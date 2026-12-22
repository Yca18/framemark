"""The extension reads the dctmark tag on frames smaller than its 512x288 grid, as Python does.

dctmark reads every frame on a fixed 512x288 grid (``dctmark.CANON_W`` x ``CANON_H``), resized
with OpenCV's ``INTER_AREA``. A 4:3 frame at 360p is 480 wide, narrower than the grid, and a
240p frame is shorter. ``INTER_AREA`` only averages areas when it shrinks both ways; otherwise
OpenCV resizes linearly with area-mode weights. The WASM core used to refuse those frames, so the
badge never saw a tag on 4:3 video at 360p, which YouTube serves often, while ``framemark verify``
read the same file by its tag. The tag is only a hint (the frame's hashes still have to match the
manifest), and these tests also check that unmarked frames at those sizes read no tag.
"""

from __future__ import annotations

import ctypes
import json
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from framemark import dctmark
from framemark.frametag import FrameTag
from tests.test_extension_parity import FRAMES, native, wasm  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
NODE = shutil.which("node")
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
TAG = FrameTag(0x4A3B, 7)
MIN_TAG_FRAMES = 3                  # capture.MIN_TAG_FRAMES: reads before anything is looked up

# Below the grid on one side or both: 4:3 at 360p (480 wide, and 482 from a 642x480 master with
# scale=-2:360), 4:3 and 16:9 at 240p, and one pixel short of the grid each way.
SMALL = [(480, 360), (482, 360), (320, 240), (426, 240), (511, 288), (512, 287), (640, 240)]


def _marked_4x3() -> np.ndarray:
    """A 960x720 picture (the pillarboxed fixture frame without its bars) carrying TAG."""
    pic = np.ascontiguousarray(FRAMES["apollo_1280x720_pillarbox"][:, 160:1120])
    return dctmark.embed_bits(pic, TAG.to_bits())


def _native_soft(lib, rgb: np.ndarray) -> list[float] | None:
    h, w = rgb.shape[:2]
    rgb = np.ascontiguousarray(rgb)
    out = (ctypes.c_double * 64)()
    rc = lib.fm_soft_bits(rgb.ctypes.data_as(ctypes.c_void_p), w * 3, 3, w, h, out)
    return list(out) if rc == 0 else None


def _assert_soft_matches(name: str, got: list[float] | None, rgb: np.ndarray) -> None:
    """test_extension_parity's rule: within 1e-3, every sign not within 1e-3 of zero, same tag."""
    want = dctmark.soft_bits(rgb)
    assert got is not None, f"{name}: no soft bits"
    soft = np.asarray(got)
    assert soft == pytest.approx(want, abs=1e-3), name
    sure = np.abs(want) > 1e-3
    assert ((soft > 0) == (want > 0))[sure].all(), name
    assert FrameTag.from_bits((soft > 0).astype(np.uint8)) == dctmark.decode_tag_rgb(rgb), name


def _scan(wasm_path: Path, frames: list[np.ndarray], tmp_path: Path) -> list[dict]:
    """Each frame's soft bits and scanTag read from the WASM core in node (scantag.mjs)."""
    h, w = frames[0].shape[:2]
    raw, spec = tmp_path / "frames.rgb", tmp_path / "frames.json"
    raw.write_bytes(b"".join(np.ascontiguousarray(f).tobytes() for f in frames))
    spec.write_text(json.dumps({"path": str(raw), "width": w, "height": h, "count": len(frames)}))
    p = subprocess.run([NODE, str(EXT / "tests" / "scantag.mjs"), str(spec), str(wasm_path)],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)["frames"]


@pytest.mark.parametrize("size", SMALL, ids=[f"{w}x{h}" for w, h in SMALL])
def test_native_soft_bits_below_the_grid_match_python(native, size):  # noqa: F811
    small = cv2.resize(_marked_4x3(), size, interpolation=cv2.INTER_AREA)
    _assert_soft_matches(f"{size}", _native_soft(native, small), small)
    assert dctmark.decode_tag_rgb(small) == TAG


