// framemark.edgestrip's decoder: the tag in a thin strip along the bottom of the picture.
// Each of the 64 bits is a (high, low) or (low, high) pair of cells; a bit's soft value is the
// first cell's mean luma minus the second's. Plain JS: it averages a few rows, no DCT, so it
// doesn't need the WASM core. tests/test_extension_edgestrip.py checks it against Python.
//
// Unlike a dctmark tag, an edgestrip tag names the exact frame, not the segment.
//
// A frame is a view: { data (RGBA), width, height, x?, y?, stride?, channels? } (bars.applyCrop).

import { tagFromSoft } from "./frametag.mjs";

export const STRIP_FRAC = 1 / 90;
export const MIN_STRIP_PX = 4;
export const N_CELLS = 128;
export const INNER_X = 0.2;
// A read counts only if every bit's two cells differ by this much: unmarked pictures always have
// some pair within a level, and a stray CRC pass would otherwise fail a genuine frame.
export const MIN_MARGIN = 24.0;

/** edgestrip.strip_height: Python's round() is half to even. */
function stripHeight(h) {
  const v = h * STRIP_FRAC, f = Math.floor(v);
  const r = v - f > 0.5 || (v - f === 0.5 && f % 2 === 1) ? f + 1 : f;
  return Math.max(MIN_STRIP_PX, r);
}

/** edgestrip.soft_bits: 64 values, positive for a 1 bit. */
export function softBits(frame) {
  const { data, width: w, height: h } = frame;
  const ch = frame.channels ?? 4, x0 = frame.x ?? 0, top = frame.y ?? 0;
  const stride = frame.stride ?? w * ch;
  const sh = stripHeight(h);
  let y0 = h - sh, y1 = h;
  if (sh >= 4) [y0, y1] = [y0 + 1, y1 - 1];        // inner rows: the strip's edges bleed
  const luma = new Float64Array(w);
  for (let y = y0; y < y1; y++) {
    let o = (top + y) * stride + x0 * ch;
    for (let x = 0; x < w; x++, o += ch) luma[x] += data[o] * 0.299 + data[o + 1] * 0.587 + data[o + 2] * 0.114;
  }
  for (let x = 0; x < w; x++) luma[x] /= y1 - y0;
  const step = w / N_CELLS;
  const cell = new Float64Array(N_CELLS);
  for (let i = 0; i < N_CELLS; i++) {
    const a = i * step, b = i === N_CELLS - 1 ? w : (i + 1) * step;      // np.linspace
    const pad = (b - a) * INNER_X;
    const lo = Math.floor(a + pad), hi = Math.max(Math.ceil(b - pad), lo + 1);
    let s = 0, n = 0;
    for (let x = lo; x < Math.min(hi, w); x++, n++) s += luma[x];
    cell[i] = s / n;
  }
  const soft = new Float64Array(N_CELLS / 2);
  for (let i = 0; i < soft.length; i++) soft[i] = cell[2 * i] - cell[2 * i + 1];
  return soft;
}

/** edgestrip.decode_tag_rgb: { videoTag, frameNumber } or null without a confident strip. */
export function decodeEdgestripTag(frame) {
  if (frame.width < N_CELLS || frame.height < MIN_STRIP_PX) return null;
  const soft = softBits(frame);
  for (const v of soft) if (Math.abs(v) < MIN_MARGIN) return null;
  return tagFromSoft(soft);
}
