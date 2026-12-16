// The per-frame verifier: a thin wrapper over wasm/verifier.c (see its header for what each
// export reproduces from the Python core). Used by the service worker, the offscreen
// document, the content script and the node parity test (tests/test_extension_parity.py).

import { CROP_STRIP_ROWS, CROP_WORK_HEIGHT, PHASH_SOFT, TILE_SOFT } from "./constants.mjs";

const ERRORS = { [-1]: "bad frame arguments", [-2]: "frame too large", [-3]: "frame too small" };

export class FrameError extends Error {}

/** Load the core from wasm bytes (an ArrayBuffer/Uint8Array or a Response). */
export async function loadVerifier(source) {
  // Callers pass fetch(...) itself: a promise of a Response, which WebAssembly.instantiate
  // rejects ("Argument 0 must be a buffer source"). Awaiting first takes either.
  source = await source;
  const { instance } =
    source instanceof Response
      ? await WebAssembly.instantiateStreaming(source, {})
      : await WebAssembly.instantiate(source, {});
  return new Verifier(instance.exports);
}

/**
 * A frame is { data, width, height, channels = 4, stride = width * channels, x = 0, y = 0 }:
 * ImageData-shaped RGBA by default, RGB with channels: 3. x/y/width/height select a crop
 * without copying it.
 */
export class Verifier {
  constructor(exports) {
    this.x = exports;
  }

  // Copy the frame (or the rows of it the crop needs) into wasm memory; returns its pointer
  // plus room for `extra` output bytes after it.
  _put(frame, extra) {
    const ch = frame.channels ?? 4;
    const stride = frame.stride ?? frame.width * ch;
    const x0 = frame.x ?? 0, y0 = frame.y ?? 0;
    const { width: w, height: h } = frame;
    if (!(w > 0 && h > 0)) throw new FrameError("empty frame");
    const rowBytes = w * ch;
    const n = rowBytes * h;
    const ptr = this.x.fm_input(n + extra + 16);
    if (!ptr) throw new FrameError("out of memory");
    const mem = new Uint8Array(this.x.memory.buffer);
    const src = frame.data;
    if (x0 === 0 && stride === rowBytes) {
      mem.set(src.subarray(y0 * stride, y0 * stride + n), ptr);
    } else {
      for (let y = 0; y < h; y++) {
        const off = (y0 + y) * stride + x0 * ch;
        mem.set(src.subarray(off, off + rowBytes), ptr + y * rowBytes);
      }
    }
    const out = (ptr + n + 15) & ~15;
    return { ptr, ch, stride: rowBytes, w, h, out };
  }

  _check(rc) {
    if (rc < 0) throw new FrameError(ERRORS[rc] ?? `verifier error ${rc}`);
    return rc;
  }

  /** dctmark.soft_bits: Float64Array(64), positive means 1. null if the frame is < 512x288. */
  softBits(frame) {
    const f = this._put(frame, 64 * 8);
    const rc = this.x.fm_soft_bits(f.ptr, f.stride, f.ch, f.w, f.h, f.out);
    if (rc === -3) return null;
    this._check(rc);
    return new Float64Array(this.x.memory.buffer.slice(f.out, f.out + 64 * 8));
  }

  /** imagehash.phash as a BigInt (bits = 256 for manifest formats v2/v3, 64 for v1). */
  phash(frame, bits = 256) {
    const side = bits === 256 ? 16 : bits === 64 ? 8 : 0;
    if (!side) throw new FrameError("bits must be 256 or 64");
    const f = this._put(frame, bits / 8);
    this._check(this.x.fm_phash(f.ptr, f.stride, f.ch, f.w, f.h, side, f.out));
    return bytesToBigInt(new Uint8Array(this.x.memory.buffer, f.out, bits / 8));
  }

  /** segments.phash_and_mask: { hash, mask } as BigInts; mask has every bit set where the
   * size has no PHASH_SOFT entry (v1's 64-bit pHash). */
  phashMask(frame, bits = 256) {
    const side = bits === 256 ? 16 : bits === 64 ? 8 : 0;
    if (!side) throw new FrameError("bits must be 256 or 64");
    const [margin, cap, minLow] = PHASH_SOFT[bits] ?? [0, 0, 0];
    const f = this._put(frame, 2 * bits / 8);
    const maskPtr = f.out + bits / 8;
    this._check(this.x.fm_phash_mask(f.ptr, f.stride, f.ch, f.w, f.h, side, margin, cap, minLow, f.out, maskPtr));
    const mem = this.x.memory.buffer;
    return {
      hash: bytesToBigInt(new Uint8Array(mem, f.out, bits / 8)),
      mask: bytesToBigInt(new Uint8Array(mem, maskPtr, bits / 8)),
    };
  }

