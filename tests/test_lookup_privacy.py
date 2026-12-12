"""Lookup privacy (roadmap #26): content lookups send only as many hex digits of a bucket as
the store size allows (``framemark.buckets``), and never the full tag once buckets are on."""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from framemark import buckets as bk
from framemark import frame_index as fi
from framemark.keys import CreatorKey
from framemark.manifest_lookup import (LIST_FORMAT, bucket_path, fetch_candidates, fetch_frame_rows,
                                       parse_bucket, tag_hex)
from framemark.mirror import MirrorTransport, _sync_manifests, bucket_path_for
from framemark.registry import seal_hash
from tests.test_frame_index import _build
from tests.test_tile_hashes import _natural

SRC = "https://registry.example"


# -- the rule ----------------------------------------------------------------------------------

def test_prefix_length_grows_one_digit_per_16x_and_starts_at_everything():
    assert bk.lookup_chars(None) == 4                      # no verified count: as before
    assert [bk.lookup_chars(n) for n in (0, 16, 319)] == [0, 0, 0]
    assert [bk.lookup_chars(n) for n in (320, 5120, 81920, 2 ** 40)] == [1, 2, 3, 4]
    assert bk.shorten(["abcd", "abff", "0123"], 2) == ["01", "ab"]
    assert bk.shorten(["abcd"], 0) == [""]


def _leaf(record):
    return json.dumps({"record": record}).encode()


def test_store_size_is_the_signed_anchor_count():
    leaves = [_leaf({"type": "register", "creator_id": "a.example"}),
              _leaf({"type": "anchor", "size": 3, "root": "00" * 32}),
              _leaf({"type": "anchor", "size": 1, "root": "11" * 32}),
              _leaf({"type": "anchor", "size": "x"}), b"not json"]
    assert bk.anchored_seals(leaves) == 4


def test_paging_follows_next_and_stops_on_a_loop():
    calls = []

    def get(path):
        calls.append(path)
        q = parse_qs(urlparse(path).query)
        after = q.get("after", [""])[0]
        nxt = {"": "aa", "aa": "bb", "bb": "bb"}[after]       # the third page loops
        return 200, {"format": "f", "rows": [after or "first"], "next": nxt}

    status, data = bk.fetch_paged(get, "/x", [("prefix", "")], "rows")
    assert status == 200 and data["rows"] == ["first", "aa", "bb"] and len(calls) == 3

    def failing(path):
        return (200, {"rows": [1], "next": "aa"}) if "after" not in path else (500, None)
    assert bk.fetch_paged(failing, "/x", [], "rows") == (200, {"rows": [1], "next": "aa"})


# -- manifests by bucket ------------------------------------------------------------------------

@pytest.fixture(scope="module")
def manifests():
    key = CreatorKey.generate()
    frames = _natural(12, size=(360, 640))
    return [_build(key, frames, crops=False, video_id=f"ep{i}") for i in range(3)]


class Store:
    """A registry with buckets: records every path asked for."""

    def __init__(self, manifests, buckets=True):
        self.manifests, self.buckets, self.paths = manifests, buckets, []

    def __call__(self, url):
        u = urlparse(url)
        self.paths.append(u.path + ("?" + u.query if u.query else ""))
        if u.path.startswith("/v1/manifest-buckets/") and self.buckets:
            p = parse_bucket(u.path.rsplit("/", 1)[1])
            ms = [m.to_dict() for m in self.manifests if tag_hex(m.video_tag).startswith(p)]
            return 200, json.dumps({"format": LIST_FORMAT, "bucket": p, "manifests": ms, "next": None}).encode()
        if u.path.startswith("/v1/manifests/"):
            tag = u.path.rsplit("/", 1)[1]
            ms = [m.to_dict() for m in self.manifests if tag_hex(m.video_tag) == tag]
            return 200, json.dumps({"format": LIST_FORMAT, "manifests": ms, "next": None}).encode()
        return 404, b""


def test_a_small_store_is_fetched_whole_and_the_tag_never_sent(manifests):
    store = Store(manifests)
    want = manifests[1]
    got = fetch_candidates(SRC, want.video_tag, http_get=store, chars=0)
    assert want.video_tag in {m.video_tag for m in got} and all(m.video_tag == want.video_tag for m in got)
    assert store.paths == ["/v1/manifest-buckets/all"]
    assert not any(tag_hex(want.video_tag) in p for p in store.paths)


def test_a_bucket_sends_only_its_digits(manifests):
    store = Store(manifests)
    tag = tag_hex(manifests[0].video_tag)
    fetch_candidates(SRC, manifests[0].video_tag, http_get=store, chars=2)
    assert store.paths == [f"/v1/manifest-buckets/{tag[:2]}"]


