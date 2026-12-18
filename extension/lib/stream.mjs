// framemark.segments.SegmentStreamVerifier, SegmentVideoCheck and manifest_lookup.select_manifest
// in JS: given each frame's hashes (from the WASM core) and decoded tag, decide frame by frame
// whether the video matches a signed segment manifest. Ported line for line so the extension
// reaches the CLI's verdict; tests/test_extension_stream.py replays frame sequences through
// both. Keep in step with framemark/segments.py.
//
// A frame is passed as a "features" object for the already cropped picture:
//   { width, height, phash(bits) -> BigInt, phashMask?(bits) -> { hash, mask },
//     tiles(grid, bits) -> { hashes: BigInt[], contrast: number[], masks?: BigInt[] },
//     strip: null | { width, window(x, w) -> { phash(bits), tiles(grid, bits) } } }
// The masks are segments.confident_mask: the bits the verifier counts. Without them every bit
// counts (strip windows: the crop path doesn't skip bits, as in segments.py).
// so the WASM work is only done when a check needs it (tiles only for v3, and only on some frames).
// `strip` is the frame's segments.crop_strip, for v4's crop search (frames narrower than 16:9).

import * as C from "./constants.mjs";
import { INTERIOR_THRESHOLDS } from "./manifest.mjs";
import { cropWindowWidth } from "./verifier.mjs";

export const OK = "ok";
export const NO_MATCH = "no_match";
export const CONTENT_MISMATCH = "content_mismatch";
export const DISCONTINUITY = "discontinuity";
export const FOREIGN_TAG = "foreign_tag";
export const PARTIAL = "partial";
export const CROPPED = "cropped";      // v4: a vertical or square crop of the signed picture
// Frames with bars compared both ways before the crop is kept anyway (segments.BAR_LOOKS).
export const BAR_LOOKS = 90;

const MATCH_RATIO = C.MATCH_RATIO;

function popcount32(x) {
  x -= (x >>> 1) & 0x55555555;
  x = (x & 0x33333333) + ((x >>> 2) & 0x33333333);
  return (((x + (x >>> 4)) & 0x0f0f0f0f) * 0x01010101) >>> 24;
}

/** Hamming distance between BigInts (any width). */
export function hamming(a, b) {
  let x = a ^ b, n = 0;
  while (x) {
    n += popcount32(Number(x & 0xffffffffn));
    x >>= 32n;
  }
  return n;
}

/** segments.masked_hamming: bits that differ, counting only those set in `mask`. */
export function maskedHamming(a, b, mask) {
  return hamming((a ^ b) & mask, 0n);
}

const allBits = (bits) => (1n << BigInt(bits)) - 1n;

/** The frame's full pHash and confident_mask (segments.phash_and_mask). */
function hashAndMask(frame, bits) {
  return frame.phashMask ? frame.phashMask(bits) : { hash: frame.phash(bits), mask: allBits(bits) };
}

/** segments.tile_hashes_contrast_masks */
function tilesOf(frame, grid, bits) {
  const t = frame.tiles(grid, bits);
  return { hashes: t.hashes, contrast: t.contrast, masks: t.masks ?? t.hashes.map(() => allBits(bits)) };
}

/** Python's round() for x.5 (to even) as int(round(v)) */
function pyRound(v) {
  const f = Math.floor(v), d = v - f;
  if (d > 0.5) return f + 1;
  if (d < 0.5) return f;
  return f % 2 === 0 ? f : f + 1;
}

export function interiorTiles(grid) {
  const out = [];
  for (let r = 1; r < grid - 1; r++) for (let c = 1; c < grid - 1; c++) out.push(r * grid + c);
  return out;
}

/** segments.tile_verdict */
export function tileVerdict(matches, grid) {
  const n = grid * grid;
  const share = matches.filter(Boolean).length / n;
  const bad = [];
  matches.forEach((m, i) => { if (!m) bad.push([Math.floor(i / grid), i % grid]); });
  if (!bad.length) return { partial: true, share, reason: "all tiles match" };
  if (bad.some(([r, c]) => r > 0 && r < grid - 1 && c > 0 && c < grid - 1)) {
    return { partial: false, share, reason: "the middle of the picture differs" };
  }
  if (share < C.TILE_MIN_SHARE) return { partial: false, share, reason: "too few tiles match" };
  const sides = [(r) => r === 0, (r) => r === grid - 1, (r, c) => c === 0, (r, c) => c === grid - 1];
  for (let i = 0; i < 4; i++) {
    for (let j = i; j < 4; j++) {
      if (bad.every(([r, c]) => sides[i](r, c) || sides[j](r, c))) {
        return { partial: true, share, reason: "differs only along the edges" };
      }
    }
  }
  return { partial: false, share, reason: "differences on more than two sides" };
}

const fc = (status, frameNumber, distance, method, tileShare = null) => ({ status, frameNumber, distance, method, tileShare });

