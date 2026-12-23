"""
framemark.dctmark — whole-frame, resolution-normalized DCT spread-spectrum tag.

Carries a 64-bit :class:`framemark.frametag.FrameTag` (version, video tag,
frame number, CRC-16) across the *whole* frame with no graphic drawn on it.  It is
not invisible: it shows as a texture, strongest on smooth and dark areas.
Unlike :mod:`framemark.pixelcode` it is designed to survive a downstream
re-encode and a resize, because:

* **Resolution-normalized.**  Everything happens on a fixed canonical luma
  grid (``CANON_W x CANON_H`` = 512x288) obtained by resizing whatever frame
  arrives.  The embedder computes the mark at canonical resolution and
  upsamples it to the frame; the detector downsamples the received frame
  back.  A 1280x720 master and a 640x360 platform rendition land on the same
  grid, so the bit layout never depends on the pixel dimensions.
* **Low/mid frequencies.**  The chips live in 5 low-order AC coefficients of
  each 8x8 *canonical* block — spatial periods of ~25-50 px at 720p — which
  H.264 quantizes gently and which survive down-scaling.  Fine per-pixel
  patterns (pixelcode) are exactly what a resize filter or a deblocking pass
  removes first.
* **Spread spectrum + repetition coding.**  2304 blocks x 5 coefficients =
  11 520 chips; each of the 64 tag bits gets 180 of them, scattered over the
  frame by a fixed seeded shuffle, each with a pseudo-random ±1 sign.  The
  decoder correlates (soft-combines) all 180 chips per bit, i.e. a rate-1/180
  repetition code with soft decisions, and the tag's CRC-16 rejects the rare
  frame where that still isn't enough.
* **Informed embedding.**  The host image's own projection onto each bit's
  chip vector is measured first; the embedder only adds what is needed to push
  that projection past ``+/-ALPHA`` in the right direction (host interference
  cancellation, as in ISS watermarking), then re-measures after upsampling and
  uint8 rounding and tops up any bit that fell short.  Decoding needs only
  the *sign*, so it is invariant to brightness/contrast gain.
* **Perceptual masking.**  Within each bit the extra energy is distributed
  across chips in proportion to the local block's AC activity (textured
  blocks hide more), never changing the projection the decoder sees.

The mark is luma-only (equal shift on R, G and B) like pixelcode.

Known limits (see docs/verification-markers.md): cropping, letterboxing or
aspect-ratio changes shift the canonical grid and break the tag; so would a
deliberate collusion/averaging attack.  The tag is *not* authenticated on its
own — it only says which manifest entry to check the frame's pHash against.
"""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from .frametag import TAG_BITS, FrameTag

CANON_W, CANON_H = 512, 288
BLOCK = 8
_BH, _BW = CANON_H // BLOCK, CANON_W // BLOCK            # 36 x 64 blocks
_COEFS = [(0, 1), (1, 0), (1, 1), (0, 2), (2, 0)]         # (row, col) within the 8x8 DCT
N_CHIPS = _BH * _BW * len(_COEFS)                        # 11 520
CHIPS_PER_BIT = N_CHIPS // TAG_BITS                      # 180

ALPHA = 120.0           # target |projection| per bit (orthonormal-DCT luma units).
                        # Swept on the Apollo sample at 720p (see docs/verification-markers.md):
                        # 24 -> PSNR 44 dB but lost at the first re-encode; 80 -> 39.6 dB,
                        # ~88 % at CRF 28 / 360p; 120 -> 37 dB, 97-100 % at CRF 28, 480p,
                        # 360p and YouTube-like 720p/360p with TagAccumulator.  Requires
                        # the payload to be held constant per segment -- a per-frame
                        # payload is quantized away by inter prediction at any alpha
                        # that is still comfortable to watch.
LAMBDA = 1.0            # fraction of host interference canceled (1 = full ISS)
_REFINE_ITERS = 2       # top-up passes after upsampling + rounding
_MASK_MIN, _MASK_MAX = 0.4, 2.5
_SEED = 0x46524D4B       # "FRMK" — layout is fixed, independent of resolution and content


def _dct_matrix(n: int = BLOCK) -> np.ndarray:
    k = np.arange(n)[:, None]
    i = np.arange(n)[None, :]
    m = np.cos(np.pi * (2 * i + 1) * k / (2 * n)) * np.sqrt(2.0 / n)
    m[0] /= np.sqrt(2.0)
    return m


_D = _dct_matrix()

