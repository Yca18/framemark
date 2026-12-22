"""The extension checks "derived from" records (``framemark-derived/1``, roadmap #24) with
``extension/lib/derived.mjs``: the same answer as the core's ``framemark.derived.check`` for
every outcome (match, edited, mismatch, unchecked, invalid), byte for byte in its JSON, and the
verdict shows the label as a neutral note (D9) or amber (D10), never red.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

SOUND_NOTE = "Only the picture is checked, not the sound: the audio could have been replaced."

from framemark import derived as dv
from framemark.keys import CreatorKey
from framemark.registry import canonical_json, seal_hash
from framemark.segments import HASH_BITS, SegmentManifest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")
X, Y = "example.com", "example.org"


def _rand(rng, bits):
    return int.from_bytes(rng.bytes(bits // 8), "big")


def _source(key, n=90):
    rng = np.random.default_rng(5)
    ph = [_rand(rng, HASH_BITS) for _ in range(n)]
    tiles = [[_rand(rng, 64) for _ in range(16)] for _ in range(n)]
    return SegmentManifest.build(key, X, "talk", ph, segment_frames=30, tile_hashes=tiles), ph, tiles


def _clip(key, ph, tiles, *, edit=False, vid="talk-clip"):
    ph, tiles = list(ph[20:80]), [list(t) for t in tiles[20:80]]
    if edit:    # a caption bar: the full-frame hash and the bottom row of tiles change
        ph = [p ^ ((1 << 64) - 1) for p in ph]
        tiles = [t[:12] + [x ^ ((1 << 40) - 1) for x in t[12:]] for t in tiles]
    return SegmentManifest.build(key, Y, vid, ph, segment_frames=30, tile_hashes=tiles)


def _record(key, clip, src, ranges, extra=None):
    m = SegmentManifest.from_dict(clip.to_dict())
    rec = dv.DerivedRecord.sign(key, m, [dv.Source.of(src, ranges)])
    if extra:      # a field a later writer adds, inside the signature
        body = {**rec.body(), **extra}
        rec = dv.DerivedRecord.from_dict({**body, "signature": key.sign(dv.SIG_DOMAIN + canonical_json(body)).hex()})
    dv.attach(m, rec)
    return m


def _cases():
    kx, ky = CreatorKey.generate(), CreatorKey.generate()
    src, ph, tiles = _source(kx)
    clip = _clip(ky, ph, tiles)
    whole = [dv.Range((0, 59), (20, 79))]
    trusted = [kx.public_key.to_base64()]
    tampered = _record(ky, clip, src, whole)
    tampered.derived = {**tampered.derived, "kind": "reaction"}
    moved = _clip(ky, ph[1:], tiles[1:], vid="talk-clip")
    moved.derived = _record(ky, clip, src, whole).derived
    return {
        "match": (_record(ky, clip, src, whole), [src], trusted),
        "match, later field": (_record(ky, clip, src, whole, {"note": "ünïcode ✓"}), [src], trusted),
        "edited": (_record(ky, _clip(ky, ph, tiles, edit=True), src, whole), [src], trusted),
        "mismatch": (_record(ky, clip, src, [dv.Range((0, 59), (0, 59))]), [src], trusted),
        "source missing": (_record(ky, clip, src, whole), [], trusted),
        "source key untrusted": (_record(ky, clip, src, whole), [src], []),
        "tampered": (tampered, [src], trusted),
        "signed by another key": (_record(kx, clip, src, whole), [src], trusted),
        "moved to another video": (moved, [src], trusted),
        "malformed": (_malformed(clip), [src], trusted),
        "none": (clip, [src], trusted),
    }


def _malformed(clip):
    m = SegmentManifest.from_dict(clip.to_dict())
    m.derived = {"format": dv.FORMAT, "kind": "clip"}
    return m


def _python(m, sources, trusted):
    by_seal = {seal_hash(s).hex(): s for s in sources}
    found = dv.check(m, fetch=lambda tag, sh: by_seal.get(sh), key_ok=lambda s: s.public_key_b64 in trusted)
    return None if found is None else found.to_dict()


def test_extension_matches_the_core(tmp_path):
    cases = _cases()
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([{"manifest": m.to_dict(), "sources": [s.to_dict() for s in srcs],
                                 "trusted": t} for m, srcs, t in cases.values()]))
    out = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "derived.mjs"), str(path)],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    got = dict(zip(cases, json.loads(out.stdout)))
    want = {name: _python(*args) for name, args in cases.items()}
    statuses = {name: (w or {}).get("status") for name, w in want.items()}
    assert statuses == {"match": "match", "match, later field": "match", "edited": "edited",
                        "mismatch": "mismatch", "source missing": "unchecked",
                        "source key untrusted": "unchecked", "tampered": "invalid",
                        "signed by another key": "invalid", "moved to another video": "invalid",
                        "malformed": "invalid", "none": None}
    for name in cases:
        js = dict(got[name]["derived"] or {}) or None
        py = dict(want[name] or {}) or None
        # The reasons a record fails are worded by each side; the outcome must agree exactly.
        if js:
            js.pop("errors", None)
        if py:
            py.pop("errors", None)
        assert js == py, name

    def verdict(name):
        v = got[name]["verdict"]
        assert v["lines"][0] == SOUND_NOTE, name       # the picture is signed, not the sound
        return v["level"], v["lines"][1:]

    assert verdict("match") == ("green", [f"Clip of {X}'s video."])          # D9: a neutral note
    assert verdict("source missing") == ("green", [f"Says it uses {X}'s video (not checked)."])
    for name in ("edited", "mismatch", "tampered"):
        level, lines = verdict(name)
        assert level == "amber", name                                         # D10: never red
        assert lines == [got[name]["derived"]["label"] + "."]
    assert verdict("none") == ("green", [])
