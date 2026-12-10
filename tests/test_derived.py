"""Signed "derived from" records, ``framemark-derived/1`` (roadmap #24; docs/trust-registry.md
§4.17).  A re-publisher (Y) signs a record bound to their own manifest that names the source
video (X's ``video_tag`` and seal hash) and which of Y's frames came from which of X's.  The
verifier compares the two *manifests*, not pixels: Y's signed hashes for the claimed frames must
match X's.  A matching claim is a neutral note (D9); a false one is amber, never red (D10)."""

import json

import numpy as np
import pytest

from framemark import derived as dv
from framemark.keys import CreatorKey
from framemark.registry import seal_hash
from framemark.segments import SegmentManifest, compute_phash, compute_tile_hashes
from tests.test_tile_hashes import _natural, caption

X_ID, Y_ID = "source.example", "clips.example"


def _build(key, cid, vid, frames):
    return SegmentManifest.build(key, cid, vid, [compute_phash(f) for f in frames], fps=30,
                                 tile_hashes=[compute_tile_hashes(f) for f in frames])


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
def clip(keys, frames):
    """Y's clip: X's frames 40-99, re-signed by Y."""
    return _build(keys[1], Y_ID, "talk-clip", frames[40:100])


def _signed(keys, clip, source, ranges=None, kind="clip"):
    ranges = dv.find_ranges(clip, source) if ranges is None else ranges
    m = SegmentManifest.from_dict(clip.to_dict())
    rec = dv.DerivedRecord.sign(keys[1], m, [dv.Source.of(source, ranges)], kind=kind)
    dv.attach(m, rec)
    return m, rec


def _check(m, *sources, key_ok=lambda _m: True):
    by_seal = {seal_hash(s).hex(): s for s in sources}
    return dv.check(m, fetch=lambda tag, sh: by_seal.get(sh), key_ok=key_ok)


# -- producing a record --------------------------------------------------------

def test_find_ranges_finds_the_clipped_frames(clip, source):
    assert dv.find_ranges(clip, source) == [dv.Range((0, 59), (40, 99))]


def test_find_ranges_finds_nothing_in_unrelated_footage(keys, clip):
    other = _build(keys[0], X_ID, "other", _natural(90, seed=99, size=(270, 480)))
    assert dv.find_ranges(clip, other) == []


def test_find_ranges_joins_two_cuts(keys, frames, source):
    cut = _build(keys[1], Y_ID, "cut", frames[10:40] + frames[80:110])
    assert dv.find_ranges(cut, source) == [dv.Range((0, 29), (10, 39)), dv.Range((30, 59), (80, 109))]


def test_record_round_trips_and_binds_to_the_clip(keys, clip, source):
    m, rec = _signed(keys, clip, source)
    d = rec.to_dict()
    assert d["format"] == dv.FORMAT == "framemark-derived/1"
    assert d["derived"] == {"creator_id": Y_ID, "video_id": "talk-clip", "seal_hash": seal_hash(clip).hex()}
    src = d["sources"][0]
    assert src["creator_id"] == X_ID and src["seal_hash"] == seal_hash(source).hex()
    assert src["video_tag"] == f"{source.video_tag:04x}"
    assert src["ranges"] == [{"derived": [0, 59], "source": [40, 99]}]
    assert dv.DerivedRecord.from_dict(json.loads(json.dumps(d))) == rec
    assert rec.errors(m) == []


def test_record_does_not_change_the_manifest_seal(keys, clip, source):
    """The record travels inside Y's manifest JSON but outside everything Y's manifest signs,
    so attaching it changes neither the seal hash nor what older readers parse."""
    m, rec = _signed(keys, clip, source)
    assert seal_hash(m) == seal_hash(clip)
    back = SegmentManifest.from_dict(json.loads(json.dumps(m.to_dict())))
    assert back.derived == rec.to_dict()
    assert SegmentManifest.from_compact(m.to_compact()).derived == rec.to_dict()
    assert "derived" not in clip.to_dict()


def test_record_cannot_move_to_another_video(keys, frames, clip, source):
    _, rec = _signed(keys, clip, source)
    other = _build(keys[1], Y_ID, "talk-clip", frames[41:101])     # same ids, other frames
    assert any("seal" in e for e in rec.errors(other))


def test_record_signed_by_someone_else_fails(keys, clip, source):
    m = SegmentManifest.from_dict(clip.to_dict())
    rec = dv.DerivedRecord.sign(keys[0], m, [dv.Source.of(source, dv.find_ranges(clip, source))])
    assert any("signature" in e for e in rec.errors(m))


def test_tampered_record_fails(keys, clip, source):
    m, rec = _signed(keys, clip, source)
    d = rec.to_dict()
    d["sources"][0]["creator_id"] = "someone.example"
    assert any("signature" in e for e in dv.DerivedRecord.from_dict(d).errors(m))


@pytest.mark.parametrize("bad", [
    {"format": "framemark-derived/2"},
    {"kind": "remix-of-everything"},
    {"sources": []},
])
def test_malformed_records_are_rejected(keys, clip, source, bad):
    _, rec = _signed(keys, clip, source)
    with pytest.raises(ValueError):
        dv.DerivedRecord.from_dict({**rec.to_dict(), **bad})