export class SegmentStreamVerifier {
  /** `vtag` is `await manifest.videoTag()`; the constructor stays synchronous. */
  constructor(manifest, vtag, { threshold = null, window = null } = {}) {
    this.manifest = manifest;
    this._bits = manifest.hashBits;
    this._ints = manifest.allPhashes();
    this._words = this._bits / 32;
    this._ph = new Uint32Array(this._ints.length * this._words);
    this._ints.forEach((p, i) => this._ph.set(this._toWords(p), i * this._words));
    this._threshold = threshold ?? manifest.threshold;
    this._window = window ?? Math.max(15, pyRound(manifest.fps * 2));
    this._vtag = vtag;
    this._tiles = manifest.allTiles();
    this._cropInts = manifest.allCropPhashes();
    this._cropPh = new Uint32Array(this._cropInts.length * this._words);
    this._cropInts.forEach((p, i) => this._cropPh.set(this._toWords(p), i * this._words));
    this._cropTiles = manifest.allCropTiles();
    this._cropX = null;                  // window position found in the last cropped frame
    this.cropped = 0;
    this.lastIndex = null;
    this.maxIndex = -1;
    this.checked = 0;
    this.failures = 0;
    this.partials = 0;
    this.foreign = 0;
    this._frame = [0n, 0n];              // the frame being checked: [pHash, confident_mask]
    this._near = null;                   // a seek found no pHash: the media-time index to place by
    // Frames a match may sit from the expected one before it counts as a jump. 0 is the CLI's
    // rule (it sees every frame); sampled playback (SampledCheck) allows the player's timing.
    this.slack = 0;
  }

  _toWords(p) {
    const w = new Uint32Array(this._words);
    for (let k = this._words - 1; k >= 0; k--) {
      w[k] = Number(p & 0xffffffffn);
      p >>= 32n;
    }
    return w;
  }

  _distance(q, i, table = this._ph, m = null) {
    let d = 0;
    const o = i * this._words;
    if (m === null) for (let k = 0; k < this._words; k++) d += popcount32((table[o + k] ^ q[k]) >>> 0);
    else for (let k = 0; k < this._words; k++) d += popcount32(((table[o + k] ^ q[k]) & m[k]) >>> 0);
    return d;
  }

  /** `table`: the signed hashes to search (the full-frame ones, or the crop path's). `mask`:
   * the bits of `ph` to count (confident_mask; null: all). */
  _align(ph, bounds = null, table = this._ph, mask = null) {
    const n = table.length / this._words;
    const q = this._toWords(ph), m = mask === null ? null : this._toWords(mask);
    const expected = this._expected();
    let lo = Math.max(0, expected - this._window), hi = Math.min(n, expected + this._window + 1);
    let searches = [[lo, hi], [0, n]];
    if (bounds !== null) {
      lo = Math.max(lo, bounds[0]);
      hi = Math.min(hi, bounds[1]);
      searches = [[lo, hi], bounds];
    }
    for (const [a, b] of searches) {
      if (a >= b) continue;
      let best = Infinity;
      const d = [];
      for (let i = a; i < b; i++) {
        d.push(this._distance(q, i, table, m));
        if (d[d.length - 1] < best) best = d[d.length - 1];
      }
      if (best <= this._threshold) {
        let idx = null;
        for (let i = 0; i < d.length; i++) {
          if (d[i] === best && (idx === null || Math.abs(a + i - expected) < Math.abs(idx - expected))) idx = a + i;
        }
        if (lo <= expected && expected < hi && expected < n) {
          const de = this._distance(q, expected, table, m);
          if (de <= this._threshold) return [expected, de];
        }
        return [idx, best];
      }
    }
    return [null, null];
  }

  /** SegmentStreamVerifier.check on a cropped frame. `frame` may be null with `phash` given
   * (choosing among candidate manifests): then tiles are not checked. */
  check(frame, tag = null, { phash = null, segmentTag = false } = {}) {
    const placing = this._placing();
    if (phash === null && frame !== null && frame.strip && this._narrower(frame)) {
      const r = this.checkCropStrip(frame.strip);
      if (r !== null) return this._place(r, placing);
    }
    return this._place(this._check(frame, tag, phash, segmentTag), placing);
  }

  /** After a seek whose pHash matched nothing (a logo or a caption over the picture), the stream
   * has no position: the next frame's tiles place it near its media time instead of frame 0, as
   * the pHash would have, and that first match is a placement, not a jump. */
  _placing() {
    return this._near !== null && this.lastIndex === null;
  }

  /** The frame placed the stream, or it stays unplaced for the next one. */
  _place(r, placing) {
    if (!placing) return r;
    const matched = r.frameNumber !== null && r.status !== NO_MATCH && r.status !== CONTENT_MISMATCH;
    if (matched) this._near = null;
    else this.lastIndex = null;
    return r;
  }

  /** The index the next frame should show: after the last one, or where a failed seek left it. */
  _expected(last = this.lastIndex) {
    if (last !== null) return last + 1;
    if (this._near === null) return 0;
    return Math.max(0, Math.min(this._ints.length - 1, this._near));
  }

  _check(frame, tag, phash, segmentTag) {
    const before = this.lastIndex, beforeMax = this.maxIndex;
    const r = this._checkFull(frame, tag, phash, segmentTag);
    if (!this._tiles.length || frame === null) return r;
    if (r.status === NO_MATCH || r.status === CONTENT_MISMATCH) {
      const alt = this._tileFallback(frame, r, before, segmentTag ? tag : null);
      if (alt !== null) return alt;
    } else if (r.status === OK && frame.height >= C.INTERIOR_MIN_HEIGHT) {
      return this._interiorCheck(frame, r, before, beforeMax);
    }
    return r;
  }

