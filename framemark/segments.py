"""
framemark.segments — group signatures + per-frame perceptual hashes.

The per-frame schemes (QR, chromawave, pixelcode) put a full 64-byte Ed25519
signature *inside every frame*.  That is what makes the in-frame marker big
or fragile.  This module separates the two concerns:

* **What is signed** — one Ed25519 signature per *segment* (default 30
  frames = 1 s at 30 fps) over the creator/video ids, the segment's position,
  the pHash of every frame in it (256-bit in format v2, 64-bit in v1), and
  the previous segment's chain
  hash.  A :class:`SegmentSeal` at the end signs the total frame count and
  the final chain hash, so trimming the end is still detectable.
* **What is in the frame** — at most a 64-bit :class:`~framemark.frametag.FrameTag`
  (``dctmark`` invisible, ``edgestrip`` thin visible strip) saying *which*
  manifest entry this frame claims to be — or nothing at all
  (``PHashSync`` finds the entry from the frame's own pHash).

A frame is *verified* when its pHash matches (Hamming <= threshold) the
signed pHash of the manifest entry it is aligned to, and its index follows
the previous frame's.  The manifest travels as a sidecar
(``<video>.segments.json``), in the MP4's metadata
(:func:`embed_in_mp4` / :func:`extract_from_mp4`), or from the creator's
well-known URL; see docs/verification-markers.md for the trade-offs —
notably that platform re-encodes strip container metadata, so the
in-file copy alone does not survive the same pipelines the in-frame tag does.

Signing cost drops ~30x (one signature per segment instead of per frame) and
the manifest is ~35 bytes/frame (v2) instead of ~250.

Why a 256-bit pHash (format v2): scripts/bench_hashes.py on the Apollo sample
found the 64-bit pHash put 84 % of frames within its match threshold of some
frame >2 s away (it can't tell frames of low-detail footage apart).  A 256-bit
pHash (``imagehash.phash(hash_size=16)``) drifts at most 8 bits under any
tested re-encode; at threshold 12 its collision rate is ~19 %.  It also beat
Meta's PDQ (more drift under downscaling, 7x slower).  v1 manifests (64-bit,
threshold 10) still load and verify.

Format v3 (docs/verification-markers.md "Tile hashes", roadmap P8b(b)) also signs a 4x4
grid of 64-bit tile pHashes per frame, so a frame with captions or app UI drawn over its edges can
be reported as ``PARTIAL`` ("matches except where something is drawn over it", amber) instead of
failing outright; an edit in the middle still fails.

Format v4 (roadmap #24, ``scripts/bench_crops.py``) also signs, per frame, the pHash and tile
hashes of a narrow window: the middle ``CROP_INNER`` of the center 9:16 crop, full height. A
landscape video re-posted as a vertical or square crop fails every frame against the full-frame
hashes; a verifier slides that window across a frame *narrower than the signed one* and reports
the frame ``CROPPED`` ("a crop of the signed video", amber) when it matches. Any full-height crop
containing the window qualifies: 9:16 up to about 4.7 % of the width off center, 1:1 much more.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import imagehash
import numpy as np
from PIL import Image

from .exceptions import InvalidSignatureError
from .bars import BarCropper
from .frametag import FrameTag, video_tag
from .keys import CreatorKey, CreatorPublicKey

FORMAT_V1 = "framemark-segments/1"     # 64-bit pHash
FORMAT = "framemark-segments/2"        # 256-bit pHash
FORMAT_V3 = "framemark-segments/3"     # 256-bit pHash + per-frame tile hashes (current default)
FORMAT_V4 = "framemark-segments/4"     # v3 + per-frame hashes of a center crop window (opt-in)
FORMAT_V5 = "framemark-segments/5"     # v3 or v4 + per-frame audio hashes (framemark.audio)
SEGMENT_FORMATS = (FORMAT_V5, FORMAT_V4, FORMAT_V3, FORMAT, FORMAT_V1)   # every format from_dict reads
HASH_BITS = 256
SEGMENT_FRAMES = 30
GENESIS = bytes(16)
# Match thresholds per hash size: max re-encode drift measured by
# scripts/bench_hashes.py was 4/64 and 8/256 bits; v2 uses 1.5x margin.
THRESHOLDS = {64: 10, 256: 12}
PHASH_THRESHOLD = THRESHOLDS[HASH_BITS]
MP4_METADATA_KEY = "framemark_segments"
# Domain tag of the anchor pre-image (``SegmentManifest.anchor_bytes``).  A VideoSeal's
# pre-image starts with its version byte 0x02, so the two can never hash the same input.
ANCHOR_DOMAIN = b"framemark-segment-manifest-anchor/1\x00"


def compute_phash(rgb: np.ndarray, bits: int = HASH_BITS) -> int:
    """DCT pHash of an RGB uint8 frame as an int: 256-bit (v2) or 64-bit (v1,
    same algorithm as frame._compute_phash)."""
    side = {64: 8, 256: 16}[bits]
    return int(str(imagehash.phash(Image.fromarray(rgb), hash_size=side)), 16)


# -- low-confidence bits (docs/verification-markers.md "Low-confidence bits") -----------------
# A pHash bit says whether one DCT coefficient is above or below the median of its block. Where
# the picture is nearly blank (glare, a dark sky, a bright dot on black) many coefficients sit
# close to the median, and any re-encode flips their bits: honest copies of the Artemis I launch
# drifted 10-22 bits on such frames and failed.  The verifier therefore doesn't count a bit whose
# coefficient, in the frame being checked, is within a margin of the median: at most a cap of
# bits per hash, nearest the median first.  The signed hashes and the manifest format are
# unchanged.  Any small change flips those bits first, an edit as much as a re-encode, so a tile
# skips bits only when at least min_low of its coefficients are within the margin (it is
# near-blank to the hash): a textured tile, where a face swap shows, counts every bit as before.
# Margins are in each hash's own DCT units (scipy's unnormalized DCT-II of the 64x64 gray frame
# for the full pHash; _dct_matrix of a 32x32 tile for tiles).  Hash sizes not listed (v1's
# 64-bit pHash, 16-bit tiles) count every bit.  Numbers: scripts/bench_soft_bits.py,
# docs/verification-markers.md.
PHASH_SOFT = {256: (400.0, 96, 0)}  # full pHash bits -> (margin, cap, min_low)
TILE_SOFT = {64: (60.0, 32, 24)}    # tile hash bits -> (margin, cap, min_low)


def confident_mask(coefs: np.ndarray, soft: tuple[float, int, int] | None) -> int:
    """The bits of a hash made from *coefs* (one row: a block's low-frequency coefficients, in
    hash bit order) that the verifier counts: all but up to *cap* whose coefficient is within
    *margin* of the median, smallest gap first, then lowest index; all of them if fewer than
    *min_low* are.  *soft*: (margin, cap, min_low) from PHASH_SOFT or TILE_SOFT; None counts
    every bit."""
    n = coefs.size
    full = (1 << n) - 1
    if soft is None:
        return full
    margin, cap, min_low = soft
    gap = np.abs(coefs - np.median(coefs))
    low = np.nonzero(gap < margin)[0]
    if len(low) < min_low:
        return full
    if len(low) > cap:
        low = low[np.argsort(gap[low], kind="stable")[:cap]]
    for i in low:
        full &= ~(1 << (n - 1 - int(i)))
    return full


def _bits_of(on: np.ndarray) -> int:
    v = 0
    for b in on:
        v = (v << 1) | int(b)
    return v


def phash_and_mask(rgb: np.ndarray, bits: int = HASH_BITS) -> tuple[int, int]:
    """:func:`compute_phash` and its :func:`confident_mask`, from one resize and DCT (the same
    steps as imagehash.phash; tests check the hash is identical)."""
    if bits not in PHASH_SOFT:
        return compute_phash(rgb, bits), (1 << bits) - 1
    from scipy.fftpack import dct
    side = {64: 8, 256: 16}[bits]
    px = np.asarray(Image.fromarray(rgb).convert("L").resize((side * 4, side * 4), Image.Resampling.LANCZOS))
    low = dct(dct(px, axis=0), axis=1)[:side, :side].reshape(-1)
    return _bits_of(low > np.median(low)), confident_mask(low, PHASH_SOFT[bits])


def masked_hamming(a: int, b: int, mask: int) -> int:
    """Bits that differ between *a* and *b*, counting only those set in *mask*."""
    return ((a ^ b) & mask).bit_count()


# -- tile hashes (format v3, docs/verification-markers.md "Tile hashes") ----------------------
# A grid of small pHashes, one per tile, so a frame with app UI drawn over its edges (captions,
# a button column) can still be shown to match everywhere else.  Grid, tile size, threshold and
# the acceptance rule come from scripts/bench_tile_hashes.py.
TILE_GRID = 4
TILE_BITS = 64
TILE_THRESHOLDS = {64: 11, 16: 5}
TILE_MIN_SHARE = 0.5           # at least half the tiles must match
_TILE_PX = {64: 32, 16: 16}
# v3: a frame whose full pHash passes must also match its interior tiles (the ones off the outer
# ring: the center 2x2 of a 4x4 grid), each within the tile threshold.  The 256-bit full pHash
# lets ~92 % of face-sized (20 % x 20 %) central swaps through; this catches them for ~2-3 ms per
# frame.  Rule and numbers: scripts/bench_interior_tiles.py, docs/verification-markers.md.
# Its own threshold, looser than TILE_THRESHOLDS: it decides failure, not amber, so an honest
# re-encode must clear it (honest drift <= 14 even at CRF 35, face-sized swaps >= 16: docs/verification-markers.md).
INTERIOR_THRESHOLDS = {64: 15, 16: 5}
INTERIOR_MAX_MISSES = 0
# A tile that is flat (one color, grey std below this) in the frame being verified is skipped:
# its DCT has no structure, so its pHash bits are float rounding noise that differs between
# machines and encoders (a black area flipped 32 of 64 bits on CI's x86 libx264, 0 on macOS).
# Honest flat tiles measure 0.0; swapped tiles in the benchmark >= 3.4.  Hiding an edit this way
# means painting a whole tile (a 25 % x 25 % area) one flat color.
INTERIOR_FLAT_STD = 2.0
# Below this many rows (after bar cropping) tiles are too small to hash stably across encoders:
# on x86 libx264 honest copies drifted 16-20 bits at 180 rows and below, as far as a swap.  Such
# frames get the full-pHash result only, as v1/v2 do (docs/verification-markers.md).
INTERIOR_MIN_HEIGHT = 240    # tile resized to this square before the DCT (imagehash's 4x)
# In a near-static shot pHash can't tell frame N from N+1, so alignment may sit a frame or two off
# and the interior check then compares the wrong signed frame. When it fails, signed frames up to
# this far away whose pHash also matches are tried (tests/test_interior_resync.py). Kept small:
# a wider reach would let frames be reordered inside a still shot (a talking head) unnoticed.
RESYNC_FRAMES = 2

# -- crop windows (format v4, roadmap #24) ------------------------------------------------------
# The signed window: full height, CROP_INNER of the width of a CROP_ASPECT crop, centered. Its
# width is CROP_INNER * 9/16 of the frame height (0.39 h); scripts/bench_crops.py measured it
# surviving 9:16 crops up to 3 % of a 16:9 frame's width off center (fails from 5 %), and 0 false
# matches against unrelated footage.
CROP_ASPECT = (9, 16)
CROP_INNER_PERMILLE = 700
# Crops are signed only when the frame is wide enough that a 9:16 crop is a real re-cut: the
# 9:16 crop is at most this share of the width (a 4:5 frame qualifies, a 9:16 one doesn't).
CROP_MAX_SHARE = 0.8
# Crops are signed only from frames at least this tall: the window is 0.39 x the height, and its
# 4x4 tiles need ~70 px of width to hash stably (at 360 rows honest re-encodes drifted interior
# tiles 16-22 bits, as far as a face swap; at 720 they pass, scripts/bench_crops.py).
CROP_MIN_HEIGHT = 720
# The verifier searches on a *crop strip*: the received frame in grey, resized once to
# CROP_STRIP_ROWS rows and to the width it would have at CROP_WORK_HEIGHT rows (405 px for a
# 9:16 frame).  Windows are cut from the strip one pixel apart (123 positions across a 9:16
# crop, ~7 once the position is locked) and hashed like any picture (pHash resizes to 64 rows,
# tiles to 128), so a strip is all a verifier needs: the browser extension keeps one per frame
# instead of pixels.
CROP_WORK_HEIGHT = 720
CROP_STRIP_ROWS = 128
# A received frame takes the crop path only if it is narrower than the signed one by this factor.
# A same-shape copy whose sides were changed must fail, not pass as a crop.
CROP_NARROWER = 0.97
# Once a window position is found, later frames try it (and this many px either side) first.
CROP_LOCK_PX = 3
# The window's interior tiles (64-bit): the worst one may drift up to CROP_INTERIOR_WORST bits, the
# others CROP_INTERIOR_REST.  Window tiles are narrow (70 x 180 px at 720 rows) and drift more
# than full-frame ones: on Apollo, honest 9:16 crops at CRF 26-32 reached 22 on the worst tile and
# 18 on the next; face-sized swaps put two tiles at 28+ and got through on 0-4 % of frames (a
# swap lasts many frames, and one bad frame fails the video).  Numbers: docs/bench/crops.md.
CROP_INTERIOR_WORST = 24
CROP_INTERIOR_REST = 18


def _dct_matrix(n: int) -> np.ndarray:
    k = np.arange(n)[:, None]
    return np.cos(np.pi * (2 * np.arange(n)[None, :] + 1) * k / (2 * n))


def _tile_blocks(rgb: np.ndarray, grid: int, bits: int) -> np.ndarray:
    """Grey tiles, shape (grid*grid, px, px): the frame resized once to grid*px square."""
    px = _TILE_PX[bits]
    grey = Image.fromarray(np.ascontiguousarray(rgb)).convert("L").resize(
        (grid * px, grid * px), Image.Resampling.LANCZOS)
    a = np.asarray(grey, dtype=np.float64).reshape(grid, px, grid, px).transpose(0, 2, 1, 3)
    return a.reshape(grid * grid, px, px)


def _block_coefs(blocks: np.ndarray, bits: int) -> np.ndarray:
    """Each block's low-frequency DCT coefficients, one row per block, in hash bit order."""
    px, side = blocks.shape[1], {64: 8, 16: 4}[bits]
    c = _dct_matrix(px)
    return (c @ blocks @ c.T)[:, :side, :side].reshape(len(blocks), side * side)


