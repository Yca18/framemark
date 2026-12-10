"""Where a "derived from" record (``framemark-derived/1``) shows up: signing writes it
(``sign --derived-from``, ``sign_segment_video(derived_from=)``), and every verifier reports it
the same way: the SDK (``VerifyResult.derived``), the CLI, the registry identity check behind the
player and viewer, and the HUD.  A matching claim is a neutral note (D9), an edited or false one
amber (D10); neither changes a status or an exit code."""

import json
import re
import shutil

import click.testing
import numpy as np
import pytest

from framemark import derived as dv
from framemark import hud
from framemark.cli import cli
from framemark.fingerprint import FirstSigned
from framemark.identity import DomainVerifyStatus, registry_check, registry_check_for
from framemark.keys import CreatorKey
from framemark.registry import seal_hash
from framemark.sdk import KeyStore, VideoVerifier, VerifyStatus
from framemark.segments import SegmentManifest, find_manifest
from tests.test_derived import X_ID, Y_ID, _build, _signed
from tests.test_tile_hashes import _encode, _natural

ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
runner = click.testing.CliRunner()


@pytest.fixture(scope="module")
def keys():
    return CreatorKey.generate(), CreatorKey.generate()


@pytest.fixture(scope="module")
def frames():
    return _natural(120, seed=7, size=(270, 480))


@pytest.fixture(scope="module")
def source(keys, frames):
    return _build(keys[0], X_ID, "talk", frames)


@pytest.fixture(scope="module")
def clip(keys, frames, source):
    m, _ = _signed(keys, _build(keys[1], Y_ID, "talk-clip", frames[40:100]), source)
    return m


# -- SDK -----------------------------------------------------------------------

def _store(*ks):
    s = KeyStore()
    for cid, k in ks:
        s.add(cid, k.public_key)
    return s


def test_sdk_reports_a_matching_claim_without_changing_the_status(keys, clip, source):
    v = VideoVerifier(_store((Y_ID, keys[1]), (X_ID, keys[0])), source_manifests=[source])
    r = v.verify_segments(clip)
    assert r.status == VerifyStatus.VALID and r.notice is None
    assert r.derived["status"] == "match" and r.derived["level"] == "neutral"
    assert r.derived["label"] == f"Clip of {X_ID}'s video"


def test_sdk_false_claim_is_amber_but_still_valid(keys, frames, source):
    m, _ = _signed(keys, _build(keys[1], Y_ID, "talk-clip", frames[40:100]), source,
                   ranges=[dv.Range((0, 59), (0, 59))])
    r = VideoVerifier(_store((Y_ID, keys[1]), (X_ID, keys[0])), source_manifests=[source]).verify_segments(m)
    assert r.status == VerifyStatus.VALID
    assert r.derived["status"] == "mismatch" and r.derived["level"] == "noted"


def test_sdk_source_key_must_be_trusted(keys, clip, source):
    """X's manifest is there but nothing vouches for X's key: the claim is not checked."""
    r = VideoVerifier(_store((Y_ID, keys[1])), source_manifests=[source]).verify_segments(clip)
    assert r.valid and r.derived["status"] == "unchecked"


def test_sdk_without_a_record(keys, source):
    r = VideoVerifier(_store((X_ID, keys[0]))).verify_segments(source)
    assert r.valid and r.derived is None


# -- registry check (player, viewer) -------------------------------------------

class _Client:
    def __init__(self, manifests, first=None):
        self.manifests, self.first = manifests, first

    def manifest_candidates(self, tag):
        return [m for m in self.manifests if m.video_tag == tag]

    def first_signed(self, manifest):
        return self.first


class _Resolver:
    """A registry that trusts both keys and lists X's manifest."""

    def __init__(self, keys, manifests, first=None):
        self.ok = {(Y_ID, keys[1].public_key.to_base64()), (X_ID, keys[0].public_key.to_base64())}
        self.client, self.last_error = _Client(manifests, first), None

    def key_status(self, cid, b64):
        return "active" if (cid, b64) in self.ok else "unregistered"

    def anchor_status(self, cid, b64, seal):
        return self.key_status(cid, b64), None

    def resolve(self, cid):
        return None

    def identity(self, cid):
        return {"display": cid}


def test_registry_check_carries_the_claim(keys, clip, source):
    res = registry_check(_Resolver(keys, [source]), Y_ID, keys[1].public_key, clip)
    assert res.status == DomainVerifyStatus.VERIFIED
    assert res.derived.status == dv.DerivedStatus.MATCH


def test_declared_source_replaces_first_signed_notice(keys, clip, source):
    """Design #24 piece 4: a re-signed clip that declares its source gets the derived note
    instead of "first signed by" that source."""
    first = FirstSigned(X_ID, "2026-01-01T00:00:00+00:00", 7, seal_hash(source).hex())
    res = registry_check(_Resolver(keys, [source], first), Y_ID, keys[1].public_key, clip)
    assert res.first_signed is None and res.derived.status == dv.DerivedStatus.MATCH
    other = FirstSigned("third.example", "2026-01-01T00:00:00+00:00", 7, "00" * 32)
    res = registry_check(_Resolver(keys, [source], other), Y_ID, keys[1].public_key, clip)
    assert res.first_signed is other            # an undeclared earlier signer still shows


def _viewer_session():
    pytest.importorskip("tkinter")
    from framemark.viewer import ViewerSession
    return ViewerSession


def test_viewer_shows_the_note_next_to_signed_by(keys, clip, source):
    ViewerSession = _viewer_session()
    s = ViewerSession(segments=clip, identity_check=registry_check_for(_Resolver(keys, [source])))
    s.maybe_domain_check(Y_ID)
    s.wait_for_identity(5)
    s.content_frames = 60
    st = s.status()
    assert st.state == "verified"
    assert st.text().startswith(f"✓ Signed by {Y_ID}")
    assert f"Clip of {X_ID}'s video" in st.text()


