"""P3: report a second framemark signature on a re-signed copy, and a key-dependent badge path.

A fast, in-memory form of ``scripts/experiment_crop_resign.sh``: creator A signs a clip, creator
B re-signs A's published copy (B's dctmark / edgestrip tag goes over A's), and the copy is
checked against A's manifest. A's frames still match, so the verdict doesn't change, but every
display must also say the video "also carries another framemark signature"
(docs/threat-model-adoption.md §1).
"""

import shutil

import click.testing
import cv2
import numpy as np
import pytest
from PIL import Image

from framemark import dctmark, edgestrip, hud
from framemark.cli import cli
from framemark.frame import FrameSigner
from framemark.frametag import FrameTag
from framemark.keys import CreatorKey
from framemark.sdk import FOREIGN_MARKS_NOTICE, KeyStore, StreamVerifier
from framemark.segment_playback import SegmentPlayback
from framemark.segments import OK, SegmentManifest, SegmentStreamVerifier, compute_phash
from framemark.viewer import ViewerSession

from tests.test_viewer_segments import _verified

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
SEG = 10


def _synthetic(n: int, h=360, w=640) -> list[np.ndarray]:
    rng = np.random.default_rng(0)
    out = []
    for _ in range(n):
        small = rng.integers(30, 220, (9, 16, 3)).astype(np.uint8)
        out.append(cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC))
    return out


def _sign(frames, key, creator_id, video_id, style):
    """What ``framemark sign --style <style>`` does to the pixels, without the encoder."""
    vtag = SegmentManifest.build(key, creator_id, video_id, [0]).video_tag
    marker = {"dctmark": dctmark, "edgestrip": edgestrip}[style]
    out = []
    for n, rgb in enumerate(frames):
        value = n // SEG if style == "dctmark" else n
        out.append(marker.embed_bits(rgb, FrameTag(vtag, value).to_bits()))
    manifest = SegmentManifest.build(key, creator_id, video_id, [compute_phash(f) for f in out],
                                     fps=30, segment_frames=SEG)
    return out, manifest


@pytest.fixture(scope="module")
def keys():
    return CreatorKey.generate(), CreatorKey.generate()


@pytest.mark.parametrize("style", ["dctmark", "edgestrip"])
def test_resigned_copy_reports_foreign_marks(keys, style):
    a_key, b_key = keys
    frames = _synthetic(3 * SEG)
    a_frames, a_manifest = _sign(frames, a_key, "alice.test", "clip", style)
    b_frames, b_manifest = _sign(a_frames, b_key, "a1ice.test", "clip", style)

    # A's own copy: nothing foreign.
    pb = SegmentPlayback(a_manifest)
    for f in a_frames:
        pb.check_rgb(f)
    assert pb.foreign_marks is False

    # B's re-signed copy against A's manifest: the tags in it belong to another video.
    pb = SegmentPlayback(a_manifest)
    checks = [pb.check_rgb(f).check for f in b_frames]
    assert pb.foreign_frames > 0
    assert pb.foreign_marks is True
    if style == "dctmark":
        # Segment tags are only hints: each frame gets the verdict it would get with no tag at
        # all (pHash against A's manifest), so reporting the foreign tag changes no pass/fail.
        plain = SegmentStreamVerifier(a_manifest)
        assert [c.status for c in checks] == [plain.check(f).status for f in b_frames]
        assert sum(c.status == OK for c in checks) > len(checks) * 0.9


def test_clean_video_never_reports_foreign_marks(keys):
    a_key, _ = keys
    a_frames, a_manifest = _sign(_synthetic(3 * SEG), a_key, "alice.test", "clip", "dctmark")
    pb = SegmentPlayback(a_manifest)
    assert all(pb.check_rgb(f).check.status == OK for f in a_frames)
    assert pb.foreign_frames == 0


def test_hud_shows_foreign_marks_amber_without_changing_verdict():
    s = hud.Status.from_counts(checked=30, invalid=0, unread=0, creator="alice.test", foreign=True)
    assert s.state == "foreign"
    assert hud._COLORS["foreign"] == hud._COLORS["lookalike"]          # amber
    assert s.text().startswith("! Signed by alice.test")
    assert "also carries another framemark signature" in s.text()
    bad = hud.Status.from_counts(checked=30, invalid=3, unread=0, creator="alice.test", foreign=True)
    assert bad.state == "invalid"                                      # a failure stays a failure
    assert "also carries another framemark signature" in bad.text()


def test_viewer_session_reports_foreign_marks(keys):
    a_key, b_key = keys
    a_frames, a_manifest = _sign(_synthetic(3 * SEG), a_key, "alice.test", "clip", "dctmark")
    b_frames, _ = _sign(a_frames, b_key, "a1ice.test", "clip", "dctmark")
    session = ViewerSession(None, a_key.public_key, segments=a_manifest, identity_check=_verified)
    for f in b_frames:
        session.process(np.ascontiguousarray(f[:, :, ::-1]))
    status = session.status()
    assert status.state == "foreign"
    assert "also carries another framemark signature" in status.text()


# -- per-frame styles (QR / pixelcode payloads) ------------------------------------------------

def test_stream_verifier_counts_payloads_from_another_video(keys):
    a_key, b_key = keys
    img = Image.fromarray(_synthetic(1)[0])
    signer = FrameSigner(a_key, "alice.test", "clip")
    a_sigs = [signer.sign_frame(img, i, i / 30) for i in range(3)]
    b_sig = FrameSigner(b_key, "a1ice.test", "other").sign_frame(img, 0, 0.0)
    store = KeyStore()
    store.add("alice.test", a_key.public_key)
    store.add("a1ice.test", b_key.public_key)
    sv = StreamVerifier(store)
    results = [sv.verify_decoded_frame(s) for s in (a_sigs[0], a_sigs[1], b_sig)]
    assert [r.foreign for r in results] == [False, False, True]
    assert results[0].valid and results[1].valid
    assert sv.foreign_frames == 1
    assert FOREIGN_MARKS_NOTICE == "also carries another framemark signature"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_cli_resign_reports_foreign(tmp_path, keys):
    a_key, b_key = keys
    src = tmp_path / "in.mp4"
    writer = cv2.VideoWriter(str(src), cv2.VideoWriter_fourcc(*"mp4v"), 30, (640, 360))
    for f in _synthetic(2 * SEG):
        writer.write(f[:, :, ::-1])
    writer.release()
    for name, k in (("a", a_key), ("b", b_key)):
        k.save(tmp_path / f"{name}.pem")
        k.public_key.save(tmp_path / f"{name}.pub.pem")
    runner = click.testing.CliRunner()

    a_out = tmp_path / "a.mp4"
    r = runner.invoke(cli, ["sign", str(src), "-k", str(tmp_path / "a.pem"), "--creator-id",
                            "alice.test", "-o", str(a_out), "--style", "dctmark"])
    assert r.exit_code == 0, r.output
    b_out = tmp_path / "b.mp4"
    r = runner.invoke(cli, ["sign", str(a_out), "-k", str(tmp_path / "b.pem"), "--creator-id",
                            "a1ice.test", "-o", str(b_out), "--style", "dctmark"])
    assert r.exit_code == 0, r.output
    r = runner.invoke(cli, ["verify", str(b_out), "--segments", str(a_out.with_suffix(".segments.json")),
                            "--key", str(tmp_path / "a.pub.pem")])
    assert "also carries another framemark signature" in r.output, r.output
