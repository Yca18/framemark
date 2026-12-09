"""
framemark.chromawave — rotating ring-seal visual encoding for frame signatures.

Renders per-frame signature data as a "seal" anchored in the frame's
bottom-right corner: concentric data rings of colored wedge cells around a
solid center disc, with a decorative rotating sweep in the gaps between
rings.  Each cell encodes 3 bits via independent presence/absence of three
color channels (C/M/Y-style — 8 distinguishable combined colors per cell):

    (c, m, y) bits  →  color = BASE + c*DELTA_C + m*DELTA_M + y*DELTA_Y

Ring layout (innermost → outermost): N_RINGS rings, each RING_THICKNESS px
thick with a RING_GAP px gap between rings (and between the center disc and
ring 0).  Each ring is divided into wedge cells of ~CELL_ARC px arc length
at its mid-radius.  Bits fill rings inner→outer; within a ring, cells read
clockwise starting at 12 o'clock.  That starting position is a fixed
structural constant — never derived from frame data — so any single frame
can be decoded standalone, with no knowledge of neighboring frames.

The decorative sweep lives entirely in the background gap bands between
rings (never on top of a data cell), so it can be as bright as we like
without ever risking a decode misread.

Wire format (unchanged from the original design):
    uint16  payload length  (big-endian)
    bytes   FrameSignature.to_bytes()
    uint32  CRC-32          (big-endian, over payload bytes)
"""

from __future__ import annotations

import math
import struct
import zlib

import numpy as np
from PIL import Image

from .frame import FrameSignature

# C extension — built via `python setup_ext.py build_ext --inplace`.
# Falls back to the numpy implementation transparently if not built.
try:
    from . import _chroma_c as _c_ext
    _HAS_C_EXT = True
except ImportError:
    _c_ext     = None  # type: ignore[assignment]
    _HAS_C_EXT = False

# ---------------------------------------------------------------------------
# Ring geometry
# ---------------------------------------------------------------------------

CENTER_RADIUS  = 20     # solid center disc, px — purely decorative (never sampled), so shrinking
                         # it costs some capacity margin (rings sit at a smaller radius) but has
                         # zero effect on per-cell reliability (cell thickness/arc are unchanged)
RING_GAP       =  3     # gap between rings (and center disc <-> ring 0), px
RING_THICKNESS = 10     # radial thickness of each data ring, px
N_RINGS        =  5
CELL_ARC       = 3.0    # target arc length per data cell at ring mid-radius, px
SEAL_MARGIN    =  6     # gap from the frame's right/bottom edge to the seal, px

_DRAW_INSET_ANGLE_FRAC = 0.15    # fraction of a cell's angular span left undrawn on each side,
                                  # purely visual — keeps cell boundaries crisp
_SAMPLES_PER_CELL      = 26      # decode sample points per cell — cells run ~18-28px raw pixels, so
                                  # this uses nearly every pixel of even the biggest cells to average
                                  # down compression noise (smaller cells just resample some points)
_INTERIOR_MARGIN_PX    = 0       # cells are too small for erosion to leave anything at margin>=1;
                                  # the sweep is masked out of data-cell territory at render time
                                  # instead (see encode()), so boundary samples are still safe


