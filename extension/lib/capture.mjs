// Reading frames from a <video> element and reducing each to what verification needs (bars
// cropped, edgestrip or dctmark tag, pHash-256, tile hashes), so pixels never leave the place
// they were read. The one exception: a frame narrower than 16:9 also carries its crop strip
// (segments.crop_strip: grey, 128 rows), which the crop search needs (format 4, roadmap #24).
// It goes to the extension's service worker in memory and is never stored or sent on.
// Used by the content script (a video on the page) and the offscreen document (a pasted URL).
//
// requestVideoFrameCallback gives each presented frame with its media time; frames the page
// skips under load are skipped here too, and stream.checkSampled accounts for the gaps.

import { BarCropper } from "./bars.mjs";
import { CROP_NARROWER, CROP_STRIP_ROWS } from "./constants.mjs";
import { b64, unb64 } from "./crypto.mjs";
import { decodeEdgestripTag } from "./edgestrip.mjs";
import { TagAccumulator } from "./frametag.mjs";


export class ProtectedVideo extends Error {}     // DRM or a cross-origin source: pixels unreadable
export class NotPlaying extends Error {}

const TILE_GRID = 4, TILE_BITS = 64;
// A tag must be read (CRC-valid) on this many frames before anything is looked up for it
// (docs/trust-registry.md §4.16). Here so the page scripts and the service worker share it.
export const MIN_TAG_FRAMES = 3;
// The widest frame that can be a crop of a 16:9 source (SegmentStreamVerifier._narrower). Crops
// of wider sources to frames between this and their own width aren't searched here.
export const STRIP_MAX_ASPECT = (CROP_NARROWER * 16) / 9;

/** The video element worth checking: the largest one that is visible and has frames. */
export function pickVideo(doc = document) {
  let best = null, area = 0;
  for (const v of doc.querySelectorAll("video")) {
    const r = v.getBoundingClientRect();
    const a = Math.max(0, r.width) * Math.max(0, r.height);
    if (v.readyState >= 2 && v.videoWidth > 0 && a > area) [best, area] = [v, a];
  }
  return best;
}

/** The frame's tag as check_segment_video reads it: the edgestrip strip (an exact frame number)
 * first, else dctmark (a segment number), which only then sees the frame. */
function readTag(verifier, acc, frame) {
  const strip = decodeEdgestripTag(frame);
  if (strip) return [strip, false];
  const soft = verifier.softBits(frame);
  return [soft ? acc.pushSoft(soft) : null, true];
}

function features(verifier, acc, frame, t) {
  const [tag, segmentTag] = readTag(verifier, acc, frame);
  const { hash: ph, mask: phMask } = verifier.phashMask(frame, 256);
  const { hashes, contrast, masks } = verifier.tiles(frame, TILE_GRID, TILE_BITS);
  let strip = null, stripWidth = null;
  if (frame.width < STRIP_MAX_ASPECT * frame.height) {
    const st = verifier.cropStrip(frame);
    [strip, stripWidth] = [b64(st.data), st.width];
  }
  return {
    t,
    width: frame.width,
    height: frame.height,
    strip,
    strip_width: stripWidth,
    phash: ph.toString(16).padStart(64, "0"),
    phash_mask: phMask.toString(16).padStart(64, "0"),
    tiles: hashes.map((h) => h.toString(16).padStart(TILE_BITS / 4, "0")),
    tile_masks: masks.map((h) => h.toString(16).padStart(TILE_BITS / 4, "0")),
    tile_grid: TILE_GRID,
    tile_bits: TILE_BITS,
    contrast,
    tag: tag ? [tag.videoTag, tag.frameNumber] : null,
    segment_tag: segmentTag,
  };
}

/** One frame's features, as plain JSON (BigInts as hex). When bars are cropped and `fullAcc`
 * is given, `full` holds the whole frame's too: the bars may be part of the signed picture
 * (space footage), which only the manifest can tell (stream.settleBars). */
export function frameFeatures(verifier, cropper, acc, image, t, fullAcc = null) {
  const whole = { data: image.data, width: image.width, height: image.height, channels: 4 };
  const frame = cropper.apply(whole);
  const out = features(verifier, acc, frame, t);
  if (fullAcc && (frame.width !== whole.width || frame.height !== whole.height)) {
    const { t: _, ...full } = features(verifier, fullAcc, whole, t);
    out.full = full;
  }
  return out;
}

/** Only the tag of one frame: the cheap read the badge watcher scans with (no hashes). With
 * bars cropped and `fullAcc` given, the whole frame is read too (frameFeatures). */
export function scanTag(verifier, cropper, acc, image, fullAcc = null) {
  const whole = { data: image.data, width: image.width, height: image.height, channels: 4 };
  const frame = cropper.apply(whole);
  const tag = readTag(verifier, acc, frame)[0];
  if (tag || !fullAcc || (frame.width === whole.width && frame.height === whole.height)) return tag;
  return readTag(verifier, fullAcc, whole)[0];
}

