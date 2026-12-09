"""Partial (overlay) matches in the SDK (roadmap #18).

A format-3 segment video with captions or app UI drawn over its edges reads as amber ``PARTIAL``
frame by frame. The CLI says "PARTLY UNVERIFIED" and exits 3; ``VideoVerifier.verify_segment_video``
must say the same (UNVERIFIED, reason ``partial_frames``), never a plain, full pass. Clean v3 videos
and v2 manifests are unchanged. The registry's ``/v1/verify/manifest`` returns these same fields,
and its own tests check it agrees with the SDK and the CLI.
"""

import shutil

import pytest

from framemark.keys import CreatorKey
from framemark.sdk import PARTIAL_FRAMES_REASON, KeyStore, VerifyStatus, VideoVerifier
from framemark.segments import SegmentManifest, compute_phash, compute_tile_hashes
from tests.test_registry import CID
from tests.test_tile_hashes import _encode, _natural, _read, caption

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture(scope="module")
def key():
    return CreatorKey.generate()


@pytest.fixture(scope="module")
def videos(tmp_path_factory, key):
    """signed.mp4 (clean) and overlaid.mp4 (captions), with v3 and v2 manifests for both."""
    d = tmp_path_factory.mktemp("partial")
    _encode(_natural(40, size=(360, 640)), d / "signed.mp4", 18)
    signed = _read(d / "signed.mp4")
    _encode([caption(f) for f in signed], d / "overlaid.mp4", 23)
    phashes = [compute_phash(f) for f in signed]
    v3 = SegmentManifest.build(key, CID, "ep1", phashes, fps=30, segment_frames=30,
                               tile_hashes=[compute_tile_hashes(f) for f in signed])
    v2 = SegmentManifest.build(key, CID, "ep1", phashes, fps=30, segment_frames=30)
    for name, m in (("v3", v3), ("v2", v2)):
        m.save(d / f"{name}.segments.json")
    return d


def _sdk(key, d, video, manifest="v3"):
    return VideoVerifier(KeyStore.from_dict({CID: key.public_key.to_base64()})).verify_segment_video(
        d / video, d / f"{manifest}.segments.json")


def test_overlaid_v3_is_partial_not_a_pass(key, videos):
    r = _sdk(key, videos, "overlaid.mp4")
    assert r.status == VerifyStatus.UNVERIFIED and not r.valid
    assert r.reason == PARTIAL_FRAMES_REASON and r.partial
    assert r.partial_frames >= 30
    assert 0.5 <= r.tile_share < 1.0
    assert "drawn over" in r.message


def test_clean_v3_is_a_full_pass(key, videos):
    r = _sdk(key, videos, "signed.mp4")
    assert r.valid and r.reason is None and not r.partial
    assert r.partial_frames == 0 and r.tile_share is None
    assert r.frame_count == 40


def test_v2_unchanged_overlay_fails_clean_passes(key, videos):
    assert _sdk(key, videos, "signed.mp4", "v2").valid
    r = _sdk(key, videos, "overlaid.mp4", "v2")
    assert r.status == VerifyStatus.INVALID and r.partial_frames == 0 and r.failures


def test_wrong_key_still_fails_before_frames(videos):
    r = _sdk(CreatorKey.generate(), videos, "overlaid.mp4")
    assert r.status == VerifyStatus.INVALID and r.partial_frames == 0
