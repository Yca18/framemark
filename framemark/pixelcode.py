"""
framemark.pixelcode — invisible, whole-frame watermark for per-frame signatures.

Replaces chromawave's visible rotating-ring seal with a blind differential
("patchwork") luma watermark baked directly into the frame's own pixels,
with no visible graphic at all.

Design
------
Pixels are grouped into immediately-adjacent pairs (consecutive pixels in
raster order -- almost always horizontal neighbors), and each pair is
assigned (by a resolution-only, content-independent, deterministically
seeded shuffle -- see ``_build_lut``) to carry one sample of exactly one
of CAPACITY_BITS payload bits, with a randomly-chosen polarity (which of
the pair's two pixels is the "positive" one). The *set* of pairs assigned
to a given bit is scattered across the entire frame, so no single
localized object (a logo, a moving badge, a small crop) can
disproportionately corrupt one bit -- but within each individual pair,
the two sampled pixels are neighbors.

That locality is the whole point, and was found empirically (see
scripts/validate_pixelcode.py): a bit's decoded value comes from averaging
many pairs' (positive pixel - negative pixel) differences, and real image
content has large luma swings across a whole frame (bright sky vs. dark
ground) but very small ones between truly neighboring pixels outside hard
edges. Pairing adjacent pixels makes that natural local difference mostly
cancel out over many samples, leaving mostly our injected delta -- pairing
pixels at random across the *whole* frame (tried first) measured far
worse, since then each sample's "noise floor" is the frame's full dynamic
range, not a neighbor's small local gradient.

Encoding a bit adds +delta to R, G and B for a pair's positive pixel and
-delta for its negative pixel (clipped to [0, 255]). Shifting all three
channels equally shifts luma (Y = 0.299R + 0.587G + 0.114B) by exactly
delta while leaving Cb/Cr -- and therefore hue -- exactly unchanged, so
the mark is luma-only and chroma-neutral by construction.

delta itself varies per pixel (see _delta_map): small in flat/smooth
regions, larger near real edges and texture. This is deliberate and only
possible because of how decoding works -- it reads the *sign* of each
pair's difference, never an expected magnitude (see below) -- so a
flat-image test clip with no pre-existing noise to hide in exposed that a
single flat delta big enough for the hardest content (sharp text edges)
is a clearly visible woven texture across smooth content, even though
smooth content decodes reliably at a much smaller delta on its own. See
DELTA_MIN/DELTA_MAX for the full story and measurements.

Decoding is blind (no access to the original frame): for each bit, take
the mean luma of its pairs' positive pixels minus the mean luma of its
negative pixels; bit = 1 if that difference is positive, else 0. Decode
never needs to know what delta encode used for any given pixel -- only
the sign of the shift matters, which is what makes the adaptive delta
above possible. Because a bit's pairs are scattered across the whole
frame, any *global* brightness/contrast shift introduced by compression
also cancels out in the subtraction -- unlike chromawave, no percentile
recalibration is needed.

Wire format (unchanged from chromawave):
    uint16  payload length  (big-endian)
    bytes   FrameSignature.to_bytes()
    uint32  CRC-32          (big-endian, over payload bytes)

DELTA and MIN_PIXELS_PER_PAIR below are tuned empirically against a real
``ffmpeg -c:v libx264 -preset medium -crf 18`` round-trip -- see
scripts/validate_pixelcode.py -- not guessed, since chromawave's own
history shows small margins here fail rarely but really (see that
module's old comments on a near-miss at a narrower luma gap). The initial
globally-scattered design needed DELTA=24 (visibly grainy, ~20dB PSNR on
real footage) to hit zero bit errors; local pairing needs far less.

Scope -- only the as-signed file is covered
---------------------------------------------------------------------------
Decode is only validated against the exact file `framemark sign` produces:
same pixel dimensions, encoded once at libx264 crf18. It is NOT expected to
survive a *second*, independent re-encode done by a downstream platform --
measured directly: re-compressing an already-signed video a second time at
crf28 (same resolution, a bitrate closer to typical mobile delivery) dropped
decode success from 30/30 sampled frames to 7/30, and resizing it at all
(854x480 -> 640x360, a plausible platform delivery size) dropped it to 0/30.

That's structural, not a tuning gap, for two compounding reasons: (1)
`_build_lut` keys the whole bit/pair layout to the exact (width, height) of
the frame -- resize to different dimensions and decode is reconstructing a
layout that no longer corresponds to anything that was actually encoded; (2)
the pairing design that makes this survive compression (two adjacent pixels
pushed in opposite directions, so their natural similarity cancels out) is
*specifically* undone by any local blending -- which is what resize
interpolation (and to a lesser extent, blur/smoothing) does to neighboring
pixels. There's no delta large enough to fix this; it would need a
different geometric design (e.g. resolution-normalized coordinates, and
regions large enough to survive local blending) that hasn't been built or
validated.

Practically: this is suitable for verifying a video against the file as
originally distributed (e.g. served directly from the creator's own
infrastructure), not for verifying copies that have passed through a
third-party platform's own re-encode -- social media apps in particular
almost always re-encode and frequently resize/crop uploaded video. A frame
that fails to decode degrades safely to "unreadable" (CRC32-protected, same
as chromawave's old behavior at its ring) rather than returning a wrong
signature, but on a transcoded copy that may mean most or all frames.
"""