/** The size a frame is read at, at most `maxHeight` tall, keeping its aspect ratio (whole
 * pixels, even dimensions). Larger frames are scaled down by the GPU as they're drawn. */
export function readSize(width, height, maxHeight = null) {
  if (!maxHeight || height <= maxHeight) return { width, height };
  const h = maxHeight - (maxHeight % 2);
  const w = Math.max(2, Math.round((width * h) / height / 2) * 2);
  return { width: w, height: h };
}

/** The most a continuously checked frame is read at (docs/design-20-continuous-badges.md D3):
 * a 480p copy hashes ~5x faster than 1080p and matches the same manifest, as a 480p stream does. */
export const FOLLOW_MAX_HEIGHT = 480;

/** The sizes to shrink through, from (width, height) to the target: halve while that stays at
 * least the target, then one last step of at most 2x. Each 2x bilinear step averages 2x2
 * blocks, which is area averaging: a single bilinear shrink of more than 2x skips pixels, and
 * the aliasing made honest 1080p video read red from 480p copies (tests/test_extension_check.py
 * ::test_following_at_480p_matches_a_manifest_signed_at_full_size). */
export function shrinkSteps(width, height, target) {
  const steps = [];
  let w = width, h = height;
  while (h / 2 >= target.height) {
    w = Math.round(w / 2);
    h = Math.round(h / 2);
    steps.push({ width: w, height: h });
  }
  if (h !== target.height || w !== target.width) steps.push({ ...target });
  return steps;
}

/** Draws a video's current frame and reads its pixels back: at the video's own size, or with
 * `maxHeight`, scaled down to at most that tall, on the GPU, in steps of at most 2x. */
export class FrameReader {
  constructor(video, { maxHeight = null } = {}) {
    this.videoWidth = video.videoWidth;
    this.videoHeight = video.videoHeight;
    this.maxHeight = maxHeight;
    ({ width: this.width, height: this.height } = readSize(this.videoWidth, this.videoHeight, maxHeight));
    const ctx2d = (w, h) => {
      const c = new OffscreenCanvas(w, h).getContext("2d", { willReadFrequently: true });
      c.imageSmoothingEnabled = true;
      c.imageSmoothingQuality = "low";             // plain bilinear: at <= 2x a step, area averaging
      return c;
    };
    const steps = shrinkSteps(this.videoWidth, this.videoHeight, { width: this.width, height: this.height });
    // Intermediate canvases for all but the last step; the last is the one read back.
    this.chain = steps.slice(0, -1).map((s) => ctx2d(s.width, s.height));
    this.ctx = ctx2d(this.width, this.height);
  }

  /** The stream changed resolution (adaptive streaming does): read with a new one. */
  stale(video) { return video.videoWidth !== this.videoWidth || video.videoHeight !== this.videoHeight; }

  read(video) {
    if (video.mediaKeys) throw new ProtectedVideo("DRM-protected video");
    let src = video;
    for (const c of this.chain) {
      c.drawImage(src, 0, 0, c.canvas.width, c.canvas.height);
      src = c.canvas;
    }
    this.ctx.drawImage(src, 0, 0, this.width, this.height);
    try {
      return this.ctx.getImageData(0, 0, this.width, this.height);
    } catch (e) {
      if (e && e.name === "SecurityError") throw new ProtectedVideo("cross-origin video");
      throw e;
    }
  }
}

/** A crop strip as stream.mjs takes it: windows of it hashed by `verifier` on demand. */
export function stripOf(data, width, verifier) {
  return {
    width,
    window(x, w) {
      const fr = { data, width: w, height: CROP_STRIP_ROWS, channels: 1, stride: width, x };
      return { phash: (bits) => verifier.phash(fr, bits), tiles: (grid, bits) => verifier.tiles(fr, grid, bits) };
    },
  };
}

/** Back from JSON to what stream.mjs takes. `verifier` (the WASM core) hashes crop-strip
 * windows; without one, strips are dropped and the crop search doesn't run. */
export function revive(f, verifier = null) {
  const big = (h) => BigInt("0x" + h);
  const okStrip = verifier && typeof f.strip === "string" && Number.isInteger(f.strip_width) && f.strip_width > 0;
  let strip = null;
  if (okStrip) {
    let data = null;
    try { data = unb64(f.strip); } catch { /* a malformed strip: no crop search for this frame */ }
    if (data && data.length === f.strip_width * CROP_STRIP_ROWS) strip = stripOf(data, f.strip_width, verifier);
  }
  return {
    full: f.full ? revive({ ...f.full, t: f.t }, verifier) : null,
    t: f.t,
    tag: f.tag ? { videoTag: f.tag[0], frameNumber: f.tag[1] } : null,
    segmentTag: f.segment_tag ?? true,  // dctmark tags name segments, edgestrip tags frames
    features: {
      width: f.width,
      height: f.height,
      strip,
      phash(bits) {
        if (bits !== 256) throw new Error("only 256-bit pHashes were computed");
        return big(f.phash);
      },
      // segments.confident_mask of each hash; a frame captured without masks counts every bit.
      phashMask(bits) {
        if (bits !== 256) throw new Error("only 256-bit pHashes were computed");
        return { hash: big(f.phash), mask: typeof f.phash_mask === "string" ? big(f.phash_mask) : (1n << 256n) - 1n };
      },
      tiles(grid, bits) {
        if (grid !== f.tile_grid || bits !== f.tile_bits) throw new Error("tile layout not computed");
        const all = (1n << BigInt(bits)) - 1n;
        const masks = Array.isArray(f.tile_masks) && f.tile_masks.length === f.tiles.length
          ? f.tile_masks.map(big) : f.tiles.map(() => all);
        return { hashes: f.tiles.map(big), contrast: f.contrast, masks };
      },
    },
  };
}