def _ring_geometry() -> list[tuple[float, float, float, int]]:
    """Return [(r_in, r_out, r_mid, n_cells), ...], innermost ring first."""
    rings = []
    for i in range(N_RINGS):
        r_in  = CENTER_RADIUS + RING_GAP + i * (RING_THICKNESS + RING_GAP)
        r_out = r_in + RING_THICKNESS
        r_mid = (r_in + r_out) / 2
        n_cells = max(1, int((2 * math.pi * r_mid) // CELL_ARC))
        rings.append((r_in, r_out, r_mid, n_cells))
    return rings


_RINGS        = _ring_geometry()
OUTER_RADIUS  = _RINGS[-1][1]
TOTAL_CELLS   = sum(n for *_r, n in _RINGS)
BITS_PER_CELL = 3
CAPACITY_BITS = TOTAL_CELLS * BITS_PER_CELL

# Seal image extends a small gap past the last ring for breathing room —
# nothing renders beyond that (see VISIBLE_RADIUS / the alpha mask in
# encode()), so the corners of the square canvas stay transparent instead
# of a solid dark box around the ring.
VISIBLE_RADIUS = OUTER_RADIUS + RING_GAP
SEAL_DIAMETER  = int(math.ceil(VISIBLE_RADIUS * 2))

# ---------------------------------------------------------------------------
# Colours — 8 states per cell (3 bits: c,m,y), muted/darkened to fit the
# brand teal.  A cell's color is BASE plus whichever channel deltas are "on":
#
#     color(c, m, y) = BASE + c*DELTA_C + m*DELTA_M + y*DELTA_Y
#
# Standard lossy video compression (H.264 and friends) preserves *luma*
# (perceived brightness) far more faithfully than fine color/chroma detail —
# that's true even without chroma subsampling, since rate-distortion
# optimization spends its error budget on luma first.  A decode that reads
# color hue/channel-presence directly turns out not to survive a real
# compress/decompress round trip reliably.  So the deltas below are chosen
# so C/M/Y contribute luma in a strict 4:2:1 ratio (matching their bit
# weight, c*4 + m*2 + y*1) — the 8 resulting colors land at exactly
# evenly-spaced luma levels, and decode classifies each cell by *luma rank*
# only, ignoring hue entirely for the bit decision (hue is still real and
# varies per state — it's just decorative from decode's point of view).
# ---------------------------------------------------------------------------

_LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114])   # standard R,G,B -> luma weights
_LUMA_STEP    = 32.0                               # target luma spacing between adjacent values

# Deltas are a 35/65 blend of a pure hue direction (cyan/magenta/yellow)
# and gray — pure gray is maximally luma-efficient (lets the levels spread
# out furthest with zero clipping) but reads as washed out; pure hue clips
# hard and collapses the luma gap between levels. A 50% blend (tried first)
# clipped slightly and landed at a 31.4-unit gap — close to, but not quite,
# the fully-validated 32-unit margin, and it turned out to matter: real
# encoded video occasionally missed a cell at that gap (roughly 1 in every
# few hundred frames — rare, but a false "tampered" reading is a bad
# failure mode for an authenticity tool). 35% is the most saturated blend
# that still lands at exactly a 32-unit gap with zero clipping.
_BASE    = np.array([  8,  20,  18], dtype=np.float64)
_DELTA_C = np.array([ 93.54989234, 143.92291129, 136.36695845])   # 4 * _LUMA_STEP of luma, teal
_DELTA_M = np.array([ 81.16008192,  52.75405325,  76.89917762])   # 2 * _LUMA_STEP of luma, plum
_DELTA_Y = np.array([ 33.32986147,  33.32986147,  21.66440996])   # 1 * _LUMA_STEP of luma, gold

_BG          = (  4,  10,   9)   # near-black background (gaps, canvas)
_CENTER_FILL = ( 24, 138, 118)   # solid center disc
_SWEEP_COLOR = ( 50, 205, 180)   # decorative rotating sweep accent

# The 8 palette colors, indexed by value = c*4 + m*2 + y (0..7).  Luma is
# strictly increasing with the index by construction (see above), which is
# what decode's rank-based classification relies on.
_PALETTE = np.clip(
    np.stack([
        _BASE + ((v >> 2) & 1) * _DELTA_C + ((v >> 1) & 1) * _DELTA_M + (v & 1) * _DELTA_Y
        for v in range(8)
    ]),
    0, 255,
).astype(np.uint8)
_PALETTE_LUMA = _PALETTE.astype(np.float64) @ _LUMA_WEIGHTS   # (8,) reference luma per value

# ---------------------------------------------------------------------------
# Decorative rotating sweep (aesthetic only — lives entirely in the
# background gap bands between rings, so decode never has to care about it)
# ---------------------------------------------------------------------------

_SWEEP_WIDTH_DEG = 55.0
_SWEEP_SPEED = [(-1) ** i * (7.0 - 0.5 * i) for i in range(N_RINGS)]  # deg/frame, per gap band