from __future__ import annotations

import struct
import zlib

import numpy as np
from PIL import Image

from .frame import FrameSignature

# ---------------------------------------------------------------------------
# Tunable constants -- see scripts/validate_pixelcode.py
# ---------------------------------------------------------------------------

CAPACITY_BITS = 1600   # 200 bytes; comfortable headroom over typical ~100-120
                        # byte FrameSignature payloads (domain-length creator/
                        # video ids + fixed-size fields + 64-byte signature)

DELTA = 12                   # flat (non-adaptive) amplitude -- kept for scripts/
                              # validate_pixelcode.py's scalar delta sweeps and for
                              # comparison; overlay_on_frame uses the content-adaptive
                              # DELTA_MIN/DELTA_MAX mapping below by default, not this.
                              # Still validated and correct on its own: must be tuned
                              # with each test frame carrying its OWN distinct
                              # bit pattern (realistic -- every real frame's payload differs:
                              # frame_number, timestamp, phash, signature). An earlier pass
                              # reused one fixed bit pattern across every frame of a test clip
                              # and got a falsely rosy DELTA=8 -- with identical bits frame to
                              # frame, H.264 inter-frame prediction carries the mark forward
                              # almost for free instead of re-quantizing it fresh each frame,
                              # which doesn't happen in real signed video. Signing the actual
                              # 600-frame local_testing sample end-to-end caught this (dozens
                              # of real decode failures, concentrated on a burned-in caption
                              # overlay scene) when the short constant-bit validation clips had
                              # shown zero errors. DELTA=12 gives zero bit errors on that full
                              # sample, including the caption scene, with varying per-frame
                              # bits; DELTA=10 also cleared it but with less margin. ~27-30dB
                              # PSNR on real content -- a faint but perceptible grain on close
                              # inspection of smooth areas, not literally invisible (deliberate
                              # tradeoff; see the module docstring). Synthetic pure-random-noise
                              # frames, unlike real camera footage, can still misdecode at this
                              # delta -- an accepted edge case (CRC32 catches it and the frame
                              # reports as unreadable, same safe degrade chromawave already had
                              # at its ring).
MIN_PIXELS_PER_PAIR = 72     # validated -- see scripts/validate_pixelcode.py: with varying
                              # per-frame bits at DELTA=12, real content (including the caption
                              # scene) decoded with zero bit errors at 640x360 (72 pairs/bit)
                              # and 480x270 (40.5 pairs/bit), but not at 384x216 (26 pairs/bit).
                              # Only the apollo11 sample was tested at each resolution -- treat
                              # this floor as a reasonable margin, not an exhaustively proven one.

