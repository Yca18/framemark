// The badge's sound check (manifest format 5, docs/design-30-audio.md): capture a <video>'s
// sound as it plays and compare it with the signed per-frame audio values, in blocks.
//
// Capture: video.captureStream()'s audio track read with MediaStreamTrackProcessor. It needs no
// AudioContext (no autoplay rules), changes nothing the viewer hears, and still delivers the
// sound when the video or the tab is muted. Each chunk carries a capture-clock timestamp;
// currentTime minus that timestamp, steady within a run of playback, places the sound in media
// time. A seek, a source change or a gap starts a new run.
//
// Capture starts with the picture check, from the first frame played, before anyone knows which
// signed video this is: the sound is kept (at most SOUND_KEEP_S a run) and compared once the
// picture check says (setPlan). An unsigned video's sound is dropped unread.
//
// Blocks: every SOUND_STRIDE_S of a run, the last SOUND_BLOCK_S are compared (audio.mjs, in ~2 ms
// slices) with the signed values at the frames they cover. The sound never leaves the page: only
// each block's result goes to the service worker, which keeps the verdict (soundsession.mjs).
//
// The output device's delay: currentTime is what the viewer hears, so Chrome holds it back by
// the audio output latency (about 50 ms on built-in speakers, 150-250 ms on Bluetooth
// headphones, up to 2 s on AirPlay), while the captured sound is the decoded audio, ahead of it
// by that much. So each run first calibrates: its first block is searched over a wide window on
// that side (down to -SOUND_LATENCY_MAX_S), and the offset where most of its frames match is
// locked in as the run's delay. Every block is then compared ±150 ms around it, as framemark
// verify compares a file around 0. A block whose frames don't mostly match anywhere locks
// nothing (a replaced soundtrack reads red either way). What this accepts: a soundtrack shifted
// as a whole by less than SOUND_LATENCY_MAX_S reads as in sync; a stretch shifted against the
// rest still reads out of sync. Two things end a run where they began, and the next run
// calibrates again: currentTime moving against the capture clock and staying there (a different
// output device mid-playback, headphones connected), and the capture clock moving against the
// samples (chunks dropped while the page was busy). Both are judged on the median of recent
// chunks, so the timestamps' jitter (±35 ms on Bluetooth) ends nothing.

import { FS, OFFSETS_MS, OFFSET_MAX_MS, OFFSET_STEP_MS, Resampler, bestOffset, checkAdded, compareSliced } from "./audio.mjs";

export const SOUND_BLOCK_S = 10;
export const SOUND_STRIDE_S = 8;
export const SOUND_MIN_BLOCK_S = 3;     // a run's tail shorter than this isn't compared
export const SOUND_EDGE_S = 0.25;       // frames this close to a block's ends: windows and offsets need room
export const SOUND_SEEK_S = 0.25;       // currentTime off the run's clock by more: a new run
export const SOUND_JUMP_S = 0.25;       // capture timestamps that skip more (a pause): a new run
export const SOUND_GAP_S = 0.05;        // the capture clock ahead of the samples by more, held: chunks were dropped
export const SOUND_KEEP_S = 30;
export const SOUND_ANCHOR_CHUNKS = 64;  // the clock offset is the median of a run's first chunks
export const SOUND_NO_TRACK_S = 5;      // playing this long with no audio track: the copy has none
export const SOUND_HELD_RUNS = 3;       // ended runs kept while waiting for the plan
export const SOUND_LATENCY_MAX_S = 2.5; // the widest output delay a run calibrates for (AirPlay)
export const SOUND_CALIBRATE_BER = 0.15; // median frame bit error at the best offset, at most, to lock it
export const SOUND_CALIBRATE_MIN_S = 2; // seconds of frames a calibration needs
export const SOUND_RESYNC_S = 0.05;     // currentTime moved this far off the run's clock, held: a new device
export const SOUND_RESYNC_CHUNKS = 16;  // ...over the median of this many chunks (~0.2-0.4 s)
export const SOUND_BUFFER_CHUNKS = 128; // chunks Chrome keeps while the page is busy (~1.5-3 s)

function median(values) {
  const s = [...values].sort((a, b) => a - b), n = s.length;
  return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
}

