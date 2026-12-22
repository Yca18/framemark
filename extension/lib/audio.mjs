// The sound check (manifest format 5, roadmap #30): framemark/audio.py in JS.
//
// Signing stores one 33-bit value per video frame, `quiet << 32 | bits`: 32 Haitsma–Kalker band
// bits over a 128 ms window of 8 kHz mono, and a quiet bit. This module compares the sound a tab
// captured with those values: the copy's constant delay is found within ±150 ms, then each frame's
// bit errors over its 24 most confident bits are averaged over 200 ms; a window over THRESHOLD
// means the sound changed. Constants and outcomes are Python's (docs/design-30-audio.md, §5).
//
// One difference, for speed: spectra are taken at window centers rounded to a grid of `hop`
// samples (default 16, 2 ms) and reused across offsets and frames, about 30 times less work than
// one FFT per frame per offset. hop 1 reproduces Python exactly (tests/test_extension_audio.py).

export const VERSION = 1;
export const FS = 8000;
export const WINDOW_MS = 128;
export const BAND_LO = 300, BAND_HI = 3400, NBANDS = 33;
export const QUIET_DB = 30;
export const QUIET_MARGIN_DB = 6;
export const SOFT = 8;
export const AVERAGE_S = 0.2;
export const THRESHOLD = 0.29;
export const OFFSET_MAX_MS = 150;
export const OFFSET_STEP_MS = 4;
export const SILENT_DBFS = -55;

const WIN = Math.floor((WINDOW_MS / 1000) * FS / 2) * 2;     // 1024
const NFFT = 1 << Math.ceil(Math.log2(WIN));                  // 1024
export const OFFSETS_MS = [];
for (let ms = -OFFSET_MAX_MS - (OFFSET_MAX_MS % OFFSET_STEP_MS); ms <= OFFSET_MAX_MS; ms += OFFSET_STEP_MS) OFFSETS_MS.push(ms);

// -- numpy helpers ---------------------------------------------------------------

/** np.percentile, linear interpolation. */
export function npPercentile(values, p) {
  const a = Float64Array.from(values).sort();
  if (!a.length) return NaN;
  const pos = (p / 100) * (a.length - 1), lo = Math.floor(pos), hi = Math.ceil(pos);
  return a[lo] + (a[hi] - a[lo]) * (pos - lo);
}

function audioMedian(a) {
  const s = Float64Array.from(a).sort(), n = s.length;
  return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
}

const HANN = new Float64Array(WIN);
for (let i = 0; i < WIN; i++) HANN[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (WIN - 1));

// Each rfft bin's band (or -1): np.geomspace edges, bins with edge[b] <= f < edge[b+1].
const BAND_OF = new Int8Array(NFFT / 2 + 1).fill(-1);
{
  const edges = [];
  for (let i = 0; i <= NBANDS; i++) edges.push(Math.exp(Math.log(BAND_LO) + ((Math.log(BAND_HI) - Math.log(BAND_LO)) * i) / NBANDS));
  edges[0] = BAND_LO; edges[NBANDS] = BAND_HI;
  for (let k = 0; k <= NFFT / 2; k++) {
    const f = (k * FS) / NFFT;
    for (let b = 0; b < NBANDS; b++) if (f >= edges[b] && f < edges[b + 1]) { BAND_OF[k] = b; break; }
  }
}

