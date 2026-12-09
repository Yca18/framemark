"""Round-trips pixelcode through a *real* ffmpeg libx264 crf18 encode -- the exact
codec/settings `framemark sign` actually uses (see cli.py's _open_ffmpeg_writer).

This is the test chromawave's suite never had: its tests only round-tripped
through PIL/numpy, never real compression, so they couldn't have caught a mark
that looks fine on paper but dies under lossy encoding. See
scripts/validate_pixelcode.py for the broader parameter sweep this is distilled
from -- this test just locks in that the chosen DELTA still survives the real
pipeline, as a regression guard.
"""

import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from framemark import CreatorKey, FrameSigner
from framemark import pixelcode as pc

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_VIDEO = ROOT / "samples" / "apollo11_one_small_step.mp4"

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)


def _ffmpeg_roundtrip(frames_rgb: list[np.ndarray], tmp_path: Path, fps: int = 30) -> list[np.ndarray]:
    h, w = frames_rgb[0].shape[:2]
    out = tmp_path / "roundtrip.mp4"
    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
        "-i", "pipe:0",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for f in frames_rgb:
        proc.stdin.write(np.ascontiguousarray(f).tobytes())
    proc.stdin.close()
    proc.wait()

    cap = cv2.VideoCapture(str(out))
    decoded = []
    while True:
        ret, bgr = cap.read()
        if not ret:
            break
        decoded.append(bgr[:, :, ::-1].copy())
    cap.release()
    return decoded


def _load_sample_frames(n: int) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(SAMPLE_VIDEO))
    frames = []
    for _ in range(n):
        ret, bgr = cap.read()
        if not ret:
            break
        frames.append(bgr[:, :, ::-1].copy())
    cap.release()
    return frames


@pytest.mark.skipif(not SAMPLE_VIDEO.exists(), reason="sample video not present")
def test_survives_real_h264_crf18_roundtrip(tmp_path):
    key = CreatorKey.generate()
    signer = FrameSigner(key, "whitehouse.gov", "compression-test")
    sig = signer.sign_frame(Image.fromarray(np.zeros((16, 16, 3), dtype=np.uint8)), 0, 0.0)

    real_frames = _load_sample_frames(16)
    assert real_frames, "could not read any frames from the sample video"

    encoded = [pc.overlay_on_frame(Image.fromarray(f), sig) for f in real_frames]
    encoded_arrs = [np.array(im) for im in encoded]

    decoded = _ffmpeg_roundtrip(encoded_arrs, tmp_path)
    assert len(decoded) == len(encoded_arrs)

    for i, bgr in enumerate(decoded):
        recovered = pc.decode_from_bgr(bgr)
        assert recovered == sig, f"frame {i} failed to decode after real H.264 compression"
