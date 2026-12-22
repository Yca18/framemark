"""A signed video uploaded with its opening or ending cut off: the extension says which part of
the signed video the copy is (docs/extension.md "Excerpts").

Before 0.2.8 the in-page badge never sent the <video>'s duration, so a trim was only seen when
the capture itself began at media time 0 or reached the end, which the badge's never does (it
reads the tag first). A copy cut to leave out context read plain green. Now the duration and
where the stream is placed say where the copy starts and ends in the signed video, wherever the
viewer joins: amber "Excerpt", with the range and what's missing. Never green, and not red: what
it shows was signed, in order. The CLI still fails a trimmed file (it reports what it decodes).

Frames are the synthetic clips of test_extension_stream.py, as test_extension_no_match.py sends them.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from framemark.keys import CreatorKey
from framemark.manifest_lookup import tag_hex

from tests.test_extension_no_match import FPS, _captured, _swap_middle
from tests.test_extension_stream import _manifest, _video

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
CID = "example.com"
N = 150                                    # 6 s at 25 fps


def _run(tmp, runs):
    if NODE is None:
        pytest.skip("needs node")
    path = Path(tmp) / "cases.json"
    path.write_text(json.dumps(runs))
    out = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "excerpt.mjs"), str(path)],
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    return {r["name"]: v for r, v in zip(runs, json.loads(out.stdout))}


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    key = CreatorKey.generate()
    clip, other = _video(31, 240, 320, N), _video(32, 240, 320, N)
    m = _manifest(key, CID, "clip", clip)
    vt = m.video_tag
    lists = {f"/v1/manifests/{tag_hex(vt)}": [m.to_dict()]}
    play = list(enumerate(clip))

    def copy(a=0, b=N, extra=0):
        """Signed frames a..b-1 as an upload, `extra` seconds of something else after them."""
        return play[a:b], {"duration": (b - a) / FPS + extra, "ended": False}

    def badge(seq, media, start=20, stretches=2, count=30):
        """As the badge reads a copy: from `start` (after its tag scan), in stretches of `count`
        presented frames, each sent with the <video>'s state then."""
        out = []
        for k in range(stretches):
            s = start + k * count
            if s >= len(seq):
                break
            frames = _captured(seq, vt, step=2, count=count, start=s)
            ended = s + count >= len(seq)
            out.append({"frames": frames, "media": {**media, "ended": ended and media["ended"] is not False}})
        return out

    runs = []

    def add(name, seq_media, **kw):
        seq, media = seq_media
        runs.append({"name": name, "lists": lists, "stretches": badge(seq, media, **kw)})

    add("whole", copy())
    add("whole, joined late", copy(), start=60)
    add("whole, to the end", copy(), start=90, count=30)
    add("front cut", copy(a=50))                       # the first 2 s gone
    add("end cut", copy(b=100))                        # the last 2 s gone
    add("both cut", copy(a=25, b=125))                 # 1 s off each end
    add("front cut, joined late", copy(a=50), start=40)
    add("within slack", copy(a=2, b=N - 2))            # RESYNC_FRAMES at each end: not an excerpt
    add("unsigned ending", copy(extra=2.0))            # 2 s of something else after the signed video
    # Cut and edited: red, as before.
    seq, media = copy(a=50)
    swapped = [(i, _swap_middle(f, other[i])) if 30 <= k < 60 else (i, f) for k, (i, f) in enumerate(seq)]
    runs.append({"name": "front cut, middle swapped", "lists": lists, "stretches": badge(swapped, media)})
    # Without the <video>'s state (older pages, tab capture): no excerpt is seen.
    runs.append({"name": "front cut, no media", "lists": lists,
                 "stretches": [{**s, "media": None} for s in badge(*copy(a=50))]})
    runs.append({"name": "front cut, tab capture", "lists": lists, "screen": True, "stretches": badge(*copy(a=50))})
    return _run(tmp_path_factory.mktemp("excerpt"), runs)


def _levels(vs):
    return [v["level"] for v in vs]


def test_whole_copies_stay_green(got):
    for name in ("whole", "whole, joined late", "whole, to the end", "within slack"):
        vs = got[name]
        assert set(_levels(vs)) == {"green"}, (name, vs[-1])
        assert not any("Excerpt" in x for v in vs for x in v["lines"])


def test_a_cut_copy_is_an_amber_excerpt_with_its_range(got):
    want = {
        "front cut": "Excerpt: this copy is 0:02–0:06 of a 0:06 video example.com signed. The first 0:02 is not in it.",
        "end cut": "Excerpt: this copy is 0:00–0:04 of a 0:06 video example.com signed. The last 0:02 is not in it.",
        "both cut": "Excerpt: this copy is 0:01–0:05 of a 0:06 video example.com signed. "
                    "The first 0:01 and the last 0:01 are not in it.",
        "front cut, joined late": "Excerpt: this copy is 0:02–0:06 of a 0:06 video example.com signed. "
                                  "The first 0:02 is not in it.",
    }
    for name, line in want.items():
        vs = got[name]
        # From the first verdict on, and every one after: never green, never red.
        assert set(_levels(vs)) == {"amber"}, (name, [(v["level"], v["title"]) for v in vs])
        for v in vs:
            assert v["title"] == f"Excerpt · picture signed by {CID}", (name, v["title"])
            assert line in v["lines"], (name, v["lines"])


def test_an_unsigned_part_beyond_the_signed_video_is_named(got):
    v = got["unsigned ending"][-1]
    assert v["level"] == "amber" and v["title"] == f"Partly signed · picture signed by {CID}", v
    assert f"0:02 of this copy is not part of what {CID} signed, and wasn't checked." in v["lines"], v["lines"]


def test_a_cut_and_edited_copy_is_red(got):
    vs = got["front cut, middle swapped"]
    assert vs[-1]["level"] == "red" and vs[-1]["title"] == "Changed since signing", vs[-1]


def test_without_the_videos_state_no_excerpt_is_claimed(got):
    assert set(_levels(got["front cut, no media"])) == {"green"}
    # Tab capture: amber for being a screen read, but it knows no media time, so no range.
    for v in got["front cut, tab capture"]:
        assert v["level"] == "amber" and not any("Excerpt" in x for x in v["lines"]), v
