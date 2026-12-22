"""Audio hashes: one 33-bit hash per video frame, signed in manifest format 5 (roadmap #30,
docs/design-30-audio.md).

The 32 band bits are a Haitsma–Kalker fingerprint: the energy in 33 log-spaced bands from 300
to 3,400 Hz, in a 128 ms window of 8 kHz mono centered on the middle of the frame; bit b is
whether the difference between bands b and b+1 grew or shrank since the previous frame.  The
33rd bit marks a quiet frame, more than 30 dB under the clip's loud parts (its 95th
percentile).  A frame's value is ``quiet << 32 | bits``.

A copy is compared frame by frame after finding its constant offset (encoder delay, within
+-150 ms): the bit error rate over the copy's 24 most confident bits, a signed-quiet frame
skipped unless the copy is clearly loud there, then averaged over 200 ms.  Any window over
``THRESHOLD`` means the sound changed.  ``scripts/bench_audio.py`` measures these settings.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

VERSION = 1                      # signed with the hashes: what these constants are
FS = 8000                        # analysis rate: the speech band, and cheap
WINDOW_MS = 128
BAND_LO, BAND_HI, NBANDS = 300.0, 3400.0, 33
QUIET_DB = 30.0                  # quiet = more than this under the clip's 95th-percentile level
QUIET_MARGIN_DB = 6.0            # a copy counts as loud where signed was quiet only this far above
SOFT = 8                         # the copy's least confident bits per frame, skipped
AVERAGE_S = 0.2                  # sliding window
THRESHOLD = 0.29                 # worst window above this: the sound changed
OFFSET_MAX_MS = 150
OFFSET_STEP_MS = 4
SILENT_DBFS = -55.0              # a track whose loud frames are all under this is silent

QUIET_BIT = 1 << 32
BITS_MASK = QUIET_BIT - 1


def decode(path: str | Path) -> np.ndarray | None:
    """The first audio stream of ``path`` as 8 kHz mono float64, or None if it has none."""
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                            "stream=index", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    if probe.returncode != 0 or not probe.stdout.strip():
        return None
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", "0:a:0",
                          "-ac", "1", "-ar", str(FS), "-f", "f32le", "-"], capture_output=True)
    if out.returncode != 0:
        return None
    x = np.frombuffer(out.stdout, dtype=np.float32).astype(np.float64)
    return x if len(x) else None


def is_silent(x: np.ndarray | None) -> bool:
    """No track, or nothing in it louder than ``SILENT_DBFS`` (a silent track some tools add)."""
    if x is None or not len(x):
        return True
    win = int(FS * WINDOW_MS / 1000)
    n = len(x) // win
    if n == 0:
        return bool(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-12) < SILENT_DBFS)
    rms = np.sqrt(np.mean(x[: n * win].reshape(n, win) ** 2, axis=1))
    return bool(20 * np.log10(np.percentile(rms, 99) + 1e-12) < SILENT_DBFS)


_BANDS: dict[int, np.ndarray] = {}


def _band_matrix(nfft: int) -> np.ndarray:
    if nfft not in _BANDS:
        freqs = np.fft.rfftfreq(nfft, 1 / FS)
        edges = np.geomspace(BAND_LO, BAND_HI, NBANDS + 1)
        m = np.zeros((len(freqs), NBANDS))
        for b in range(NBANDS):
            m[(freqs >= edges[b]) & (freqs < edges[b + 1]), b] = 1.0
        _BANDS[nfft] = m
    return _BANDS[nfft]


@dataclass
class Fingerprint:
    """Per video frame: the 32 band bits (bool, n x 32), each bit's confidence, and how many dB
    the frame is above the clip's quiet line (negative: quiet)."""
    bits: np.ndarray
    conf: np.ndarray
    above: np.ndarray


