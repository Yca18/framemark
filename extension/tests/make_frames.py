"""Write the raw-RGB frame fixture the extension parity tests read (tests/fixtures/extension/).

The fixture pins the hash *functions*, not a decoder: frames are decoded once here with
ffmpeg and committed, so the parity test compares Python and the WASM core on identical
pixels (roadmap #20, "Parity test"). Frames carry a dctmark tag where a real signed video
would, so the tag decode is exercised, and the portrait frame is padded the way TikTok and
Reels pad a landscape upload (bars.py).

Run from the repo root with ffmpeg on PATH: python extension/tests/make_frames.py
"""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from framemark import dctmark  # noqa: E402
from framemark.frametag import FrameTag  # noqa: E402

SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
OUT = ROOT / "tests" / "fixtures" / "extension"
TAG = FrameTag(0xBEEF, 7)          # video_tag, segment index: any CRC-valid tag will do


def _decode(index: int) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(SAMPLE), "-vf", f"select=eq(n\\,{index})",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(480, 854, 3).copy()


def _mark(rgb: np.ndarray) -> np.ndarray:
    return dctmark.embed_bits(rgb, TAG.to_bits())


def frames() -> dict[str, np.ndarray]:
    a, b, c = (_decode(i) for i in (30, 300, 540))
    out = {
        "apollo_480p_a": _mark(a),
        "apollo_480p_b": _mark(b),
        "apollo_480p_c_unmarked": c,
    }
    # 1080x1920 portrait: the picture at 1080x608, marked, then centered on black bars.
    pic = _mark(cv2.resize(b, (1080, 608), interpolation=cv2.INTER_CUBIC))
    portrait = np.zeros((1920, 1080, 3), np.uint8)
    portrait[656:656 + 608] = pic
    out["apollo_1080x1920_bars"] = portrait
    # Grey (not black) pillarbox bars on a 1280x720 canvas; also INTER_AREA's general path.
    wide = np.full((720, 1280, 3), 40, np.uint8)
    wide[:, 160:1120] = _mark(cv2.resize(a, (960, 720), interpolation=cv2.INTER_CUBIC))
    out["apollo_1280x720_pillarbox"] = wide
    # Exactly 2x the canonical grid: INTER_AREA's fast path.
    out["apollo_1024x576"] = _mark(cv2.resize(c, (1024, 576), interpolation=cv2.INTER_CUBIC))
    # Flat and dark frames: where INTERIOR_FLAT_STD and bars._flat exist.
    out["flat_grey_640x360"] = np.full((360, 640, 3), 128, np.uint8)
    out["black_854x480"] = np.zeros((480, 854, 3), np.uint8)
    out["dark_apollo_854x480"] = (a.astype(np.float32) * 0.06).round().astype(np.uint8)
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index = []
    for name, rgb in frames().items():
        (OUT / f"{name}.rgb.gz").write_bytes(gzip.compress(rgb.tobytes(), 9, mtime=0))
        index.append({"name": name, "width": rgb.shape[1], "height": rgb.shape[0]})
    (OUT / "frames.json").write_text(json.dumps(
        {"tag": {"video_tag": TAG.video_tag, "frame_number": TAG.frame_number}, "frames": index},
        indent=1) + "\n")
    print(f"wrote {len(index)} frames to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