// In-place radix-2 complex FFT on (re, im), length NFFT.
const REV = new Uint32Array(NFFT), COS = new Float64Array(NFFT / 2), SIN = new Float64Array(NFFT / 2);
{
  const bits = Math.log2(NFFT);
  for (let i = 0; i < NFFT; i++) { let r = 0; for (let b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b); REV[i] = r; }
  for (let i = 0; i < NFFT / 2; i++) { COS[i] = Math.cos((-2 * Math.PI * i) / NFFT); SIN[i] = Math.sin((-2 * Math.PI * i) / NFFT); }
}
const FFT_RE = new Float64Array(NFFT), FFT_IM = new Float64Array(NFFT);
function fft1024() {
  for (let i = 0; i < NFFT; i++) { const j = REV[i]; if (j > i) { let t = FFT_RE[i]; FFT_RE[i] = FFT_RE[j]; FFT_RE[j] = t; t = FFT_IM[i]; FFT_IM[i] = FFT_IM[j]; FFT_IM[j] = t; } }
  for (let size = 2; size <= NFFT; size <<= 1) {
    const half = size >> 1, step = NFFT / size;
    for (let start = 0; start < NFFT; start += size) {
      for (let k = 0; k < half; k++) {
        const c = COS[k * step], s = SIN[k * step], a = start + k, b = a + half;
        const tr = FFT_RE[b] * c - FFT_IM[b] * s, ti = FFT_RE[b] * s + FFT_IM[b] * c;
        FFT_RE[b] = FFT_RE[a] - tr; FFT_IM[b] = FFT_IM[a] - ti; FFT_RE[a] += tr; FFT_IM[a] += ti;
      }
    }
  }
}

// -- the hash --------------------------------------------------------------------

/** No sound, or nothing in it louder than SILENT_DBFS. `x` is 8 kHz mono. */
export function isSilent(x) {
  if (!x || !x.length) return true;
  const n = Math.floor(x.length / WIN);
  const db = (r) => 20 * Math.log10(r + 1e-12);
  if (n === 0) { let s = 0; for (const v of x) s += v * v; return db(Math.sqrt(s / x.length)) < SILENT_DBFS; }
  const rms = new Float64Array(n);
  for (let i = 0; i < n; i++) { let s = 0; for (let j = i * WIN; j < (i + 1) * WIN; j++) s += x[j] * x[j]; rms[i] = Math.sqrt(s / WIN); }
  return db(npPercentile(rms, 99)) < SILENT_DBFS;
}

/** Band energies (33) of the window centered on sample `center` of x (zero outside it). */
function bandEnergy(x, center) {
  const start = center - WIN / 2;
  for (let i = 0; i < WIN; i++) { const j = start + i; FFT_RE[i] = j >= 0 && j < x.length ? x[j] * HANN[i] : 0; FFT_IM[i] = 0; }
  fft1024();
  const e = new Float64Array(NBANDS);
  for (let k = 0; k <= NFFT / 2; k++) { const b = BAND_OF[k]; if (b >= 0) e[b] += FFT_RE[k] * FFT_RE[k] + FFT_IM[k] * FFT_IM[k]; }
  for (let b = 0; b < NBANDS; b++) e[b] += 1e-12;
  return e;
}

/** Spectra of one capture, cached by (rounded) window center. */
export class Spectra {
  constructor(x, hop = 16) { this.x = x; this.hop = hop; this.cache = new Map(); this.ffts = 0; }
  at(center) {
    // Python reads the window from x padded with zeros, as bandEnergy does.
    const c = this.hop > 1 ? Math.round(center / this.hop) * this.hop : center;
    let e = this.cache.get(c);
    if (!e) { e = bandEnergy(this.x, c); this.cache.set(c, e); this.ffts++; }
    return e;
  }
}

/**
 * Per video frame, for frames 0..n-1 of `spectra`'s capture at `offsetS`: the 32 band bits,
 * their confidences, and dB above the capture's quiet line. Frame n's window is centered on
 * (n + 0.5) / fps + offsetS seconds.
 */
export function fingerprint(spectra, fps, n, offsetS = 0) {
  const energy = [];
  for (let f = -1; f < n; f++) energy.push(spectra.at(Math.trunc(((f + 0.5) / fps + offsetS) * FS)));
  const bits = new Uint8Array(n * 32), conf = new Float64Array(n * 32), level = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    const p = energy[i], e = energy[i + 1];
    let total = 0;
    for (let b = 0; b < NBANDS; b++) total += e[b];
    level[i] = 10 * Math.log10(total);
    for (let b = 0; b < 32; b++) {
      const f = (e[b] - e[b + 1]) - (p[b] - p[b + 1]);
      bits[i * 32 + b] = f > 0 ? 1 : 0;
      conf[i * 32 + b] = Math.abs(f) / (e[b] + e[b + 1] + p[b] + p[b + 1]);
    }
  }
  const line = npPercentile(level, 95) - QUIET_DB;
  const above = level.map((l) => l - line);
  return { n, bits, conf, above };
}