  /** v4: the frame is clearly narrower (relative to its height) than the signed one. */
  _narrower(frame) {
    const m = this.manifest;
    return m.hasCrops && frame.height > 0 && frame.width * m.sourceHeight < C.CROP_NARROWER * m.sourceWidth * frame.height;
  }

  /** segments.SegmentStreamVerifier.check_crop_strip: slide the signed crop window across the
   * frame's crop strip; CROPPED where a position matches a signed window (pHash within
   * threshold, tiles passing _cropTilesPass), else null (the frame is then checked as usual). */
  checkCropStrip(strip) {
    const ww = strip.width, iw = cropWindowWidth(C.CROP_WORK_HEIGHT);
    if (iw > ww) return null;
    const xs = [];
    for (let x = 0; x <= ww - iw; x++) xs.push(x);
    const placing = this._placing(), expected = this._expected();
    const n = this._cropInts.length;
    const wins = new Map(), hashes = new Map();
    const win = (x) => {
      if (!wins.has(x)) wins.set(x, strip.window(x, iw));
      return wins.get(x);
    };
    const phAt = (x) => {
      if (!hashes.has(x)) hashes.set(x, win(x).phash(this._bits));
      return hashes.get(x);
    };
    const accept = (x, idx, overlay = false) => {
      const v = this._cropTilesPass(win(x), idx);
      if (v === null || (overlay && v.share >= 1.0)) return null;
      const dist = hamming(phAt(x), this._cropInts[idx]);
      this.checked += 1;
      this._cropX = x;
      this.lastIndex = idx;
      this.maxIndex = Math.max(this.maxIndex, idx);
      if (!placing && this._jumped(idx, expected)) {
        this.failures += 1;
        return fc(DISCONTINUITY, idx, dist, "crop", v.share);
      }
      this.cropped += 1;
      return fc(CROPPED, idx, dist, "crop", v.share);
    };
    const tryExpected = (cands) => {
      if (expected >= n) return null;
      const ranked = cands.map((x) => [hamming(phAt(x), this._cropInts[expected]), x])
        .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      for (const [d, x] of ranked) {
        if (d > this._threshold) break;
        const r = accept(x, expected);
        if (r !== null) return r;
      }
      return null;
    };
    let r;
    if (this._cropX !== null) {
      const lock = xs.filter((x) => Math.abs(x - this._cropX) <= C.CROP_LOCK_PX);
      if ((r = tryExpected(lock)) !== null) return r;
    }
    if ((r = tryExpected(xs)) !== null) return r;
    // A caption over the crop: the expected frame's tiles near the last position, without the
    // pHash, if an edge tile differs (an overlay must explain the pHash miss).
    if (expected < n) {
      const home = this._cropX !== null ? this._cropX : Math.floor((ww - iw) / 2);
      const near = xs.filter((x) => Math.abs(x - home) <= C.CROP_LOCK_PX)
        .sort((a, b) => Math.abs(a - home) - Math.abs(b - home));          // stable, as sorted()
      for (const x of near) if ((r = accept(x, expected, true)) !== null) return r;
    }
    const best = [];
    for (const x of xs) {
      const [idx, dist] = this._align(phAt(x), null, this._cropPh);
      if (idx !== null) best.push([dist, Math.abs(idx - expected), x, idx]);
    }
    best.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3]);
    for (const [, , x, idx] of best) if ((r = accept(x, idx)) !== null) return r;
    return null;
  }

  /** segments._crop_tiles_pass: the tile verdict of a crop window against signed frame idx's,
   * if it passes (interior tiles CROP_INTERIOR_WORST / _REST, edge tiles as tileVerdict). */
  _cropTilesPass(w, idx) {
    const grid = this.manifest.tileGrid, t = this.manifest.tileThreshold;
    const { hashes: got, contrast } = w.tiles(grid, this.manifest.tileBits);
    const ref = this._cropTiles[idx];
    const interior = interiorTiles(grid);
    const dists = interior.filter((i) => contrast[i] >= C.INTERIOR_FLAT_STD)
      .map((i) => hamming(got[i], ref[i])).sort((a, b) => b - a);
    if (dists.length && (dists[0] > C.CROP_INTERIOR_WORST || dists.slice(1).some((x) => x > C.CROP_INTERIOR_REST))) {
      return null;
    }
    const inner = new Set(interior), matches = [];
    for (let k = 0; k < Math.min(got.length, ref.length); k++) matches.push(inner.has(k) || hamming(got[k], ref[k]) <= t);
    const v = tileVerdict(matches, grid);
    return v.partial ? v : null;
  }

  /** idx -> whether `frame`'s interior tiles match signed frame idx (the _interiorCheck test),
   * or null where that check doesn't run (no tiles, no pixels, a frame too small). */
  _interiorPasses(frame) {
    if (!this._tiles.length || frame === null || !(frame.height >= C.INTERIOR_MIN_HEIGHT)) return null;
    const grid = this.manifest.tileGrid;
    const { hashes: got, contrast, masks } = tilesOf(frame, grid, this.manifest.tileBits);
    const ti = INTERIOR_THRESHOLDS[this.manifest.tileBits];
    const inner = interiorTiles(grid).filter((i) => contrast[i] >= C.INTERIOR_FLAT_STD);
    return (idx) => {
      const ref = this._tiles[idx];
      return inner.filter((i) => maskedHamming(got[i], ref[i], masks[i]) > ti).length <= C.INTERIOR_MAX_MISSES;
    };
  }

  /** If the interior tiles don't match frame N, the signed frames up to RESYNC_FRAMES away
   * whose pHash also matches are tried, nearest first (segments.py _interior_check). */
  _interiorCheck(frame, r, before, beforeMax) {
    const grid = this.manifest.tileGrid;
    const { hashes: got, contrast, masks } = tilesOf(frame, grid, this.manifest.tileBits);
    const t = this.manifest.tileThreshold, ti = INTERIOR_THRESHOLDS[this.manifest.tileBits];
    const inner = interiorTiles(grid).filter((i) => contrast[i] >= C.INTERIOR_FLAT_STD);
    const passes = (idx) => {
      const ref = this._tiles[idx];
      return inner.filter((i) => maskedHamming(got[i], ref[i], masks[i]) > ti).length <= C.INTERIOR_MAX_MISSES;
    };
    const share = (idx) => {
      const ref = this._tiles[idx];
      let matched = 0;
      for (let i = 0; i < Math.min(got.length, ref.length); i++) if (maskedHamming(got[i], ref[i], masks[i]) <= t) matched++;
      return matched / ref.length;
    };
    const f = r.frameNumber;
    if (passes(f)) {
      r.tileShare = share(f);
      return r;
    }
    if (r.method !== "tag") {
      const n = this._ints.length, [ph, fm] = this._frame;
      const expected = this._expected(before);
      // The best pHash match whose tiles pass, nearest the expected position on ties (as _align).
      const near = [];
      for (let i = Math.max(0, f - C.RESYNC_FRAMES); i < Math.min(n, f + C.RESYNC_FRAMES + 1); i++) {
        if (i !== f) near.push([maskedHamming(ph, this._ints[i], fm), Math.abs(i - expected), i]);
      }
      near.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
      for (const [dist, , idx] of near) {
        if (dist > this._threshold || !passes(idx)) continue;
        this.lastIndex = idx;
        this.maxIndex = Math.max(beforeMax, idx);
        if (this._jumped(idx, expected)) {
          this.failures += 1;
          return fc(DISCONTINUITY, idx, dist, r.method, share(idx));
        }
        return fc(OK, idx, dist, r.method, share(idx));
      }
    }
    this.failures += 1;
    return fc(CONTENT_MISMATCH, f, r.distance, "tiles", share(f));
  }

  _tileFallback(frame, r, last, segTag) {
    const n = this._tiles.length;
    const placing = last === null && this._near !== null;
    const expected = this._expected(last);
    let cands;
    if (r.status === CONTENT_MISMATCH && r.method === "tag") {
      cands = [r.frameNumber];
    } else {
      let lo = Math.max(0, expected - this._window), hi = Math.min(n, expected + this._window + 1);
      if (segTag !== null && segTag.videoTag === this._vtag && segTag.frameNumber < this.manifest.segments.length) {
        // Placing: the whole tagged segment, as seek searches it (media time says nothing
        // about the signed index in a cut or shuffled copy).
        const seg = this.manifest.segments[segTag.frameNumber];
        const end = seg.firstFrame + seg.phashes.length;
        lo = placing ? seg.firstFrame : Math.max(lo, seg.firstFrame);
        hi = placing ? end : Math.min(hi, end);
      }
      cands = [];
      for (let i = lo; i < hi; i++) cands.push(i);
      cands.sort((x, y) => Math.abs(x - expected) - Math.abs(y - expected));      // stable, as sorted()
    }
    const grid = this.manifest.tileGrid;
    const { hashes: got, contrast, masks } = tilesOf(frame, grid, this.manifest.tileBits);
    const t = this.manifest.tileThreshold;
    const flat = new Set(interiorTiles(grid).filter((i) => contrast[i] < C.INTERIOR_FLAT_STD));
    let best = null;
    for (const idx of cands) {
      if (idx === null || !(idx >= 0 && idx < n)) continue;
      const ref = this._tiles[idx];
      const matches = [];
      for (let k = 0; k < Math.min(got.length, ref.length); k++) matches.push(flat.has(k) || maskedHamming(got[k], ref[k], masks[k]) <= t);
      const v = tileVerdict(matches, grid);
      if (best === null || v.share > best.share) best = v;
      if (!v.partial) continue;
      this.lastIndex = idx;
      this.maxIndex = Math.max(this.maxIndex, idx);
      this.failures -= 1;
      const dist = maskedHamming(this._frame[0], this._ints[idx], this._frame[1]);
      if (!placing && this._jumped(idx, expected)) {
        this.failures += 1;
        return fc(DISCONTINUITY, idx, dist, "tiles", v.share);
      }
      this.partials += 1;
      return fc(PARTIAL, idx, dist, "tiles", v.share);
    }
    r.tileShare = best === null ? null : best.share;
    return null;
  }

  _checkFull(frame, tag, phash, segmentTag) {
    // Only a frame with pixels gets a confident_mask: a bare pHash counts every bit.
    const { hash: ph, mask } = phash === null ? hashAndMask(frame, this._bits) : { hash: phash, mask: allBits(this._bits) };
    this._frame = [ph, mask];
    this.checked += 1;
    const n = this._ints.length;
    const expected = this._expected();
    if (tag !== null && tag.videoTag !== this._vtag) this.foreign += 1;
    if (segmentTag && tag !== null && (tag.videoTag !== this._vtag || tag.frameNumber >= this.manifest.segments.length)) {
      tag = null;
    }
    if (tag !== null && tag.videoTag !== this._vtag) {
      this.failures += 1;
      this.lastIndex = expected;
      return fc(FOREIGN_TAG, tag.frameNumber, null, "tag");
    }
    let idx, dist, method;
    if (tag !== null && segmentTag) {
      const seg = this.manifest.segments[tag.frameNumber];
      const de = expected < n ? maskedHamming(ph, this._ints[expected], mask) : null;
      if (de !== null && de <= this._threshold) {
        [idx, dist] = [expected, de];
      } else {
        [idx, dist] = this._align(ph, [seg.firstFrame, seg.firstFrame + seg.phashes.length], this._ph, mask);
      }
      method = "segment-tag";
      if (idx === null) {
        [idx, dist] = this._align(ph, null, this._ph, mask);
        method = "phash";
      }
      if (idx === null) {
        this.failures += 1;
        this.lastIndex = expected;
        return fc(NO_MATCH, null, null, method);
      }
    } else if (tag !== null && tag.frameNumber < n) {
      [idx, method] = [tag.frameNumber, "tag"];
      dist = maskedHamming(ph, this._ints[idx], mask);
      if (dist > this._threshold) {
        this.failures += 1;
        this.lastIndex = idx;
        return fc(CONTENT_MISMATCH, idx, dist, method);
      }
    } else {
      [idx, dist] = this._align(ph, null, this._ph, mask);
      method = "phash";
      if (idx === null) {
        this.failures += 1;
        this.lastIndex = expected;
        return fc(NO_MATCH, null, null, method);
      }
    }
    this.lastIndex = idx;
    this.maxIndex = Math.max(this.maxIndex, idx);
    if (this._jumped(idx, expected)) {
      this.failures += 1;
      return fc(DISCONTINUITY, idx, dist, method);
    }
    return fc(OK, idx, dist, method);
  }

  get foreignMarks() { return this.foreign >= C.FOREIGN_MIN_FRAMES; }

  // -- sampled playback (extension only; not in segments.py) ----------------------------------
  // The Python verifier sees every frame from the first. A page's <video> is sampled: it starts
  // wherever the viewer is and frames are skipped when the machine is busy. seek places the
  // stream; SampledCheck then expects each frame at its media time. Every frame is still matched
  // against its signed pHash.

  /** Place the stream: at a match near the media time if there is one (below), else where
   * `phash` best matches (anywhere, or inside the tagged segment). On ties, the index nearest
   * `near` (the frame's media time times fps), then the lowest: in a held shot many frames tie exactly, and the lowest put a capture joining at 0.3 s one frame
   * early, so the cut that followed read as a jump (YouTube #1, 2026-12-04). Not _align, which
   * prefers the expected index (0 here) whenever it is within threshold: in a still opening
   * that put a capture starting at frame 3 on frame 0. */
  seek(phash, segTag = null, near = null, mask = null, frame = null) {
    let [lo, hi] = [0, this._ints.length];
    if (segTag !== null && segTag.videoTag === this._vtag && segTag.frameNumber < this.manifest.segments.length) {
      const seg = this.manifest.segments[segTag.frameNumber];
      [lo, hi] = [seg.firstFrame, seg.firstFrame + seg.phashes.length];
    }
    const q = this._toWords(phash), m = mask === null ? null : this._toWords(mask);
    const far = (i) => (near === null ? 0 : Math.abs(i - near));
    const pick = (a, b, ok = null) => {
      let idx = null, best = Infinity;
      for (let i = Math.max(0, a); i < Math.min(this._ints.length, b); i++) {
        const d = this._distance(q, i, this._ph, m);
        if (ok !== null && d <= this._threshold && !ok(i)) continue;
        if (d < best || (d === best && far(i) < far(idx))) [idx, best] = [i, d];
      }
      return best > this._threshold ? null : idx;
    };
    // A match within RESYNC_FRAMES of the media time first, then the best in the tagged segment
    // (or anywhere). In a near-still shot many frames match and the closest hash is noise: taking
    // it put a 720p copy of the Artemis launch half a second off its media time, and the motion
    // that followed read as a cut. The media-time window may cross into the next segment: a
    // dctmark tag is read over several frames, so the first frames can carry the segment before.
    // Near the media time, a frame with interior tiles must pass them too, as every frame
    // checked after must: where pHash can't tell still frames apart, the tiles can.
    const passes = near === null ? null : this._interiorPasses(frame);
    let idx = near === null ? null : pick(near - C.RESYNC_FRAMES, near + C.RESYNC_FRAMES + 1, passes ?? (() => true));
    if (idx === null) idx = pick(lo, hi);
    this.lastIndex = idx === null ? null : idx - 1;
    this._near = idx === null && near !== null ? near : null;
    return idx;
  }

  /** `idx` is not where the stream should be: further from `expected` than the slack allows,
   * and not a frame that looks the same (a held shot). */
  _jumped(idx, expected) {
    return Math.abs(idx - expected) > this.slack && !this._sameContent(idx, expected);
  }

  _sameContent(a, b) {
    const n = this._ints.length;
    if (!(a >= 0 && a < n && b >= 0 && b < n)) return false;
    return hamming(this._ints[a], this._ints[b]) <= Math.floor(this._threshold / 2);
  }

  finish() { return this.maxIndex >= this.manifest.totalFrames - 1; }
}