def _hash_blocks(blocks: np.ndarray, bits: int, d: np.ndarray | None = None) -> list[int]:
    side = {64: 8, 16: 4}[bits]
    d = _block_coefs(blocks, bits) if d is None else d
    on = d > np.median(d, axis=1, keepdims=True)
    weights = 1 << np.arange(side * side - 1, -1, -1, dtype=object)
    return [int(np.dot(row.astype(object), weights)) for row in on]


def compute_tile_hashes(rgb: np.ndarray, grid: int = TILE_GRID, bits: int = TILE_BITS) -> list[int]:
    """One pHash per tile of a *grid* x *grid* split, row-major from the top left.

    Same algorithm as imagehash.phash (grey, resize, 2-D DCT-II, low-frequency block vs. its
    median), batched: the frame is resized once to grid*px square and every tile's DCT is one
    matrix product, so 16 tiles cost about one full-frame pHash.
    """
    return _hash_blocks(_tile_blocks(rgb, grid, bits), bits)


def tile_hashes_and_contrast(rgb: np.ndarray, grid: int = TILE_GRID,
                             bits: int = TILE_BITS) -> tuple[list[int], list[float]]:
    """:func:`compute_tile_hashes` plus each tile's grey standard deviation (0-255 scale), from
    the same resize, for :data:`INTERIOR_FLAT_STD`."""
    b = _tile_blocks(rgb, grid, bits)
    return _hash_blocks(b, bits), b.reshape(len(b), -1).std(axis=1).tolist()


def tile_hashes_contrast_masks(rgb: np.ndarray, grid: int = TILE_GRID, bits: int = TILE_BITS
                               ) -> tuple[list[int], list[float], list[int]]:
    """:func:`tile_hashes_and_contrast` plus each tile's :func:`confident_mask`."""
    b = _tile_blocks(rgb, grid, bits)
    d = _block_coefs(b, bits)
    return (_hash_blocks(b, bits, d), b.reshape(len(b), -1).std(axis=1).tolist(),
            [confident_mask(row, TILE_SOFT.get(bits)) for row in d])


@dataclass
class TileVerdict:
    """Outcome of :func:`tile_verdict`: ``partial`` is True when the tiles that match are
    enough, and the ones that don't are all on at most two edges of the picture."""
    partial: bool
    share: float
    reason: str


def interior_tiles(grid: int) -> list[int]:
    """Row-major indices of the tiles not on the outer ring of a *grid* x *grid* split."""
    return [r * grid + c for r in range(1, grid - 1) for c in range(1, grid - 1)]