class SoundRun {
  constructor(id, rate, ts) {
    this.id = id; this.rate = rate; this.ts0 = ts; this.nextTs = ts;
    this.resampler = new Resampler(rate);
    this.parts = []; this.length = 0;   // 8 kHz samples kept (from sample `dropped`)
    this.dropped = 0; this.total = 0;
    this.doneTo = 0;                    // seconds of the run already compared
    this.ds = []; this.frozen = null;
    this.input = 0;                     // seconds of captured sound added
    this.skews = []; this.skew0 = null; // capture clock minus samples: the first chunks' median
    this.recent = [];                   // the last chunks' { d, skew, at }: 8 kHz samples before it
  }
  get anchor() { return this.frozen ?? median(this.ds); }
  get seconds() { return this.total / FS; }
  add(mono, ts, d) {
    const skew = ts - this.ts0 - this.input;
    this.input += mono.length / this.rate;
    if (this.frozen === null) {
      this.ds.push(d); this.skews.push(skew);
      if (this.ds.length >= SOUND_ANCHOR_CHUNKS) { this.frozen = median(this.ds); this.skew0 = median(this.skews); }
    }
    this.recent.push({ d, skew, at: this.total });
    if (this.recent.length > SOUND_RESYNC_CHUNKS) this.recent.shift();
    this.nextTs = ts + mono.length / this.rate;
    const y = this.resampler.push(mono);
    if (!y.length) return;
    this.parts.push(y); this.length += y.length; this.total += y.length;
    const keep = SOUND_KEEP_S * FS;
    while (this.length - this.parts[0].length >= keep) {
      const p = this.parts.shift(); this.length -= p.length; this.dropped += p.length;
    }
  }
  /** Whether currentTime has moved off the run's clock and stayed there (the output device
   * changed), or the capture clock off the samples (chunks dropped); if so, the run is cut back
   * to the chunk where it began to move. */
  moved() {
    if (this.frozen === null || this.recent.length < SOUND_RESYNC_CHUNKS) return false;
    const off = (key, base, limit) => Math.abs(median(this.recent.map((c) => c[key])) - base) > limit
      ? this.recent.find((c) => Math.abs(c[key] - base) > limit / 2) ?? this.recent[0] : null;
    const from = off("d", this.frozen, SOUND_RESYNC_S) ?? off("skew", this.skew0, SOUND_GAP_S);
    if (!from) return false;
    this.cut(from.at);
    return true;
  }
  /** Drop what was kept from 8 kHz sample `at` of the run on. */
  cut(at) {
    let drop = this.total - Math.max(at, this.dropped);
    while (drop > 0 && this.parts.length) {
      const p = this.parts[this.parts.length - 1];
      if (p.length <= drop) { this.parts.pop(); this.length -= p.length; this.total -= p.length; drop -= p.length; }
      else { this.parts[this.parts.length - 1] = p.subarray(0, p.length - drop); this.length -= drop; this.total -= drop; drop = 0; }
    }
  }
  /** Samples from second `a` to `b` of the run (within what is kept). */
  slice(a, b) {
    const from = Math.max(0, Math.round(a * FS) - this.dropped), to = Math.round(b * FS) - this.dropped;
    const out = new Float64Array(Math.max(0, to - from));
    let o = 0, at = 0;
    for (const p of this.parts) {
      const lo = Math.max(from - at, 0), hi = Math.min(to - at, p.length);
      if (hi > lo) { out.set(p.subarray(lo, hi), o); o += hi - lo; }
      at += p.length;
    }
    return out;
  }
}

/**
 * One source's captured sound, cut into blocks and judged. plan (from the service worker, or
 * null until the picture check says which signed video this is; then setPlan):
 * { fps, present, values (9-hex per signed frame, [] when signed silent), frameOffset (signed
 * frame minus media-time frame) }. onBlock({ run, span, result, signedLoud }) for each block:
 * span is in media seconds, result audio.compare's (or checkAdded's), signedLoud whether the
 * signed sound has any loud frame there.
 */
export class SoundBlocks {
  constructor(plan, onBlock) {
    this.plan = plan ?? null; this.onBlock = onBlock;
    this.run = null; this.runs = 0; this.queue = Promise.resolve();
    this.held = [];                     // runs that ended before the plan came
    this.noSoundAt = null;              // no audio track, found before the plan came
    this.delays = new Map();            // run -> its output delay (ms), once calibrated
  }