/** segment_playback.SegmentVideoCheck: per-frame results gathered into a verdict. */
export class SegmentVideoCheck {
  constructor() {
    this.checked = 0;
    this.counts = {};
    this.methods = {};
    this.failures = [];
    this.tileShares = [];
    this.croppedFrames = 0;           // v4: frames that are a crop of the signed picture (CROPPED)
    this.complete = false;
    this.overLimit = false;
    this.foreign = 0;
    this.foreignMarks = false;
    this.cropText = "";
    this.trimStart = 0;               // signed frames missing before the copy's first (an excerpt)
    this.trimEnd = 0;                 // and after its last
    this.extra = 0;                   // frames of the copy outside what was signed (from its duration)
  }

  add(r) {
    this.counts[r.status] = (this.counts[r.status] ?? 0) + 1;
    this.methods[r.method] = (this.methods[r.method] ?? 0) + 1;
    if (r.status === PARTIAL) this.tileShares.push(r.tileShare);
    else if (r.status === CROPPED) this.croppedFrames += 1;
    else if (r.status !== OK) this.failures.push([this.checked, r]);
    this.checked += 1;
  }

  finishWith(sv, cropText = "") {
    this.cropText = cropText;
    this.complete = sv.finish();
    this.foreign = sv.foreign;
    this.foreignMarks = sv.foreignMarks;
    return this;
  }