def tile_verdict(matches: list[bool], grid: int = TILE_GRID) -> TileVerdict:
    """Decide whether per-tile matches describe "the signed frame with something drawn over
    its edges".

    The rule (docs/verification-markers.md "Tile hashes"): every *interior* tile (not on the
    outer ring) matches; at least ``TILE_MIN_SHARE`` of all tiles match; and every tile that
    does not match lies on one of at most two sides of the frame (a caption bar plus a button
    column, say).  A changed region in the middle (a face swap) breaks an interior tile and
    fails.  This never makes a frame valid: callers report it amber, never green.
    """
    n = grid * grid
    share = sum(matches) / n
    bad = [(i // grid, i % grid) for i, m in enumerate(matches) if not m]
    if not bad:
        return TileVerdict(True, share, "all tiles match")
    if any(0 < r < grid - 1 and 0 < c < grid - 1 for r, c in bad):
        return TileVerdict(False, share, "the middle of the picture differs")
    if share < TILE_MIN_SHARE:
        return TileVerdict(False, share, "too few tiles match")
    sides = {"top": lambda r, c: r == 0, "bottom": lambda r, c: r == grid - 1,
             "left": lambda r, c: c == 0, "right": lambda r, c: c == grid - 1}
    names = list(sides)
    for i in range(4):
        for j in range(i, 4):
            pick = (sides[names[i]], sides[names[j]])
            if all(pick[0](r, c) or pick[1](r, c) for r, c in bad):
                return TileVerdict(True, share, "differs only along the edges")
    return TileVerdict(False, share, "differences on more than two sides")


def crop_window_width(height: int) -> int:
    """Width in pixels of the signed crop window for a frame *height* rows tall."""
    aw, ah = CROP_ASPECT
    return max(2, int(round(height * aw / ah * CROP_INNER_PERMILLE / 1000)))


def signs_crops(width: int, height: int) -> bool:
    """True when a *width* x *height* frame is wide enough to be re-cut to 9:16 (CROP_MAX_SHARE)
    and tall enough for stable window tiles (CROP_MIN_HEIGHT)."""
    aw, ah = CROP_ASPECT
    return height >= CROP_MIN_HEIGHT and height * aw / ah <= CROP_MAX_SHARE * width


def crop_window(rgb: np.ndarray) -> np.ndarray:
    """The signed window of a frame: centered, full height, ``crop_window_width(h)`` wide."""
    h, w = rgb.shape[:2]
    iw = min(w, crop_window_width(h))
    x = (w - iw) // 2
    return np.ascontiguousarray(rgb[:, x:x + iw])


def crop_strip(rgb: np.ndarray) -> np.ndarray:
    """The crop strip of a received frame (CROP_STRIP_ROWS x width-at-720-rows, grey uint8):
    what :meth:`SegmentStreamVerifier.check_crop_strip` searches.  PIL's convert("L") and
    LANCZOS resize, which the extension reproduces exactly."""
    h, w = rgb.shape[:2]
    width = max(1, int(round(w * CROP_WORK_HEIGHT / h)))
    grey = Image.fromarray(np.ascontiguousarray(rgb)).convert("L")
    return np.asarray(grey.resize((width, CROP_STRIP_ROWS), Image.Resampling.LANCZOS))


def compute_crop_hashes(rgb: np.ndarray) -> tuple[int, list[int]]:
    """(256-bit pHash, 4x4 tile hashes) of :func:`crop_window`: what format v4 signs per frame."""
    win = crop_window(rgb)
    return compute_phash(win), compute_tile_hashes(win)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _chain(sig: bytes) -> bytes:
    return hashlib.sha256(sig).digest()[:16]


def _segment_payload(creator_id: str, video_id: str, index: int, first_frame: int,
                     phashes: list[int], prev_hash: bytes, hash_bits: int = HASH_BITS,
                     tiles: list[list[int]] | None = None, tile_grid: int = 0,
                     tile_bits: int = 0, crops: "CropHashes | None" = None) -> bytes:
    # v1 and v2 payloads are unchanged; each version has its own domain tag so a signature
    # can never be replayed as another version's.  v3 appends the grid shape and every
    # frame's tile hashes, so they are signed with the rest.  v4 appends the crop geometry
    # (window aspect, inner share, signed frame size) and every frame's crop pHash and tiles.
    if crops is not None:
        tb = tile_bits // 8
        return (
            b"FMSEG4\x00" + creator_id.encode() + b"\x00" + video_id.encode() + b"\x00"
            + struct.pack(">IIH", index, first_frame, len(phashes))
            + b"".join(p.to_bytes(hash_bits // 8, "big") for p in phashes)
            + struct.pack(">BB", tile_grid, tile_bits)
            + b"".join(t.to_bytes(tb, "big") for frame in tiles for t in frame)    # type: ignore[union-attr]
            + struct.pack(">BBHII", crops.aspect[0], crops.aspect[1], crops.inner_permille,
                          crops.source_width, crops.source_height)
            + b"".join(p.to_bytes(hash_bits // 8, "big") for p in crops.phashes)
            + b"".join(t.to_bytes(tb, "big") for frame in crops.tiles for t in frame)
            + prev_hash
        )
    if tiles is not None:
        tb = tile_bits // 8
        return (
            b"FMSEG3\x00" + creator_id.encode() + b"\x00" + video_id.encode() + b"\x00"
            + struct.pack(">IIH", index, first_frame, len(phashes))
            + b"".join(p.to_bytes(hash_bits // 8, "big") for p in phashes)
            + struct.pack(">BB", tile_grid, tile_bits)
            + b"".join(t.to_bytes(tb, "big") for frame in tiles for t in frame)
            + prev_hash
        )
    tag = b"FMSEG1\x00" if hash_bits == 64 else b"FMSEG2\x00"
    nbytes = hash_bits // 8
    return (
        tag + creator_id.encode() + b"\x00" + video_id.encode() + b"\x00"
        + struct.pack(">IIH", index, first_frame, len(phashes))
        + b"".join(p.to_bytes(nbytes, "big") for p in phashes)
        + prev_hash
    )


def _audio_part(audio_version: int, audio_present: bool, values: list[int] | None) -> bytes:
    """v5: the audio hash version, whether the video was signed with sound, and every frame's
    ``quiet << 32 | bits`` (framemark.audio) as 5 bytes."""
    head = struct.pack(">BB", audio_version, 1 if audio_present else 0)
    return head + (b"".join(v.to_bytes(5, "big") for v in values) if audio_present and values else b"")


def _seal_payload(creator_id: str, video_id: str, total_frames: int, n_segments: int,
                  final_chain_hash: bytes, hash_bits: int = HASH_BITS, tiled: bool = False,
                  cropped: bool = False, audio: tuple[int, bool] | None = None) -> bytes:
    if audio is not None:
        # v5: the picture's shape (crops or not) and the sound's, signed in the seal too, so a
        # manifest can't be relabeled as signed without sound.
        return (b"FMSEAL5\x00" + creator_id.encode() + b"\x00" + video_id.encode() + b"\x00"
                + struct.pack(">II", total_frames, n_segments) + final_chain_hash
                + struct.pack(">BBB", 1 if cropped else 0, audio[0], 1 if audio[1] else 0))
    tag = (b"FMSEAL4\x00" if cropped else b"FMSEAL3\x00" if tiled
           else b"FMSEAL1\x00" if hash_bits == 64 else b"FMSEAL2\x00")
    return (
        tag + creator_id.encode() + b"\x00" + video_id.encode() + b"\x00"
        + struct.pack(">II", total_frames, n_segments) + final_chain_hash
    )


@dataclass
class CropHashes:
    """One segment's v4 crop data, as signed: the window geometry and per-frame hashes."""
    aspect: tuple[int, int]
    inner_permille: int
    source_width: int
    source_height: int
    phashes: list[int]
    tiles: list[list[int]]


@dataclass
class Segment:
    index: int
    first_frame: int
    phashes: list[int]
    prev_hash: bytes
    signature: bytes
    tiles: list[list[int]] | None = None     # v3: per frame, grid*grid tile hashes
    crop_phashes: list[int] | None = None    # v4: per frame, the crop window's pHash
    crop_tiles: list[list[int]] | None = None  # v4: per frame, the crop window's tile hashes
    audio: list[int] | None = None           # v5, signed with sound: per frame, quiet << 32 | bits

    def chain_hash(self) -> bytes:
        return _chain(self.signature)

    def to_dict(self, hash_bits: int = HASH_BITS, tile_bits: int = 0) -> dict:
        width = hash_bits // 4
        d = {
            "index": self.index,
            "first_frame": self.first_frame,
            "phashes": [f"{p:0{width}x}" for p in self.phashes],
            "prev_hash": self.prev_hash.hex(),
            "signature": self.signature.hex(),
        }
        if self.tiles is not None:
            tw = tile_bits // 4      # one hex string per frame: its tiles concatenated
            d["tiles"] = ["".join(f"{t:0{tw}x}" for t in frame) for frame in self.tiles]
        if self.crop_phashes is not None:
            tw = tile_bits // 4
            d["crop_phashes"] = [f"{p:0{width}x}" for p in self.crop_phashes]
            d["crop_tiles"] = ["".join(f"{t:0{tw}x}" for t in frame) for frame in self.crop_tiles or []]
        if self.audio is not None:
            d["audio"] = [f"{v:09x}" for v in self.audio]
        return d

    @staticmethod
    def _tile_rows(rows: list[str], tile_grid: int, tile_bits: int) -> list[list[int]]:
        tw, n = tile_bits // 4, tile_grid * tile_grid
        out = []
        for row in rows:
            if len(row) != tw * n:
                raise ValueError("tile hashes have the wrong length")
            out.append([int(row[k * tw:(k + 1) * tw], 16) for k in range(n)])
        return out

    @classmethod
    def from_dict(cls, d: dict, tile_grid: int = 0, tile_bits: int = 0, crops: bool = False,
                  audio: bool = False) -> "Segment":
        tiles = cls._tile_rows(d["tiles"], tile_grid, tile_bits) if tile_grid else None
        crop_ph = crop_tl = None
        if crops:
            crop_ph = [int(p, 16) for p in d["crop_phashes"]]
            crop_tl = cls._tile_rows(d["crop_tiles"], tile_grid, tile_bits)
        values = None
        if audio:
            values = [int(v, 16) for v in d["audio"]]
            if any(v >> 33 for v in values):
                raise ValueError("audio hashes wider than 33 bits")
        return cls(d["index"], d["first_frame"], [int(p, 16) for p in d["phashes"]],
                   bytes.fromhex(d["prev_hash"]), bytes.fromhex(d["signature"]), tiles, crop_ph, crop_tl,
                   values)


@dataclass
class SegmentSeal:
    total_frames: int
    n_segments: int
    final_chain_hash: bytes
    signature: bytes


@dataclass
class ManifestCheck:
    valid: bool
    errors: list[str] = field(default_factory=list)


@dataclass
class SegmentManifest:
    creator_id: str
    video_id: str
    public_key_b64: str
    fps: float
    segment_frames: int
    segments: list[Segment]
    seal: SegmentSeal
    hash_bits: int = HASH_BITS
    tile_grid: int = 0           # v3 only: tiles per side (0 = no tile hashes, v1/v2)
    tile_bits: int = 0
    # v4 only: the signed frame size (0 = no crop hashes) and the crop window's geometry.
    source_width: int = 0
    source_height: int = 0
    crop_aspect: tuple[int, int] = CROP_ASPECT
    crop_inner_permille: int = CROP_INNER_PERMILLE
    # A signed "derived from" record (``framemark.derived``, ``framemark-derived/1``) as JSON, or
    # None.  Outside everything this manifest signs: it is signed on its own, with this
    # manifest's key, and bound to its seal hash.  Readers that don't know it ignore it.
    derived: dict | None = None
    # v5 only: the audio hash version (framemark.audio.VERSION) and whether the video was signed
    # with sound.  None: a manifest from before audio was signed (v1-v4).
    audio_version: int = 0
    audio_present: bool | None = None

    @property
    def format(self) -> str:
        if self.audio_present is not None:
            return FORMAT_V5
        if self.source_width:
            return FORMAT_V4
        if self.tile_grid:
            return FORMAT_V3
        return FORMAT_V1 if self.hash_bits == 64 else FORMAT

    @property
    def has_tiles(self) -> bool:
        return self.tile_grid > 0

    @property
    def has_crops(self) -> bool:
        return self.source_width > 0

    @property
    def signs_audio(self) -> bool:
        """A v5 manifest: its sound was signed, as hashes or as "no sound"."""
        return self.audio_present is not None

    def all_audio(self) -> list[int]:
        """Every frame's audio value (v5, signed with sound), or []."""
        return [v for s in self.segments for v in (s.audio or [])] if self.audio_present else []

    @property
    def tile_threshold(self) -> int:
        return TILE_THRESHOLDS[self.tile_bits]

    def _crops(self, seg: Segment) -> CropHashes | None:
        if not self.source_width:
            return None
        return CropHashes(self.crop_aspect, self.crop_inner_permille, self.source_width,
                          self.source_height, seg.crop_phashes or [], seg.crop_tiles or [])

    def _payload(self, seg: Segment) -> bytes:
        body = _segment_payload(self.creator_id, self.video_id, seg.index, seg.first_frame,
                                seg.phashes, seg.prev_hash, self.hash_bits,
                                seg.tiles if self.tile_grid else None, self.tile_grid, self.tile_bits,
                                self._crops(seg))
        if self.audio_present is None:
            return body
        # v5: v3's or v4's fields (without their tag and chain link), which one in a flag byte,
        # then the audio, then the chain link, under the v5 domain tag.
        return (b"FMSEG5\x00" + bytes([1 if self.source_width else 0]) + body[7:-16]
                + _audio_part(self.audio_version, self.audio_present, seg.audio) + seg.prev_hash)

    def _seal_bytes(self) -> bytes:
        s = self.seal
        return _seal_payload(self.creator_id, self.video_id, s.total_frames, s.n_segments,
                             s.final_chain_hash, self.hash_bits, bool(self.tile_grid),
                             bool(self.source_width),
                             None if self.audio_present is None else (self.audio_version, self.audio_present))

    @property
    def threshold(self) -> int:
        return THRESHOLDS[self.hash_bits]

    # -- construction -------------------------------------------------------

    @classmethod
    def build(cls, key: CreatorKey, creator_id: str, video_id: str, phashes: list[int],
              fps: float = 30.0, segment_frames: int = SEGMENT_FRAMES,
              hash_bits: int = HASH_BITS, tile_hashes: list[list[int]] | None = None,
              tile_grid: int = TILE_GRID, tile_bits: int = TILE_BITS,
              crop_hashes: list[tuple[int, list[int]]] | None = None,
              source_size: tuple[int, int] | None = None,
              audio: list[int] | None | bool = False) -> "SegmentManifest":
        """*phashes* must come from ``compute_phash(frame, hash_bits)``.  With *tile_hashes*
        (``compute_tile_hashes(frame, tile_grid, tile_bits)`` per frame) it is a v3 manifest.
        With *crop_hashes* too (:func:`compute_crop_hashes` per frame) and *source_size* (the
        signed frame's width and height, which :func:`signs_crops` must accept) it is v4.
        With *audio* it is v5: a list is every frame's :func:`framemark.audio.frame_values`
        (signed with sound), None means signed with no sound, False (the default) leaves the
        sound unsigned (v3/v4)."""
        if hash_bits not in THRESHOLDS:
            raise ValueError(f"hash_bits must be one of {sorted(THRESHOLDS)}")
        if any(p >> hash_bits for p in phashes):
            raise ValueError(f"pHash wider than {hash_bits} bits")
        if not phashes:
            raise ValueError("cannot build a manifest for zero frames")
        if tile_hashes is not None:
            if hash_bits != HASH_BITS or tile_bits not in TILE_THRESHOLDS or not 2 <= tile_grid <= 8:
                raise ValueError("tile hashes need 256-bit pHashes and a supported grid")
            if len(tile_hashes) != len(phashes) or any(
                    len(f) != tile_grid * tile_grid or any(t >> tile_bits for t in f) for f in tile_hashes):
                raise ValueError("need one full set of tile hashes per frame")
        else:
            tile_grid = tile_bits = 0
        sw = sh = 0
        if crop_hashes is not None:
            if tile_hashes is None or source_size is None:
                raise ValueError("crop hashes need tile hashes and the source frame size")
            sw, sh = source_size
            if not signs_crops(sw, sh):
                raise ValueError(f"crop hashes need a landscape or square frame at least "
                                 f"{CROP_MIN_HEIGHT} px tall, not {sw}x{sh}")
            if len(crop_hashes) != len(phashes) or any(
                    p >> HASH_BITS or len(t) != tile_grid * tile_grid or any(x >> tile_bits for x in t)
                    for p, t in crop_hashes):
                raise ValueError("need one crop pHash and one full set of crop tiles per frame")
        if audio is not False:
            if tile_hashes is None:
                raise ValueError("audio hashes need tile hashes (format 5 extends 3 and 4)")
            if audio is not None and (len(audio) != len(phashes) or any(v < 0 or v >> 33 for v in audio)):
                raise ValueError("need one 33-bit audio value per frame")
        m = cls(creator_id, video_id, key.public_key.to_base64(), fps, segment_frames, [],
                SegmentSeal(0, 0, b"", b""), hash_bits, tile_grid, tile_bits, sw, sh)
        if audio is not False:
            from .audio import VERSION as AUDIO_VERSION
            m.audio_version, m.audio_present = AUDIO_VERSION, audio is not None
        prev = GENESIS
        for idx, start in enumerate(range(0, len(phashes), segment_frames)):
            chunk = list(phashes[start:start + segment_frames])
            tiles = None if tile_hashes is None else [list(f) for f in tile_hashes[start:start + segment_frames]]
            seg = Segment(idx, start, chunk, prev, b"", tiles)
            if crop_hashes is not None:
                part = crop_hashes[start:start + segment_frames]
                seg.crop_phashes, seg.crop_tiles = [p for p, _ in part], [list(t) for _, t in part]
            if audio:
                seg.audio = list(audio[start:start + segment_frames])
            seg.signature = key.sign(m._payload(seg))
            m.segments.append(seg)
            prev = seg.chain_hash()
        m.seal = SegmentSeal(len(phashes), len(m.segments), prev, b"")
        m.seal.signature = key.sign(m._seal_bytes())
        return m

    # -- accessors ----------------------------------------------------------

    @property
    def total_frames(self) -> int:
        return self.seal.total_frames

    @property
    def video_tag(self) -> int:
        return video_tag(self.creator_id, self.video_id)

    def tag_for(self, frame_number: int) -> FrameTag:
        return FrameTag(self.video_tag, frame_number)

    def all_phashes(self) -> list[int]:
        return [p for s in self.segments for p in s.phashes]

    def all_tiles(self) -> list[list[int]]:
        """Every frame's tile hashes (v3), or [] for a manifest without them."""
        return [t for s in self.segments for t in (s.tiles or [])] if self.tile_grid else []

    def all_crop_phashes(self) -> list[int]:
        """Every frame's crop-window pHash (v4), or []."""
        return [p for s in self.segments for p in (s.crop_phashes or [])] if self.source_width else []

    def all_crop_tiles(self) -> list[list[int]]:
        """Every frame's crop-window tile hashes (v4), or []."""
        return [t for s in self.segments for t in (s.crop_tiles or [])] if self.source_width else []

    def anchor_bytes(self) -> bytes:
        """Canonical pre-image of this manifest's seal hash (``registry.seal_hash``).

        ``ANCHOR_DOMAIN``, the hash size, the public key, then every segment's signed payload and
        signature and the final seal's payload and signature, each length-prefixed.  It covers
        everything the signatures cover (ids, positions, every frame's pHash, the chain, the
        frame count) and the signatures themselves, but not unsigned metadata (``fps``,
        ``segment_frames``), so re-serializing the manifest doesn't change its hash.
        """
        def part(b: bytes) -> bytes:
            return struct.pack(">I", len(b)) + b
        try:
            key_raw = base64.b64decode(self.public_key_b64, validate=True)
        except ValueError:
            key_raw = self.public_key_b64.encode()
        out = [ANCHOR_DOMAIN, struct.pack(">HI", self.hash_bits, len(self.segments)), part(key_raw)]
        for seg in self.segments:
            out += [part(self._payload(seg)), part(seg.signature)]
        out += [part(self._seal_bytes()), part(self.seal.signature)]
        return b"".join(out)

    # -- verification -------------------------------------------------------

    def verify(self, public_key: CreatorPublicKey | None = None) -> ManifestCheck:
        """Check every segment signature, the segment chain, contiguity, and the seal."""
        key = public_key or CreatorPublicKey.from_base64(self.public_key_b64)
        errors: list[str] = []
        prev = GENESIS
        expected_first = 0
        for i, seg in enumerate(self.segments):
            if seg.index != i or seg.first_frame != expected_first:
                errors.append(f"segment {i}: out of order / gap")
            if seg.prev_hash != prev:
                errors.append(f"segment {i}: chain broken")
            if (self.tile_grid and (seg.tiles is None or len(seg.tiles) != len(seg.phashes))) or (
                    self.source_width and (seg.crop_phashes is None or seg.crop_tiles is None
                                           or len(seg.crop_phashes) != len(seg.phashes)
                                           or len(seg.crop_tiles) != len(seg.phashes))):
                errors.append(f"segment {i}: tile hashes missing")
                prev = seg.chain_hash()
                expected_first += len(seg.phashes)
                continue
            if (self.audio_present and (seg.audio is None or len(seg.audio) != len(seg.phashes))) or (
                    self.audio_present is False and seg.audio is not None):
                errors.append(f"segment {i}: audio hashes missing")
                prev = seg.chain_hash()
                expected_first += len(seg.phashes)
                continue
            try:
                key.verify(seg.signature, self._payload(seg))
            except InvalidSignatureError:
                errors.append(f"segment {i}: bad signature")
            prev = seg.chain_hash()
            expected_first += len(seg.phashes)
        s = self.seal
        if s.total_frames != expected_first or s.n_segments != len(self.segments) \
                or s.final_chain_hash != prev:
            errors.append("seal: frame count / chain mismatch (trimmed?)")
        try:
            key.verify(s.signature, self._seal_bytes())
        except InvalidSignatureError:
            errors.append("seal: bad signature")
        return ManifestCheck(not errors, errors)

    # -- serialization ------------------------------------------------------

    def to_dict(self) -> dict:
        d = {
            "format": self.format,
            "creator_id": self.creator_id,
            "video_id": self.video_id,
            "public_key_b64": self.public_key_b64,
            "fps": self.fps,
            "segment_frames": self.segment_frames,
            "segments": [s.to_dict(self.hash_bits, self.tile_bits) for s in self.segments],
            "seal": {
                "total_frames": self.seal.total_frames,
                "n_segments": self.seal.n_segments,
                "final_chain_hash": self.seal.final_chain_hash.hex(),
                "signature": self.seal.signature.hex(),
            },
        }
        if self.tile_grid:
            d["tile_grid"], d["tile_bits"] = self.tile_grid, self.tile_bits
        if self.source_width:
            d["crop"] = {"aspect": list(self.crop_aspect), "inner_permille": self.crop_inner_permille,
                         "source": [self.source_width, self.source_height]}
        if self.audio_present is not None:
            d["audio"] = {"version": self.audio_version, "present": self.audio_present}
        if self.derived is not None:
            d["derived"] = self.derived
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "SegmentManifest":
        fmt = d.get("format")
        if fmt not in SEGMENT_FORMATS:
            raise ValueError(f"not a {FORMAT_V5} (or {FORMAT_V4}, {FORMAT_V3}, {FORMAT}, {FORMAT_V1}) manifest")
        hash_bits = 64 if fmt == FORMAT_V1 else HASH_BITS
        grid = bits = 0
        if fmt in (FORMAT_V3, FORMAT_V4, FORMAT_V5):
            grid, bits = int(d["tile_grid"]), int(d["tile_bits"])
            if bits not in TILE_THRESHOLDS or not 2 <= grid <= 8:
                raise ValueError("unsupported tile grid")
        sw = sh = 0
        aspect, inner = CROP_ASPECT, CROP_INNER_PERMILLE
        if fmt == FORMAT_V4 or (fmt == FORMAT_V5 and "crop" in d):
            c = d["crop"]
            aspect, inner = (int(c["aspect"][0]), int(c["aspect"][1])), int(c["inner_permille"])
            sw, sh = int(c["source"][0]), int(c["source"][1])
            # Only the window this code searches for; the values are signed, so a manifest that
            # claims another window can't verify as this one anyway.
            if (aspect, inner) != (CROP_ASPECT, CROP_INNER_PERMILLE) or not signs_crops(sw, sh):
                raise ValueError("unsupported crop window")
        a_version, a_present = 0, None
        if fmt == FORMAT_V5:
            from .audio import VERSION as AUDIO_VERSION
            a = d["audio"]
            a_version, a_present = int(a["version"]), a["present"]
            if a_version != AUDIO_VERSION or not isinstance(a_present, bool):
                raise ValueError("unsupported audio hashes")
        s = d["seal"]
        m = cls(d["creator_id"], d["video_id"], d["public_key_b64"], d["fps"],
                   d["segment_frames"],
                   [Segment.from_dict(x, grid, bits, crops=bool(sw), audio=bool(a_present)) for x in d["segments"]],
                   SegmentSeal(s["total_frames"], s["n_segments"],
                               bytes.fromhex(s["final_chain_hash"]), bytes.fromhex(s["signature"])),
                   hash_bits, grid, bits, sw, sh, aspect, inner,
                   d["derived"] if isinstance(d.get("derived"), dict) else None)
        m.audio_version, m.audio_present = a_version, a_present
        return m

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict()))

    @classmethod
    def load(cls, path: str | Path) -> "SegmentManifest":
        return cls.from_dict(json.loads(Path(path).read_text()))

    def to_compact(self) -> str:
        """gzip+base64 form for container metadata (~45 bytes/frame for v2)."""
        raw = json.dumps(self.to_dict(), separators=(",", ":")).encode()
        return base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")

    @classmethod
    def from_compact(cls, text: str) -> "SegmentManifest":
        return cls.from_dict(json.loads(gzip.decompress(base64.b64decode(text))))


# ---------------------------------------------------------------------------
# Container metadata (MP4 udta) — survives remuxing, NOT platform re-encodes.
# ---------------------------------------------------------------------------

def embed_in_mp4(video: str | Path, manifest: SegmentManifest, output: str | Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(video), "-map", "0", "-c", "copy",
         "-movflags", "use_metadata_tags",
         "-metadata", f"{MP4_METADATA_KEY}={manifest.to_compact()}", str(output)],
        check=True,
    )


def extract_from_mp4(video: str | Path) -> SegmentManifest | None:
    if shutil.which("ffprobe") is None:
        return None
    r = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(video)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        return None
    tags = json.loads(r.stdout).get("format", {}).get("tags", {})
    blob = tags.get(MP4_METADATA_KEY)
    if not blob:
        return None
    try:
        return SegmentManifest.from_compact(blob)
    except Exception:
        return None


def find_manifest(video: str | Path) -> SegmentManifest | None:
    """Sidecar ``<video>.segments.json`` first, then MP4 metadata."""
    p = Path(video)
    for cand in (p.with_suffix(".segments.json"), Path(str(p) + ".segments.json")):
        if cand.exists():
            try:
                return SegmentManifest.load(cand)
            except Exception:
                pass
    return extract_from_mp4(p)


# ---------------------------------------------------------------------------
# Per-frame streaming verification
# ---------------------------------------------------------------------------

OK = "ok"
NO_MATCH = "no_match"                 # pHash matches no signed frame nearby
CONTENT_MISMATCH = "content_mismatch"  # tag says frame N, pixels don't match N
DISCONTINUITY = "discontinuity"        # valid frame, but not the one after the previous
FOREIGN_TAG = "foreign_tag"            # tag belongs to another video
# v3 only: full-frame pHash fails, but the tiles match except along the edges (captions, app UI
# drawn over the picture).  Amber, never green: it is not OK and never counts as valid.
PARTIAL = "partial"
# v4 only: the frame is narrower than the signed one (a vertical or square re-cut) and the signed
# crop window was found inside it.  Amber, never green: what was cut away was not checked.
CROPPED = "cropped"

# A tag passes its CRC by chance about once in 2**24 reads of noise (version byte + CRC-16), so
# one foreign read is not reported: a re-signed copy carries the other tag on every frame.
FOREIGN_MIN_FRAMES = 3


@dataclass
class FrameCheck:
    status: str
    frame_number: int | None
    distance: int | None
    method: str            # "tag" or "phash"
    tile_share: float | None = None    # share of tiles matched, when tiles were checked

    @property
    def valid(self) -> bool:
        return self.status == OK

    @property
    def partial(self) -> bool:
        return self.status == PARTIAL

    @property
    def cropped(self) -> bool:
        return self.status == CROPPED


# Frames with bars compared both ways (cropped and full) before the crop is kept anyway.
BAR_LOOKS = 90


class SegmentStreamVerifier:
    """Verifies a stream of frames against a (pre-verified) SegmentManifest.

    Per frame: index from the in-frame tag if one decoded (``tag`` argument),
    otherwise from pHash alignment around the expected next index (scheme
    (d) — no in-frame marker at all).  Then the frame's pHash must be within
    ``threshold`` of the signed pHash at that index.

    With a ``resolver`` (any ``framemark.sdk`` key resolver), the manifest is passed to it the
    way ``StreamVerifier.apply_seal`` passes a ``VideoSeal``: ``key_status`` is the signing key's
    registry status ("anchored" for a revoked or expired key whose manifest was anchored in
    time), ``anchor`` the ``registry.AnchorInfo`` behind it, and ``public_key`` the key to trust,
    or None if the resolver doesn't trust it.  Without one, all three stay None.
    """

    def __init__(self, manifest: SegmentManifest, threshold: int | None = None,
                 window: int | None = None, *, resolver: object | None = None,
                 autocrop: bool = True) -> None:
        self.manifest = manifest
        self.key_status: str | None = None
        self.anchor = None
        self.public_key: CreatorPublicKey | None = None
        if resolver is not None:
            from .sdk import _resolve_key
            self.public_key, self.key_status, self.anchor = _resolve_key(
                resolver, manifest.creator_id, manifest.public_key_b64, manifest)  # type: ignore[arg-type]
        self._bits = manifest.hash_bits
        self._ints = manifest.all_phashes()
        nbytes = self._bits // 8
        self._ph = np.frombuffer(b"".join(p.to_bytes(nbytes, "big") for p in self._ints),
                                 dtype=np.uint8).reshape(len(self._ints), nbytes)
        self._threshold = manifest.threshold if threshold is None else threshold
        self._window = window if window is not None else max(15, int(round(manifest.fps * 2)))
        self._vtag = manifest.video_tag
        self._tiles = manifest.all_tiles()
        self._crop_ints = manifest.all_crop_phashes()
        self._crop_ph = np.frombuffer(b"".join(p.to_bytes(nbytes, "big") for p in self._crop_ints),
                                      dtype=np.uint8).reshape(len(self._crop_ints), nbytes)
        self._crop_tiles = manifest.all_crop_tiles()
        self._crop_x: int | None = None      # window position found in the last cropped frame
        self.cropped = 0
        self.last_index: int | None = None
        self.max_index: int = -1
        self.checked = 0
        self.failures = 0
        self.partials = 0
        # Letterbox/pillarbox bars are cropped before hashing (roadmap P6, framemark.bars),
        # unless they were in the signed picture (crop()).
        self.cropper: BarCropper | None = BarCropper() if autocrop else None
        self._bars_settled = False
        self._bar_looks = 0
        # Frames whose in-frame tag belongs to another video or signer (a re-signed copy:
        # docs/threat-model-adoption.md §1).  Counted only; it never changes a frame's status.
        self.foreign = 0
        # The frame being checked: its full pHash and which of its bits count (confident_mask),
        # set by _check_full and reused by the tile checks that follow on the same frame.
        self._frame: tuple[int, int] = (0, 0)

    def crop(self, rgb: np.ndarray) -> np.ndarray:
        """*rgb* without platform bars. Call once per frame, in order, before decoding an
        in-frame tag, then pass the result to ``check(..., cropped=True)``.

        Bars that look like padding may be part of the signed picture (space footage: black
        above and below a planet). Until that is settled, each frame with bars is compared both
        ways against every signed pHash: if only the full frame matches, the bars were signed
        and nothing is cropped from then on; if only the cropped one does, they are padding.
        Either way the frame must still match the manifest, so this decides which picture is
        checked, never whether it passes (docs/verification-markers.md, "Bars")."""
        if self.cropper is None:
            return rgb
        out = self.cropper.apply(rgb)
        if self._bars_settled or out.shape == rgb.shape:
            return out
        self._bar_looks += 1
        full = self._matches_somewhere(compute_phash(np.ascontiguousarray(rgb), self._bits))
        cut = self._matches_somewhere(compute_phash(np.ascontiguousarray(out), self._bits))
        if full and not cut:
            self.cropper, self._bars_settled = None, True
            return rgb
        if cut and not full or self._bar_looks >= BAR_LOOKS:
            self._bars_settled = True
        return out

    def _matches_somewhere(self, ph: int) -> bool:
        return bool(len(self._ph)) and int(self._distances(ph, 0, len(self._ph)).min()) <= self._threshold

    @property
    def crop_text(self) -> str:
        """"cropped N px bars (…)" once bars are found, else ""."""
        return self.cropper.describe() if self.cropper is not None else ""

    def _distances(self, ph: int, lo: int, hi: int, table: np.ndarray | None = None,
                   mask: int | None = None) -> np.ndarray:
        table = self._ph if table is None else table
        q = np.frombuffer(ph.to_bytes(table.shape[1], "big"), dtype=np.uint8)
        x = np.bitwise_xor(table[lo:hi], q)
        if mask is not None:
            x &= np.frombuffer(mask.to_bytes(table.shape[1], "big"), dtype=np.uint8)
        return np.unpackbits(x, axis=1).sum(axis=1)

    def _align(self, ph: int, bounds: tuple[int, int] | None = None,
               table: np.ndarray | None = None, mask: int | None = None) -> tuple[int | None, int | None]:
        """Best pHash match near the expected index; *bounds* restricts the search
        (a segment tag pins the frame to one segment's range).  *table*: the signed hashes to
        search (default the full-frame ones; the crop path passes the crop-window ones).
        *mask*: the bits of *ph* to count (confident_mask; default all)."""
        table = self._ph if table is None else table
        n = len(table)
        expected = 0 if self.last_index is None else self.last_index + 1
        lo, hi = max(0, expected - self._window), min(n, expected + self._window + 1)
        searches = ((lo, hi), (0, n))
        if bounds is not None:
            lo, hi = max(lo, bounds[0]), min(hi, bounds[1])
            searches = ((lo, hi), bounds)
        for a, b in searches:                    # local window first, then wider
            if a >= b:
                continue
            d = self._distances(ph, a, b, table, mask)
            best = int(d.min())
            if best <= self._threshold:
                cands = np.nonzero(d == best)[0] + a
                idx = int(cands[np.argmin(np.abs(cands - expected))])
                # Prefer the expected index whenever it is also within threshold
                # (static scenes: many frames share a pHash).
                if lo <= expected < hi and expected < n:
                    de = int(self._distances(ph, expected, expected + 1, table, mask)[0])
                    if de <= self._threshold:
                        idx, best = expected, de
                return idx, best
        return None, None

    def check(self, rgb: np.ndarray, tag: FrameTag | None = None,
              phash: int | None = None, segment_tag: bool = False,
              cropped: bool = False) -> FrameCheck:
        """Check one frame.

        *tag* is a decoded in-frame FrameTag, if any.  With ``segment_tag=True``
        its ``frame_number`` field holds the *segment* index (dctmark: the mark
        is held constant for a whole segment so inter-frame prediction carries
        it through re-encodes) and the exact frame is found by pHash within it.

        With a v3 manifest, a frame whose full pHash passes must also match its interior tiles
        (:meth:`_interior_check`, else CONTENT_MISMATCH); one whose full pHash fails gets a second look at its tiles
        (:meth:`_tile_fallback`); it may come back ``PARTIAL`` (amber), never ``OK``.
        Bars are cropped off first unless ``cropped=True`` (the caller already did it with
        :meth:`crop`) or a precomputed *phash* is given; the tile fallback sees the same
        cropped frame.
        """
        if not cropped and phash is None:
            rgb = self.crop(rgb)
        if phash is None and rgb is not None and self._narrower(rgb):
            fc = self._check_crop(rgb)
            if fc is not None:
                return fc
        before = (self.last_index, self.max_index)
        fc = self._check_full(rgb, tag, phash, segment_tag)
        # Tiles need pixels: a caller with only a precomputed pHash (manifest_lookup choosing
        # among candidates) gets the full-pHash result, which can only be stricter for amber
        # and is never used as the final verdict on a v3 video.
        if not self._tiles or rgb is None:
            return fc
        if fc.status in (NO_MATCH, CONTENT_MISMATCH):
            alt = self._tile_fallback(rgb, fc, before[0], tag if segment_tag else None)
            if alt is not None:
                return alt
        elif fc.status == OK and rgb.shape[0] >= INTERIOR_MIN_HEIGHT:
            return self._interior_check(rgb, fc, before)
        return fc

    def _narrower(self, rgb: np.ndarray) -> bool:
        """v4: True when *rgb* is clearly narrower (relative to its height) than the signed frame."""
        m = self.manifest
        h, w = rgb.shape[:2]
        return m.has_crops and h > 0 and w * m.source_height < CROP_NARROWER * m.source_width * h

    def _check_crop(self, rgb: np.ndarray) -> FrameCheck | None:
        """:meth:`check_crop_strip` on this frame's :func:`crop_strip`."""
        return self.check_crop_strip(crop_strip(rgb))

    def check_crop_strip(self, strip: np.ndarray) -> FrameCheck | None:
        """v4: slide the signed crop window across a narrower frame's :func:`crop_strip` and
        report it CROPPED when a position matches a signed crop window (pHash within threshold,
        tiles passing :meth:`_crop_tiles_pass`).  None when nothing matches: the caller then
        checks the frame as usual (it will fail).  Call only for frames :meth:`_narrower`
        accepts.

        The expected next frame is tried first, at the position found last time (±CROP_LOCK_PX)
        and then at every position: in a pan the window of frame N+1 sits a few pixels from
        frame N's, so "first position that matches anything" would jump between frames.  Only
        if the expected frame matches nowhere are its tiles tried near the last position without
        the pHash (a caption over the crop), and then the best match near it accepted (it may be
        a discontinuity, as in :meth:`_align`)."""
        ww = strip.shape[1]
        iw = crop_window_width(CROP_WORK_HEIGHT)
        if iw > ww:
            return None
        xs = range(ww - iw + 1)
        expected = 0 if self.last_index is None else self.last_index + 1
        n = len(self._crop_ints)
        hashes: dict[int, int] = {}

        def ph_at(x: int) -> int:
            if x not in hashes:
                hashes[x] = compute_phash(np.ascontiguousarray(strip[:, x:x + iw]), self._bits)
            return hashes[x]

        def accept(x: int, idx: int, overlay: bool = False) -> FrameCheck | None:
            v = self._crop_tiles_pass(np.ascontiguousarray(strip[:, x:x + iw]), idx)
            if v is None or (overlay and v.share >= 1.0):
                return None
            dist = hamming(ph_at(x), self._crop_ints[idx])
            self.checked += 1
            self._crop_x = x
            self.last_index, self.max_index = idx, max(self.max_index, idx)
            if idx != expected and not self._same_content(idx, expected):
                self.failures += 1
                return FrameCheck(DISCONTINUITY, idx, dist, "crop", v.share)
            self.cropped += 1
            return FrameCheck(CROPPED, idx, dist, "crop", v.share)

        def try_expected(cands) -> FrameCheck | None:
            if expected >= n:
                return None
            ranked = sorted((hamming(ph_at(x), self._crop_ints[expected]), x) for x in cands)
            for d, x in ranked:
                if d > self._threshold:
                    break
                fc = accept(x, expected)
                if fc is not None:
                    return fc
            return None

        if self._crop_x is not None:
            lock = [x for x in xs if abs(x - self._crop_x) <= CROP_LOCK_PX]
            if (fc := try_expected(lock)) is not None:
                return fc
        if (fc := try_expected(xs)) is not None:
            return fc
        # A caption or sticker over the crop moves the window's pHash too far to locate it, but
        # its tiles still pass: try the expected frame's tiles where the window was last (or at
        # the center), as full frames fall back to tiles.  Only if some edge tile differs: an
        # overlay must explain the pHash miss.  With every edge intact the change is in the
        # middle (a face swap), which the pHash gate is there to catch.
        if expected < n:
            home = self._crop_x if self._crop_x is not None else (ww - iw) // 2
            for x in sorted((x for x in xs if abs(x - home) <= CROP_LOCK_PX), key=lambda x: abs(x - home)):
                if (fc := accept(x, expected, overlay=True)) is not None:
                    return fc
        best: list[tuple[int, int, int]] = []          # (distance, x, signed index)
        for x in xs:
            idx, dist = self._align(ph_at(x), table=self._crop_ph)
            if idx is not None:
                best.append((dist, abs(idx - expected), x, idx))   # type: ignore[arg-type]
        for _, _, x, idx in sorted(best):
            if (fc := accept(x, idx)) is not None:
                return fc
        return None

    def _crop_tiles_pass(self, win: np.ndarray, idx: int) -> TileVerdict | None:
        """The tile verdict of crop window *win* against signed frame *idx*'s, if it passes.

        Interior tiles (not flat, INTERIOR_FLAT_STD) must pass CROP_INTERIOR_WORST /
        CROP_INTERIOR_REST: this decides failure, so an honest re-encode must clear it.  Edge
        tiles keep the tile threshold, and :func:`tile_verdict` allows misses on two sides
        (captions)."""
        grid, bits = self.manifest.tile_grid, self.manifest.tile_bits
        t = TILE_THRESHOLDS[bits]
        got, contrast = tile_hashes_and_contrast(win, grid, bits)
        ref = self._crop_tiles[idx]
        inner = [i for i in interior_tiles(grid) if contrast[i] >= INTERIOR_FLAT_STD]
        dists = sorted((hamming(got[i], ref[i]) for i in inner), reverse=True)
        if dists and (dists[0] > CROP_INTERIOR_WORST or any(x > CROP_INTERIOR_REST for x in dists[1:])):
            return None
        interior = set(interior_tiles(grid))
        v = tile_verdict([k in interior or hamming(a, b) <= t
                          for k, (a, b) in enumerate(zip(got, ref))], grid)
        return v if v.partial else None

    def _interior_check(self, rgb: np.ndarray, fc: FrameCheck,
                        before: tuple[int | None, int]) -> FrameCheck:
        """v3: the full pHash matched frame N; its interior tiles must match N's too, or the
        middle of the picture was changed (a face swap) and the frame is a content mismatch.
        If they don't, the signed frames up to RESYNC_FRAMES from N whose pHash also matches
        are tried, nearest first: in a still shot alignment can sit a frame off (*before* is
        the position before this frame). A frame placed by an exact frame tag isn't moved."""
        grid = self.manifest.tile_grid
        got, contrast, masks = tile_hashes_contrast_masks(rgb, grid, self.manifest.tile_bits)
        t, ti = self.manifest.tile_threshold, INTERIOR_THRESHOLDS[self.manifest.tile_bits]
        inner = [i for i in interior_tiles(grid) if contrast[i] >= INTERIOR_FLAT_STD]

        def passes(idx: int) -> bool:
            ref = self._tiles[idx]
            return sum(masked_hamming(got[i], ref[i], masks[i]) > ti for i in inner) <= INTERIOR_MAX_MISSES

        def share(idx: int) -> float:
            ref = self._tiles[idx]
            return sum(masked_hamming(a, b, m) <= t for a, b, m in zip(got, ref, masks)) / len(ref)

        f = fc.frame_number
        if passes(f):
            fc.tile_share = share(f)
            return fc
        if fc.method != "tag":
            n, (ph, fm) = len(self._ints), self._frame
            expected = 0 if before[0] is None else before[0] + 1
            # The best pHash match whose tiles pass, nearest the expected position on ties (as
            # _align). Nearest-to-N-then-lowest picked a frame behind playback in a still shot,
            # stuck there, and later jumped ahead: a false discontinuity on YouTube.
            near = [(masked_hamming(ph, self._ints[i], fm), abs(i - expected), i)
                    for i in range(max(0, f - RESYNC_FRAMES), min(n, f + RESYNC_FRAMES + 1)) if i != f]
            for dist, _, idx in sorted(near):
                if dist > self._threshold or not passes(idx):
                    continue
                self.last_index, self.max_index = idx, max(before[1], idx)
                if idx != expected and not self._same_content(idx, expected):
                    self.failures += 1
                    return FrameCheck(DISCONTINUITY, idx, dist, fc.method, share(idx))
                return FrameCheck(OK, idx, dist, fc.method, share(idx))
        self.failures += 1
        return FrameCheck(CONTENT_MISMATCH, f, fc.distance, "tiles", share(f))

    def _tile_fallback(self, rgb: np.ndarray, fc: FrameCheck, last: int | None,
                       seg_tag: FrameTag | None) -> FrameCheck | None:
        """Tiles of the expected frame (or the tagged one) first, then of nearby frames; the
        first whose tiles pass :func:`tile_verdict` makes this a PARTIAL.  Only a window
        around the expected position is searched, never the whole video, which keeps the
        chance of matching unrelated frames down (docs/verification-markers.md)."""
        n = len(self._tiles)
        expected = 0 if last is None else last + 1
        if fc.status == CONTENT_MISMATCH and fc.method == "tag":
            cands = [fc.frame_number]
        else:
            lo, hi = max(0, expected - self._window), min(n, expected + self._window + 1)
            if seg_tag is not None and seg_tag.video_tag == self._vtag \
                    and seg_tag.frame_number < len(self.manifest.segments):
                seg = self.manifest.segments[seg_tag.frame_number]
                lo, hi = max(lo, seg.first_frame), min(hi, seg.first_frame + len(seg.phashes))
            cands = sorted(range(lo, hi), key=lambda i: abs(i - expected))
        grid = self.manifest.tile_grid
        got, contrast, masks = tile_hashes_contrast_masks(rgb, grid, self.manifest.tile_bits)
        t = self.manifest.tile_threshold
        # Flat interior tiles carry no signal (INTERIOR_FLAT_STD); they don't block a PARTIAL.
        # Only interior ones: counting flat edge tiles as matches would raise the share for
        # unrelated footage with dark borders.
        flat = {i for i in interior_tiles(grid) if contrast[i] < INTERIOR_FLAT_STD}
        best: TileVerdict | None = None
        for idx in cands:
            if idx is None or not 0 <= idx < n:
                continue
            v = tile_verdict([k in flat or masked_hamming(a, b, masks[k]) <= t
                              for k, (a, b) in enumerate(zip(got, self._tiles[idx]))], grid)
            if best is None or v.share > best.share:
                best = v
            if not v.partial:
                continue
            self.last_index = idx
            self.max_index = max(self.max_index, idx)
            self.failures -= 1                      # _check_full counted it as a failure
            dist = masked_hamming(self._frame[0], self._ints[idx], self._frame[1])
            if idx != expected and not self._same_content(idx, expected):
                self.failures += 1
                return FrameCheck(DISCONTINUITY, idx, dist, "tiles", v.share)
            self.partials += 1
            return FrameCheck(PARTIAL, idx, dist, "tiles", v.share)
        fc.tile_share = None if best is None else best.share
        return None

    def _check_full(self, rgb: np.ndarray, tag: FrameTag | None, phash: int | None,
                    segment_tag: bool) -> FrameCheck:
        # Only a frame with pixels gets a confident_mask: a bare pHash (manifest_lookup) counts
        # every bit, which can only be stricter.
        ph, mask = phash_and_mask(rgb, self._bits) if phash is None else (phash, (1 << self._bits) - 1)
        self._frame = (ph, mask)
        self.checked += 1
        expected = 0 if self.last_index is None else self.last_index + 1
        if tag is not None and tag.video_tag != self._vtag:
            self.foreign += 1
        if segment_tag and tag is not None and (
                tag.video_tag != self._vtag or tag.frame_number >= len(self.manifest.segments)):
            tag = None      # segment tags are hints; a stray CRC pass must not raise an alarm
        if tag is not None and tag.video_tag != self._vtag:
            self.failures += 1
            self.last_index = expected        # assume this frame consumed one position
            return FrameCheck(FOREIGN_TAG, tag.frame_number, None, "tag")
        if tag is not None and segment_tag:
            # The tag narrows the search to one segment.  It is only a hint:
            # around a boundary the accumulator can still report the previous
            # segment, so if nothing matches there, fall back to plain alignment.
            # The expected next frame always wins when it matches: the tag is
            # for (re)synchronizing, not for overriding a consistent stream.
            seg = self.manifest.segments[tag.frame_number]
            de = (masked_hamming(ph, self._ints[expected], mask) if expected < len(self._ph) else None)
            if de is not None and de <= self._threshold:
                idx, dist = expected, de
            else:
                idx, dist = self._align(ph, (seg.first_frame, seg.first_frame + len(seg.phashes)),
                                        mask=mask)
            method = "segment-tag"
            if idx is None:
                idx, dist = self._align(ph, mask=mask)
                method = "phash"
            if idx is None:
                self.failures += 1
                self.last_index = expected
                return FrameCheck(NO_MATCH, None, None, method)
        elif tag is not None and tag.frame_number < len(self._ph):
            idx, method = tag.frame_number, "tag"
            dist = masked_hamming(ph, self._ints[idx], mask)
            if dist > self._threshold:
                self.failures += 1
                self.last_index = idx
                return FrameCheck(CONTENT_MISMATCH, idx, dist, method)
        else:
            idx, dist = self._align(ph, mask=mask)
            method = "phash"
            if idx is None:
                self.failures += 1
                self.last_index = expected
                return FrameCheck(NO_MATCH, None, None, method)
        self.last_index = idx
        self.max_index = max(self.max_index, idx)
        if idx != expected and not self._same_content(idx, expected):
            self.failures += 1
            return FrameCheck(DISCONTINUITY, idx, dist, method)
        return FrameCheck(OK, idx, dist, method)

    @property
    def foreign_marks(self) -> bool:
        """True when enough frames carried another video's tag to report "also carries another
        framemark signature".  Pass/fail of the frames that match is unaffected."""
        return self.foreign >= FOREIGN_MIN_FRAMES

    def _same_content(self, a: int, b: int) -> bool:
        n = len(self._ph)
        if not (0 <= a < n and 0 <= b < n):
            return False
        return hamming(self._ints[a], self._ints[b]) <= self._threshold // 2

    def finish(self) -> bool:
        """True if playback reached the last signed frame (no end-trim)."""
        return self.max_index >= self.manifest.total_frames - 1