def _gap_bands() -> list[tuple[float, float]]:
    """Return [(r_outer, width), ...] for each background gap band, innermost first.

    r_outer is the band's outer radius — PIL's arc() strokes inward from the
    bbox radius, so bands are specified the same way rings are.  There's no
    band beyond the outermost ring — that used to host a purely decorative
    "halo" that just read as a dark ring around the data, with no data or
    locating purpose, so it's gone.
    """
    bands = [(CENTER_RADIUS + RING_GAP, float(RING_GAP))]
    for i in range(N_RINGS - 1):
        r_in_next = _RINGS[i + 1][0]
        bands.append((float(r_in_next), float(RING_GAP)))
    return bands


_GAP_BANDS = _gap_bands()

# ---------------------------------------------------------------------------
# Render LUT — precomputed once: which cell (if any) does each seal pixel
# belong to.  Geometry is fixed (independent of any frame's dimensions), so
# this never needs to be recomputed.  Used by both encode (vectorised
# rendering) and, indirectly, nothing on the decode side (decode instead
# samples a handful of points per cell via _sample_lut below).
# ---------------------------------------------------------------------------

_RENDER_LUT: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None


def _build_render_lut() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (cell_index, center_mask, data_mask, visible_mask), each
    (SEAL_DIAMETER, SEAL_DIAMETER).

    cell_index holds the flat cell index (0..TOTAL_CELLS-1) for pixels that
    belong to a data cell, and -1 everywhere else (background/gaps).
    visible_mask is True within VISIBLE_RADIUS of center (the circular
    "coin" the seal actually draws) — False in the square canvas's corners,
    which encode() renders fully transparent instead of a solid dark box.
    """
    size = SEAL_DIAMETER
    cx = cy = size / 2.0
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float64)
    dx = (xx - cx).ravel()
    dy = (yy - cy).ravel()
    r   = np.hypot(dx, dy)
    phi = (np.degrees(np.arctan2(dy, dx)) + 90.0) % 360.0   # 0 = 12 o'clock, clockwise

    cell_index = np.full(size * size, -1, dtype=np.int32)

    offset = 0
    for (r_in, r_out, _r_mid, n_cells) in _RINGS:
        step  = 360.0 / n_cells
        inset = step * _DRAW_INSET_ANGLE_FRAC
        in_ring = (r >= r_in) & (r < r_out)

        local_phi  = phi[in_ring]
        local_cell = np.minimum((local_phi / step).astype(np.int64), n_cells - 1)
        within     = local_phi - local_cell * step
        visible    = (within >= inset) & (within <= step - inset)

        cell_index[in_ring] = np.where(visible, offset + local_cell, -1).astype(np.int32)
        offset += n_cells

    center_mask  = r < CENTER_RADIUS
    data_mask    = cell_index >= 0
    visible_mask = r <= VISIBLE_RADIUS

    shape = (size, size)
    return (cell_index.reshape(shape), center_mask.reshape(shape),
            data_mask.reshape(shape), visible_mask.reshape(shape))


def _render_lut() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    global _RENDER_LUT
    if _RENDER_LUT is None:
        _RENDER_LUT = _build_render_lut()
    return _RENDER_LUT


_SWEEP_LUT: list[tuple[np.ndarray, np.ndarray, np.ndarray]] | None = None


def _build_sweep_lut() -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Precompute, per gap band, the (rows, cols, phi) of just that band's
    own pixels — gap bands and rings occupy disjoint radius ranges, so this
    is naturally disjoint from any data cell too."""
    size = SEAL_DIAMETER
    cx = cy = size / 2.0
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float64)
    dx = xx - cx
    dy = yy - cy
    r   = np.hypot(dx, dy)
    phi = (np.degrees(np.arctan2(dy, dx)) + 90.0) % 360.0

    bands = []
    for (r_outer, width) in _GAP_BANDS:
        in_band    = (r >= r_outer - width) & (r < r_outer)
        rows, cols = np.nonzero(in_band)
        bands.append((rows, cols, phi[rows, cols]))
    return bands


def _sweep_lut() -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    global _SWEEP_LUT
    if _SWEEP_LUT is None:
        _SWEEP_LUT = _build_sweep_lut()
    return _SWEEP_LUT


# ---------------------------------------------------------------------------
# Encode
# ---------------------------------------------------------------------------


