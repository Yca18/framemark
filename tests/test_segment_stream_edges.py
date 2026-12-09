"""SegmentStreamVerifier alignment and ``extract_from_mp4`` error branches (roadmap #17 item 9).

Alignment decides which signed frame a played frame is compared with; if it were too loose, an
unrelated or reordered frame could come back OK. These drive the verifier with precomputed
pHashes (``phash=``), so the thresholds are exercised exactly, without codec noise. The real
re-encode coverage stays in ``test_segments.py``."""

import json
import random
import shutil
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from framemark import segments
from framemark.frametag import FrameTag
from framemark.keys import CreatorKey
from framemark.segments import (
    CONTENT_MISMATCH,
    DISCONTINUITY,
    FOREIGN_TAG,
    HASH_BITS,
    NO_MATCH,
    OK,
    SegmentManifest,
    SegmentStreamVerifier,
    extract_from_mp4,
)

RGB = np.zeros((8, 8, 3), dtype=np.uint8)      # unused when phash= is given
SEG = 10


def _flip(ph: int, n: int, rng: random.Random) -> int:
    for bit in rng.sample(range(HASH_BITS), n):
        ph ^= 1 << bit
    return ph


@pytest.fixture
def m():
    rng = random.Random(7)
    phashes = [rng.getrandbits(HASH_BITS) for _ in range(40)]   # ~128 bits apart: unrelated frames
    return SegmentManifest.build(CreatorKey.generate(), "studio.example", "ep1", phashes,
                                 segment_frames=SEG, hash_bits=HASH_BITS)


def _sv(m, **kw):
    return SegmentStreamVerifier(m, autocrop=False, **kw)


def test_threshold_is_inclusive_and_one_more_bit_fails(m):
    rng, t, ph = random.Random(1), m.threshold, m.all_phashes()
    sv = _sv(m)
    assert sv.check(RGB, phash=_flip(ph[0], t, rng)).status == OK
    fc = sv.check(RGB, phash=_flip(ph[1], t + 1, rng))
    assert fc.status == NO_MATCH and not fc.valid
    assert sv.failures == 1


def test_unrelated_frame_never_matches(m):
    sv = _sv(m)
    for seed in range(20):
        assert sv.check(RGB, phash=random.Random(seed + 100).getrandbits(HASH_BITS)).status == NO_MATCH


def test_jump_ahead_is_a_discontinuity_not_ok(m):
    ph = m.all_phashes()
    sv = _sv(m)
    assert sv.check(RGB, phash=ph[0]).status == OK
    fc = sv.check(RGB, phash=ph[30])               # outside the local window: found by the wide search
    assert fc.status == DISCONTINUITY and fc.frame_number == 30 and not fc.valid
    assert sv.check(RGB, phash=ph[31]).status == OK  # and re-syncs from there


def test_reordered_frames_are_flagged(m):
    ph = m.all_phashes()
    sv = _sv(m)
    statuses = [sv.check(RGB, phash=ph[i]).status for i in (0, 1, 2, 5, 3, 4)]
    assert statuses == [OK, OK, OK, DISCONTINUITY, DISCONTINUITY, OK]


def test_static_scene_prefers_the_expected_frame():
    same = random.Random(3).getrandbits(HASH_BITS)
    m = SegmentManifest.build(CreatorKey.generate(), "s.example", "v", [same] * 12, segment_frames=SEG)
    sv = _sv(m)
    got = [sv.check(RGB, phash=same).frame_number for _ in range(12)]
    assert got == list(range(12))
    assert sv.finish() and sv.failures == 0


def test_tag_pins_the_frame_and_content_must_match(m):
    ph = m.all_phashes()
    sv = _sv(m)
    fc = sv.check(RGB, tag=FrameTag(m.video_tag, 0), phash=ph[5])   # tag says 0, pixels are frame 5
    assert fc.status == CONTENT_MISMATCH and fc.frame_number == 0


def test_tag_past_the_end_falls_back_to_phash(m):
    ph = m.all_phashes()
    sv = _sv(m)
    assert sv.check(RGB, tag=FrameTag(m.video_tag, 10_000), phash=ph[0]).status == OK
    fc = sv.check(RGB, tag=FrameTag(m.video_tag, 10_000), phash=random.Random(9).getrandbits(HASH_BITS))
    assert fc.status == NO_MATCH