  get bad() {
    return Object.entries(this.counts).filter(([k]) => k !== OK && k !== PARTIAL && k !== CROPPED)
      .reduce((a, [, v]) => a + v, 0);
  }

  get partialFrames() { return this.tileShares.length; }

  get tileShare() {
    if (!this.tileShares.length) return null;
    return [...this.tileShares].sort((a, b) => a - b)[Math.floor(this.tileShares.length / 2)];
  }

  get intact() { return this.bad === 0 && this.complete && !this.overLimit && this.checked > 0; }
}

/** Check frames sampled from playback (each with `t`, its media time in seconds), accounting
 * for where playback started and for skipped frames. Returns the SegmentVideoCheck.
 *
 * fromStart / toEnd / duration: see SampledCheck.result (docs/extension.md "Excerpts"). */
export function checkSampled(manifest, vtag, frames, { fromStart = false, toEnd = false, duration = null } = {}) {
  return new SampledCheck(manifest, vtag).add(frames).result({ fromStart, toEnd, duration });
}

/** checkSampled, one stretch of frames at a time (docs/design-20-continuous-badges.md D3): the
 * stream verifier keeps its place in the signed video between stretches, so a video checked
 * as it plays gives the same result as all its frames checked at once. ``result()`` can be
 * read after every stretch; it doesn't end the check. */