def test_ranges_must_be_the_same_length_and_inside_the_clip(keys, clip, source):
    with pytest.raises(ValueError):
        dv.Range((0, 59), (40, 98))
    m = SegmentManifest.from_dict(clip.to_dict())
    rec = dv.DerivedRecord.sign(keys[1], m, [dv.Source.of(source, [dv.Range((0, 199), (0, 199))])])
    assert any("range" in e for e in rec.errors(m))


# -- checking a record -----------------------------------------------------------

def test_matching_claim_is_a_neutral_note(keys, clip, source):
    m, _ = _signed(keys, clip, source)
    res = _check(m, source)
    assert res.status == dv.DerivedStatus.MATCH
    assert res.label() == f"Clip of {X_ID}'s video"
    assert not res.amber        # D9: never extra green, never amber either


def test_claim_pointing_at_other_frames_is_amber(keys, clip, source):
    m, _ = _signed(keys, clip, source, ranges=[dv.Range((0, 59), (0, 59))])
    res = _check(m, source)
    assert res.status == dv.DerivedStatus.MISMATCH
    assert res.amber            # D10: amber, not red
    assert res.label() == f"Claims to use {X_ID}'s video; the frames don't match it"


def test_claim_on_unrelated_video_is_amber(keys, clip):
    other = _build(keys[0], X_ID, "other", _natural(90, seed=99, size=(270, 480)))
    m, _ = _signed(keys, clip, other, ranges=[dv.Range((0, 59), (0, 59))])
    assert _check(m, other).status == dv.DerivedStatus.MISMATCH


def test_clip_with_captions_is_an_edited_clip(keys, frames, source):
    """Y burned captions into the clip: the full-frame hashes differ, the tiles match except
    along the bottom edge (format v3), so it is an edited clip, shown amber."""
    edited = _build(keys[1], Y_ID, "captioned", [caption(f) for f in frames[40:100]])
    m, _ = _signed(keys, edited, source, ranges=[dv.Range((0, 59), (40, 99))])
    res = _check(m, source)
    assert res.status == dv.DerivedStatus.EDITED
    assert res.amber
    assert res.label() == f"Edited clip of {X_ID}'s video"


def test_source_not_found_is_unchecked(keys, clip, source):
    m, _ = _signed(keys, clip, source)
    res = _check(m)
    assert res.status == dv.DerivedStatus.UNCHECKED
    assert not res.amber
    assert res.label() == f"Says it uses {X_ID}'s video (not checked)"


def test_untrusted_source_key_is_unchecked(keys, clip, source):
    m, _ = _signed(keys, clip, source)
    assert _check(m, source, key_ok=lambda _m: False).status == dv.DerivedStatus.UNCHECKED


def test_source_with_another_creator_than_claimed_is_unchecked(keys, frames, clip):
    """The fetched manifest must be the one the record names: same seal, same creator."""
    m = SegmentManifest.from_dict(clip.to_dict())
    real = _build(keys[0], X_ID, "talk", frames)
    src = dv.Source.of(real, [dv.Range((0, 59), (40, 99))])
    src.creator_id = "famous.example"
    dv.attach(m, dv.DerivedRecord.sign(keys[1], m, [src]))
    assert _check(m, real).status == dv.DerivedStatus.UNCHECKED


def test_record_that_does_not_verify_is_amber(keys, clip, source):
    m, rec = _signed(keys, clip, source)
    d = rec.to_dict()
    d["sources"][0]["ranges"][0]["source"] = [0, 59]
    m.derived = d
    res = _check(m, source)
    assert res.status == dv.DerivedStatus.INVALID and res.amber


def test_no_record_no_check(clip, source):
    assert _check(clip, source) is None


def test_check_result_serialises(keys, clip, source):
    m, _ = _signed(keys, clip, source)
    d = _check(m, source).to_dict()
    assert d["status"] == "match" and d["kind"] == "clip" and d["level"] == "neutral"
    assert d["label"] == f"Clip of {X_ID}'s video"
    assert d["sources"] == [{"creator_id": X_ID, "seal_hash": seal_hash(source).hex(),
                             "status": "match", "label": f"Clip of {X_ID}'s video"}]


def test_find_ranges_is_fast_on_long_videos(keys):
    """10 minutes at 30 fps against a 12-minute source: the per-frame search follows the
    current run and only rescans when it breaks."""
    import time
    rng = np.random.default_rng(3)
    x = [int.from_bytes(rng.bytes(32), "big") for _ in range(21600)]
    src = SegmentManifest.build(keys[0], X_ID, "long", x)
    y = SegmentManifest.build(keys[1], Y_ID, "long-clip", x[3000:21000])
    t = time.perf_counter()
    assert dv.find_ranges(y, src) == [dv.Range((0, 17999), (3000, 20999))]
    assert time.perf_counter() - t < 5


@pytest.mark.parametrize("field,value", [("seal_hash", "ab" * 32 + "\n"), ("video_tag", "abcd\n")])
def test_trailing_newline_is_not_hex(keys, clip, source, field, value):
    """The extension's parser rejects these too; both must agree on what is well-formed."""
    _, rec = _signed(keys, clip, source)
    d = rec.to_dict()
    d["sources"][0][field] = value
    with pytest.raises(ValueError):
        dv.DerivedRecord.from_dict(d)
