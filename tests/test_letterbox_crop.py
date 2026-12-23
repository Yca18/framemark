"""P6: letterbox / pillarbox bars are cropped off before hashing (roadmap P6, threat-model §4).

A landscape video padded into 1080x1920 (TikTok, Reels) changed every pHash and failed on
every frame. ``framemark.bars`` finds stable uniform bars on the first frames and crops them;
dark scenes must not be mistaken for bars.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from click.testing import CliRunner

from framemark import edgestrip
from framemark.bars import BarCropper, detect_bars
from framemark.keys import CreatorKey
from framemark.segment_playback import SegmentPlayback
from framemark.segments import SegmentManifest, SegmentStreamVerifier, compute_phash

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def _clip(n=40, h=360, w=640, seed=0) -> list[np.ndarray]:
    """Smooth, distinct, slowly moving frames (realistic enough for pHash and x264)."""
    rng = np.random.default_rng(seed)
    base = cv2.resize(rng.integers(30, 220, (18, 32, 3)).astype(np.uint8), (w * 2, h),
                      interpolation=cv2.INTER_CUBIC)
    return [np.ascontiguousarray(base[:, i * 8:i * 8 + w]) for i in range(n)]


def _pad(frames, top=0, bottom=0, left=0, right=0, color=(0, 0, 0)):
    return [cv2.copyMakeBorder(f, top, bottom, left, right, cv2.BORDER_CONSTANT, value=color)
            for f in frames]


def _noisy(frames, sigma=1.5, seed=1):
    rng = np.random.default_rng(seed)
    return [np.clip(f + rng.normal(0, sigma, f.shape), 0, 255).astype(np.uint8) for f in frames]


@pytest.fixture(scope="module")
def key():
    return CreatorKey.generate()


@pytest.fixture(scope="module")
def signed(key):
    frames = _clip()
    m = SegmentManifest.build(key, "studio.example", "ep1", [compute_phash(f) for f in frames])
    return frames, m


def _pass_rate(manifest, frames, **kw) -> float:
    sv = SegmentStreamVerifier(manifest, **kw)
    return sum(sv.check(f).valid for f in frames) / len(frames)


# -- detection ----------------------------------------------------------------

def test_detects_letterbox_and_pillarbox_any_flat_colour():
    f = _clip(1)[0]
    lb = detect_bars(_noisy(_pad([f], top=140, bottom=140))[0])
    assert (lb.top, lb.bottom, lb.left, lb.right) == pytest.approx((140, 140, 0, 0), abs=2)
    pb = detect_bars(_noisy(_pad([f], left=200, right=200, color=(40, 90, 200)))[0])
    assert (pb.top, pb.bottom, pb.left, pb.right) == pytest.approx((0, 0, 200, 200), abs=2)
    assert detect_bars(f) is None


def test_dark_scene_is_not_cropped():
    """Night footage: dark, noisy surround with a moving bright object. Not bars."""
    rng = np.random.default_rng(3)
    frames = []
    for i in range(20):
        f = np.clip(rng.normal(12, 3, (360, 640, 3)), 0, 255).astype(np.uint8)
        cv2.circle(f, (200 + i * 10, 150 + i * 3), 60, (200, 180, 160), -1)
        frames.append(f)
    c = BarCropper()
    out = [c.apply(f) for f in frames]
    assert c.crop is None
    assert all(o.shape == f.shape for o, f in zip(out, frames))


def test_static_black_surround_off_centre_is_not_cropped():
    """A still, perfectly black frame with an off-center subject: uneven 'bars' aren't bars."""
    f = np.zeros((360, 640, 3), np.uint8)
    f[40:200, 300:600] = _clip(1, 160, 300)[0]
    c = BarCropper()
    for _ in range(12):
        c.apply(f)
    assert c.crop is None


def test_bars_must_be_stable_across_frames():
    """A frame that happens to look letterboxed among frames that don't: no crop."""
    clip = _clip(12)
    frames = clip[:3] + _pad(clip[3:4], top=60, bottom=60) + clip[4:]
    frames = [cv2.resize(f, (640, 360)) for f in frames]
    c = BarCropper()
    for f in frames:
        c.apply(f)
    assert c.crop is None


def test_black_fade_in_does_not_block_detection():
    clip = _pad(_clip(20), top=140, bottom=140)
    frames = [np.zeros_like(clip[0])] * 5 + clip
    c = BarCropper()
    for f in frames:
        c.apply(f)
    assert c.crop is not None and c.crop.top == pytest.approx(140, abs=2)
    assert "cropped 280 px bars" in c.describe()


# -- verification ---------------------------------------------------------------

def test_letterboxed_and_pillarboxed_renditions_pass(signed):
    frames, m = signed
    letter = _noisy(_pad(frames, top=140, bottom=140))
    pillar = _noisy(_pad(frames, left=220, right=220, color=(250, 250, 250)))
    assert _pass_rate(m, letter, autocrop=False) < 0.5         # the bug
    assert _pass_rate(m, letter) == 1.0
    assert _pass_rate(m, pillar) == 1.0
    assert _pass_rate(m, frames) == 1.0                         # unpadded still passes


def test_bars_in_the_signed_picture_are_not_cropped(key):
    """Space footage: black above and below the subject, in the picture as signed. The bars
    look like padding, but only the full frame matches the manifest, so nothing is cropped
    (the NASA Earth clip failed on every frame, untouched, 2026-12-07)."""
    frames = _noisy(_pad(_clip(), top=140, bottom=140))
    m = SegmentManifest.build(key, "studio.example", "space", [compute_phash(f) for f in frames])
    sv = SegmentStreamVerifier(m)
    assert sum(sv.check(f).valid for f in frames) == len(frames)
    assert sv.crop_text == ""
    # A platform's padding around such a video is still cropped.
    inner = _noisy(_clip(seed=4))
    m2 = SegmentManifest.build(key, "studio.example", "plain", [compute_phash(f) for f in inner])
    sv2 = SegmentStreamVerifier(m2)
    assert sum(sv2.check(f).valid for f in _pad(inner, top=140, bottom=140)) == len(inner)
    assert "cropped 280 px bars" in sv2.crop_text


