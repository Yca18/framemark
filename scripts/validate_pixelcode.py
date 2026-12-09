#!/usr/bin/env python3
"""
scripts/validate_pixelcode.py — empirically tune framemark.pixelcode's DELTA
(and sanity-check MIN_PIXELS_PER_PAIR) against a *real* ffmpeg
`-c:v libx264 -preset medium -crf 18` round-trip — the exact codec/settings
`framemark sign` actually uses — rather than guessing.

chromawave's own history is the reason this isn't skipped: a seemingly fine
color gap that was a little too narrow failed in roughly 1 out of every few
hundred real compressed frames. A small per-pixel delta is exactly the kind
of margin that needs measuring, not assuming.

IMPORTANT — every frame in a candidate clip MUST carry its own distinct bit
pattern (a real signature's frame_number/timestamp/phash all differ frame to
frame, same as actual signed video). An earlier version of this script
reused one fixed bit pattern across every frame of a clip, which quietly
inflated the result: with an identical embedded pattern frame to frame,
H.264 inter-frame prediction carries it forward almost for free instead of
re-quantizing it independently each frame, which real signed video never
gets to do. That gave a falsely low DELTA that then failed for real once the
full 600-frame local_testing sample was actually signed and verified — see
pixelcode.py's DELTA comment for the full story. Don't reintroduce that bug.

For each candidate DELTA and a handful of frame types -- including a real
burned-in-caption scene, the hardest content found in practice -- this
embeds a distinct signature per frame, round-trips a clip through real
libx264, decodes, and reports the worst per-frame bit error count — zero is
the bar, since a single bit flip fails the CRC.

Usage:
    .venv/bin/python scripts/validate_pixelcode.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

FRAMEMARK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRAMEMARK))

from framemark import pixelcode as pc  # noqa: E402
from framemark.frame import FrameSigner  # noqa: E402
from framemark.keys import CreatorKey  # noqa: E402

SAMPLE_VIDEO = FRAMEMARK / "samples" / "apollo11_one_small_step.mp4"
# Prefer the local_testing sample (has a burned-in caption scene around frame
# 480-600 that turned out to be the hardest real content found) when present;
# fall back to the repo-tracked sample otherwise.
LOCAL_SAMPLE = FRAMEMARK / "local_testing" / "input" / "apollo11_one_small_step.mp4"
CAPTION_SCENE_START = 480

N_FRAMES = 40
PRESET = "medium"
CRF = "18"
CANDIDATE_DELTAS = [6, 8, 10, 12, 16, 20, 24, 32]


def ffmpeg_roundtrip(frames_rgb: list[np.ndarray], fps: int = 30) -> list[np.ndarray]:
    """Encode frames through a real libx264 crf18 mp4 and decode them back."""
    h, w = frames_rgb[0].shape[:2]
    tmp = Path("/tmp/pixelcode_validate.mp4")
    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
        "-i", "pipe:0",
        "-c:v", "libx264", "-preset", PRESET, "-crf", CRF, str(tmp),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for f in frames_rgb:
        proc.stdin.write(np.ascontiguousarray(f).tobytes())
    proc.stdin.close()
    proc.wait()

    cap = cv2.VideoCapture(str(tmp))
    out = []
    while True:
        ret, bgr = cap.read()
        if not ret:
            break
        out.append(bgr[:, :, ::-1].copy())
    cap.release()
    tmp.unlink(missing_ok=True)
    return out


def load_real_frames(n: int, source: Path, start: int = 0) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(source))
    if start:
        cap.set(cv2.CAP_PROP_POS_FRAMES, start)
    frames = []
    for _ in range(n):
        ret, bgr = cap.read()
        if not ret:
            break
        frames.append(bgr[:, :, ::-1].copy())
    cap.release()
    return frames


def make_flat_frames(n: int, w: int, h: int, value: int, noise: int = 3) -> list[np.ndarray]:
    """Near-flat frames with tiny per-frame dither so the encoder can't just skip-block them."""
    rng = np.random.default_rng(42)
    base = np.full((h, w, 3), value, dtype=np.int16)
    out = []
    for _ in range(n):
        f = base + rng.integers(-noise, noise + 1, (h, w, 3))
        out.append(np.clip(f, 0, 255).astype(np.uint8))
    return out


def make_noise_frames(n: int, w: int, h: int, seed: int = 7) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    return [rng.integers(0, 256, (h, w, 3), dtype=np.uint8) for _ in range(n)]


def make_letterbox_frames(real_frames: list[np.ndarray], bar_frac: float = 0.12) -> list[np.ndarray]:
    out = []
    for f in real_frames:
        h, _w = f.shape[:2]
        bar = int(h * bar_frac)
        g = f.copy()
        g[:bar] = 0
        g[-bar:] = 0
        out.append(g)
    return out


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return float("inf") if mse == 0 else 10 * np.log10(255.0 ** 2 / mse)