def encode(frame_sig: FrameSignature) -> Image.Image:
    """Render a chromawave seal (SEAL_DIAMETER x SEAL_DIAMETER RGBA image) encoding *frame_sig*.

    Transparent outside VISIBLE_RADIUS of center — the seal reads as a
    circular "coin", not a square with a dark box around it.
    """
    payload = frame_sig.to_bytes()
    crc     = zlib.crc32(payload) & 0xFFFF_FFFF
    packed  = struct.pack(">H", len(payload)) + payload + struct.pack(">I", crc)

    bits: list[int] = []
    for byte in packed:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)

    if len(bits) > CAPACITY_BITS:
        raise ValueError(
            f"chromawave payload {len(bits)} bits exceeds seal capacity "
            f"{CAPACITY_BITS} bits"
        )
    bits += [0] * (CAPACITY_BITS - len(bits))

    # Vectorised rendering: look up each cell's (c, m, y) color in one shot
    # rather than issuing one draw call per cell (the latter dominated
    # encode time badly enough to make signing a whole video noticeably slow).
    cmy = np.array(bits, dtype=np.int64).reshape(TOTAL_CELLS, 3)
    values = cmy[:, 0] * 4 + cmy[:, 1] * 2 + cmy[:, 2]   # 0..7 per cell
    cell_colors = _PALETTE[values]

    cell_index, center_mask, data_mask, visible_mask = _render_lut()
    img = np.empty((SEAL_DIAMETER, SEAL_DIAMETER, 3), dtype=np.uint8)
    img[:, :] = _BG
    img[data_mask]   = cell_colors[cell_index[data_mask]]
    img[center_mask] = _CENTER_FILL

    # Vectorised sweep: light up whichever gap-band pixels currently fall
    # within that band's rotating angular window. Each band's own (rows,
    # cols, phi) are precomputed once — gap bands are only ~1-2% of the
    # canvas each, so working from that short list instead of re-scanning
    # the whole SEAL_DIAMETER x SEAL_DIAMETER grid per band keeps this
    # cheap. Gap bands and rings occupy disjoint radius ranges (see
    # _build_sweep_lut), so this can never touch a data cell.
    for band_i, (rows, cols, band_phi) in enumerate(_sweep_lut()):
        theta = (frame_sig.frame_number * _SWEEP_SPEED[band_i]) % 360.0
        lit   = ((band_phi - theta) % 360.0) <= _SWEEP_WIDTH_DEG
        img[rows[lit], cols[lit]] = _SWEEP_COLOR

    rgba = np.empty((SEAL_DIAMETER, SEAL_DIAMETER, 4), dtype=np.uint8)
    rgba[:, :, :3] = img
    rgba[:, :, 3]  = np.where(visible_mask, 255, 0).astype(np.uint8)

    return Image.fromarray(rgba, mode="RGBA")


# ---------------------------------------------------------------------------
# Decode
# ---------------------------------------------------------------------------

_SAMPLE_ROWS: np.ndarray | None = None
_SAMPLE_COLS: np.ndarray | None = None


def _erode_interior(cell_index: np.ndarray) -> np.ndarray:
    """True for pixels whose 4-neighbors all belong to the same cell.

    Checks up to _INTERIOR_MARGIN_PX pixels out in each cardinal direction —
    not just the immediate neighbor — since the decorative sweep overlay is
    still PIL-drawn on top afterwards (antialiased), and can bleed a pixel
    or so past its nominal gap-band boundary into an adjacent ring.
    """
    sentinel = -2
    interior = np.ones_like(cell_index, dtype=bool)
    for d in range(1, _INTERIOR_MARGIN_PX + 1):
        up    = np.full_like(cell_index, sentinel); up[d:, :]    = cell_index[:-d, :]
        down  = np.full_like(cell_index, sentinel); down[:-d, :] = cell_index[d:, :]
        left  = np.full_like(cell_index, sentinel); left[:, d:]  = cell_index[:, :-d]
        right = np.full_like(cell_index, sentinel); right[:, :-d] = cell_index[:, d:]
        interior &= (up == cell_index) & (down == cell_index) & (left == cell_index) & (right == cell_index)
    return interior