def test_foreign_tag_fails_the_frame_even_when_pixels_match(m):
    ph = m.all_phashes()
    sv = _sv(m)
    fc = sv.check(RGB, tag=FrameTag(m.video_tag ^ 1, 0), phash=ph[0])
    assert fc.status == FOREIGN_TAG and sv.failures == 1 and sv.foreign == 1


def test_segment_tag_hints_never_override_or_alarm(m):
    ph = m.all_phashes()
    sv = _sv(m)
    # A foreign or out-of-range segment tag is ignored (counted as foreign only when foreign).
    assert sv.check(RGB, tag=FrameTag(m.video_tag ^ 1, 0), phash=ph[0], segment_tag=True).status == OK
    assert sv.foreign == 1
    assert sv.check(RGB, tag=FrameTag(m.video_tag, 99), phash=ph[1], segment_tag=True).status == OK
    # A stale tag (still segment 0 at the boundary) doesn't stop the frame matching segment 1.
    for i in range(2, 12):
        assert sv.check(RGB, tag=FrameTag(m.video_tag, 0), phash=ph[i], segment_tag=True).status == OK, i
    # A segment tag can't make unrelated pixels pass.
    fc = sv.check(RGB, tag=FrameTag(m.video_tag, 1), phash=random.Random(5).getrandbits(HASH_BITS),
                  segment_tag=True)
    assert fc.status == NO_MATCH and not fc.valid


def test_segment_tag_restricts_search_to_its_segment(m):
    """Frame 25's pixels with a tag for segment 2 jump there (a seek), found within segment 2."""
    ph = m.all_phashes()
    sv = _sv(m)
    sv.check(RGB, phash=ph[0])
    fc = sv.check(RGB, tag=FrameTag(m.video_tag, 2), phash=ph[25], segment_tag=True)
    assert fc.frame_number == 25 and fc.status == DISCONTINUITY and fc.method == "segment-tag"


def test_end_trim_is_not_finished(m):
    ph = m.all_phashes()
    sv = _sv(m)
    for i in range(len(ph) - 1):
        assert sv.check(RGB, phash=ph[i]).status == OK
    assert not sv.finish()
    sv.check(RGB, phash=ph[-1])
    assert sv.finish()


# ---------------------------------------------------------------------------
# extract_from_mp4
# ---------------------------------------------------------------------------

def _fake_ffprobe(monkeypatch, returncode=0, stdout=""):
    monkeypatch.setattr(segments.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(segments.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(returncode=returncode, stdout=stdout, stderr=""))


def test_extract_without_ffprobe_is_none(monkeypatch, tmp_path):
    monkeypatch.setattr(segments.shutil, "which", lambda name: None)
    assert extract_from_mp4(tmp_path / "x.mp4") is None


@pytest.mark.parametrize("returncode,stdout", [
    (1, ""),
    (0, '{"format": {}}'),
    (0, json.dumps({"format": {"tags": {segments.MP4_METADATA_KEY: ""}}})),
    (0, json.dumps({"format": {"tags": {segments.MP4_METADATA_KEY: "garbage"}}})),
])
def test_extract_with_failed_or_untagged_probe_is_none(monkeypatch, tmp_path, returncode, stdout):
    _fake_ffprobe(monkeypatch, returncode, stdout)
    assert extract_from_mp4(tmp_path / "x.mp4") is None


def test_extract_returns_a_manifest_that_still_has_to_verify(monkeypatch, tmp_path, m):
    """Extraction only parses: a tampered manifest comes back, and its own verify() fails."""
    tampered = SegmentManifest.from_compact(m.to_compact())
    tampered.creator_id = "evil.example"
    _fake_ffprobe(monkeypatch, 0, json.dumps({"format": {"tags": {segments.MP4_METADATA_KEY: tampered.to_compact()}}}))
    got = extract_from_mp4(tmp_path / "x.mp4")
    assert got is not None and got.creator_id == "evil.example"
    assert not got.verify().valid


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="needs ffmpeg")


@needs_ffmpeg
def test_extract_from_real_files(tmp_path, m):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all")
    assert extract_from_mp4(junk) is None
    plain = tmp_path / "plain.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.2",
                    "-c:v", "libx264", str(plain)], check=True)
    assert extract_from_mp4(plain) is None
    tagged = tmp_path / "tagged.mp4"
    segments.embed_in_mp4(plain, m, tagged)
    got = extract_from_mp4(tagged)
    assert got is not None and got.to_compact() == m.to_compact() and got.verify().valid