_rng = np.random.default_rng(_SEED)
_CHIP_BIT = np.empty(N_CHIPS, dtype=np.int64)
_CHIP_BIT[_rng.permutation(N_CHIPS)] = np.arange(N_CHIPS) % TAG_BITS
_CHIP_SIGN = _rng.choice(np.array([-1.0, 1.0]), N_CHIPS)
_ROWS = np.array([r for r, _ in _COEFS])
_COLS = np.array([c for _, c in _COEFS])


# ---------------------------------------------------------------------------
# Canonical-domain helpers
# ---------------------------------------------------------------------------

def _luma(rgb: np.ndarray) -> np.ndarray:
    rgb = rgb.astype(np.float32)
    return rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114


_LUMA_ROW = np.array([[0.299, 0.587, 0.114]], dtype=np.float32)


def _luma_fast(rgb: np.ndarray) -> np.ndarray:
    """:func:`_luma` in one OpenCV pass, for the embedder's own reads (twice as fast at 1080p;
    the values differ by ~3e-5).  Verifiers keep :func:`_luma`."""
    return cv2.transform(rgb.astype(np.float32), _LUMA_ROW)


def _to_canon(luma: np.ndarray) -> np.ndarray:
    return cv2.resize(luma, (CANON_W, CANON_H), interpolation=cv2.INTER_AREA).astype(np.float64)


# The 8x8 block DCT as two broadcast matmuls (D B D^T).  It was a three-operand
# ``np.einsum``, which numpy runs as one unoptimized loop: ~20x slower and most of the
# signing time (roadmap #21).  The results differ by ~1e-13, and the marked pixels
# are byte-identical (tests/test_signing_speed.py pins them).
def _block_dct(canon: np.ndarray) -> np.ndarray:
    blocks = canon.reshape(_BH, BLOCK, _BW, BLOCK).transpose(0, 2, 1, 3)
    return _D @ blocks @ _D.T


def _block_idct(coefs: np.ndarray) -> np.ndarray:
    blocks = _D.T @ coefs @ _D
    return blocks.transpose(0, 2, 1, 3).reshape(CANON_H, CANON_W)


def _chips(coefs: np.ndarray) -> np.ndarray:
    """(N_CHIPS,) chip values in fixed order: block-major, then coefficient."""
    return coefs[:, :, _ROWS, _COLS].reshape(-1)


def _soft_from_canon(canon: np.ndarray) -> np.ndarray:
    chips = _chips(_block_dct(canon)) * _CHIP_SIGN
    return np.bincount(_CHIP_BIT, weights=chips, minlength=TAG_BITS) / np.sqrt(CHIPS_PER_BIT)


def soft_bits(rgb: np.ndarray) -> np.ndarray:
    """Per-bit soft correlation values (positive -> 1) for an RGB uint8 frame of any size."""
    return _soft_from_canon(_to_canon(_luma(rgb)))


def _mask_weights(coefs: np.ndarray) -> np.ndarray:
    """Per-chip masking weight from each block's AC energy (higher = busier block)."""
    ac = np.sqrt((coefs ** 2).sum(axis=(2, 3)) - coefs[:, :, 0, 0] ** 2)  # (BH, BW)
    ref = np.median(ac) + 1e-6
    w = np.clip(np.sqrt(ac / ref), _MASK_MIN, _MASK_MAX)
    return np.repeat(w.reshape(-1), len(_COEFS))