# DELTA_MIN/DELTA_MAX drive the *default* content-adaptive embedding (see
# _delta_map): flat DELTA=12 above survives real H.264 everywhere, but visual
# testing on a clean, grain-free 1080p clip (gradients + a burned-in caption,
# no pre-existing noise to hide in -- the apollo11 archival footage's own film
# grain had been masking this) showed a clearly visible fine woven texture
# across smooth regions at a flat DELTA=12, even though those same smooth
# regions decoded reliably at DELTA as low as 2-3 on their own. Since decode
# only reads the *sign* of each pair's difference, never an expected
# magnitude, delta can safely vary per pixel: small where content is flat
# (least robustness headroom needed, most visually exposed), larger only
# near real edges/texture (most headroom needed, best masked by the human
# visual system already being less sensitive there). DELTA_MAX=16 matches
# the flat delta that separately validated clean against random-noise
# content too (see scripts/validate_pixelcode.py); DELTA_MIN=3 matches the
# low end flat content held up at. Re-validate before trusting these if
# MIN_PIXELS_PER_PAIR, CAPACITY_BITS, or the pairing scheme ever change.
DELTA_MIN = 3
DELTA_MAX = 16

_LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114])   # standard R,G,B -> luma weights

# ---------------------------------------------------------------------------
# Geometry-only LUT -- depends only on (width, height), never per-frame data,
# so it is cached once per resolution (mirrors chromawave's _render_lut /
# _sample_lut caching).
# ---------------------------------------------------------------------------

_LUT_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}