// Signed video missing at an end, in seconds, before a copy is called an excerpt (result()).
export const EXCERPT_MIN_S = 0.25;
// Frames remembered for _ambiguous: past this many, a placement has had its chance to be wrong.
const MAX_SINCE = 600;

export class SampledCheck {
  constructor(manifest, vtag) {
    this.manifest = manifest;
    this.sv = new SegmentStreamVerifier(manifest, vtag);
    this.out = new SegmentVideoCheck();
    // The player's frame times are off by up to one of its frames, and YouTube serves 480p and
    // below at 30 fps: one such frame is 2 signed frames of a 60 fps video (33 ms).
    this.sv.slack = Math.max(1, Math.round(manifest.fps / 30));
    this.offset = null;
    this.since = [];                    // the frames matched since it was set: [media-time index, pHash, mask]
    this.seeked = false;                // placed by seek, and no frame matched since
    this.prevT = null;
    this.firstT = null;
    this.first = null;
    this.last = null;
  }

  add(frames) {
    const m = this.manifest, sv = this.sv;
    for (const f of frames) {
      const gap = this.prevT === null ? null : Math.round((f.t - this.prevT) * m.fps);
      const at = Math.round(f.t * m.fps);
      // Unplaced (the last seek's frame matched nothing), a jump back or a long gap: seek again.
      if (gap === null || gap <= 0 || gap > m.fps * 5 || sv.lastIndex === null || this.offset === null) {
        const { hash, mask } = hashAndMask(f.features, m.hashBits);
        const idx = sv.seek(hash, f.segmentTag ? f.tag : null, at, mask, f.features);
        this.offset = idx === null ? null : this._offset(idx, at);
        this.since = [];
        this.seeked = idx !== null;
      } else {
        // Where this frame should be: its media time, shifted as placed. Not the last match plus
        // the gap: rounding each gap let the position drift a frame at a time unchecked.
        sv.lastIndex = at + this.offset - 1;
      }
      this.prevT = f.t;
      if (this.firstT === null) this.firstT = f.t;
      let r = sv.check(f.features, f.tag, { segmentTag: f.segmentTag });
      if (r.status === DISCONTINUITY && (this.seeked || this._ambiguous(r.frameNumber - at))) {
        // Not a cut: nothing matched since seek placed the stream, and this frame's full check
        // (tiles too) put it elsewhere; or every frame since the placement fits the new one as
        // well (a still shot, where many signed frames match and seek took one a few frames
        // off). Both seen on copies with their opening cut off: no media time to place them by,
        // and the launch pad is still.
        sv.failures -= 1;
        r = { ...r, status: OK };
        this.offset = r.frameNumber - at;
      }
      // Placed by this frame (after a seek that matched nothing), or moved by a counted jump:
      // the next frames are expected from here. A match within the slack moves nothing, so
      // frames dropped one at a time add up to a jump.
      const matched = r.frameNumber !== null && r.status !== NO_MATCH && r.status !== CONTENT_MISMATCH
        && r.status !== FOREIGN_TAG;
      if (matched && (this.offset === null || r.status === DISCONTINUITY)) {
        this.offset = this._offset(r.frameNumber, at);
        this.since = [];
      }
      if (matched && this.since.length < MAX_SINCE) {
        const [hash, mask] = sv._frame;
        this.since.push([at, sv._toWords(hash), mask === null ? null : sv._toWords(mask)]);
      }
      if (matched) this.seeked = false;
      this.out.add(r);
      if (this.out.checked === 1) this.first = r.frameNumber;
      this.last = r.frameNumber;
    }
    return this;
  }