def _build_sample_lut() -> tuple[np.ndarray, np.ndarray]:
    """Precompute (row, col) sample-pixel indices for every cell, once.

    Derived directly from the render LUT's own pixel classification (rather
    than an independently-computed continuous-angle formula) so sample
    points can never disagree with what was actually rendered there —
    the vectorised renderer has hard pixel edges (no PIL antialiasing to
    paper over small mismatches), so two separate formulas landing on
    opposite sides of a boundary after integer rounding is a real risk at
    this cell size, not just a theoretical one.

    Geometry is fixed (independent of any frame's dimensions — the seal is
    always rendered at SEAL_DIAMETER x SEAL_DIAMETER and pasted/cropped as a
    unit) so this table never needs to be recomputed per frame.
    """
    cell_index, _center_mask, _data_mask, _visible_mask = _render_lut()
    interior = _erode_interior(cell_index)

    rows_per_cell = np.zeros((TOTAL_CELLS, _SAMPLES_PER_CELL), dtype=np.int32)
    cols_per_cell = np.zeros((TOTAL_CELLS, _SAMPLES_PER_CELL), dtype=np.int32)

    for k in range(TOTAL_CELLS):
        mask = cell_index == k
        interior_ys, interior_xs = np.nonzero(mask & interior)
        if len(interior_ys) >= _SAMPLES_PER_CELL:
            ys, xs = interior_ys, interior_xs
        else:
            # Not enough eroded interior left (small cell) — fall back to
            # the full cell rather than leaving it under-sampled.
            ys, xs = np.nonzero(mask)

        # Deterministic, evenly-spaced pick across the available pixels,
        # repeating points if the cell has fewer than SAMPLES_PER_CELL.
        pick = np.linspace(0, len(ys) - 1, _SAMPLES_PER_CELL).round().astype(np.int64)
        rows_per_cell[k] = ys[pick]
        cols_per_cell[k] = xs[pick]

    return rows_per_cell, cols_per_cell


def _sample_lut() -> tuple[np.ndarray, np.ndarray]:
    global _SAMPLE_ROWS, _SAMPLE_COLS
    if _SAMPLE_ROWS is None:
        _SAMPLE_ROWS, _SAMPLE_COLS = _build_sample_lut()
    return _SAMPLE_ROWS, _SAMPLE_COLS


