"""framemark.bars: find letterbox / pillarbox bars and crop them off before hashing.

Why: platforms that pad a landscape video into 1080x1920 (TikTok, Reels) change every
frame's pHash, so a genuine re-upload failed on 100 % of frames (docs/threat-model-adoption.md
§4, docs/TODO.md P6). With the bars cropped off it passes.

Cropping never weakens verification. It only removes uniform padding, which anyone could
strip themselves before submitting, and the cropped picture must still match the signed
pHashes, the segment signatures and the seal exactly as before.

False positives (a dark scene taken for bars) are an accuracy risk, not a security one, but
they would make a genuine video fail, so detection is strict:

* a bar is a run of rows (or columns) from the edge that are flat (low spread, compression
  noise tolerated) and the same colour as the corner;
* bars come in balanced pairs (top/bottom or left/right within a few px) of the same colour,
  as padding to a fixed canvas always is;
* the picture left over must not itself be flat;
* the same bars must appear on every one of the first ``sample`` informative frames
  (fully flat frames, such as a black fade-in, are skipped). Moving dark content changes its
  "edges" from frame to frame and so never locks.

Per-frame cost: full detection runs on the first few frames only, then each frame is a numpy
slice (a view, no copy).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

FLAT_STD = 6.0          # max spread of a bar row/column (x264 at crf 28 measured <= ~3)
COLOUR_TOL = 10.0       # max distance of a bar row's mean from the corner colour
MIN_BAR = 0.02          # a bar is at least 2 % of the dimension...
MIN_BAR_PX = 4          # ...and at least this many px
MIN_PICTURE = 0.25      # the picture keeps at least 25 % of each dimension
BALANCE_PX = 4          # opposite bars differ by at most max(this, 1 % of the dimension)
STABLE_PX = 2           # bars may wobble by this much between frames
SAMPLE = 8              # informative frames that must agree before locking
MAX_LOOK = 90           # give up (no crop) after this many frames without locking


@dataclass(frozen=True)
class Crop:
    """Bars in px on each side of a frame of ``shape`` (height, width)."""

    top: int
    bottom: int
    left: int
    right: int
    shape: tuple[int, int]

    @property
    def total(self) -> int:
        return self.top + self.bottom + self.left + self.right

    def apply(self, frame: np.ndarray) -> np.ndarray:
        """The picture inside the bars. Frames of any other size are returned unchanged."""
        h, w = frame.shape[:2]
        if (h, w) != self.shape:
            return frame
        return frame[self.top:h - self.bottom, self.left:w - self.right]

    def describe(self) -> str:
        sides = [f"{n} {v}" for n, v in (("top", self.top), ("bottom", self.bottom),
                                          ("left", self.left), ("right", self.right)) if v]
        return f"cropped {self.total} px bars ({', '.join(sides)})"


def _run(lines_mean: np.ndarray, lines_std: np.ndarray, ref: np.ndarray) -> int:
    """How many leading lines (rows or columns) are flat and the reference colour."""
    ok = (lines_std <= FLAT_STD) & (np.abs(lines_mean - ref).max(axis=1) <= COLOUR_TOL)
    bad = np.flatnonzero(~ok)
    return int(bad[0]) if bad.size else len(ok)


def _pair(a: int, b: int, n: int) -> tuple[int, int] | None:
    lo = max(MIN_BAR_PX, int(MIN_BAR * n))
    if a < lo or b < lo or abs(a - b) > max(BALANCE_PX, n // 100):
        return None
    if n - a - b < MIN_PICTURE * n:
        return None
    return a, b


STRIDE = 4              # statistics along a line use every 4th pixel: 20x faster, same answer


def _flat(frame: np.ndarray) -> bool:
    f = frame[::STRIDE * 2, ::STRIDE * 2].astype(np.float32)
    return float(f.reshape(-1, f.shape[-1] if f.ndim == 3 else 1).std(axis=0).max()) <= FLAT_STD


def _line_stats(f: np.ndarray, axis: int) -> tuple[np.ndarray, np.ndarray]:
    """Per-line mean colour (n, channels) and max per-channel std (n,) along *axis*."""
    dim = 1 if axis == 1 else 0                         # cv2.reduce: 1 = to a column
    mean = cv2.reduce(f, dim, cv2.REDUCE_AVG)
    sq = cv2.reduce(f * f, dim, cv2.REDUCE_AVG)
    mean, sq = mean.reshape(-1, f.shape[2]), sq.reshape(-1, f.shape[2])
    return mean, np.sqrt(np.maximum(sq - mean * mean, 0)).max(axis=1)


def detect_bars(frame: np.ndarray) -> Crop | None:
    """Bars on one frame (RGB or BGR uint8), or None. Use :class:`BarCropper` for video:
    a single frame can't tell bars from a dark scene."""
    if frame.ndim == 2:
        frame = frame[:, :, None]
    h, w = frame.shape[:2]
    if _flat(frame):
        return None
    top = bottom = left = right = 0
    # cv2.reduce over strided views: ~1 ms on 1080x1920 where numpy took ~30 ms.
    rows = np.ascontiguousarray(frame[:, ::STRIDE]).astype(np.float32)   # full vertical res
    cols = np.ascontiguousarray(frame[::STRIDE, :]).astype(np.float32)   # full horizontal res
    row_mean, row_std = _line_stats(rows, axis=1)
    col_mean, col_std = _line_stats(cols, axis=0)
    t = _run(row_mean, row_std, row_mean[0])
    b = _run(row_mean[::-1], row_std[::-1], row_mean[-1])
    if (p := _pair(t, b, h)) and np.abs(row_mean[0] - row_mean[-1]).max() <= COLOUR_TOL:
        top, bottom = p
    l_ = _run(col_mean, col_std, col_mean[0])
    r = _run(col_mean[::-1], col_std[::-1], col_mean[-1])
    if (p := _pair(l_, r, w)) and np.abs(col_mean[0] - col_mean[-1]).max() <= COLOUR_TOL:
        left, right = p
    if not (top or left):
        return None
    crop = Crop(top, bottom, left, right, (h, w))
    if _flat(crop.apply(frame)):
        return None
    return crop