  /** Whether offset `o` explains every frame matched since the placement too: each would have
   * matched the signed frame `o` names for it (pHash within threshold). Then a jump to `o`
   * moves the placement, and isn't counted. A frame only the old placement explains (motion)
   * rules it out, so a cut after motion is still a jump. */
  _ambiguous(o) {
    const sv = this.sv;
    if (this.offset === null || !this.since.length || this.since.length >= MAX_SINCE) return false;
    return this.since.every(([a, q, m]) => a + o >= 0 && a + o < sv._ints.length
      && sv._distance(q, a + o, sv._ph, m) <= sv._threshold);
  }

  /** Signed index minus media-time index. A placement within the slack of the media time is
   * taken as the media time itself (a copy that plays from the start, as on YouTube): the
   * player's frame times are off by up to a frame, and an offset learned from one of them would
   * add that error to every frame after. Not within RESYNC_FRAMES: at 25 or 30 fps that is
   * more than the slack, and a copy 2 frames off (its first 2 frames gone) failed every frame,
   * a counted jump snapping back to the same wrong place each time. */
  _offset(idx, at) {
    return Math.abs(idx - at) <= this.sv.slack ? 0 : idx - at;
  }

  /** Media seconds from the first frame checked to the last. */
  get seconds() { return this.firstT === null ? 0 : this.prevT - this.firstT; }

  /** The check so far, and how much of the signed video the copy holds (docs/extension.md
   * "Excerpts"): trimStart / trimEnd signed frames missing before / after it, `extra` frames of
   * it outside what was signed. Each up to EXCERPT_MIN_S counts as none.
   *
   * duration: the copy's length in seconds (the <video>'s). With the stream placed, it says
   * where the copy starts and ends in the signed video wherever the viewer joined: the signed
   * frame at media time 0 is the media-time index plus the placement's offset.
   * fromStart / toEnd: the capture began at the start of the media / reached its end. Then the
   * first / last frame read says the same from the pixels. */
  result({ fromStart = false, toEnd = false, duration = null } = {}) {
    const out = this.out, fps = this.manifest.fps, total = this.manifest.totalFrames;
    out.finishWith(this.sv);
    let before = 0, after = 0, extra = 0;
    // A frame that matched nothing is already a failure; only a matched end can show a trim.
    if (fromStart && this.first !== null && this.firstT !== null) before = this.first - Math.round(this.firstT * fps);
    if (toEnd && this.last !== null) after = total - 1 - this.last;
    if (Number.isFinite(duration) && duration > 0 && this.offset !== null) {
      const first = this.offset, last = this.offset + Math.round(duration * fps) - 1;
      before = Math.max(before, first);
      after = Math.max(after, total - 1 - last);
      extra = Math.max(0, -first) + Math.max(0, last - (total - 1));
    }
    // Where the copy starts is known to a few frames: in a still or slow shot, frames that far
    // apart look the same, and the placement can be on any of them (0.1 s on the Artemis
    // launch). A quarter second missing at an end says nothing about context; more does.
    const over = (n) => (n > Math.max(C.RESYNC_FRAMES + this.sv.slack, Math.round(fps * EXCERPT_MIN_S)) ? n : 0);
    out.trimStart = over(before);
    out.trimEnd = over(after);
    out.extra = over(extra);
    return out;
  }
}

/** Bars the capture cropped may be part of the signed picture (space footage: black above and
 * below a planet). segments.SegmentStreamVerifier.crop decides it per video: each frame with
 * bars (`full` set) is compared both ways against every signed pHash, until only the full
 * frame matches (bars signed: the whole frame from then on) or only the cropped one does
 * (padding: keep cropping), or BAR_LOOKS frames have been looked at. Returns the frames to check. */
export function settleBars(manifest, frames) {
  return new BarSettler(manifest).settle(frames);
}

/** settleBars across stretches of frames (continuous checking): the decision, once made,
 * holds for the rest of the video. */
