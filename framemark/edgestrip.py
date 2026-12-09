"""
framemark.edgestrip — a thin visible strip along the bottom edge carrying a FrameTag.

The smallest *visible* marker we could make that still decodes after a
platform re-encode and a downscale.  It carries only the 64-bit
:class:`framemark.frametag.FrameTag` (the signatures live in a
:class:`framemark.segments.SegmentManifest`), so it needs a few hundred
pixels' worth of area instead of chromawave's 176x176 block.

Layout: a full-width band ``STRIP_FRAC`` of the frame height tall (min
``MIN_STRIP_PX``), flush with the bottom edge — 8 px at 720p, 5 px at 480p,
~1.1 % of the picture, and typically sitting where a player's own progress
bar or a letterbox would be anyway.  The band is divided into
``2 * TAG_BITS`` equal cells in *normalized* x coordinates, so the layout
scales with the frame and needs no knowledge of the original resolution.
Each bit is Manchester-coded as a (high, low) or (low, high) pair of cells,
which makes decoding a local comparison of two neighbouring cells —
immune to any global brightness/contrast change the codec introduces, no
threshold calibration needed.

Decoding averages the interior (inner ~60 % of width, inner rows) of each
cell, which suppresses the ringing/blur that compression and resizing put
on cell boundaries.
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from .frametag import TAG_BITS, FrameTag

STRIP_FRAC = 1 / 90
MIN_STRIP_PX = 4
N_CELLS = 2 * TAG_BITS
_LO, _HI = 24, 200           # cell luma (gray, so chroma-neutral)
_INNER_X = 0.2               # fraction of a cell's width ignored on each side when decoding
# Smallest luma gap between a bit's two cells for a read to count as a tag.  Painted strips keep
# >= 92 levels at CRF 35 / 360p and CRF 28 / 240p; reads off unmarked pictures (a dctmark video's
# bottom rows, say) always have some pair within 1 level.  Without this gate one such read in
# 2**24 passes the CRC and fails a genuine frame as another video's tag.  Dropping a weak read
# only loses a hint: the frame is then aligned by pHash, which must still match.
MIN_MARGIN = 24.0


def strip_height(frame_h: int) -> int:
    return max(MIN_STRIP_PX, int(round(frame_h * STRIP_FRAC)))


def strip_bbox(frame_w: int, frame_h: int) -> tuple[int, int, int, int]:
    return 0, frame_h - strip_height(frame_h), frame_w, frame_h


def _cell_edges(w: int) -> np.ndarray:
    return np.round(np.linspace(0, w, N_CELLS + 1)).astype(int)


def embed_bits(rgb: np.ndarray, bits: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    out = rgb.copy()
    sh = strip_height(h)
    levels = np.empty(N_CELLS, dtype=np.uint8)
    b = np.asarray(bits, dtype=np.uint8)
    levels[0::2] = np.where(b == 1, _HI, _LO)
    levels[1::2] = np.where(b == 1, _LO, _HI)
    edges = _cell_edges(w)
    row = np.repeat(levels, np.diff(edges))
    out[h - sh:, :, :] = row[None, :, None]
    return out


def soft_bits(rgb: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    sh = strip_height(h)
    # Inner rows only: the top row of the strip bleeds into picture content
    # after compression; the bottom row is sometimes cropped by 1 px of
    # macroblock padding.  Fall back to the whole strip if it is tiny.
    y0, y1 = h - sh, h
    if sh >= 4:
        y0, y1 = y0 + 1, y1 - 1
    band = rgb[y0:y1].astype(np.float32)
    luma = (band[..., 0] * 0.299 + band[..., 1] * 0.587 + band[..., 2] * 0.114).mean(axis=0)
    edges = np.linspace(0, w, N_CELLS + 1)
    cell = np.empty(N_CELLS)
    for i in range(N_CELLS):
        a, b = edges[i], edges[i + 1]
        pad = (b - a) * _INNER_X
        lo, hi = int(np.floor(a + pad)), int(np.ceil(b - pad))
        cell[i] = luma[lo:max(hi, lo + 1)].mean()
    return cell[0::2] - cell[1::2]


def decode_bits(rgb: np.ndarray) -> np.ndarray:
    return (soft_bits(rgb) > 0).astype(np.uint8)


def overlay_tag(frame: Image.Image, tag: FrameTag) -> Image.Image:
    return Image.fromarray(embed_bits(np.array(frame.convert("RGB")), tag.to_bits()), mode="RGB")


def decode_tag_rgb(rgb: np.ndarray) -> FrameTag | None:
    """The strip's tag, or None when there is no confidently painted strip (``MIN_MARGIN``)."""
    soft = soft_bits(rgb)
    if np.abs(soft).min() < MIN_MARGIN:
        return None
    return FrameTag.from_bits((soft > 0).astype(np.uint8))


def decode_tag_bgr(bgr: np.ndarray) -> FrameTag | None:
    return decode_tag_rgb(bgr[:, :, ::-1])


def decode_tag(frame: Image.Image) -> FrameTag | None:
    return decode_tag_rgb(np.array(frame.convert("RGB")))