def _build_lut(w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    """Return (bit_id_map, sign_map), each (h, w).

    bit_id_map: int32 in [0, CAPACITY_BITS), or -1 for the single leftover
    pixel (only when w*h is odd) that doesn't fit a pair. sign_map: int8
    in {-1, +1} -- a pixel's role within its pair (0 for the leftover
    pixel, which encode/decode both ignore).

    Pairs are consecutive pixels in raster order (almost always true
    horizontal neighbors, except at most one row-wrap per image), assigned
    round-robin to bits after a seeded shuffle of pair order -- so each
    bit's pairs are scattered across the whole frame, but each individual
    pair samples two adjacent pixels.

    Seeded only from (w, h) -- an explicit integer formula, not Python's
    string hash -- so the LUT is reproducible across processes/
    PYTHONHASHSEED and never needs the frame's actual content.
    """
    n = w * h
    n_pairs = n // 2
    rng = np.random.default_rng((w << 20) ^ h)

    pair_perm = rng.permutation(n_pairs)
    pair_bit = np.empty(n_pairs, dtype=np.int32)
    pair_bit[pair_perm] = np.arange(n_pairs) % CAPACITY_BITS
    pair_role = rng.integers(0, 2, n_pairs)   # which pixel of the pair is "+"

    bit_id = np.full(n, -1, dtype=np.int32)
    sign = np.zeros(n, dtype=np.int8)
    bit_id[0:2 * n_pairs:2] = pair_bit
    bit_id[1:2 * n_pairs:2] = pair_bit
    sign[0:2 * n_pairs:2] = np.where(pair_role == 0, 1, -1)
    sign[1:2 * n_pairs:2] = -sign[0:2 * n_pairs:2]

    return bit_id.reshape(h, w), sign.reshape(h, w)


def _get_lut(w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    key = (w, h)
    cached = _LUT_CACHE.get(key)
    if cached is None:
        cached = _build_lut(w, h)
        _LUT_CACHE[key] = cached
    return cached


def min_usable_pixels() -> int:
    """Minimum frame pixel count below which the mark can't be reliably embedded."""
    return CAPACITY_BITS * 2 * MIN_PIXELS_PER_PAIR


# ---------------------------------------------------------------------------
# Bit packing (wire format identical to chromawave's)
# ---------------------------------------------------------------------------


def _pack_bits(frame_sig: FrameSignature) -> np.ndarray:
    """Return a CAPACITY_BITS-length uint8 array of 0/1, zero-padded."""
    payload = frame_sig.to_bytes()
    crc = zlib.crc32(payload) & 0xFFFF_FFFF
    packed = struct.pack(">H", len(payload)) + payload + struct.pack(">I", crc)

    bits: list[int] = []
    for byte in packed:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)

    if len(bits) > CAPACITY_BITS:
        raise ValueError(
            f"pixelcode payload {len(bits)} bits exceeds capacity {CAPACITY_BITS} bits"
        )
    bits += [0] * (CAPACITY_BITS - len(bits))
    return np.array(bits, dtype=np.uint8)


def _unpack_bits(bits: np.ndarray) -> "FrameSignature | None":
    """Inverse of _pack_bits -- returns None if the CRC fails or decoding errors."""
    n = (len(bits) // 8) * 8
    weights = np.array([128, 64, 32, 16, 8, 4, 2, 1])
    raw_bytes = bits[:n].reshape(-1, 8).dot(weights).astype(np.uint8).tobytes()
    raw = bytearray(raw_bytes)

    if len(raw) < 6:
        return None

    payload_len = struct.unpack(">H", raw[:2])[0]
    end = 2 + payload_len
    if len(raw) < end + 4:
        return None

    payload = bytes(raw[2:end])
    stored_crc = struct.unpack(">I", raw[end:end + 4])[0]
    if stored_crc != (zlib.crc32(payload) & 0xFFFF_FFFF):
        return None

    try:
        return FrameSignature.from_bytes(payload)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Core array encode/decode (no PIL, no public-API guards -- used directly
# by scripts/validate_pixelcode.py to tune DELTA, and wrapped below for the
# public API)
# ---------------------------------------------------------------------------


def _detail_map(rgb: np.ndarray, block: int = 8) -> np.ndarray:
    """Per-pixel detail score in [0, 1], block-quantized to the codec's own 8x8 DCT
    grid: high near edges/texture (where an overlaid mark is visually masked by the
    content already there), low in flat regions (where it's most visible and least
    needed -- see scripts/validate_pixelcode.py, flat content decoded reliably at
    far smaller delta than busy content needed).

    Computed once from the frame being encoded -- decode never sees or needs this:
    it only reads the sign of each pair's (positive - negative) luma difference,
    never an expected magnitude, so varying delta per pixel at encode time is
    fully decode-compatible (see the module docstring for why that matters).
    """
    h, w = rgb.shape[:2]
    luma = rgb.astype(np.float64) @ _LUMA_WEIGHTS
    gy, gx = np.gradient(luma)
    mag = np.hypot(gx, gy)

    bh, bw = (h + block - 1) // block, (w + block - 1) // block
    pad_h, pad_w = bh * block - h, bw * block - w
    mag_p = np.pad(mag, ((0, pad_h), (0, pad_w)), mode="edge")
    block_max = mag_p.reshape(bh, block, bw, block).max(axis=(1, 3))

    # Normalize against the 90th percentile (not the max) so a handful of
    # extreme-gradient blocks -- hard text edges, high-contrast borders --
    # don't wash out the mapping for everything else; sqrt gives a gentler
    # ramp than a linear one (most content sits well below the ceiling).
    hi = np.percentile(block_max, 90)
    score = np.clip(block_max / hi, 0, 1) ** 0.5 if hi > 0 else np.zeros_like(block_max)
    return np.repeat(np.repeat(score, block, axis=0), block, axis=1)[:h, :w]


def _delta_map(rgb: np.ndarray) -> np.ndarray:
    """Per-pixel embedding amplitude in [DELTA_MIN, DELTA_MAX] -- see _detail_map."""
    return DELTA_MIN + (DELTA_MAX - DELTA_MIN) * _detail_map(rgb)


def _encode_array(rgb: np.ndarray, bits: np.ndarray, delta: "int | np.ndarray | None" = None) -> np.ndarray:
    """Return a copy of uint8 (h, w, 3) RGB array with *bits* embedded.

    *delta* is the per-pixel embedding amplitude: a scalar for a flat amplitude
    (useful for scripts/validate_pixelcode.py sweeps), an (h, w) array for a
    precomputed content-adaptive map, or None (default) to compute the
    content-adaptive map from *rgb* itself via _delta_map.
    """
    h, w = rgb.shape[:2]
    if delta is None:
        delta = _delta_map(rgb)
    bit_id_map, sign_map = _get_lut(w, h)
    valid = bit_id_map >= 0
    safe_bit_id = np.where(valid, bit_id_map, 0)
    polarity = np.where(bits[safe_bit_id] == 1, 1, -1).astype(np.float64)
    pixel_delta = np.where(valid, sign_map.astype(np.float64) * polarity * delta, 0)
    out = rgb.astype(np.float64) + pixel_delta[:, :, None]
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _decode_bits_array(rgb: np.ndarray) -> np.ndarray:
    """Return the raw (pre-CRC) CAPACITY_BITS-length uint8 bit array decoded from *rgb*."""
    h, w = rgb.shape[:2]
    bit_id_map, sign_map = _get_lut(w, h)
    luma = rgb.astype(np.float64) @ _LUMA_WEIGHTS

    pos = sign_map == 1
    neg = sign_map == -1
    sum_pos = np.bincount(bit_id_map[pos], weights=luma[pos], minlength=CAPACITY_BITS)
    cnt_pos = np.bincount(bit_id_map[pos], minlength=CAPACITY_BITS)
    sum_neg = np.bincount(bit_id_map[neg], weights=luma[neg], minlength=CAPACITY_BITS)
    cnt_neg = np.bincount(bit_id_map[neg], minlength=CAPACITY_BITS)

    mean_pos = sum_pos / np.maximum(cnt_pos, 1)
    mean_neg = sum_neg / np.maximum(cnt_neg, 1)
    return (mean_pos - mean_neg > 0).astype(np.uint8)


def _decode_array(rgb: np.ndarray) -> "FrameSignature | None":
    return _unpack_bits(_decode_bits_array(rgb))


# ---------------------------------------------------------------------------
# Public API -- mirrors chromawave's call shape for overlay/decode so
# callers only need to swap the module/import, not the call site.
# ---------------------------------------------------------------------------


def overlay_on_frame(frame: Image.Image, frame_sig: FrameSignature) -> Image.Image:
    """Return a copy of *frame* with *frame_sig* embedded invisibly in its pixels."""
    w, h = frame.size
    if w * h < min_usable_pixels():
        raise ValueError(
            f"frame {w}x{h} ({w * h} px) too small for pixelcode "
            f"(needs at least {min_usable_pixels()} px)"
        )
    bits = _pack_bits(frame_sig)
    rgb = np.array(frame.convert("RGB"))
    out = _encode_array(rgb, bits)
    return Image.fromarray(out, mode="RGB")


def decode_from_bgr(bgr: np.ndarray) -> "FrameSignature | None":
    """Decode directly from a BGR uint8 numpy array (a full video frame)."""
    h, w = bgr.shape[:2]
    if w * h < min_usable_pixels():
        return None
    rgb = bgr[:, :, ::-1]
    return _decode_array(rgb)


def decode_from_frame(frame: Image.Image) -> "FrameSignature | None":
    """Decode directly from a full PIL frame."""
    w, h = frame.size
    if w * h < min_usable_pixels():
        return None
    rgb = np.array(frame.convert("RGB"))
    return _decode_array(rgb)