/** The values signing stores (BigInt-free: [bits as uint32, quiet 0/1]) for a capture. */
export function frameValues(x, fps, n, hop = 1) {
  const fp = fingerprint(new Spectra(x, hop), fps, n);
  const out = [];
  for (let i = 0; i < n; i++) {
    let v = 0;
    for (let b = 0; b < 32; b++) if (fp.bits[i * 32 + b]) v |= 1 << b;
    out.push([v >>> 0, fp.above[i] < 0 ? 1 : 0]);
  }
  return out;
}

/** Signed values (9-hex strings, as in the manifest JSON) as { bits: Uint8Array n*32, quiet }. */
export function unpack(values) {
  const n = values.length, bits = new Uint8Array(n * 32), quiet = new Uint8Array(n);
  values.forEach((h, i) => {
    const v = typeof h === "string" ? h.padStart(9, "0") : h;
    const lo = parseInt(v.slice(-8), 16), hi = parseInt(v.slice(0, -8) || "0", 16);
    quiet[i] = hi & 1;
    for (let b = 0; b < 32; b++) bits[i * 32 + b] = (lo >>> b) & 1;
  });
  return { n, bits, quiet };
}

export function frameBer(signed, copy, soft = SOFT) {
  const n = Math.min(signed.n, copy.n), out = new Float64Array(n);
  const low = new Int32Array(soft), lowConf = new Float64Array(soft);
  for (let i = 0; i < n; i++) {
    const o = i * 32;
    // The `soft` least confident bits (np.argsort's first `soft`), by insertion: no full sort.
    let m = 0;
    for (let b = 0; b < 32 && soft; b++) {
      const c = copy.conf[o + b];
      if (m < soft || c < lowConf[m - 1]) {
        let j = m < soft ? m++ : m - 1;
        while (j > 0 && lowConf[j - 1] > c) { lowConf[j] = lowConf[j - 1]; low[j] = low[j - 1]; j--; }
        lowConf[j] = c; low[j] = b;
      }
    }
    let bad = 0, skipped = 0;
    for (let b = 0; b < 32; b++) if (signed.bits[o + b] !== copy.bits[o + b]) bad++;
    for (let j = 0; j < m; j++) if (signed.bits[o + low[j]] !== copy.bits[o + low[j]]) skipped++;
    let ber = (bad - skipped) / (32 - m);
    const sq = signed.quiet[i], cq = copy.above[i];
    if (sq && cq < QUIET_MARGIN_DB) ber = 0;
    else if (sq) ber = 0.5;
    else if (cq < -QUIET_MARGIN_DB) ber = 0.5;
    out[i] = ber;
  }
  return out;
}

export const windowFrames = (fps) => Math.max(1, Math.round(AVERAGE_S * fps));

function berWindows(ber, k) {
  if (ber.length < k) { let s = 0; for (const v of ber) s += v; return Float64Array.of(ber.length ? s / ber.length : 0); }
  const out = new Float64Array(ber.length - k + 1);
  for (let i = 0; i < out.length; i++) { let s = 0; for (let j = 0; j < k; j++) s += ber[i + j] / k; out[i] = s; }
  return out;
}

function berSpans(flags, k, firstFrame, fps) {
  const out = [];
  flags.forEach((on, i) => {
    if (!on) return;
    const a = (firstFrame + i) / fps, b = (firstFrame + i + k) / fps;
    if (out.length && a <= out[out.length - 1][1]) out[out.length - 1][1] = b;
    else out.push([a, b]);
  });
  return out;
}

