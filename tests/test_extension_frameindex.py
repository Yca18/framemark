"""The extension's frame index client (extension/lib/frameindex.mjs) gives framemark.frame_index's
answers: which frames a lookup queries, the buckets it sends, which rows it keeps, and how it
ranks candidates (a trimmed copy's chain, scattered look-alikes, too few hits, ties)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from framemark import frame_index as fi

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def _cases():
    rnd = random.Random(7)
    seal = lambda i: f"{i:064x}"                                     # noqa: E731
    row = lambda b, f, s, tag=1, cid="a.example": {"prefix": b, "frame": f, "seal_hash": s,   # noqa: E731
                                                   "video_tag": tag, "creator_id": cid}
    ranks = []
    for trial in range(30):
        buckets = [f"{rnd.randrange(1 << 16):04x}" for _ in range(12)]
        hits = [(b, sorted(rnd.sample(range(60), rnd.choice([1, 1, 2])))) for b in buckets]
        rows = []
        for s in range(rnd.randint(1, 6)):
            off = rnd.randrange(0, 400)
            for b, fs in hits:
                if rnd.random() < 0.6:
                    frame = (rnd.randrange(0, 1000) if trial % 2 else          # scattered look-alikes
                             max(0, off + fs[0] * rnd.choice([1, 1, 2]) + rnd.randint(-8, 8)))
                    rows.append(row(b, frame, seal(trial * 10 + s), tag=s, cid=f"c{s}.example"))
        rnd.shuffle(rows)
        ranks.append({"hits": hits, "rows": {"format": fi.FORMAT, "rows": rows}})
    good = row("abcd", 6, seal(1))
    parse = [{"format": fi.FORMAT, "rows": [good, {**good, "prefix": "xyz"}, {**good, "video_tag": 1 << 20},
                                            {**good, "seal_hash": "zz"}, {**good, "frame": -1}, "junk",
                                            {**good, "prefix": "ABCD"}, {**good, "creator_id": None}]},
             {"format": "other", "rows": [good]}, None, {"format": fi.FORMAT, "rows": "x"}]
    full = [[f"{rnd.getrandbits(256):064x}" for _ in range(n)] for n in (0, 1, 7, 10, 33, 90)]
    positions = [[n, k] for n in (0, 1, 5, 10, 11, 37, 600) for k in (1, 4, 10)]
    return {"rank": ranks, "parse": parse, "full": full, "positions": positions}


def test_js_frame_index_matches_python(tmp_path):
    cases = _cases()
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases))
    out = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "frameindex.mjs"), str(path)],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    js = json.loads(out.stdout)
    assert js["positions"] == [fi.query_positions(n, k) for n, k in cases["positions"]]
    want_parsed = [[[r["seal_hash"], r["video_tag"], r["prefix"], r["frame"], r["creator_id"]]
                    for r in fi.parse_rows(d)] for d in cases["parse"]]
    assert js["parsed"] == want_parsed
    for hs, got in zip(cases["full"], js["full"]):
        q = fi.full_query([int(h, 16) for h in hs])
        assert got["buckets"] == q.buckets and got["hits"] == q.hits
    found = 0
    for c, got in zip(cases["rank"], js["ranked"]):
        q = fi.Query("crop")
        for b, frames in c["hits"]:
            for f in frames:
                q.add(b, f)
        want = [[x.seal_hash, x.video_tag, x.creator_id, x.hits] for x in fi.rank(q, fi.parse_rows(c["rows"]))]
        assert got == want
        found += bool(want)
    assert 0 < found < len(cases["rank"])            # the cases reach both outcomes


def test_js_bucket_rule_matches_python():
    """buckets.mjs against framemark.buckets (roadmap #26): the same prefix length for the same
    store size, and the same shortened prefixes."""
    from framemark import buckets as bk

    sizes = [0, 1, 19, 20, 319, 320, 321, 5119, 5120, 81919, 81920, 1310719, 1310720, 2 ** 40]
    script = (
        "import { lookupChars, shorten } from './extension/lib/buckets.mjs';"
        f"const sizes = {json.dumps(sizes)};"
        "console.log(JSON.stringify({chars: [lookupChars(null), ...sizes.map((n) => lookupChars(n))],"
        "short: [0, 1, 2, 3, 4].map((c) => shorten(['abcd', 'abff', '0123'], c))}));")
    out = subprocess.run([NODE, "--input-type=module", "-e", script], cwd=ROOT, capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["chars"] == [bk.lookup_chars(None), *(bk.lookup_chars(n) for n in sizes)]
    assert got["short"] == [bk.shorten(["abcd", "abff", "0123"], c) for c in range(5)]