def per_frame_bits(signer: FrameSigner, frames: list[np.ndarray], start_frame_number: int = 0) -> list[np.ndarray]:
    """A distinct, realistic bit pattern per frame -- see the module docstring for why
    this matters (a shared/constant pattern across frames is not representative)."""
    sigs = [
        signer.sign_frame(Image.fromarray(f), start_frame_number + i, (start_frame_number + i) / 30.0)
        for i, f in enumerate(frames)
    ]
    return [pc._pack_bits(s) for s in sigs]


def test_delta(frames: list[np.ndarray], bits_list: list[np.ndarray], delta: int, label: str) -> dict:
    encoded = [pc._encode_array(f, b, delta=delta) for f, b in zip(frames, bits_list)]
    decoded = ffmpeg_roundtrip(encoded)

    if len(decoded) != len(encoded):
        print(f"  [{label}] WARNING: frame count mismatch {len(encoded)} -> {len(decoded)}")

    per_frame_errors = [
        int(np.sum(pc._decode_bits_array(dec) != bits))
        for dec, bits in zip(decoded, bits_list)
    ]

    max_px_delta = max(
        int(np.max(np.abs(e.astype(np.int16) - f.astype(np.int16))))
        for e, f in zip(encoded, frames)
    )
    mean_psnr = float(np.mean([psnr(e, f) for e, f in zip(encoded, frames)]))

    return dict(
        delta=delta, label=label,
        max_bit_errors=max(per_frame_errors) if per_frame_errors else -1,
        total_errors=sum(per_frame_errors),
        total_bits=sum(len(b) for b in bits_list),
        max_px_delta=max_px_delta, mean_psnr=mean_psnr,
    )


def main() -> None:
    key = CreatorKey.generate()
    signer = FrameSigner(key, "local-test", "validate-pixelcode")

    source = LOCAL_SAMPLE if LOCAL_SAMPLE.exists() else SAMPLE_VIDEO
    real = load_real_frames(N_FRAMES, source)
    caption_scene = (
        load_real_frames(N_FRAMES, LOCAL_SAMPLE, start=CAPTION_SCENE_START)
        if LOCAL_SAMPLE.exists() else []
    )
    h, w = real[0].shape[:2]
    print(f"Using {source}, resolution {w}x{h}, {len(real)} frames per set")
    print(f"CAPACITY_BITS={pc.CAPACITY_BITS}, pairs/bit at this resolution={(w * h // 2) / pc.CAPACITY_BITS:.0f}\n")

    frame_sets = {
        "real-content": real,
        "random-noise": make_noise_frames(N_FRAMES, w, h),
        "flat-midgray": make_flat_frames(N_FRAMES, w, h, 128),
        "flat-near-black": make_flat_frames(N_FRAMES, w, h, 3),
        "flat-near-white": make_flat_frames(N_FRAMES, w, h, 252),
        "letterboxed": make_letterbox_frames(real),
    }
    if caption_scene:
        frame_sets["caption-scene"] = caption_scene

    bits_by_label = {
        label: per_frame_bits(signer, frames, start_frame_number=CAPTION_SCENE_START if label == "caption-scene" else 0)
        for label, frames in frame_sets.items()
    }

    header = f"{'delta':>6} {'frame-type':>16} {'max-bit-err':>12} {'err/bits':>12} {'max-px-Δ':>9} {'mean-PSNR':>10}"
    print(header)
    print("-" * len(header))

    results = []
    for delta in CANDIDATE_DELTAS:
        for label, frames in frame_sets.items():
            r = test_delta(frames, bits_by_label[label], delta, label)
            results.append(r)
            print(f"{r['delta']:>6} {r['label']:>16} {r['max_bit_errors']:>12} "
                  f"{r['total_errors']:>5}/{r['total_bits']:<6} {r['max_px_delta']:>9} "
                  f"{r['mean_psnr']:>9.1f}dB")

    by_delta: dict[int, list[dict]] = {}
    for r in results:
        by_delta.setdefault(r["delta"], []).append(r)

    chosen = next(
        (d for d in CANDIDATE_DELTAS if all(r["max_bit_errors"] == 0 for r in by_delta[d])),
        None,
    )

    print()
    if chosen is None:
        print("No candidate DELTA achieved zero bit errors across every frame type.")
        print("Consider larger deltas, higher MIN_PIXELS_PER_PAIR, or an ECC layer.")
    else:
        worst_psnr = min(r["mean_psnr"] for r in by_delta[chosen])
        print(f"Chosen DELTA = {chosen}  (smallest delta with 0 bit errors on every frame type; "
              f"worst-case mean PSNR {worst_psnr:.1f}dB)")


if __name__ == "__main__":
    main()