/**
 * Compare captured sound `x` (8 kHz mono) with the signed `values` (9-hex strings) from signed
 * frame `firstFrame`, which plays `lead` seconds into `x` (audio.compare's lead_s: keep the sound
 * before a stretch's first frame, which its window and the offset search reach into). Returns Python's AudioCheck.to_dict()
 * shape: { status, worst, offset_ms, changed, shifted, muted }. `offsets` (ms) defaults to
 * Python's ±150 ms; the badge centers it on the delay it calibrated (sound.mjs).
 */
export function compare(values, x, fps, opts = {}) {
  const steps = compareSteps(values, x, fps, opts);
  for (;;) { const { value, done } = steps.next(); if (done) return value; }
}

/** compare, yielding to the page between offsets (each step is ~2 ms): a 10 s block takes
 * ~130 ms in all, too long for one task on the page's main thread. */
export async function compareSliced(values, x, fps, opts = {}, pause = () => new Promise((r) => setTimeout(r, 0))) {
  const steps = compareSteps(values, x, fps, opts);
  for (;;) { const { value, done } = steps.next(); if (done) return value; await pause(); }
}

/** The offset where `x` best matches the signed values, searched over `offsets` (ms), and the
 * median frame bit error there: { ms, median }, or null for silence or no frames. The badge's
 * calibration (sound.mjs): one wide search per playback finds the output device's delay. It
 * yields to the page every `every` offsets (~2 ms each). */
export async function bestOffset(values, x, fps, { firstFrame = 0, hop = 16, lead = 0, offsets, every = 4 } = {},
  pause = () => new Promise((r) => setTimeout(r, 0))) {
  if (isSilent(x)) return null;
  const signed = unpack(values.slice(firstFrame));
  const n = Math.min(signed.n, Math.trunc((x.length / FS - lead) * fps));
  if (n <= 0) return null;
  const sig = { n, bits: signed.bits.subarray(0, n * 32), quiet: signed.quiet.subarray(0, n) };
  const sp = new Spectra(x, hop);
  let best = null;
  for (const [i, ms] of offsets.entries()) {
    if (i % every === 0) await pause();
    const score = offsetScore(sig, fingerprint(sp, fps, n, ms / 1000 + lead), ms);
    if (!best || less(score, best.score)) best = { score, ms };
  }
  return { ms: best.ms, median: best.score[0] };
}

// An offset's score, compared in order: median hard bit error, then mean, then distance from 0.
function offsetScore(signed, c, ms) {
  const hard = frameBer(signed, c, 0);
  let mean = 0; for (const v of hard) mean += v / hard.length;
  return [audioMedian(hard), mean, Math.abs(ms)];
}
const less = (a, b) => a[0] < b[0] || (a[0] === b[0] && (a[1] < b[1] || (a[1] === b[1] && a[2] < b[2])));

function* compareSteps(values, x, fps, { firstFrame = 0, hop = 16, lead = 0, offsets = OFFSETS_MS } = {}) {
  const result = (status, worst = 0, offset = 0, changed = [], shifted = [], muted = []) =>
    ({ status, worst, offset_ms: offset, changed, shifted, muted });
  if (isSilent(x)) return result("missing");
  let signed = unpack(values.slice(firstFrame));
  const n = Math.min(signed.n, Math.trunc((x.length / FS - lead) * fps));
  if (n <= 0) return result("missing");
  signed = { n, bits: signed.bits.subarray(0, n * 32), quiet: signed.quiet.subarray(0, n) };
  const k = windowFrames(fps), sp = new Spectra(x, hop), all = [];
  let best = null;
  for (const [j, ms] of offsets.entries()) {
    yield;
    const c = fingerprint(sp, fps, n, ms / 1000 + lead);
    all.push(berWindows(frameBer(signed, c), k));
    const score = offsetScore(signed, c, ms);
    if (!best || less(score, best.score)) best = { score, j, ms };
  }
  const w = all[best.j];
  let worst = -Infinity; for (const v of w) worst = Math.max(worst, v);
  if (worst <= THRESHOLD) return result("match", worst, best.ms);
  const c = fingerprint(sp, fps, n, best.ms / 1000 + lead);
  const ber = frameBer(signed, c);
  const unmutedBer = ber.map((v, i) => (c.above[i] < -QUIET_MARGIN_DB && !signed.quiet[i] ? 0 : v));
  const unmuted = berWindows(unmutedBer, k).map((v) => (v > THRESHOLD ? 1 : 0));
  const over = w.map((v) => (v > THRESHOLD ? 1 : 0));
  const anywhere = w.map((_, i) => (all.some((ws) => ws[i] <= THRESHOLD) ? 1 : 0));
  const changed = berSpans(over.map((o, i) => o && !anywhere[i] && unmuted[i]), k, firstFrame, fps);
  const muted = berSpans(over.map((o, i) => o && !anywhere[i] && !unmuted[i]), k, firstFrame, fps);
  const shifted = berSpans(over.map((o, i) => o && anywhere[i]), k, firstFrame, fps);
  return result(changed.length ? "changed" : muted.length ? "muted" : "out_of_sync", worst, best.ms, changed, shifted, muted);
}