def test_crop_does_not_make_other_footage_pass(signed):
    _, m = signed
    other = _pad(_clip(seed=9), top=140, bottom=140)
    assert _pass_rate(m, other) == 0.0


def test_playback_crops_before_reading_tags(key):
    frames = _clip()
    m = SegmentManifest.build(key, "studio.example", "ep2", [compute_phash(f) for f in frames])
    tagged = [edgestrip.embed_bits(f, m.tag_for(i).to_bits()) for i, f in enumerate(frames)]
    m = SegmentManifest.build(key, "studio.example", "ep2", [compute_phash(f) for f in tagged])
    pb = SegmentPlayback(m)
    res = [pb.check_rgb(f) for f in _pad(tagged, top=140, bottom=140)]
    assert all(r.check.valid for r in res)
    assert res[-1].marker_kind == "edgestrip"
    assert "cropped 280 px bars" in pb.crop_text


def test_cropping_cost_is_small():
    """Sampling a few 1080x1920 frames, then slicing: well under a pHash per frame."""
    f = _pad([cv2.resize(_clip(1)[0], (1080, 608))], top=656, bottom=656)[0]
    c = BarCropper()
    t0 = time.perf_counter()
    for _ in range(300):
        c.apply(f)
    per_frame = (time.perf_counter() - t0) / 300
    t0 = time.perf_counter()
    for _ in range(5):
        compute_phash(f)
    phash = (time.perf_counter() - t0) / 5
    assert c.crop is not None
    assert per_frame < phash / 5, (per_frame, phash)


# -- real codec, CLI --------------------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_cli_verifies_tiktok_style_letterbox(tmp_path: Path, key, monkeypatch):
    from framemark.cli import cli

    frames, m = _clip(), None
    src = tmp_path / "src.mp4"
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", "640x360", "-r", "30", "-i", "pipe:0", "-c:v", "libx264", "-crf", "18",
                          "-pix_fmt", "yuv420p", str(src)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    assert p.wait() == 0
    cap, decoded = cv2.VideoCapture(str(src)), []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        decoded.append(bgr[:, :, ::-1].copy())
    m = SegmentManifest.build(key, "studio.example", "ep3", [compute_phash(f) for f in decoded])
    seg = tmp_path / "v.segments.json"
    m.save(seg)
    social = tmp_path / "social.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf",
                    "scale=1080:608,pad=1080:1920:0:656:black", "-c:v", "libx264", "-crf", "28",
                    "-pix_fmt", "yuv420p", str(social)], check=True)
    pem = tmp_path / "pub.pem"
    pem.write_bytes(key.public_key.to_pem())
    monkeypatch.setenv("FRAMEMARK_HOME", str(tmp_path / "home"))
    r = CliRunner().invoke(cli, ["verify", str(social), "-s", str(seg), "-k", str(pem), "-v"])
    assert "cropped" in r.output and "px bars" in r.output, r.output
    assert r.exit_code == 0, r.output


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
@pytest.mark.parametrize("style,via", [("edgestrip", "via tag"), ("dctmark", "via segment-tag")])
def test_cli_verifies_a_video_signed_with_bars_in_the_picture(tmp_path: Path, key, monkeypatch, style, via):
    """Signed with `framemark sign`, verified untouched and after a platform-style
    re-encode: the black bands were in the signed picture, so they stay. Untouched, the tag
    reads on the full frame; at 640x360 and CRF 28 frames are found by pHash."""
    from framemark.cli import cli

    src = tmp_path / "space.mp4"
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", "640x360", "-r", "30", "-i", "pipe:0", "-c:v", "libx264", "-crf", "18",
                          "-pix_fmt", "yuv420p", str(src)], stdin=subprocess.PIPE)
    for f in _pad([cv2.resize(f, (640, 240)) for f in _clip(60)], top=60, bottom=60):
        p.stdin.write(np.ascontiguousarray(f).tobytes())
    p.stdin.close()
    assert p.wait() == 0
    pem = tmp_path / "key.pem"
    pem.write_bytes(key.to_pem())
    pub = tmp_path / "pub.pem"
    pub.write_bytes(key.public_key.to_pem())
    monkeypatch.setenv("FRAMEMARK_HOME", str(tmp_path / "home"))
    signed = tmp_path / "signed.mp4"
    r = CliRunner().invoke(cli, ["sign", str(src), "-k", str(pem), "--creator-id", "studio.example",
                                 "-o", str(signed), "--style", style, "--no-anchor", "--no-publish", "--no-c2pa"])
    assert r.exit_code == 0, r.output
    seg = tmp_path / "signed.mp4.segments.json"
    if not seg.exists():
        seg = next(tmp_path.glob("*.segments.json"))
    re = tmp_path / "re.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(signed), "-map_metadata", "-1", "-c:v", "libx264",
                    "-crf", "28", "-pix_fmt", "yuv420p", str(re)], check=True)
    for video in (signed, re):
        r = CliRunner().invoke(cli, ["verify", str(video), "-s", str(seg), "-k", str(pub), "-v"])
        assert r.exit_code == 0, (video.name, r.output)
        assert "px bars" not in r.output, r.output
        if video == signed:                  # the tag reads on the full frame, where it was embedded
            assert via in r.output, r.output