  /** The picture check found the signed video: compare what was kept, then go on as it plays. */
  setPlan(plan) {
    const first = this.plan === null;
    this.plan = plan;
    if (!first) return this.queue;
    for (const r of this.held.splice(0)) this.#catchUp(r, true);
    if (this.noSoundAt !== null) this.missing(this.noSoundAt);
    if (this.run) this.#catchUp(this.run, false);
    return this.queue;
  }

  /** The copy has no audio track (captureSound's onNoTrack), the video then at `currentTime`. */
  missing(currentTime) {
    if (!this.plan) { this.noSoundAt = currentTime; return; }
    this.noSoundAt = null;
    this.onBlock({ run: 0, span: [currentTime, currentTime], signedLoud: false,
      result: { status: "missing", worst: 0, offset_ms: 0, changed: [], shifted: [], muted: [] } });
  }

  /** Every block a run holds that wasn't compared yet; `tail`: the run ended, so its end too. */
  #catchUp(r, tail) {
    for (let b = Math.max(r.doneTo + SOUND_STRIDE_S, r.dropped / FS + SOUND_BLOCK_S); b <= r.seconds + 1e-9; b += SOUND_STRIDE_S) {
      this.block(r, b);
    }
    if (tail && r.seconds - r.doneTo >= SOUND_MIN_BLOCK_S) this.block(r);
  }

  /** A captured chunk: mono samples at `rate`, captured at clock time `ts` (s), the video then at `currentTime`. */
  push(mono, rate, ts, currentTime) {
    const d = currentTime - ts;
    let r = this.run;
    if (r && (r.rate !== rate || Math.abs(ts - r.nextTs) > SOUND_JUMP_S || Math.abs(d - r.anchor) > SOUND_SEEK_S)) {
      this.end();
      r = null;
    }
    if (!r) r = this.run = new SoundRun(++this.runs, rate, ts);
    r.add(mono, ts, d);
    if (r.moved()) {                    // a new output device, or dropped chunks: end here, start afresh
      this.end();
      return;
    }
    if (this.plan && r.frozen !== null && r.seconds >= SOUND_BLOCK_S && r.seconds - r.doneTo >= SOUND_STRIDE_S) this.block(r);
  }

  /** The run ended (seek, pause, new source): compare its tail. */
  end() {
    const r = this.run;
    this.run = null;
    if (!r || !r.ds.length || r.seconds - r.doneTo < SOUND_MIN_BLOCK_S) return;
    if (this.plan) { this.block(r); return; }
    this.held.push(r);
    this.held.splice(0, Math.max(0, this.held.length - SOUND_HELD_RUNS));
  }

  /** Compare the SOUND_BLOCK_S of run `r` that end at its second `b` (from its last block on). */
  block(r, b = r.seconds) {
    const a = Math.max(r.dropped / FS, b - SOUND_BLOCK_S, r.doneTo > 0 ? r.doneTo - (SOUND_BLOCK_S - SOUND_STRIDE_S) : 0);
    r.doneTo = b;
    const x = r.slice(a, b), startMedia = r.ts0 + r.anchor + a, run = r.id;
    this.queue = this.queue.then(() => this.judge(x, startMedia, run)).catch(() => {});
    return this.queue;
  }

  /** The frames of a block from `startMedia` to `end` with `before` and `after` seconds of room
   * for windows and offsets: [first, last] in media-time frames, clipped to the signed video. */
  #frames(startMedia, end, before, after) {
    const { fps, present, values, frameOffset = 0 } = this.plan;
    let first = Math.ceil((startMedia + before) * fps), last = Math.floor((end - after) * fps);
    first = Math.max(first, -frameOffset);
    if (present) last = Math.min(last, values.length - frameOffset);
    return [first, last];
  }

  /** The run's output delay (ms), from a wide search over this block, or null: too short, or its
   * frames don't mostly match at any offset. */
  async #calibrate(x, startMedia) {
    const { fps, values, frameOffset = 0 } = this.plan;
    const end = startMedia + x.length / FS;
    const room = end - startMedia - 2 * SOUND_EDGE_S - SOUND_CALIBRATE_MIN_S;
    const widest = Math.min(SOUND_LATENCY_MAX_S, room);
    if (widest * 1000 <= OFFSET_MAX_MS) return null;
    const [first, last] = this.#frames(startMedia, end, SOUND_EDGE_S + widest, SOUND_EDGE_S);
    if (last - first < SOUND_CALIBRATE_MIN_S * fps) return null;
    // Coarse (twice the step) over the whole window, then the step around the best: within one
    // coarse step of the delay its frames already mostly match, so the minimum isn't missed.
    const opts = { firstFrame: first + frameOffset, lead: first / fps - startMedia }, signed = values.slice(0, last + frameOffset);
    const coarse = [], coarseStep = 2 * OFFSET_STEP_MS;
    for (let ms = -Math.floor(widest * 1000 / coarseStep) * coarseStep; ms <= OFFSET_MAX_MS; ms += coarseStep) coarse.push(ms);
    const rough = await bestOffset(signed, x, fps, { ...opts, offsets: coarse, every: 2 });
    if (!rough) return null;
    const fine = [-1, 0, 1].map((k) => rough.ms + k * OFFSET_STEP_MS);
    const best = await bestOffset(signed, x, fps, { ...opts, offsets: fine });
    return best && best.median <= SOUND_CALIBRATE_BER ? best.ms : null;
  }

  async judge(x, startMedia, run) {
    const { fps, present, values, frameOffset = 0 } = this.plan;
    const end = startMedia + x.length / FS;
    let delay = this.delays.get(run) ?? null;
    if (present && delay === null) {
      delay = await this.#calibrate(x, startMedia);
      if (delay !== null) this.delays.set(run, delay);
    }
    const d = (delay ?? 0) / 1000;
    const [first, last] = this.#frames(startMedia, end, SOUND_EDGE_S + Math.max(0, -d), SOUND_EDGE_S + Math.max(0, d));
    if (last - first < Math.round(fps)) return;          // under a second of frames to judge
    const span = [first / fps, last / fps];
    if (!present) return this.onBlock({ run, span, result: checkAdded(x), signedLoud: false });
    const signed = values.slice(0, last + frameOffset);
    const offsets = delay === null ? OFFSETS_MS : OFFSETS_MS.map((ms) => ms + delay);
    const result = await compareSliced(signed, x, fps, { firstFrame: first + frameOffset, lead: first / fps - startMedia, offsets });
    // Report media time, not signed time: the badge's clock is the copy's.
    const shift = frameOffset / fps;
    for (const k of ["changed", "shifted", "muted"]) result[k] = result[k].map(([p, q]) => [p - shift, q - shift]);
    const signedLoud = signed.slice(first + frameOffset).some((v) => v.padStart(9, "0")[0] === "0");
    this.onBlock({ run, span, result, signedLoud });
  }
}

