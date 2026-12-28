"""A framemark tag in the picture, but no signed manifest matches the frames: the extension's
verdict (extension/lib/check.mjs, verdict.mjs; docs/extension.md "What the verdict says").

Found on YouTube with 0.2.3: dctmark videos with the middle of the picture swapped, or cut into
pieces and shuffled, read gray ("No framemark signature found", no badge) where
``framemark verify`` says FAIL. Two causes:

- Choosing a manifest counted frames that match a signed frame out of order (``discontinuity``)
  against it. The CLI's ``content_score`` checks each frame on its own, so a shuffle still picks
  its manifest, and the full check then fails the cuts.
- Frames that match no candidate at all (the middle swapped) fell through to "no signature".
  Now: a tag read on 3+ frames, a manifest under that tag that verifies, and no candidate
  matching is red, "Changed since signing", naming no creator (tags are 16 bits and anyone can
  burn one in). Amber in tab capture. Gray still when the registry has no manifest for the tag
  or can't be reached, and when no tag was read (crops and zooms lose it).

Frames are the synthetic clips of test_extension_stream.py, hashed by Python, with the dctmark
segment tags the WASM core would read.
"""

from __future__ import annotations

import gzip
import json
import random
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from framemark import dctmark
from framemark.frametag import FrameTag
from framemark.keys import CreatorKey
from framemark.manifest_lookup import select_manifest, tag_hex
from framemark.segments import compute_phash

from tests.test_extension_stream import _edges, _feat, _manifest, _noise, _video

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
FPS = 25
CID = "example.com"
N = 120