def test_a_server_without_buckets_never_gets_the_tag(manifests):
    store = Store(manifests, buckets=False)
    assert fetch_candidates(SRC, manifests[0].video_tag, http_get=store, chars=1) == []
    assert all(not p.startswith("/v1/manifests/") for p in store.paths)


def test_full_buckets_still_ask_by_tag(manifests):
    store = Store(manifests)
    fetch_candidates(SRC, manifests[0].video_tag, http_get=store)
    assert store.paths == [f"/v1/manifests/{tag_hex(manifests[0].video_tag)}"]


def test_bucket_paths():
    assert bucket_path("") == "/v1/manifest-buckets/all" and bucket_path("a1") == "/v1/manifest-buckets/a1"
    assert parse_bucket("all") == "" and parse_bucket("abc") == "abc"
    assert parse_bucket("abcd") is None and parse_bucket("AB") is None
    with pytest.raises(ValueError):
        bucket_path("abcd")


# -- the frame index by bucket -------------------------------------------------------------------

def test_frame_rows_are_asked_for_by_short_prefix_and_filtered_here():
    q = fi.Query("full")
    for i, b in enumerate(["ab01", "ab02", "cd03"]):
        q.add(b, i * 6)
    sent = []

    def get(url):
        u = urlparse(url)
        sent.append(parse_qs(u.query, keep_blank_values=True)["prefix"])
        rows = [{"prefix": p, "seal_hash": "e" * 64, "video_tag": 1, "frame": 0, "creator_id": "x"}
                for p in ("ab01", "ab99", "cd03", "ffff")]
        return 200, json.dumps({"format": fi.FORMAT, "rows": rows, "next": None}).encode()

    rows = fetch_frame_rows(SRC, q, http_get=get, chars=2)
    assert sent == [["ab", "cd"]]
    assert sorted(r["prefix"] for r in rows) == ["ab01", "cd03"]
    fetch_frame_rows(SRC, q, http_get=get, chars=0)
    assert sent[-1] == [""]


# -- mirrors carry the buckets ----------------------------------------------------------------------

def test_mirror_sync_writes_buckets_that_the_transport_serves(tmp_path, manifests):
    by_tag: dict[str, list] = {}
    for m in manifests:
        by_tag.setdefault(tag_hex(m.video_tag), []).append(m.to_dict())

    def get(url):
        path = urlparse(url).path
        if path == "/v1/manifests":
            return 200, json.dumps({"format": "framemark-manifest-tags/1",
                                    "tags": {t: len(v) for t, v in by_tag.items()}}).encode()
        tag = path.rsplit("/", 1)[1]
        return 200, json.dumps({"format": LIST_FORMAT, "manifests": by_tag.get(tag, []), "next": None}).encode()

    # A small store: clients fetch everything (0 digits), so that is the only bucket written.
    assert _sync_manifests(get, SRC, tmp_path, 0) == len(by_tag)
    every = json.loads((tmp_path / bucket_path_for("")).read_text())
    assert {seal_hash(m).hex() for m in manifests} == {
        seal_hash(type(manifests[0]).from_dict(d)).hex() for d in every["manifests"]}
    t = tag_hex(manifests[0].video_tag)
    assert not (tmp_path / bucket_path_for(t[:1])).exists()      # not a level clients ask for
    got = fetch_candidates(str(tmp_path), manifests[0].video_tag, chars=0)
    assert seal_hash(manifests[0]).hex() in {seal_hash(m).hex() for m in got}
    # An HTTP mirror serves the same files at the same paths.
    assert len(MirrorTransport(str(tmp_path))._fetch(bucket_path_for(""))["manifests"]) == len(manifests)

    # The store grew past 16 x 20: clients now send one digit. The whole level is written,
    # even with no new tags, and the everything-bucket is dropped (it would grow without limit).
    assert _sync_manifests(get, SRC, tmp_path, 1) == 0
    assert not (tmp_path / bucket_path_for("")).exists()
    one = json.loads((tmp_path / bucket_path_for(t[:1])).read_text())
    from framemark.segments import SegmentManifest
    assert one["manifests"] and all(tag_hex(SegmentManifest.from_dict(d).video_tag).startswith(t[:1])
                                    for d in one["manifests"])
    got = fetch_candidates(str(tmp_path), manifests[0].video_tag, chars=1)
    assert seal_hash(manifests[0]).hex() in {seal_hash(m).hex() for m in got}
    levels = {len(f.name) for f in (tmp_path / bucket_path_for("0")).parent.iterdir()}
    assert levels == {1}

    # Four digits is the whole tag: the per-tag files serve it, and no bucket files remain.
    _sync_manifests(get, SRC, tmp_path, 4)
    assert not any((tmp_path / bucket_path_for("0")).parent.iterdir())
    got = fetch_candidates(str(tmp_path), manifests[0].video_tag, chars=4)
    assert seal_hash(manifests[0]).hex() in {seal_hash(m).hex() for m in got}
