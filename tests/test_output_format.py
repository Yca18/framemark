"""Signed videos must play everywhere: H.264 High profile, 4:2:0.

Piping RGB frames into libx264 without ``-pix_fmt`` gave High 4:4:4 Predictive (yuv444p), which
QuickTime, Safari, iOS and many browsers and TVs can't play, and which some platforms refuse on
upload. The marks are in luma (dctmark) or the frame edge (edgestrip), so 4:2:0 chroma
subsampling must not stop the video from verifying."""

from __future__ import annotations

import json
import shutil
import subprocess

import cv2
import numpy as np
import pytest
from click.testing import CliRunner

from framemark.cli import cli
from framemark.keys import CreatorKey

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="needs ffmpeg")


def _video(path, frames=45, size=(640, 360), fps=15.0):
    rng = np.random.default_rng(1)
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
    for _ in range(frames):
        small = rng.integers(30, 220, (9, 16, 3)).astype(np.uint8)
        w.write(cv2.resize(small, size, interpolation=cv2.INTER_CUBIC))
    w.release()


def _probe(path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=pix_fmt,profile", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["streams"][0]


@pytest.fixture
def env(tmp_path, monkeypatch):
    for var in ("FRAMEMARK_REGISTRY_URL", "FRAMEMARK_LOG_PUBLIC_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FRAMEMARK_HOME", str(tmp_path / "home"))
    key = CreatorKey.generate()
    key.save(tmp_path / "k.pem")
    key.public_key.save(tmp_path / "k.pub.pem")
    return tmp_path


def _sign(env, src, style, out):
    r = CliRunner().invoke(cli, ["sign", str(src), "-k", str(env / "k.pem"), "--creator-id", "example.com",
                                 "--style", style, "-o", str(out), "--no-anchor"])
    assert r.exit_code == 0, r.output


@pytest.mark.parametrize("style", ["dctmark", "edgestrip"])
def test_signed_video_is_widely_playable_420_and_still_verifies(env, style):
    src, out = env / "in.mp4", env / f"{style}.mp4"
    _video(src)
    _sign(env, src, style, out)
    fmt = _probe(out)
    assert fmt["pix_fmt"] == "yuv420p", fmt
    assert "4:4:4" not in fmt.get("profile", ""), fmt
    r = CliRunner().invoke(cli, ["verify", str(out), "--key", str(env / "k.pub.pem")])
    assert r.exit_code == 0 and "PASS" in r.output, r.output


def test_odd_sized_frames_keep_444_rather_than_being_resized():
    """4:2:0 can't represent odd dimensions. Real H.264 sources are even-sized (ffmpeg itself
    rounds them), so this is only a guard: don't ask x264 for 4:2:0 there."""
    from framemark.segment_sign import video_format_args
    assert video_format_args(854, 480) == ["-pix_fmt", "yuv420p", "-profile:v", "high"]
    assert video_format_args(641, 360) == [] and video_format_args(640, 361) == []