def _swap_middle(rgb, other):
    """The middle 40 % x 40 % of the picture replaced by another video's (a face-sized swap)."""
    out = rgb.copy()
    h, w = rgb.shape[:2]
    ys, xs = slice(3 * h // 10, 7 * h // 10), slice(3 * w // 10, 7 * w // 10)
    out[ys, xs] = other[ys, xs]
    return out


def _logo(rgb):
    """A small opaque logo in the top-right corner: it misses the full-frame pHash, and the tiles
    it covers are edge tiles (a partial match, as captions are)."""
    out = rgb.copy()
    w = rgb.shape[1]
    out[6:46, w - 46:w - 6] = 255
    return out


def _shuffled(frames, piece=5, seed=7):
    """Cut into `piece`-frame pieces and put them back in a shuffled order: [(original index, rgb)]."""
    order = list(range(0, len(frames), piece))
    random.Random(seed).shuffle(order)
    return [(i, frames[i]) for start in order for i in range(start, min(start + piece, len(frames)))]


def _captured(seq, vt, *, step=3, count=40, tags=True, edit=None, start=0):
    """What the badge sends: every `step`th frame of the `count` presented from `start` (a viewer
    who joined there), each carrying the dctmark segment tag of the signed frame it shows.
    `seq`: [(signed index, rgb)] in play order."""
    out = []
    for pos in range(start, min(start + count, len(seq)), step):
        i, rgb = seq[pos]
        rgb = edit(pos, rgb) if edit else rgb
        f = _feat(_noise(rgb, pos), FrameTag(vt, i // 30) if tags else None, True)
        f.pop("rgb")
        f.update(t=pos / FPS, tile_grid=4, tile_bits=64)
        out.append(f)
    return out


def _untagged(frames):
    return [{**f, "tag": None} for f in frames]


def _tagged_first(frames, n):
    """The tag read on only the first `n` frames."""
    return [{**f, "tag": f["tag"] if k < n else None} for k, f in enumerate(frames)]


@pytest.fixture(scope="module")
def clips():
    key = CreatorKey.generate()
    clip = _video(21, 240, 320, N)
    other = _video(22, 240, 320, N)
    m = _manifest(key, CID, "clip", clip)
    broken = _manifest(key, CID, "clip", clip)
    broken.segments[0].phashes[0] ^= 1                     # no longer verifies
    assert not broken.verify().valid and broken.video_tag == m.video_tag
    return clip, other, m, broken


def _run(cases):
    if NODE is None:
        pytest.skip("needs node")
    path = Path(cases["dir"]) / "cases.json"
    path.write_text(json.dumps(cases["runs"]))
    out = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "nomatch.mjs"), str(path)],
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    return {c["name"]: v for c, v in zip(cases["runs"], json.loads(out.stdout))}


@pytest.fixture(scope="module")
def got(clips, tmp_path_factory):
    clip, other, m, broken = clips
    vt = m.video_tag
    path = f"/v1/manifests/{tag_hex(vt)}"
    listed = {path: [m.to_dict()]}
    play = list(enumerate(clip))
    swapped = lambda pos, rgb: _swap_middle(rgb, other[pos])          # noqa: E731
    runs = [
        # Honest copies: as before.
        {"name": "re-encode", "frames": _captured(play, vt), "lists": listed},
        {"name": "captions", "frames": _captured(play, vt, edit=lambda p, f: _edges(f)), "lists": listed},
        # Crops and zooms lose the dctmark tag (test_crops_and_zooms_lose_the_dctmark_tag).
        # A corner logo, the capture joining after frame 0 (on YouTube the first frame read is
        # about 0.5 s in): the logo misses the pHash, so only the tiles can place the stream.
        {"name": "corner logo", "frames": _captured(play, vt, edit=lambda p, f: _logo(f)), "lists": listed},
        {"name": "corner logo, joined late", "frames": _captured(play, vt, edit=lambda p, f: _logo(f), start=32),
         "lists": listed},
        {"name": "cropped, no tag", "frames": _captured(play, vt, tags=False), "lists": listed},
        # Tampered.
        {"name": "shuffled", "frames": _captured(_shuffled(clip), vt, step=2), "lists": listed},
        {"name": "shuffled, corner logo, joined late", "lists": listed,
         "frames": _captured(_shuffled(clip), vt, step=2, edit=lambda p, f: _logo(f), start=7)},
        {"name": "middle swapped", "frames": _captured(play, vt, edit=swapped), "lists": listed},
        {"name": "unrelated, tag burned in", "frames": _captured(list(enumerate(other)), vt), "lists": listed},
        {"name": "middle swapped, tab capture", "frames": _captured(play, vt, edit=swapped), "lists": listed,
         "screen": True},
        # Nothing to compare against: gray.
        {"name": "registry has none", "frames": _captured(play, vt, edit=swapped), "lists": {}},
        {"name": "registry unreachable", "frames": _captured(play, vt, edit=swapped), "lists": listed,
         "unreachable": True},
        {"name": "only an invalid manifest", "frames": _captured(play, vt, edit=swapped),
         "lists": {path: [broken.to_dict()]}},
        # The tag read while scanning, before these frames (the page sends those reads along):
        # a swapped middle can blank it for seconds (youtu.be/1JoCK6qD5pE).
        {"name": "middle swapped, tag read only while scanning", "lists": listed,
         "frames": _untagged(_captured(play, vt, edit=swapped)), "tag_reads": [[vt, 0]] * 3},
        {"name": "middle swapped, one read while scanning, two here", "lists": listed,
         "frames": _tagged_first(_captured(play, vt, edit=swapped), 2), "tag_reads": [[vt, 0]]},
        {"name": "re-encode, tag read only while scanning", "lists": listed,
         "frames": _untagged(_captured(play, vt)), "tag_reads": [[vt, 0]] * 3},
        {"name": "two reads while scanning, none here", "lists": listed,
         "frames": _untagged(_captured(play, vt, edit=swapped)), "tag_reads": [[vt, 0]] * 2},
        {"name": "malformed reads are dropped", "lists": listed,
         "frames": _untagged(_captured(play, vt, edit=swapped)), "tag_reads": [[vt, 0], [vt, 0], [vt, -1]]},
        {"name": "too many reads are dropped", "lists": listed,
         "frames": _untagged(_captured(play, vt, edit=swapped)), "tag_reads": [[vt, 0]] * 33},
        {"name": "another tag's reads don't add up", "lists": listed,
         "frames": _tagged_first(_captured(play, vt, edit=swapped), 2), "tag_reads": [[vt ^ 1, 0]] * 2},
        {"name": "tag on two frames", "lists": listed,
         "frames": [{**f, "tag": f["tag"] if k < 2 else None} for k, f in enumerate(_captured(play, vt, edit=swapped))]},
    ]
    return _run({"dir": tmp_path_factory.mktemp("nomatch"), "runs": runs})


def test_honest_copies_keep_their_verdicts(got):
    assert (got["re-encode"]["level"], got["re-encode"]["title"]) == ("green", f"Picture signed by {CID}")
    assert got["captions"]["level"] == "amber" and "Partly matches" in got["captions"]["title"]
    v = got["cropped, no tag"]
    assert (v["level"], v["title"]) == ("grey", "No framemark signature found") and v["requested"] == []


def test_a_breakdown_that_cannot_be_read_never_changes_a_verdict(got):
    """Every case here runs with log entries the popup's breakdown can't read (nomatch.mjs). The
    verdicts stay what they are, and the popup says the record couldn't be read."""
    v = got["re-encode"]
    assert (v["level"], v["title"]) == ("green", f"Picture signed by {CID}")
    assert v["rows"]["picture"][0] == "Matches"
    assert v["rows"]["record"] == ["Couldn't check", "framemark's public record couldn't be read for this video."]
    assert got["middle swapped"]["level"] == "red"
    assert got["middle swapped"]["rows"]["picture"][0] == "Doesn't match"


@pytest.mark.parametrize("name", ["corner logo", "corner logo, joined late"])
def test_a_corner_logo_partly_matches(got, name):
    """Every frame matches by its tiles only. Joined late, the first frame used to be read as out
    of order: the pHash couldn't place the stream, so the tiles were tried from frame 0 and the
    match in the frame's own segment counted as a jump (red "Changed since signing"). The CLI,
    which decodes from frame 0, finds every frame partial."""
    v = got[name]
    assert v["level"] == "amber" and "Partly matches" in v["title"], v
    assert v["session"]


def test_a_shuffle_with_a_corner_logo_stays_red(got):
    """Placing the first frame by its tiles doesn't excuse the cuts after it."""
    v = got["shuffled, corner logo, joined late"]
    assert (v["level"], v["title"]) == ("red", "Changed since signing"), v
    assert "discontinuity" in v["lines"][0], v


def test_a_shuffled_video_picks_its_manifest_as_the_cli_does(clips, got):
    """Out-of-order frames match a signed frame: they count for the choice (content_score), and
    the check that follows reports the cuts."""
    clip, _, m, _ = clips
    seq = _shuffled(clip)
    samples = [(compute_phash(_noise(rgb, pos)), FrameTag(m.video_tag, i // 30), True)
               for pos, (i, rgb) in enumerate(seq[:90])]
    assert select_manifest(samples, [m], m.video_tag) is m              # the CLI picks it
    v = got["shuffled"]
    assert (v["level"], v["title"]) == ("red", "Changed since signing"), v
    assert "discontinuity" in v["lines"][0] and CID in v["lines"][0], v
    assert v["session"]


@pytest.mark.parametrize("name", ["middle swapped", "unrelated, tag burned in",
                                  "middle swapped, tag read only while scanning",
                                  "middle swapped, one read while scanning, two here"])
def test_a_tag_with_no_matching_manifest_is_red_and_names_no_one(got, name):
    v = got[name]
    assert (v["level"], v["title"]) == ("red", "Changed since signing"), v
    assert v["final"] is True and not v["session"]             # nothing to keep checking against
    assert not any(CID in x for x in [v["title"], *v["lines"]]), v
    assert "don't match any signed video" in " ".join(v["lines"]), v


def test_tab_capture_makes_it_amber(got):
    v = got["middle swapped, tab capture"]
    assert v["level"] == "amber" and v["final"] is True, v
    assert not any(CID in x for x in [v["title"], *v["lines"]]), v
    assert any("tab capture" in x for x in v["lines"]), v


def test_reads_made_while_scanning_count_for_an_honest_copy_too(got):
    """The tag fading after the gate doesn't turn an honest copy gray."""
    v = got["re-encode, tag read only while scanning"]
    assert (v["level"], v["title"]) == ("green", f"Picture signed by {CID}"), v


@pytest.mark.parametrize("name", ["registry has none", "registry unreachable", "only an invalid manifest",
                                  "tag on two frames", "two reads while scanning, none here",
                                  "another tag's reads don't add up", "malformed reads are dropped",
                                  "too many reads are dropped"])
def test_nothing_to_compare_against_stays_gray(got, name):
    v = got[name]
    assert (v["level"], v["title"]) == ("grey", "No framemark signature found"), v
    if name not in ("registry has none", "registry unreachable", "only an invalid manifest"):
        assert v["requested"] == []                               # the 3-frame gate: no lookup


def _fixture(name):
    index = json.loads((ROOT / "tests" / "fixtures" / "extension" / "frames.json").read_text())
    f = next(f for f in index["frames"] if f["name"] == name)
    raw = gzip.decompress((ROOT / "tests" / "fixtures" / "extension" / f"{name}.rgb.gz").read_bytes())
    return np.frombuffer(raw, np.uint8).reshape(f["height"], f["width"], 3).copy(), FrameTag(**index["tag"])


def _read(rgb, frames=8):
    acc = dctmark.TagAccumulator()
    tags = [acc.push_rgb(rgb) for _ in range(frames)]
    return [t for t in tags if t is not None]


def test_crops_and_zooms_lose_the_dctmark_tag():
    """Why a cropped or zoomed copy can't turn red: the tag isn't read at all (the WASM core
    reads dctmark bit for bit as Python does, test_extension_parity.py)."""
    rgb, tag = _fixture("apollo_480p_a")
    h, w = rgb.shape[:2]
    assert set(_read(rgb)) == {tag}
    zoom3 = cv2.resize(rgb[round(h * .015):h - round(h * .015), round(w * .015):w - round(w * .015)], (w, h),
                       interpolation=cv2.INTER_AREA)
    side10 = cv2.resize(rgb[:, : round(w * .9)], (w, h), interpolation=cv2.INTER_AREA)
    assert _read(zoom3) == [] and _read(side10) == []
