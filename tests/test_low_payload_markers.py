"""dctmark / edgestrip tag markers, the player HUD, and the CLI segment styles.

The ffmpeg tests re-encode at CRF 28 and downscale to 360p, i.e. a *second*
lossy generation like a platform transcode -- the case chromawave and
pixelcode fail (see scripts/bench_markers.py / docs/verification-markers.md).
"""

import shutil
import subprocess
from pathlib import Path

import click.testing
import cv2
import numpy as np
import pytest

from framemark import chromawave, dctmark, edgestrip, hud
from framemark.cli import cli
from framemark.frametag import FrameTag
from framemark.keys import CreatorKey

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _sample_frames(n: int, size=(1280, 720)) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(SAMPLE))
    out = []
    while len(out) < n:
        ok, bgr = cap.read()
        if not ok:
            break
        out.append(cv2.resize(bgr, size, interpolation=cv2.INTER_CUBIC)[:, :, ::-1].copy())
    cap.release()
    return out


def _synthetic(h=360, w=640, seed=0):
    rng = np.random.default_rng(seed)
    small = rng.integers(30, 220, (9, 16, 3)).astype(np.uint8)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


def _roundtrip(frames, tmp_path: Path, crf=18, scale=None) -> list[np.ndarray]:
    h, w = frames[0].shape[:2]
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{w}x{h}", "-r", "30", "-i", "pipe:0", "-c:v", "libx264",
                          "-crf", "18", "-pix_fmt", "yuv420p", str(a)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(np.ascontiguousarray(f).tobytes())
    p.stdin.close()
    assert p.wait() == 0
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(a)]
    if scale:
        cmd += ["-vf", f"scale={scale}"]
    subprocess.run(cmd + ["-c:v", "libx264", "-crf", str(crf), "-pix_fmt", "yuv420p", str(b)],
                   check=True)
    cap = cv2.VideoCapture(str(b))
    out = []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        out.append(bgr[:, :, ::-1].copy())
    return out


@pytest.mark.parametrize("mod", [dctmark, edgestrip])
def test_tag_roundtrip_lossless(mod):
    img = _synthetic()
    tag = FrameTag(0xBEEF, 4242)
    assert mod.decode_tag_rgb(mod.embed_bits(img, tag.to_bits())) == tag
    assert mod.decode_tag_rgb(img) is None


@pytest.mark.parametrize("mod", [dctmark, edgestrip])
def test_tag_survives_resize(mod):
    img = _synthetic(720, 1280)
    tag = FrameTag(7, 99)
    marked = mod.embed_bits(img, tag.to_bits())
    small = cv2.resize(marked, (640, 360), interpolation=cv2.INTER_AREA)
    assert mod.decode_tag_rgb(small) == tag


def test_dctmark_distortion_stays_small():
    img = _synthetic(720, 1280)
    marked = dctmark.embed_bits(img, FrameTag(1, 2).to_bits())
    mse = np.mean((marked.astype(float) - img) ** 2)
    assert 10 * np.log10(255 ** 2 / mse) > 36


def test_edgestrip_footprint_is_small():
    x0, y0, x1, y1 = edgestrip.strip_bbox(1280, 720)
    assert (x1 - x0) * (y1 - y0) / (1280 * 720) < 0.012


def _faint_strip(rgb: np.ndarray, tag: FrameTag, lo: int = 126, hi: int = 130) -> np.ndarray:
    """A strip carrying a CRC-valid *tag* at almost no contrast: what a chance read off ordinary
    picture content looks like (paired cells a few luma levels apart)."""
    marked = edgestrip.embed_bits(rgb, tag.to_bits()).astype(np.int16)
    y0 = edgestrip.strip_bbox(rgb.shape[1], rgb.shape[0])[1]
    band = marked[y0:]
    band[band == 200], band[band == 24] = hi, lo
    return marked.astype(np.uint8)


def test_edgestrip_ignores_a_faint_chance_read():
    """A stray CRC pass off unmarked pixels must not count as a tag (CI flake on PR #84: one
    frame of a re-encoded dctmark video read as another video's edgestrip tag and failed the
    video).  Real strips keep >= 90 luma levels between paired cells; chance reads < 1."""
    frame = _synthetic()
    assert edgestrip.decode_tag_rgb(_faint_strip(frame, FrameTag(0x1234, 3686384))) is None
    assert edgestrip.decode_tag_rgb(edgestrip.embed_bits(frame, FrameTag(0x1234, 7).to_bits())) \
        == FrameTag(0x1234, 7)


def test_faint_stray_tag_does_not_fail_a_genuine_dctmark_frame():
    from framemark.segment_playback import SegmentPlayback
    from framemark.segments import SegmentManifest, compute_phash
    from framemark.frametag import video_tag
    # Frame 2's own pixels happen to read as another video's tag; they are what was signed.
    stray = FrameTag(video_tag("example.com", "clip") ^ 0x0101, 3686384)
    frames = [_synthetic(seed=i) for i in range(4)]
    frames[2] = _faint_strip(frames[2], stray)
    m = SegmentManifest.build(CreatorKey.generate(), "example.com", "clip",
                              [compute_phash(f) for f in frames], segment_frames=30)
    pb = SegmentPlayback(m)
    checks = [pb.check_rgb(f) for f in frames]
    assert all(c.check.valid for c in checks), [c.debug_label for c in checks]
    assert pb.foreign_frames == 0