/** Read frames from `video` while it plays, for up to `seconds` of media time. */
export async function captureFrames(video, verifier, { seconds = 10, maxFrames = 600, timeoutMs = 25_000,
  onProgress = null } = {}) {
  if (video.mediaKeys) throw new ProtectedVideo("DRM-protected video");
  if (typeof video.requestVideoFrameCallback !== "function") throw new Error("this browser can't read video frames");
  const vw = video.videoWidth, vh = video.videoHeight;
  const area = { x: 0, y: 0, width: vw, height: vh };
  const canvas = new OffscreenCanvas(area.width, area.height);
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const cropper = new BarCropper(verifier), acc = new TagAccumulator(), fullAcc = new TagAccumulator();
  const frames = [];
  let first = null;

  return await new Promise((resolve, reject) => {
    let done = false, handle = 0;
    // At the end no frame comes again: stop there rather than wait out the timeout.
    const onEnded = () => finish(null);
    const finish = (err) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      video.removeEventListener?.("ended", onEnded);
      video.cancelVideoFrameCallback?.(handle);
      if (err) reject(err);
      else if (!frames.length) reject(new NotPlaying("the video isn't playing"));
      else resolve(frames);
    };
    const timer = setTimeout(() => finish(null), timeoutMs);
    const onFrame = (now, meta) => {
      if (done) return;
      const t = meta.mediaTime;
      try {
        if (video.videoWidth !== vw || video.videoHeight !== vh) {
          finish(null);                    // the stream changed resolution: stop at what we have
          return;
        }
        ctx.drawImage(video, area.x, area.y, area.width, area.height, 0, 0, area.width, area.height);
        let image;
        try {
          image = ctx.getImageData(0, 0, area.width, area.height);
        } catch (e) {
          if (e && e.name === "SecurityError") throw new ProtectedVideo("cross-origin video");
          throw e;
        }
        frames.push(frameFeatures(verifier, cropper, acc, image, t, fullAcc));
        first ??= t;
        onProgress?.(frames.length, t - first);
        if (frames.length >= maxFrames || t - first >= seconds) {
          finish(null);
          return;
        }
      } catch (e) {
        finish(e);
        return;
      }
      handle = video.requestVideoFrameCallback(onFrame);
    };
    handle = video.requestVideoFrameCallback(onFrame);
    video.addEventListener?.("ended", onEnded);
    if (video.paused) {
      // Paused: nothing will be presented. Say so rather than start playback for the viewer.
      setTimeout(() => { if (!frames.length) finish(new NotPlaying("press play, then check again")); }, 1500);
    }
  });
}

/** The most scan reads a page may send with its first frames (watch.VideoWatcher's `reads`). */
export const MAX_TAG_READS = 32;

/** A page's scan reads as dominantTag counts them, or [] if they aren't well formed: at most
 * MAX_TAG_READS, each [videoTag (16 bits), frameNumber (24 bits)]. */
export function tagReads(reads) {
  const ok = (n, bits) => Number.isInteger(n) && n >= 0 && n < 2 ** bits;
  if (!Array.isArray(reads) || reads.length > MAX_TAG_READS) return [];
  if (!reads.every((r) => Array.isArray(r) && r.length === 2 && ok(r[0], 16) && ok(r[1], 24))) return [];
  return reads.map(([v, n]) => [v, n]);
}

/** Where the capture stopped, for check.mediaEnds (docs/extension.md "Excerpts"). */
export function mediaState(video) {
  return { duration: Number.isFinite(video.duration) ? video.duration : null, ended: video.ended === true };
}

/** The most common decoded video_tag, if read on at least `min` frames (CRC-valid each time).
 * Tags read on the whole frame (`full`, bars cropped) count too: a tag reads only on the
 * picture as signed. So do `reads`, the badge watcher's scan reads before these frames
 * ([videoTag, frameNumber] each, from tagReads). */
export function dominantTag(frames, min = MIN_TAG_FRAMES, reads = []) {
  const counts = new Map();
  for (const f of frames) {
    for (const g of [f, f.full]) if (g?.tag) counts.set(g.tag[0], (counts.get(g.tag[0]) ?? 0) + 1);
  }
  for (const [v] of reads) counts.set(v, (counts.get(v) ?? 0) + 1);
  let best = null, n = 0;
  for (const [tag, c] of counts) if (c > n) [best, n] = [tag, c];
  return n >= min ? best : null;
}
