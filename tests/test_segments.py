"""Segment-signed manifests, the 64-bit frame tag, and pHash/tag stream verification."""

import numpy as np
import pytest

from framemark.frametag import FrameTag, crc16_ccitt, video_tag
from framemark.keys import CreatorKey
from framemark.segments import (
    CONTENT_MISMATCH, DISCONTINUITY, FOREIGN_TAG, NO_MATCH, OK,
    SegmentManifest, SegmentStreamVerifier, compute_phash,
)


def _frames(n: int, seed: int = 0, size=(96, 160)) -> list[np.ndarray]:
    """Distinct smooth random frames, so every frame has its own pHash."""
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(n):
        small = rng.integers(0, 256, (6, 10, 3), dtype=np.uint8)
        big = np.kron(small, np.ones((size[0] // 6, size[1] // 10, 1), dtype=np.uint8))
        out.append(big)
    return out


@pytest.fixture(scope="module")
def key():
    return CreatorKey.generate()


@pytest.fixture(scope="module")
def frames():
    return _frames(70)


@pytest.fixture(scope="module")
def manifest(key, frames):
    return SegmentManifest.build(key, "studio.example", "ep1",
                                 [compute_phash(f) for f in frames], fps=30, segment_frames=30)


# -- FrameTag ----------------------------------------------------------------

def test_frametag_roundtrip_and_crc():
    t = FrameTag(video_tag("a", "b"), 123456)
    assert FrameTag.from_bits(t.to_bits()) == t
    bits = t.to_bits().copy()
    bits[20] ^= 1
    assert FrameTag.from_bits(bits) is None
    assert crc16_ccitt(b"123456789") == 0x29B1   # CRC-16/CCITT-FALSE check value


def test_frametag_range():
    with pytest.raises(ValueError):
        FrameTag(1, 1 << 24).to_bytes()


# -- SegmentManifest ---------------------------------------------------------

def test_manifest_verifies_and_segments(manifest, key):
    assert manifest.verify(key.public_key).valid
    assert [len(s.phashes) for s in manifest.segments] == [30, 30, 10]
    assert manifest.total_frames == 70


def test_manifest_json_and_compact_roundtrip(manifest, tmp_path):
    p = tmp_path / "m.segments.json"
    manifest.save(p)
    again = SegmentManifest.load(p)
    assert again.verify().valid
    assert SegmentManifest.from_compact(manifest.to_compact()).all_phashes() == manifest.all_phashes()


def test_manifest_detects_tampered_phash(manifest):
    m = SegmentManifest.from_dict(manifest.to_dict())
    m.segments[1].phashes[3] ^= 1
    check = m.verify()
    assert not check.valid and any("segment 1" in e for e in check.errors)


def test_manifest_detects_dropped_segment(manifest):
    m = SegmentManifest.from_dict(manifest.to_dict())
    del m.segments[1]
    assert not m.verify().valid


def test_manifest_detects_trimmed_end(manifest):
    m = SegmentManifest.from_dict(manifest.to_dict())
    m.segments.pop()
    errs = m.verify().errors
    assert any("seal" in e for e in errs)


def test_manifest_wrong_key(manifest):
    other = CreatorKey.generate()
    assert not manifest.verify(other.public_key).valid


# -- Stream verification -----------------------------------------------------

def test_phash_only_in_order(manifest, frames):
    sv = SegmentStreamVerifier(manifest)
    results = [sv.check(f) for f in frames]
    assert all(r.status == OK for r in results)
    assert [r.frame_number for r in results] == list(range(70))
    assert sv.finish()


def test_phash_only_detects_reorder_and_insert(manifest, frames):
    sv = SegmentStreamVerifier(manifest)
    order = list(range(10)) + [40, 41] + list(range(12, 20))
    results = [sv.check(frames[i]) for i in order]
    assert results[10].status == DISCONTINUITY

    sv = SegmentStreamVerifier(manifest)
    foreign = _frames(1, seed=99)[0]
    assert sv.check(frames[0]).status == OK
    assert sv.check(foreign).status == NO_MATCH


def test_tag_path(manifest, frames):
    sv = SegmentStreamVerifier(manifest)
    r = sv.check(frames[0], manifest.tag_for(0))
    assert r.status == OK and r.method == "tag"
    # Tag claims frame 1 but pixels are frame 50.
    assert sv.check(frames[50], manifest.tag_for(1)).status == CONTENT_MISMATCH
    # Tag from a different video.
    assert sv.check(frames[2], FrameTag(manifest.video_tag ^ 1, 2)).status == FOREIGN_TAG


def test_tag_detects_reorder(manifest, frames):
    sv = SegmentStreamVerifier(manifest)
    for i in range(5):
        assert sv.check(frames[i], manifest.tag_for(i)).valid
    assert sv.check(frames[9], manifest.tag_for(9)).status == DISCONTINUITY


def test_trim_end_detected(manifest, frames):
    sv = SegmentStreamVerifier(manifest)
    for i in range(60):
        sv.check(frames[i])
    assert not sv.finish()


def test_unreadable_frame_does_not_cascade(manifest, frames):
    sv = SegmentStreamVerifier(manifest)
    foreign = _frames(1, seed=7)[0]
    statuses = [sv.check(f).status for f in [frames[0], foreign, frames[2], frames[3]]]
    assert statuses == [OK, NO_MATCH, OK, OK]


# -- Format versions -----------------------------------------------------------

def test_v2_is_default_and_uses_256_bit_hashes(manifest):
    assert manifest.hash_bits == 256 and manifest.threshold == 12
    d = manifest.to_dict()
    assert d["format"] == "framemark-segments/2"
    assert len(d["segments"][0]["phashes"][0]) == 64      # 256 bits of hex


def test_v1_manifest_still_loads_and_verifies(key, frames):
    v1 = SegmentManifest.build(key, "studio.example", "old", [compute_phash(f, 64) for f in frames],
                               hash_bits=64)
    d = v1.to_dict()
    assert d["format"] == "framemark-segments/1"
    assert len(d["segments"][0]["phashes"][0]) == 16
    again = SegmentManifest.from_dict(d)
    assert again.hash_bits == 64 and again.threshold == 10
    assert again.verify(key.public_key).valid
    sv = SegmentStreamVerifier(again)
    assert all(sv.check(f).valid for f in frames[:10])


def test_v1_signature_cannot_be_relabelled_as_v2(key, frames):
    v1 = SegmentManifest.build(key, "studio.example", "old", [compute_phash(f, 64) for f in frames],
                               hash_bits=64)
    d = v1.to_dict()
    d["format"] = "framemark-segments/2"
    # Pad hashes to 256-bit width so it parses; signatures must still fail.
    for seg in d["segments"]:
        seg["phashes"] = [p.rjust(64, "0") for p in seg["phashes"]]
    assert not SegmentManifest.from_dict(d).verify(key.public_key).valid


def test_build_rejects_wrong_width(key, frames):
    with pytest.raises(ValueError):
        SegmentManifest.build(key, "c", "v", [compute_phash(frames[0], 256)], hash_bits=64)
