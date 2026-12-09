"""scripts/bench_sign.py times the style it is asked for (docs/verification-markers.md, Signing speed)."""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _bench():
    spec = importlib.util.spec_from_file_location("bench_sign", ROOT / "scripts" / "bench_sign.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _clip(path: Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=30", "-frames:v", "40", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(path)], check=True)


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg and ffprobe")
@pytest.mark.parametrize("style", ["dctmark", "edgestrip"])
def test_bench_times_the_style_it_is_given(tmp_path, style):
    bench = _bench()
    src = tmp_path / "src.mp4"
    _clip(src)
    args = argparse.Namespace(video=src, frames=40, heights=[180], workers=[1, 2],
                              codecs=["libx264:medium"], encoders=["libx264:medium"], repeat=1,
                              style=style)
    res = bench.run(args)

    assert res["style"] == style
    row = res["results"][0]
    assert f"{style} embed" in row["stages_ms_per_frame"]
    other = {"dctmark": "edgestrip", "edgestrip": "dctmark"}[style]
    assert f"{other} embed" not in row["stages_ms_per_frame"]
    assert all(r["intact"] and r["identical"] for r in row["runs"])
    assert all(r["style"] == style for r in row["runs"])
    assert f"| {style} |" in bench.to_markdown(res)
