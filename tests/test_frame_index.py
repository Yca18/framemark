"""Position-free frame index (roadmap #24, P7 phase 2): finding a manifest from a video's pixels
when no tag survives (a vertical crop) or the copy is trimmed.  A fake registry serves the rows
``frame_index.index_rows`` would store and the manifest lists by tag."""

import json
import shutil
import subprocess
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest

from framemark import frame_index as fi
from framemark.keys import CreatorKey
from framemark.manifest_lookup import LIST_FORMAT, lookup_by_frames, tag_hex
from framemark.registry import seal_hash
from framemark.segments import (SegmentManifest, compute_crop_hashes, compute_phash,
                                compute_tile_hashes)
from tests.test_registry import CID
from tests.test_tile_hashes import SAMPLE, _encode, _natural, _read

ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or not SAMPLE.exists(),
                            reason="needs ffmpeg and the Apollo sample")
N = 90
REG = "https://registry.example"


def _build(key, frames, crops=True, video_id="ep1"):
    return SegmentManifest.build(
        key, CID, video_id, [compute_phash(f) for f in frames], fps=30,
        tile_hashes=[compute_tile_hashes(f) for f in frames],
        crop_hashes=[compute_crop_hashes(f) for f in frames] if crops else None,
        source_size=(1280, 720) if crops else None)


class FakeRegistry:
    """GET /v1/fingerprints/frames and /v1/manifests/<tag>, from published manifests."""

    def __init__(self, *manifests):
        self.manifests = list(manifests)
        self.queries: list[dict] = []

    def __call__(self, url):
        u = urlparse(url)
        if u.path == "/v1/fingerprints/frames":
            q = parse_qs(u.query)
            self.queries.append(q)
            kind, buckets = q["kind"][0], set(q["prefix"])
            assert len(buckets) <= fi.MAX_QUERY_PREFIXES
            rows = [{"prefix": b, "seal_hash": seal_hash(m).hex(), "video_tag": m.video_tag,
                     "frame": f, "creator_id": m.creator_id}
                    for m in self.manifests for k, b, f in fi.index_rows(m) if k == kind and b in buckets]
            return 200, json.dumps({"format": fi.FORMAT, "rows": rows}).encode()
        if u.path.startswith("/v1/manifests/"):
            tag = u.path.rsplit("/", 1)[1]
            ms = [m.to_dict() for m in self.manifests if tag_hex(m.video_tag) == tag]
            return 200, json.dumps({"format": LIST_FORMAT, "manifests": ms}).encode()
        return 404, b""


# -- the index and ranking ---------------------------------------------------------------------

def test_index_rows_every_sixth_frame_and_crops_only_for_v4():
    key = CreatorKey.generate()
    frames = _natural(13, size=(720, 1280))
    v4, v3 = _build(key, frames), _build(key, frames, crops=False)
    assert [(k, f) for k, _, f in fi.index_rows(v3)] == [("full", 0), ("full", 6), ("full", 12)]
    assert [(k, f) for k, _, f in fi.index_rows(v4)] == [
        ("full", 0), ("full", 6), ("full", 12), ("crop", 0), ("crop", 6), ("crop", 12)]
    assert all(len(b) == 4 for _, b, _ in fi.index_rows(v4))


def test_rank_needs_enough_hits_in_a_plausible_order():
    q = fi.Query("crop")
    for i, b in enumerate(["aaaa", "bbbb", "cccc", "dddd", "eeee"]):
        q.add(b, i * 10)
    row = lambda b, f, seal="a" * 64: {"prefix": b, "frame": f, "seal_hash": seal, "video_tag": 1, "creator_id": "x"}
    # In order, gaps like the captured ones (a trimmed copy: offset by 300 frames).
    good = [row(b, 300 + i * 10) for i, b in enumerate(["aaaa", "bbbb", "cccc", "dddd"])]
    assert [c.hits for c in fi.rank(q, good)] == [4]
    # The same buckets scattered over the video don't make a chain.
    scattered = [row(b, f, "b" * 64) for b, f in [("aaaa", 900), ("bbbb", 12), ("cccc", 600), ("dddd", 30)]]
    assert fi.rank(q, scattered) == []
    assert fi.rank(q, good[:3]) == []                      # too few


def test_parse_rows_drops_bad_rows():
    ok = {"prefix": "abcd", "seal_hash": "a" * 64, "video_tag": 5, "frame": 6}
    data = {"format": fi.FORMAT, "rows": [ok, {**ok, "prefix": "xyz"}, {**ok, "video_tag": 1 << 20},
                                          {**ok, "seal_hash": "zz"}, {**ok, "frame": -1}, "junk"]}
    assert len(fi.parse_rows(data)) == 1
    assert fi.parse_rows({"format": "other", "rows": [ok]}) == []