/** A video signed silent: captured sound means sound was added. */
export const checkAdded = (x) => ({ status: isSilent(x) ? "match" : "added", worst: 0, offset_ms: 0, changed: [], shifted: [], muted: [] });

// -- capture: any rate to 8 kHz mono ---------------------------------------------

/**
 * A streaming resampler to FS: a Kaiser-windowed sinc low-pass, flat to 3.4 kHz (the top band)
 * and down 60 dB by 4.25 kHz, so nothing aliases into the bands. push() takes mono samples at
 * `rate` and returns the 8 kHz samples they complete.
 */
export class Resampler {
  constructor(rate) {
    this.rate = rate; this.ratio = rate / FS;
    const pass = 3750, stop = 4250, atten = 60;
    const beta = 0.1102 * (atten - 8.7);
    this.half = Math.ceil(((atten - 8) / (2.285 * 2 * Math.PI * ((stop - pass) / rate))) / 2);
    const fc = (pass + stop) / 2 / rate;               // cutoff, cycles per input sample
    // The kernel, tabulated at OVERSAMPLE points per input sample and interpolated.
    this.table = new Float64Array(this.half * OVERSAMPLE + 2);
    const i0b = besselI0(beta);
    for (let i = 0; i < this.table.length; i++) {
      const t = i / OVERSAMPLE, r = t / this.half;
      if (r >= 1) continue;
      const sinc = t === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * t) / (Math.PI * t);
      this.table[i] = (sinc * besselI0(beta * Math.sqrt(1 - r * r))) / i0b;
    }
    this.buf = new Float64Array(0); this.base = 0;     // buf[0] is input sample `base`
    this.next = 0;                                     // next output sample index
  }
  kernel(t) {                                          // t in input samples from the center
    const p = Math.abs(t) * OVERSAMPLE, i = Math.floor(p);
    if (i + 1 >= this.table.length) return 0;
    return this.table[i] + (this.table[i + 1] - this.table[i]) * (p - i);
  }
  push(samples) {
    const merged = new Float64Array(this.buf.length + samples.length);
    merged.set(this.buf); merged.set(samples, this.buf.length);
    this.buf = merged;
    const out = [], end = this.base + this.buf.length;
    for (;;) {
      const t = this.next * this.ratio;                // input position of this output sample
      if (Math.ceil(t) + this.half >= end) break;
      let s = 0;
      for (let j = Math.floor(t) - this.half + 1; j <= Math.ceil(t) + this.half - 1; j++) {
        const i = j - this.base;
        if (i >= 0) s += this.buf[i] * this.kernel(t - j);
      }
      out.push(s); this.next++;
    }
    const keep = Math.floor(this.next * this.ratio) - this.half - 1 - this.base;
    if (keep > 0) { this.buf = this.buf.slice(keep); this.base += keep; }
    return Float64Array.from(out);
  }
}

const OVERSAMPLE = 256;

function besselI0(x) {
  let sum = 1, term = 1;
  for (let k = 1; k < 50; k++) { term *= (x / (2 * k)) ** 2; sum += term; if (term < 1e-12 * sum) break; }
  return sum;
}