  /** segments.tile_hashes_contrast_masks: { hashes: BigInt[], contrast: number[], masks: BigInt[] }. */
  tiles(frame, grid = 4, bits = 64) {
    const n = grid * grid, hb = bits / 8;
    const [margin, cap, minLow] = TILE_SOFT[bits] ?? [0, 0, 0];
    const f = this._put(frame, 2 * n * hb + 16 + n * 8);
    const maskPtr = f.out + n * hb;
    const stdPtr = (maskPtr + n * hb + 15) & ~15;
    this._check(this.x.fm_tiles_mask(f.ptr, f.stride, f.ch, f.w, f.h, grid, bits, margin, cap, minLow,
      f.out, stdPtr, maskPtr));
    const mem = this.x.memory.buffer;
    const raw = new Uint8Array(mem, f.out, n * hb), rawMask = new Uint8Array(mem, maskPtr, n * hb);
    const hashes = [], masks = [];
    for (let i = 0; i < n; i++) {
      hashes.push(bytesToBigInt(raw.subarray(i * hb, (i + 1) * hb)));
      masks.push(bytesToBigInt(rawMask.subarray(i * hb, (i + 1) * hb)));
    }
    const contrast = Array.from(new Float64Array(mem.slice(stdPtr, stdPtr + n * 8)));
    return { hashes, contrast, masks };
  }

  /**
   * segments.crop_strip: the frame in grey, resized (Pillow Lanczos) to 128 rows and the width
   * it would have at 720 rows. A grey frame ({ data, width, height: 128, channels: 1 }) that
   * phash() and tiles() take, so the crop search can hash windows of it (x, width).
   */
  cropStrip(frame) {
    const ow = Math.max(1, pyRound((frame.width * CROP_WORK_HEIGHT) / frame.height));
    const f = this._put(frame, ow * CROP_STRIP_ROWS);
    this._check(this.x.fm_crop_strip(f.ptr, f.stride, f.ch, f.w, f.h, ow, CROP_STRIP_ROWS, f.out));
    const data = new Uint8Array(this.x.memory.buffer.slice(f.out, f.out + ow * CROP_STRIP_ROWS));
    return { data, width: ow, height: CROP_STRIP_ROWS, channels: 1 };
  }

  /** bars.detect_bars: { top, bottom, left, right } or null. */
  detectBars(frame) {
    const f = this._put(frame, 16);
    const rc = this._check(this.x.fm_detect_bars(f.ptr, f.stride, f.ch, f.w, f.h, f.out));
    if (rc !== 1) return null;
    const [top, bottom, left, right] = new Int32Array(this.x.memory.buffer.slice(f.out, f.out + 16));
    return { top, bottom, left, right };
  }

  /** bars._flat */
  isFlat(frame) {
    const f = this._put(frame, 0);
    return this._check(this.x.fm_is_flat(f.ptr, f.stride, f.ch, f.w, f.h)) === 1;
  }
}

/** segments.crop_window_width: the signed crop window's width for a frame `height` rows tall
 * (the manifest's crop aspect and inner share; format 4 signs 9:16 and 700). */
export function cropWindowWidth(height, aspect = [9, 16], innerPermille = 700) {
  return Math.max(2, pyRound(((height * aspect[0]) / aspect[1]) * innerPermille / 1000));
}

/** Python's round(): halves to even. */
export function pyRound(x) {
  const f = Math.floor(x), d = x - f;
  if (d > 0.5) return f + 1;
  if (d < 0.5) return f;
  return f % 2 === 0 ? f : f + 1;
}

export function bytesToBigInt(bytes) {
  let v = 0n;
  for (const b of bytes) v = (v << 8n) | BigInt(b);
  return v;
}

export function hamming(a, b) {
  let x = a ^ b, n = 0;
  while (x) { x &= x - 1n; n++; }
  return n;
}