def test_query_stays_within_the_bucket_limit():
    strips = [np.random.default_rng(i).integers(0, 255, (128, 405), dtype=np.uint8) for i in range(40)]
    q = fi.crop_query(strips)
    assert q.kind == "crop" and 0 < len(q.buckets) <= fi.MAX_QUERY_PREFIXES
    assert len({f for fs in q.hits.values() for f in fs}) == fi.QUERY_FRAMES


# -- lookups end to end ------------------------------------------------------------------------

@pytest.fixture(scope="module")
def signed(tmp_path_factory):
    """90 frames of the Apollo sample at 1280x720 as signed (CRF 18), and a v4 manifest."""
    d = tmp_path_factory.mktemp("frames")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "5", "-i", str(SAMPLE), "-frames:v", str(N),
                    "-vf", "scale=1280:720", "-an", "-c:v", "libx264", "-crf", "18", str(d / "signed.mp4")],
                   check=True)
    frames = _read(d / "signed.mp4")
    key = CreatorKey.generate()
    return d, frames, key, _build(key, frames)


def _crop916(frames, off=0.0):
    h, w = frames[0].shape[:2]
    cw = int(h * 9 / 16) // 2 * 2
    x = int(round((w - cw) / 2 + off * w)) // 2 * 2
    return [np.ascontiguousarray(f[:, x:x + cw]) for f in frames]


@ffmpeg
def test_trimmed_vertical_crop_is_found_by_its_frames(signed, tmp_path):
    d, frames, key, m = signed
    other = _build(key, _natural(N, seed=4, size=(720, 1280)), video_id="other")
    reg = FakeRegistry(other, m)
    path = tmp_path / "short.mp4"
    _encode(_crop916(frames[20:]), path, 26)              # cropped, and the first 20 frames cut
    got, source = lookup_by_frames(path, [REG], http_get=reg)
    assert got is not None and seal_hash(got) == seal_hash(m) and source == REG
    assert reg.queries[0]["kind"] == ["crop"]
    assert len(reg.queries[0]["prefix"]) <= fi.MAX_QUERY_PREFIXES


@ffmpeg
def test_key_check_still_decides(signed, tmp_path):
    d, frames, key, m = signed
    path = tmp_path / "short.mp4"
    _encode(_crop916(frames), path, 26)
    got, _ = lookup_by_frames(path, [REG], http_get=FakeRegistry(m), key_ok=lambda _: False)
    assert got is None


@ffmpeg
def test_unrelated_crop_finds_nothing(signed, tmp_path):
    d, frames, key, m = signed
    path = tmp_path / "unrelated.mp4"
    _encode(_crop916(_natural(N, seed=11, size=(720, 1280))), path, 26)
    assert lookup_by_frames(path, [REG], http_get=FakeRegistry(m)) == (None, None)


@ffmpeg
def test_registry_cannot_make_a_wrong_manifest_win(signed, tmp_path):
    """Rows pointing at another manifest (or a lying registry) get nothing past the checks."""
    d, frames, key, m = signed
    decoy = _build(key, _natural(N, seed=2, size=(720, 1280)), video_id="decoy")
    reg = FakeRegistry(decoy)
    real_rows = fi.index_rows(m)
    reg.manifests = [decoy]
    orig = reg.__call__

    def lying(url):          # answer with the real video's buckets, but the decoy's seal and tag
        if "/v1/fingerprints/frames" in url:
            rows = [{"prefix": b, "seal_hash": seal_hash(decoy).hex(), "video_tag": decoy.video_tag,
                     "frame": f} for k, b, f in real_rows if k == "crop"]
            return 200, json.dumps({"format": fi.FORMAT, "rows": rows}).encode()
        return orig(url)
    path = tmp_path / "short.mp4"
    _encode(_crop916(frames), path, 26)
    assert lookup_by_frames(path, [REG], http_get=lying) == (None, None)


@ffmpeg
def test_tagless_full_frame_copy_is_found(signed, tmp_path):
    d, frames, key, m = signed
    path = tmp_path / "trimmed.mp4"
    _encode(frames[15:], path, 28)
    got, _ = lookup_by_frames(path, [REG], http_get=FakeRegistry(m))
    assert got is not None and seal_hash(got) == seal_hash(m)


def test_mirror_directory_has_no_index(tmp_path):
    q = fi.full_query([1 << 200] * 12)
    from framemark.manifest_lookup import fetch_frame_rows
    assert fetch_frame_rows(str(tmp_path), q) == []