def _pattern_for(deficit: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Canonical-domain luma delta that raises bit k's projection by deficit[k] (signed)."""
    # Projection change from adding c*w_j*sign_j to each of bit k's chips is
    # c * sum_j(w_j) / sqrt(n); solve for c per bit.
    wsum = np.bincount(_CHIP_BIT, weights=weights, minlength=TAG_BITS)
    c = deficit * np.sqrt(CHIPS_PER_BIT) / np.maximum(wsum, 1e-9)
    chip_delta = c[_CHIP_BIT] * weights * _CHIP_SIGN
    coefs = np.zeros((_BH, _BW, BLOCK, BLOCK))
    coefs[:, :, _ROWS, _COLS] = chip_delta.reshape(_BH, _BW, len(_COEFS))
    return _block_idct(coefs)


def _apply_delta(rgb: np.ndarray, canon_delta: np.ndarray) -> np.ndarray:
    """*rgb* plus the upsampled luma delta on every channel, rounded and clipped to uint8.

    The delta is rounded once at one channel and added with OpenCV's saturating uint8 add and
    subtract, instead of float32 on all three channels (half the embed's time at 1080p).
    rgb + round(up) equals round(rgb + up) except at exact .5 ties and float32 rounding, a
    few pixels in a million, by one level (roadmap #21, step 3)."""
    h, w = rgb.shape[:2]
    up = cv2.resize(canon_delta.astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
    pos = cv2.convertScaleAbs(cv2.max(up, 0.0))      # saturate_cast: round half to even, clip
    neg = cv2.convertScaleAbs(cv2.min(up, 0.0))
    rgb = np.ascontiguousarray(rgb)
    return cv2.subtract(cv2.add(rgb, cv2.merge([pos, pos, pos])), cv2.merge([neg, neg, neg]))


def _soft_for_embed(rgb: np.ndarray) -> np.ndarray:
    return _soft_from_canon(_to_canon(_luma_fast(rgb)))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def embed_bits(rgb: np.ndarray, bits: np.ndarray, alpha: float = ALPHA,
               lam: float = LAMBDA) -> np.ndarray:
    """Return a copy of uint8 RGB *rgb* carrying the 64 *bits*."""
    target = np.where(np.asarray(bits) == 1, 1.0, -1.0)
    canon = _to_canon(_luma_fast(rgb))
    coefs = _block_dct(canon)
    weights = _mask_weights(coefs)

    soft = _soft_from_canon(canon)
    deficit = np.maximum(0.0, alpha - lam * target * soft) * target
    desired = soft + deficit        # projection we want each bit to end at
    total = _pattern_for(deficit, weights)
    out = _apply_delta(rgb, total)

    for _ in range(_REFINE_ITERS):
        soft = _soft_for_embed(out)
        short = np.maximum(0.0, target * (desired - soft))
        if not short.any():
            break
        # A bit can fall short only because resampling attenuated (or
        # clipping ate) part of its pattern — top up with 1.25x headroom.
        total = total + _pattern_for(1.25 * short * target, weights)
        out = _apply_delta(rgb, total)
    return out


def decode_bits(rgb: np.ndarray) -> np.ndarray:
    return (soft_bits(rgb) > 0).astype(np.uint8)


def overlay_tag(frame: Image.Image, tag: FrameTag, alpha: float = ALPHA) -> Image.Image:
    rgb = np.array(frame.convert("RGB"))
    return Image.fromarray(embed_bits(rgb, tag.to_bits(), alpha), mode="RGB")


def decode_tag_rgb(rgb: np.ndarray) -> FrameTag | None:
    return FrameTag.from_bits(decode_bits(rgb))


def decode_tag_bgr(bgr: np.ndarray) -> FrameTag | None:
    return decode_tag_rgb(bgr[:, :, ::-1])


def decode_tag(frame: Image.Image) -> FrameTag | None:
    return decode_tag_rgb(np.array(frame.convert("RGB")))


class TagAccumulator:
    """Soft-combine the last *window* frames before decoding.

    framemark holds the dctmark payload constant for a whole signed segment
    (the tag carries the *segment* index), so consecutive frames repeat the
    same 64 bits.  Summing their soft correlations multiplies the signal by
    ~window while compression noise grows only ~sqrt(window) — this is what
    carries the tag through CRF 35-40 re-encodes where a single frame is
    too damaged.  Around a segment boundary the window mixes two payloads,
    the CRC fails, and the verifier falls back to pHash alignment for those
    few frames.  A single-frame decode that passes CRC is always tried first.
    """

    def __init__(self, window: int = 8) -> None:
        self.window = window
        self._buf: list[np.ndarray] = []

    def reset(self) -> None:
        self._buf.clear()

    def push_rgb(self, rgb: np.ndarray) -> FrameTag | None:
        return self.push_soft(soft_bits(rgb))

    def push_soft(self, soft: np.ndarray) -> FrameTag | None:
        single = FrameTag.from_bits((soft > 0).astype(np.uint8))
        if single is not None:
            # Fresh, unambiguous read: drop history from a previous segment.
            if self._buf and FrameTag.from_bits((sum(self._buf) > 0).astype(np.uint8)) not in (None, single):
                self._buf.clear()
        self._buf.append(soft)
        if len(self._buf) > self.window:
            self._buf.pop(0)
        if single is not None:
            return single
        # Shortest tail first: least likely to still be dominated by the
        # previous segment's frames right after a boundary.
        for k in range(2, len(self._buf) + 1):
            tag = FrameTag.from_bits((sum(self._buf[-k:]) > 0).astype(np.uint8))
            if tag is not None:
                return tag
        return None