def _close(a: Crop | None, b: Crop | None) -> bool:
    if a is None or b is None:
        return a is b
    return a.shape == b.shape and all(
        abs(x - y) <= STABLE_PX for x, y in zip((a.top, a.bottom, a.left, a.right),
                                                (b.top, b.bottom, b.left, b.right)))


class BarCropper:
    """Streaming bar removal: ``apply`` each decoded frame in order, hash what it returns.

    Until ``sample`` informative frames agree, each frame is cropped only if its bars match
    every earlier frame's (so a letterboxed video passes from its first frame). After that
    the crop is locked: ``crop`` is the bars, or None for no cropping.
    """

    def __init__(self, sample: int = SAMPLE, max_look: int = MAX_LOOK) -> None:
        self.sample, self.max_look = sample, max_look
        self.crop: Crop | None = None
        self.locked = False
        self._seen: list[Crop | None] = []
        self._frames = 0

    def _observe(self, frame: np.ndarray) -> Crop | None:
        self._frames += 1
        if _flat(frame):                          # black fade-in: says nothing
            cand = self._seen[0] if self._seen and all(_close(self._seen[0], s) for s in self._seen) \
                else None
        else:
            c = detect_bars(frame)
            self._seen.append(c)
            consistent = all(_close(c, s) for s in self._seen)
            cand = c if consistent else None
            if not consistent:                    # unstable: never crop this video
                self.locked, self.crop = True, None
                return None
            if len(self._seen) >= self.sample:
                self.locked = True
                self.crop = None if c is None else Crop(
                    min(s.top for s in self._seen), min(s.bottom for s in self._seen),  # type: ignore[union-attr]
                    min(s.left for s in self._seen), min(s.right for s in self._seen),  # type: ignore[union-attr]
                    c.shape)
                return self.crop
        if self._frames >= self.max_look:
            self.locked, self.crop = True, None
        return cand

    def apply(self, frame: np.ndarray) -> np.ndarray:
        crop = self.crop if self.locked else self._observe(frame)
        return crop.apply(frame) if crop is not None else frame

    def describe(self) -> str:
        """"cropped N px bars (…)" once bars are locked, else ""."""
        return self.crop.describe() if self.crop is not None else ""