export class BarSettler {
  constructor(manifest) {
    this.manifest = manifest;
    this.full = false;
    this.settled = false;
    this.looks = 0;
  }

  settle(frames) {
    if (!this.full && !this.settled && !frames.some((f) => f.full)) return frames;
    const m = this.manifest;
    const ints = m.allPhashes(), bits = m.hashBits, thr = m.threshold;
    const somewhere = (f) => ints.some((p) => hamming(f.features.phash(bits), p) <= thr);
    const out = [];
    for (const f of frames) {
      if (this.full) {
        out.push(f.full ?? f);
        continue;
      }
      if (!this.settled && f.full) {
        this.looks += 1;
        const whole = somewhere(f.full), cut = somewhere(f);
        if (whole && !cut) {
          this.full = this.settled = true;
          out.push(f.full);
          continue;
        }
        if ((cut && !whole) || this.looks >= BAR_LOOKS) this.settled = true;
      }
      out.push(f);
    }
    return out;
  }
}

/** The frames a candidate is scored on: the first SAMPLE_FRAMES frames' worth of media time
 * (the CLI scores the first SAMPLE_FRAMES decoded frames, about 1.5 s at 60 fps). A page's
 * frames are a sparse sample (the badge reads 8 a second), so counting SAMPLE_FRAMES of them
 * reached 10 s into the video, and an edit there turned a doctored copy into "no signature"
 * instead of red. At least MIN_SCORE_FRAMES frames, at most SAMPLE_FRAMES. */
export const MIN_SCORE_FRAMES = 8;

export function scoringSample(frames, fps) {
  const n = Math.min(frames.length, C.SAMPLE_FRAMES);
  if (!(fps > 0) || !n || typeof frames[0].t !== "number") return frames.slice(0, n);
  const end = frames[0].t + C.SAMPLE_FRAMES / fps;
  let k = 0;
  while (k < n && frames[k].t < end - 1e-6) k++;
  return frames.slice(0, Math.max(k, Math.min(MIN_SCORE_FRAMES, n)));
}

/** The CLI's lookup (manifest_lookup.sample_video + select_manifest) for sampled frames: a
 * verified candidate must match MATCH_RATIO of the frames in its first SAMPLE_FRAMES frames'
 * worth of media time (scoringSample). A frame matches
 * if its full pHash does (content_score's rule, so an interior-tile failure or a frame out of
 * order still counts: the check that follows fails it) or its tiles make it partial (captions; the CLI's pHash-only
 * samples can't see that). Scoring every frame with failures counted against the manifest
 * turned an edited video into "no signature". The best score whose key `keyOk` accepts wins.
 * An `embedded` manifest is used as is, as find_manifest's is: only signatures and key count. */
export async function chooseManifest(frames, candidates, tag, { keyOk = null, minRatio = MATCH_RATIO,
  embedded = false } = {}) {
  const scored = [];
  for (const m of candidates) {
    const vtag = await m.videoTag();
    // tag null: candidates from the frame index, each fetched under its own tag.
    if ((tag !== null && vtag !== tag) || !(await m.verify()).valid) continue;
    const sample = scoringSample(settleBars(m, frames), m.fps);
    let score = 1;
    if (!embedded) {
      let check;
      try {
        check = checkSampled(m, vtag, sample);
      } catch {
        continue;              // e.g. tile layout this capture didn't compute
      }
      const interior = check.failures.filter(([, r]) => r.status === CONTENT_MISMATCH && r.method === "tiles").length;
      // A discontinuity matched a signed frame, only out of order (a cut, a shuffle): content_score
      // checks each frame on its own, so it counts here, and the check that follows fails it.
      const good = (check.counts[OK] ?? 0) + (check.counts[PARTIAL] ?? 0) + (check.counts[CROPPED] ?? 0) + interior
        + (check.counts[DISCONTINUITY] ?? 0);
      score = check.checked ? good / check.checked : 0;
    }
    if (score >= minRatio) scored.push([score, m]);
  }
  scored.sort((a, b) => b[0] - a[0]);
  for (const [, m] of scored) {
    if (keyOk === null || (await keyOk(m))) return m;
  }
  return null;
}

/** manifest_lookup.content_score */
export function contentScore(manifest, vtag, samples) {
  if (!samples.length) return 0;
  const sv = new SegmentStreamVerifier(manifest, vtag);
  let ok = 0;
  for (const s of samples) {
    if (sv.check(null, s.tag, { phash: s.phash, segmentTag: s.segmentTag }).status === OK) ok++;
  }
  return ok / samples.length;
}

/** manifest_lookup.select_manifest. `samples`: [{ phash (256-bit BigInt), tag, segmentTag }].
 * `keyOk` (async) is checked last, as it may ask the registry. */
export async function selectManifest(samples, candidates, tag, { keyOk = null, minRatio = MATCH_RATIO } = {}) {
  const scored = [];
  for (const m of candidates) {
    const vtag = await m.videoTag();
    if (vtag !== tag || !(await m.verify()).valid) continue;
    const score = contentScore(m, vtag, samples);
    if (score >= minRatio) scored.push([score, m]);
  }
  scored.sort((a, b) => b[0] - a[0]);          // stable, as Python's sort
  for (const [, m] of scored) {
    if (keyOk === null || (await keyOk(m))) return m;
  }
  return null;
}