def fingerprint(x: np.ndarray, fps: float, n_frames: int, offset_s: float = 0.0) -> Fingerprint:
    """Frame n's window is centered on (n + 0.5) / fps + offset_s seconds."""
    win = int(WINDOW_MS / 1000 * FS) // 2 * 2
    nfft = 1 << (win - 1).bit_length()
    pad = np.pad(x, (win, win))
    centers = (((np.arange(-1, n_frames) + 0.5) / fps + offset_s) * FS).astype(int) + win
    idx = np.clip(centers[:, None] + np.arange(-win // 2, win // 2)[None, :], 0, len(pad) - 1)
    frames = pad[idx] * np.hanning(win)[None, :]
    energy = (np.abs(np.fft.rfft(frames, nfft)) ** 2) @ _band_matrix(nfft) + 1e-12   # (N+1, 33)
    d = energy[:, :-1] - energy[:, 1:]
    f = d[1:] - d[:-1]                                                                 # (N, 32)
    scale = energy[1:, :-1] + energy[1:, 1:] + energy[:-1, :-1] + energy[:-1, 1:]
    level = 10 * np.log10(energy[1:].sum(axis=1))
    above = level - (np.percentile(level, 95) - QUIET_DB)
    return Fingerprint(f > 0, np.abs(f) / scale, above)


def frame_values(x: np.ndarray, fps: float, n_frames: int) -> list[int]:
    """What signing stores: ``quiet << 32 | bits`` per frame (bit b = band difference b)."""
    fp = fingerprint(x, fps, n_frames)
    weights = 1 << np.arange(32, dtype=np.uint64)
    bits = (fp.bits.astype(np.uint64) * weights).sum(axis=1)
    return [int(b) | (QUIET_BIT if q < 0 else 0) for b, q in zip(bits, fp.above)]


def _unpack(values: list[int]) -> tuple[np.ndarray, np.ndarray]:
    v = np.array(values, dtype=np.uint64)
    bits = ((v[:, None] >> np.arange(32, dtype=np.uint64)[None, :]) & np.uint64(1)).astype(bool)
    return bits, (v & np.uint64(QUIET_BIT)) != 0


def frame_ber(signed_bits: np.ndarray, signed_quiet: np.ndarray, copy: Fingerprint,
              soft: int = SOFT) -> np.ndarray:
    n = min(len(signed_bits), len(copy.bits))
    sb, sq = signed_bits[:n], signed_quiet[:n]
    cb, cc, cq = copy.bits[:n], copy.conf[:n], copy.above[:n]
    trust = np.ones_like(cb)
    if soft:
        np.put_along_axis(trust, np.argsort(cc, axis=1)[:, :soft], False, axis=1)
    ber = ((sb != cb) & trust).sum(axis=1) / trust.sum(axis=1)
    # Signed quiet: skip the frame unless the copy is clearly loud there (sound added to a pause);
    # room hiss near the line flips back and forth in honest copies, hence the margin.
    # Signed loud: always compare the bits; a muted or replaced word fails on them.
    ber = np.where(sq & (cq < QUIET_MARGIN_DB), 0.0, ber)
    ber = np.where(sq & (cq >= QUIET_MARGIN_DB), 0.5, ber)
    # Signed loud, the copy well under its quiet line: turned down until inaudible, or muted.
    # The bits alone can miss it (a band shape survives any gain), so it counts as a mismatch.
    return np.where(~sq & (cq < -QUIET_MARGIN_DB), 0.5, ber)


def window_frames(fps: float) -> int:
    return max(1, round(AVERAGE_S * fps))


@dataclass
class AudioCheck:
    """``status``: "match"; "changed" (``ranges``: the stretches whose sound matches the signed
    sound at no offset); "muted" (only ``muted`` stretches: the copy is silent where the signed
    sound wasn't, as a platform's copyright mute leaves it; nothing new is said); "out_of_sync" (only ``shifted`` stretches: they match, but at another
    offset than the rest, so something was cut or inserted around them); "added" (signed
    silent, the copy has sound); "missing" (signed with sound, the copy has none).  ``worst`` is
    the highest 200 ms average at the copy's offset, ``offset_ms`` that offset (its delay)."""
    status: str
    worst: float = 0.0
    offset_ms: int = 0
    ranges: list[tuple[float, float]] = field(default_factory=list)
    shifted: list[tuple[float, float]] = field(default_factory=list)
    muted: list[tuple[float, float]] = field(default_factory=list)

    def to_dict(self) -> dict:
        r = lambda rs: [[round(a, 2), round(b, 2)] for a, b in rs]
        return {"status": self.status, "worst": round(self.worst, 3), "offset_ms": self.offset_ms,
                "changed": r(self.ranges), "shifted": r(self.shifted), "muted": r(self.muted)}

    @property
    def ok(self) -> bool:
        return self.status == "match"


def _windows(ber: np.ndarray, k: int) -> np.ndarray:
    if len(ber) < k:
        return np.array([ber.mean()]) if len(ber) else np.zeros(1)
    return np.convolve(ber, np.ones(k) / k, mode="valid")


def _spans(flags: np.ndarray, k: int, first_frame: int, fps: float) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for i in np.flatnonzero(flags):
        a, b = (first_frame + int(i)) / fps, (first_frame + int(i) + k) / fps
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


OFFSETS_MS = range(-OFFSET_MAX_MS - OFFSET_MAX_MS % OFFSET_STEP_MS, OFFSET_MAX_MS + 1, OFFSET_STEP_MS)


def compare(values: list[int], x: np.ndarray | None, fps: float, first_frame: int = 0,
            lead_s: float = 0.0) -> AudioCheck:
    """Compare a copy's sound ``x`` (from :func:`decode`) with the signed per-frame ``values``
    starting at signed frame ``first_frame``, which plays ``lead_s`` seconds into ``x`` (a stretch
    cut from a longer copy keeps the sound before its first frame: that frame's window and the
    offset search reach into it)."""
    if is_silent(x):
        return AudioCheck("missing")
    sb, sq = _unpack(values[first_frame:])
    n = min(len(sb), int((len(x) / FS - lead_s) * fps))          # type: ignore[arg-type]
    if n <= 0:
        return AudioCheck("missing")
    sb, sq = sb[:n], sq[:n]
    k = window_frames(fps)
    best, windows = None, []
    for j, ms in enumerate(OFFSETS_MS):
        c = fingerprint(x, fps, n, ms / 1000 + lead_s)          # type: ignore[arg-type]
        hard = frame_ber(sb, sq, c, 0)
        windows.append(_windows(frame_ber(sb, sq, c), k))
        # The median, not the mean: an edited stretch must not pull the offset off the rest.
        score = (float(np.median(hard)), float(hard.mean()), abs(ms))
        if best is None or score < best[0]:
            best = (score, j, ms)
    _, j, ms = best                                   # type: ignore[misc]
    w = windows[j]
    worst = float(w.max())
    if worst <= THRESHOLD:
        return AudioCheck("match", worst, ms)
    over = w > THRESHOLD
    anywhere = np.min(np.stack(windows), axis=0) <= THRESHOLD
    # Muted frames: the copy is quiet where the signed sound was loud.  A window that fails only
    # because of them is "muted"; one that still fails without them was changed.
    c = fingerprint(x, fps, n, ms / 1000 + lead_s)              # type: ignore[arg-type]
    ber = frame_ber(sb, sq, c)
    unmuted = _windows(np.where((c.above < -QUIET_MARGIN_DB) & ~sq, 0.0, ber), k) > THRESHOLD
    ranges = _spans(over & ~anywhere & unmuted, k, first_frame, fps)
    muted = _spans(over & ~anywhere & ~unmuted, k, first_frame, fps)
    shifted = _spans(over & anywhere, k, first_frame, fps)
    status = "changed" if ranges else "muted" if muted else "out_of_sync"
    return AudioCheck(status, worst, ms, ranges, shifted, muted)


def check_added(x: np.ndarray | None) -> AudioCheck:
    """A video signed silent: a copy with sound has had it added."""
    return AudioCheck("match") if is_silent(x) else AudioCheck("added")