/** Read `video`'s sound into `blocks` until the returned stop() is called. onNoTrack(): the video
 * played SOUND_NO_TRACK_S with no audio track (the copy has no sound). Any failure stops quietly:
 * the picture's verdict stands, with the sound unchecked. */
export function captureSound(video, blocks, { onNoTrack = () => {} } = {}) {
  let stopped = false, reader = null;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  (async () => {
    if (typeof video.captureStream !== "function" || typeof MediaStreamTrackProcessor !== "function") return;
    let waited = 0;
    while (!stopped) {
      let track;
      try { track = video.captureStream().getAudioTracks()[0]; } catch { return; }
      if (!track) {
        await sleep(250);
        if (!video.paused && (waited += 0.25) >= SOUND_NO_TRACK_S && waited < SOUND_NO_TRACK_S + 0.25) onNoTrack();
        continue;
      }
      reader = new MediaStreamTrackProcessor({ track, maxBufferSize: SOUND_BUFFER_CHUNKS }).readable.getReader();
      let tmp = null;
      for (;;) {
        const { value, done } = await reader.read().catch(() => ({ done: true }));
        if (done || stopped) { value?.close?.(); break; }
        try {
          const n = value.numberOfFrames, ch = value.numberOfChannels;
          const mono = new Float32Array(n);
          if (!tmp || tmp.length < n) tmp = new Float32Array(n);
          for (let c = 0; c < ch; c++) {
            value.copyTo(tmp.subarray(0, n), { planeIndex: c, format: "f32-planar" });
            for (let i = 0; i < n; i++) mono[i] += tmp[i] / ch;
          }
          blocks.push(mono, value.sampleRate, value.timestamp / 1e6, video.currentTime);
        } finally {
          value.close();
        }
      }
      blocks.end();
      if (!stopped) await sleep(100);
    }
  })().catch(() => {});
  return () => { stopped = true; reader?.cancel().catch(() => {}); blocks.end(); };
}