def test_native_soft_bits_of_a_tiny_frame_match_python(native):  # noqa: F811
    """No smallest size: Python reads any frame, and so does the core (a CRC still has to pass)."""
    tiny = cv2.resize(_marked_4x3(), (16, 12), interpolation=cv2.INTER_AREA)
    _assert_soft_matches("16x12", _native_soft(native, tiny), tiny)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_wasm_soft_bits_below_the_grid_match_python(wasm, tmp_path):  # noqa: F811
    for size in SMALL:
        small = cv2.resize(_marked_4x3(), size, interpolation=cv2.INTER_AREA)
        [got] = _scan(wasm, [small], tmp_path)
        _assert_soft_matches(f"{size}", got["soft"], small)
        assert got["tag"] == [TAG.video_tag, TAG.frame_number], size


def _sample(n: int, size: tuple[int, int]) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(SAMPLE))
    out = []
    while len(out) < n:
        ok, bgr = cap.read()
        if not ok:
            break
        out.append(cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)[:, :, ::-1].copy())
    cap.release()
    return out


def _platform_copy(frames: list[np.ndarray], tmp_path: Path, scale: str, crf: int = 28) -> list[np.ndarray]:
    """A master at CRF 18, then a platform-style re-encode with `-vf scale=...`, decoded."""
    h, w = frames[0].shape[:2]
    a, b = tmp_path / "master.mp4", tmp_path / "copy.mp4"
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{w}x{h}", "-r", "30", "-i", "pipe:0", "-c:v", "libx264",
                          "-crf", "18", "-pix_fmt", "yuv420p", str(a)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(np.ascontiguousarray(f).tobytes())
    p.stdin.close()
    assert p.wait() == 0
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(a), "-vf", f"scale={scale}", "-c:v", "libx264",
                    "-crf", str(crf), "-pix_fmt", "yuv420p", str(b)], check=True)
    cap = cv2.VideoCapture(str(b))
    out = []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        out.append(bgr[:, :, ::-1].copy())
    cap.release()
    return out


def _python_reads(frames: list[np.ndarray]) -> list[list[int] | None]:
    acc = dctmark.TagAccumulator()
    return [None if t is None else [t.video_tag, t.frame_number] for t in map(acc.push_rgb, frames)]


@pytest.mark.skipif(NODE is None or not HAS_FFMPEG or not SAMPLE.exists(), reason="needs node, ffmpeg and the sample")
@pytest.mark.parametrize("master", [(642, 480), (960, 720)], ids=["642x480", "960x720"])
def test_4x3_at_360p_reads_its_tag_in_the_browser_as_in_python(wasm, tmp_path, master):  # noqa: F811
    """The reported case: a 4:3 master signed with dctmark, re-encoded to 360p at CRF 28. Two
    seconds of it: the tag is weaker than at 16:9 360p (fewer pixels carry it), and Python
    misses it on some of the first frames too."""
    marked = [dctmark.embed_bits(f, TAG.to_bits()) for f in _sample(60, master)]
    copy = _platform_copy(marked, tmp_path, "-2:360")
    assert copy[0].shape[0] == 360 and copy[0].shape[1] < dctmark.CANON_W
    want = [TAG.video_tag, TAG.frame_number]
    python = _python_reads(copy)
    assert python.count(want) >= len(copy) // 2 and all(t in (None, want) for t in python)
    browser = [f["tag"] for f in _scan(wasm, copy, tmp_path)]
    assert browser == python
    assert browser.count(want) >= MIN_TAG_FRAMES


@pytest.mark.skipif(NODE is None or not HAS_FFMPEG or not SAMPLE.exists(), reason="needs node, ffmpeg and the sample")
@pytest.mark.parametrize("scale", ["-2:360", "-2:240"])
def test_unmarked_4x3_below_the_grid_reads_no_tag(wasm, tmp_path, scale):  # noqa: F811
    """No false reads: the same footage without a tag reads none, in the browser or in Python."""
    copy = _platform_copy(_sample(60, (960, 720)), tmp_path, scale)
    assert _python_reads(copy) == [None] * len(copy)
    got = _scan(wasm, copy, tmp_path)
    assert all(f["soft"] is not None for f in got)      # the frames are read, and carry no tag
    assert [f["tag"] for f in got] == [None] * len(copy)