def _decode_array(arr: np.ndarray) -> "FrameSignature | None":
    """Core decode operating on a float32 RGB array of shape (SEAL_DIAMETER, SEAL_DIAMETER, 3)."""
    rows, cols = _sample_lut()

    # sampled: (TOTAL_CELLS, SAMPLES_PER_CELL, 3)
    sampled   = arr[rows, cols]
    cell_mean = sampled.mean(axis=1)
    luma      = cell_mean @ _LUMA_WEIGHTS   # (TOTAL_CELLS,)

    # Calibrate: compression can shift overall brightness/contrast (an
    # approximately affine transform), so map the observed luma range onto
    # the known target range before classifying.  Most cells are unused
    # capacity (padding, all value 0), so the population is *not* evenly
    # split across the 8 values — a rank/quantile split would misclassify
    # padding and skew the boundaries for real cells too.  Percentile
    # anchors only need a handful of cells near each extreme (guaranteed by
    # the padding alone), not a balanced population, while still tolerating
    # a few noisy outlier cells.
    lo, hi = np.percentile(luma, [2, 98])
    target_lo, target_hi = _PALETTE_LUMA[0], _PALETTE_LUMA[-1]
    if hi <= lo:
        values = np.zeros(TOTAL_CELLS, dtype=np.int64)
    else:
        calibrated = (luma - lo) * ((target_hi - target_lo) / (hi - lo)) + target_lo
        values = np.clip(np.round((calibrated - target_lo) / _LUMA_STEP), 0, 7).astype(np.int64)

    bits_2d = np.empty((TOTAL_CELLS, 3), dtype=np.uint8)
    bits_2d[:, 0] = (values >> 2) & 1
    bits_2d[:, 1] = (values >> 1) & 1
    bits_2d[:, 2] = values & 1

    # Bits → bytes (fully vectorised, no Python loop).
    bits_arr  = bits_2d.reshape(-1)
    n         = (len(bits_arr) // 8) * 8
    weights   = np.array([128, 64, 32, 16, 8, 4, 2, 1])
    raw_bytes = bits_arr[:n].reshape(-1, 8).dot(weights).astype(np.uint8).tobytes()
    raw       = bytearray(raw_bytes)

    if len(raw) < 6:
        return None

    payload_len = struct.unpack(">H", raw[:2])[0]
    end         = 2 + payload_len

    if len(raw) < end + 4:
        return None

    payload      = bytes(raw[2:end])
    stored_crc   = struct.unpack(">I", raw[end:end + 4])[0]
    if stored_crc != (zlib.crc32(payload) & 0xFFFF_FFFF):
        return None

    try:
        return FrameSignature.from_bytes(payload)
    except Exception:
        return None


def decode(seal: Image.Image) -> "FrameSignature | None":
    """Decode a chromawave seal image.  Returns *None* if the CRC fails."""
    arr = np.array(seal.convert("RGB"), dtype=np.float32)
    if arr.shape[0] != SEAL_DIAMETER or arr.shape[1] != SEAL_DIAMETER:
        return None
    return _decode_array(arr)


def decode_from_bgr(bgr: np.ndarray) -> "FrameSignature | None":
    """Decode directly from a BGR uint8 numpy array (a full video frame).

    Uses the C extension when available, falls back to the vectorised
    numpy path otherwise.
    """
    h, w = bgr.shape[:2]
    if _HAS_C_EXT:
        raw = _c_ext.decode_bgr(bgr, h, w)
        if raw is None:
            return None
        try:
            return FrameSignature.from_bytes(raw)
        except Exception:
            return None

    x0 = w - SEAL_MARGIN - SEAL_DIAMETER
    y0 = h - SEAL_MARGIN - SEAL_DIAMETER
    if x0 < 0 or y0 < 0:
        return None
    crop = bgr[y0:y0 + SEAL_DIAMETER, x0:x0 + SEAL_DIAMETER, ::-1].astype(np.float32)
    return _decode_array(crop)


def decode_from_frame(frame: Image.Image) -> "FrameSignature | None":
    """Extract and decode the chromawave seal from a full PIL frame."""
    if _HAS_C_EXT:
        # Convert RGB PIL → BGR numpy and reuse the fast C path.
        bgr = np.ascontiguousarray(np.array(frame.convert("RGB"))[:, :, ::-1])
        return decode_from_bgr(bgr)
    return decode(extract_strip(frame))


# ---------------------------------------------------------------------------
# Full-frame helpers
# ---------------------------------------------------------------------------


def seal_bbox(frame_w: int, frame_h: int) -> tuple[int, int, int, int]:
    """Return (x0, y0, x1, y1) of the seal's bounding box for a frame of this size."""
    x0 = frame_w - SEAL_MARGIN - SEAL_DIAMETER
    y0 = frame_h - SEAL_MARGIN - SEAL_DIAMETER
    return x0, y0, frame_w, frame_h


def overlay_on_frame(
    frame: Image.Image,
    frame_sig: FrameSignature,
) -> Image.Image:
    """Return a copy of *frame* with the chromawave seal in the bottom-right corner."""
    if frame.width < SEAL_DIAMETER + SEAL_MARGIN or frame.height < SEAL_DIAMETER + SEAL_MARGIN:
        raise ValueError(
            f"frame {frame.width}x{frame.height} too small for chromawave seal "
            f"({SEAL_DIAMETER}px + {SEAL_MARGIN}px margin)"
        )
    seal      = encode(frame_sig)
    seal_arr  = np.array(seal)
    seal_rgb  = seal_arr[:, :, :3]
    seal_opaque = seal_arr[:, :, 3] > 0

    out_arr = np.array(frame.convert("RGB"))
    x0, y0, _x1, _y1 = seal_bbox(frame.width, frame.height)
    region  = out_arr[y0:y0 + SEAL_DIAMETER, x0:x0 + SEAL_DIAMETER]
    # The seal's alpha is strictly binary (no partial transparency at the
    # circular edge), so a masked assignment does the same job as PIL's
    # generic per-pixel alpha blend for a fraction of the cost.
    region[seal_opaque] = seal_rgb[seal_opaque]

    return Image.fromarray(out_arr, mode="RGB")


def extract_strip(frame: Image.Image) -> Image.Image:
    """Crop the seal's SEAL_DIAMETER x SEAL_DIAMETER bounding box from the bottom-right corner."""
    x0, y0, _x1, _y1 = seal_bbox(frame.width, frame.height)
    return frame.crop((x0, y0, x0 + SEAL_DIAMETER, y0 + SEAL_DIAMETER))