def test_viewer_without_registry_says_not_checked(keys, clip):
    ViewerSession = _viewer_session()
    s = ViewerSession(public_key=keys[1].public_key, segments=clip)
    s.content_frames = 60
    assert f"Says it uses {X_ID}'s video (not checked)" in s.status().text()


# -- HUD -----------------------------------------------------------------------

def test_hud_neutral_note_keeps_green():
    s = hud.Status.from_counts(checked=30, invalid=0, unread=0, creator=Y_ID,
                               derived=f"Clip of {X_ID}'s video")
    assert s.state == "verified"
    assert s.text() == f"✓ Signed by {Y_ID}  ·  Clip of {X_ID}'s video"


def test_hud_false_claim_is_amber_never_red():
    label = f"Claims to use {X_ID}'s video; the frames don't match it"
    s = hud.Status.from_counts(checked=30, invalid=0, unread=0, creator=Y_ID, derived=label,
                               derived_amber=True)
    assert s.state == "claim" and hud._COLORS["claim"] == hud._COLORS["noted"]
    assert s.text().startswith(f"! Signed by {Y_ID}") and label in s.text()
    bad = hud.Status.from_counts(checked=30, invalid=2, unread=0, creator=Y_ID, derived=label,
                                 derived_amber=True)
    assert bad.state == "invalid"               # a failure stays a failure


# -- signing and the CLI -------------------------------------------------------

@pytest.fixture(scope="module")
def videos(tmp_path_factory, keys, frames):
    """X's video signed (phash style), and Y's clip of frames 40-99 as an unsigned file."""
    d = tmp_path_factory.mktemp("derived")
    _encode(frames, d / "talk.mp4", 18)
    _encode(frames[40:100], d / "clip.mp4", 18)
    kx, ky = d / "x.pem", d / "y.pem"
    keys[0].save(kx)
    keys[1].save(ky)
    keys[0].public_key.save(d / "x.pub.pem")
    keys[1].public_key.save(d / "y.pub.pem")
    return d


def _sign(d, name, key, cid, *extra):
    out = runner.invoke(cli, ["sign", str(d / f"{name}.mp4"), "--key", str(d / key), "--creator-id", cid,
                              "--style", "phash", "--no-anchor", "--no-publish", "--no-c2pa",
                              "--workers", "1", *extra], env={"FRAMEMARK_REGISTRY_URL": "off"})
    assert out.exit_code == 0, out.output
    return out


@ffmpeg
def test_sign_derived_from_writes_the_record(videos):
    d = videos
    _sign(d, "talk", "x.pem", X_ID)
    out = _sign(d, "clip", "y.pem", Y_ID, "--derived-from", str(d / "talk_signed.segments.json"))
    assert re.search(rf"Derived from\s*: clip of {re.escape(X_ID)}'s talk, frames 0-59 ← 40-99", out.output)
    m = SegmentManifest.load(d / "clip_signed.segments.json")
    rec = dv.DerivedRecord.from_dict(m.derived)
    assert rec.errors(m) == []
    assert rec.sources[0].ranges == [dv.Range((0, 59), (40, 99))]
    assert find_manifest(d / "clip_signed.mp4").derived == m.derived      # in the MP4 too

    out = runner.invoke(cli, ["verify", str(d / "clip_signed.mp4"), "--key", str(d / "y.pub.pem"),
                              "--source-manifest", str(d / "talk_signed.segments.json"),
                              "--source-key", str(d / "x.pub.pem")],
                        env={"FRAMEMARK_REGISTRY_URL": "off"})
    assert out.exit_code == 0, out.output
    assert re.search(rf"Derived from\s*: Clip of {re.escape(X_ID)}'s video", out.output)

    # Without a key for X the claim is shown, but as not checked; the exit code is the same.
    out = runner.invoke(cli, ["verify", str(d / "clip_signed.mp4"), "--key", str(d / "y.pub.pem")],
                        env={"FRAMEMARK_REGISTRY_URL": "off"})
    assert out.exit_code == 0, out.output
    assert f"Says it uses {X_ID}'s video (not checked)" in out.output


@ffmpeg
def test_sign_derived_from_unrelated_video_refuses(videos, keys):
    d = videos
    other = _build(keys[0], X_ID, "other", _natural(90, seed=99, size=(270, 480)))
    other.save(d / "other.segments.json")
    out = runner.invoke(cli, ["sign", str(d / "clip.mp4"), "--key", str(d / "y.pem"), "--creator-id", Y_ID,
                              "--style", "phash", "--no-anchor", "--no-publish", "--no-c2pa", "--workers", "1",
                              "-o", str(d / "refused.mp4"), "--derived-from", str(d / "other.segments.json")],
                        env={"FRAMEMARK_REGISTRY_URL": "off"})
    assert out.exit_code != 0
    assert "none of this video's frames match" in out.output
    assert not (d / "refused.mp4").exists()


def test_derived_from_needs_a_segment_style(tmp_path, keys):
    (tmp_path / "x.pem").write_bytes(b"")
    keys[1].save(tmp_path / "y.pem")
    (tmp_path / "v.mp4").write_bytes(b"\0")
    (tmp_path / "s.json").write_text(json.dumps({}))
    out = runner.invoke(cli, ["sign", str(tmp_path / "v.mp4"), "--key", str(tmp_path / "y.pem"),
                              "--creator-id", Y_ID, "--style", "qr", "--derived-from", str(tmp_path / "s.json")],
                        env={"FRAMEMARK_REGISTRY_URL": "off"})
    assert out.exit_code == 2 and "--derived-from needs a segment style" in out.output
