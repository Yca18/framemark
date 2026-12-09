"""framemark-viewer verifies segment-manifest videos (dctmark / edgestrip / phash).

Runs headless: ViewerSession holds the viewer's verification state without a Tk window.
"""

import shutil

import click.testing
import cv2
import numpy as np
import pytest

from framemark import dctmark, edgestrip, hud
from framemark.cli import cli
from framemark.frametag import FrameTag
from framemark.identity import DomainVerifyResult, DomainVerifyStatus
from framemark.keys import CreatorKey
from framemark.segments import SegmentManifest, compute_phash
from framemark.viewer import ViewerSession

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
CID = "studio.example"
SEG = 10


def _frames(n: int, h=360, w=640) -> list[np.ndarray]:
    """Distinct smooth RGB frames (each has its own pHash)."""
    rng = np.random.default_rng(0)
    return [cv2.resize(rng.integers(30, 220, (9, 16, 3)).astype(np.uint8), (w, h),
                       interpolation=cv2.INTER_CUBIC) for _ in range(n)]


def _sign(style: str, key: CreatorKey, n: int = 30):
    """Mark frames like `framemark sign --style <style>`; return (BGR frames, manifest)."""
    vtag = SegmentManifest.build(key, CID, "ep1", [0]).video_tag
    out = []
    for i, rgb in enumerate(_frames(n)):
        if style == "dctmark":
            rgb = dctmark.embed_bits(rgb, FrameTag(vtag, i // SEG).to_bits())
        elif style == "edgestrip":
            rgb = edgestrip.embed_bits(rgb, FrameTag(vtag, i).to_bits())
        out.append(rgb)
    manifest = SegmentManifest.build(key, CID, "ep1", [compute_phash(f) for f in out],
                                     fps=30, segment_frames=SEG)
    return [np.ascontiguousarray(f[:, :, ::-1]) for f in out], manifest


def _verified(cid, key):
    return DomainVerifyResult(DomainVerifyStatus.VERIFIED, cid)


@pytest.fixture(scope="module")
def key():
    return CreatorKey.generate()


def _play(session: ViewerSession, frames) -> list[str]:
    details = []
    for bgr in frames:
        session.process(bgr)
        details.append(session.status().text())
    session.finish()
    session.wait_for_identity(5)
    return details


@pytest.mark.parametrize("style,method,kind", [("dctmark", "segment-tag", "dctmark"),
                                               ("edgestrip", "tag", "edgestrip"),
                                               ("phash", "phash", None)])
def test_segment_video_verifies(key, style, method, kind):
    frames, manifest = _sign(style, key)
    s = ViewerSession(segments=manifest, identity_check=_verified)
    assert s.creator_id == CID and s.public_key.to_base64() == key.public_key.to_base64()
    texts = _play(s, frames)
    assert texts[-1].startswith(f"✓ Signed by {CID}")
    assert f"frame {len(frames) - 1} via {method}" in texts[-1]
    assert s.marker_kind == kind
    assert s.invalid_count == 0 and s.unread_count == 0 and s.content_frames == len(frames)
    end = s.status()
    assert s.seal_valid is True and end.state == "verified"
    assert "reached last signed frame" in end.text()
    # Key taken from the manifest, then checked for identity like the player does.
    assert s.domain_result is not None and s.domain_result.status == DomainVerifyStatus.VERIFIED


def test_trimmed_segment_video_fails(key):
    frames, manifest = _sign("dctmark", key)
    s = ViewerSession(segments=manifest, identity_check=_verified)
    texts = _play(s, frames[:20])
    assert texts[-1].startswith("✓ Signed by")          # fine while playing...
    end = s.status()
    assert s.seal_valid is False and end.state == "invalid"   # ...but the end is missing
    assert "TRIMMED (last signed frame not seen)" in end.text()


def test_tampered_manifest_or_wrong_key_fails(key):
    frames, manifest = _sign("phash", key)
    bad = SegmentManifest.from_dict(manifest.to_dict())
    bad.segments[1].phashes[3] ^= 1
    s = ViewerSession(segments=bad, identity_check=_verified)
    assert s.segments is None and s.status().state == "invalid"
    assert s.status().detail.startswith("manifest:")

    s = ViewerSession(public_key=CreatorKey.generate().public_key, segments=manifest,
                      identity_check=_verified)
    assert s.status().state == "invalid"


def test_swapped_frame_content_fails(key):
    frames, manifest = _sign("edgestrip", key)
    # Frame 12 keeps its edge-strip tag but gets other pixels.
    other = np.full(frames[0].shape, 128, np.uint8)
    forged = edgestrip.embed_bits(other,
                                  FrameTag(manifest.video_tag, 12).to_bits())[:, :, ::-1]
    frames[12] = np.ascontiguousarray(forged)
    s = ViewerSession(segments=manifest, identity_check=_verified)
    texts = _play(s, frames)
    assert any("content_mismatch at frame 12" in t for t in texts)
    assert s.status().state == "invalid"


def test_edgestrip_marker_hidden_and_shown(key):
    frames, manifest = _sign("edgestrip", key, n=3)
    s = ViewerSession(segments=manifest, identity_check=_verified)
    s.process(frames[0])
    assert s.marker_kind == "edgestrip"
    hidden = hud.hide_markers(frames[0], s.marker_kind)
    assert edgestrip.decode_tag_bgr(hidden) is None       # strip painted over for display
    assert "marker shown (M)" in s.status(show_marker=True).text()


def test_per_frame_style_unchanged_without_manifest(tmp_path):
    s = ViewerSession(tmp_path / "missing.mp4", identity_check=_verified)
    assert s.segments is None
    s.process(np.zeros((90, 160, 3), np.uint8))
    assert s.unread_count == 1 and s.status().state == "pending"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
@pytest.mark.parametrize("style", ["dctmark", "phash"])
def test_manifest_found_automatically(tmp_path, style):
    src = tmp_path / "in.mp4"
    writer = cv2.VideoWriter(str(src), cv2.VideoWriter_fourcc(*"mp4v"), 30, (640, 360))
    for rgb in _frames(40):
        writer.write(rgb[:, :, ::-1])
    writer.release()
    k = CreatorKey.generate()
    priv = tmp_path / "k.pem"
    k.save(priv)
    out = tmp_path / "signed.mp4"
    r = click.testing.CliRunner().invoke(cli, ["sign", str(src), "-k", str(priv), "--creator-id", CID,
                                               "-o", str(out), "--style", style])
    assert r.exit_code == 0, r.output

    def play_file():
        s = ViewerSession(out, identity_check=_verified)   # no --key, no --segments
        assert s.segments is not None and s.creator_id == CID
        cap = cv2.VideoCapture(str(out))
        frames = []
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            frames.append(bgr)
        _play(s, frames)
        return s

    s = play_file()                                        # <video>.segments.json
    assert s.status().state == "verified" and s.seal_valid is True
    out.with_suffix(".segments.json").unlink()
    s = play_file()                                        # MP4 metadata
    assert s.status().state == "verified" and "reached last signed frame" in s.status().text()