@pytest.mark.skipif(not (HAS_FFMPEG and SAMPLE.exists()), reason="needs ffmpeg + sample")
@pytest.mark.parametrize("mod", [dctmark, edgestrip])
def test_tag_survives_platform_reencode(mod, tmp_path):
    frames = _sample_frames(16)
    if mod is dctmark:
        # dctmark carries the segment index: constant across the segment, and
        # the verifier soft-combines consecutive frames (TagAccumulator).
        want = [FrameTag(5, 3)] * len(frames)
    else:
        want = [FrameTag(5, i) for i in range(len(frames))]
    marked = [mod.embed_bits(f, t.to_bits()) for f, t in zip(frames, want)]
    decoded = _roundtrip(marked, tmp_path, crf=28, scale="640:360")
    if mod is dctmark:
        acc = dctmark.TagAccumulator()
        got = [acc.push_rgb(f) for f in decoded]
    else:
        got = [mod.decode_tag_rgb(f) for f in decoded]
    assert not any(g is not None and g != w for g, w in zip(got, want)), "wrong tag decoded"
    ok = sum(g == w for g, w in zip(got, want))
    assert ok >= len(decoded) - 2, f"{mod.__name__}: {ok}/{len(decoded)}"


def test_accumulator_recovers_weak_frames():
    rng = np.random.default_rng(1)
    tag = FrameTag(9, 2)
    signal = np.where(tag.to_bits() == 1, 1.0, -1.0)
    acc = dctmark.TagAccumulator(8)
    results = [acc.push_soft(signal + rng.normal(0, 0.8, 64)) for _ in range(8)]
    assert results[-1] == tag
    # A new segment's payload takes over once its frames dominate the window.
    new = FrameTag(9, 3)
    s2 = np.where(new.to_bits() == 1, 1.0, -1.0)
    results = [acc.push_soft(s2 * 5) for _ in range(3)]
    assert results[-1] == new


# -- HUD -------------------------------------------------------------------------

def test_status_states():
    S = hud.Status.from_counts
    assert S(checked=0, invalid=0, unread=0, creator=None).state == "pending"
    assert S(checked=0, invalid=0, unread=100, creator=None).state == "unsigned"
    assert S(checked=100, invalid=0, unread=1, creator="a").state == "verified"
    assert S(checked=100, invalid=0, unread=20, creator="a").state == "warning"
    assert S(checked=100, invalid=1, unread=0, creator="a").state == "invalid"
    assert S(checked=100, invalid=0, unread=0, creator="a", seal_valid=False).state == "invalid"
    assert "studio" in S(checked=5, invalid=0, unread=0, creator="studio").ascii_text()


def test_compose_puts_status_below_frame():
    frame = np.full((90, 160, 3), 77, np.uint8)
    out = hud.compose(frame, hud.Status("verified", "x"))
    assert out.shape == (90 + hud.BAR_H, 160, 3)
    assert np.array_equal(out[:90], frame)


def test_hide_markers_only_touches_marker_region():
    rng = np.random.default_rng(0)
    frame = cv2.GaussianBlur(rng.integers(0, 255, (360, 640, 3), dtype=np.uint8), (0, 0), 6)
    frame[-chromawave.SEAL_DIAMETER - 10:, -chromawave.SEAL_DIAMETER - 10:] = (255, 0, 255)
    out = hud.hide_markers(frame, "chromawave")
    x0, y0, x1, y1 = hud.marker_regions("chromawave", 640, 360)[0]
    changed = np.any(out != frame, axis=2)
    ys, xs = np.nonzero(changed)
    assert ys.min() >= y0 and xs.min() >= x0
    assert hud.hide_markers(frame, None) is frame

    strip = edgestrip.embed_bits(frame, FrameTag(1, 1).to_bits())
    hidden = hud.hide_markers(strip, "edgestrip")
    assert edgestrip.decode_tag_rgb(hidden[:, :, ::-1][:, :, ::-1]) is None


# -- CLI ---------------------------------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
@pytest.mark.parametrize("style", ["edgestrip", "dctmark", "phash"])
def test_cli_sign_and_verify_segment_styles(tmp_path, style):
    src = tmp_path / "in.mp4"
    w, h = 640, 360
    writer = cv2.VideoWriter(str(src), cv2.VideoWriter_fourcc(*"mp4v"), 30, (w, h))
    for i in range(20):
        writer.write(_synthetic(h, w, seed=i)[:, :, ::-1])
    writer.release()
    key = CreatorKey.generate()
    priv = tmp_path / "k.pem"
    key.save(priv)
    out = tmp_path / "signed.mp4"
    runner = click.testing.CliRunner()
    r = runner.invoke(cli, ["sign", str(src), "-k", str(priv), "--creator-id", "studio.example",
                            "-o", str(out), "--style", style])
    assert r.exit_code == 0, r.output
    assert out.with_suffix(".segments.json").exists()

    pub = tmp_path / "k.pub.pem"
    key.public_key.save(pub)
    r = runner.invoke(cli, ["verify", str(out), "--key", str(pub)])
    assert r.exit_code == 0, r.output
    assert "PASS" in r.output
    # Without --key or --registry nothing checked who owns the embedded key: intact, UNVERIFIED.
    r = runner.invoke(cli, ["verify", str(out)])
    assert r.exit_code == 3 and "UNVERIFIED" in r.output, r.output

    # Without the sidecar the manifest is still found in the MP4 metadata.
    out.with_suffix(".segments.json").unlink()
    r = runner.invoke(cli, ["verify", str(out), "--key", str(pub)])
    assert r.exit_code == 0, r.output
