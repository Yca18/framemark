"""A frame one or two positions off in a near-static shot is re-synced, not called changed.

In a near-static shot consecutive frames have nearly the same pHash, so alignment can't tell
frame N from N+1 and keeps the expected position. The v3 interior check then compares the
frame's interior tiles with the wrong signed frame and fails a genuine frame. Found on YouTube
(docs/verification-markers.md, "Interior check"): the extension samples playback, starts wherever the
viewer is and skips frames, and its position drifted by one or two frames in the opening
seconds of a genuine video, which then read as "Changed since signing". Python's verifier
does the same after a dropped frame.

When the interior check fails, the verifier tries the signed frames up to RESYNC_FRAMES away
whose pHash also matches, and moves there if one's interior tiles pass. Pixels that match no
signed frame still fail.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from framemark.frametag import FrameTag
from framemark.keys import CreatorKey
from framemark.segments import (
    CONTENT_MISMATCH, OK, RESYNC_FRAMES, SegmentManifest, SegmentStreamVerifier, compute_phash,
    compute_tile_hashes, hamming, interior_tiles, tile_hashes_and_contrast,
)

from tests.test_tile_hashes import _encode, _read


ROOT = Path(__file__).resolve().parent.parent
PATCH = (slice(62, 118), slice(82, 158))          # inside interior tile 5 of a 240x320 frame


def _texture(rng, h, w, scale=8):
    small = rng.integers(0, 256, (h // scale + 2, w // scale + 2, 3)).astype(np.float64)
    return np.kron(small, np.ones((scale, scale, 1)))[:h, :w]


def static_clip(n=40, seed=7):
    """A still background with faint, changing detail in one interior tile: consecutive frames
    are the same content to pHash (within half its threshold) and different to that tile."""
    rng = np.random.default_rng(seed)
    bg = _texture(rng, 240, 320)
    base = bg[PATCH].mean()
    frames: list[np.ndarray] = []
    while len(frames) < n:
        f = bg.copy()
        f[PATCH] = base + 0.4 * (_texture(rng, 56, 76) - 128)
        f = np.clip(f, 0, 255).astype(np.uint8)
        if frames:
            prev = frames[-1]
            if hamming(compute_phash(f), compute_phash(prev)) > 4:
                continue
            got, ref = compute_tile_hashes(f), compute_tile_hashes(prev)
            if hamming(got[5], ref[5]) <= 18:
                continue
        frames.append(f)
    return frames


def _manifest(frames, key=None):
    return SegmentManifest.build(key or CreatorKey.generate(), "example.com", "still",
                                 [compute_phash(f) for f in frames], fps=25.0,
                                 tile_hashes=[compute_tile_hashes(f) for f in frames])


def _run(m, frames, tags=False):
    sv = SegmentStreamVerifier(m, autocrop=False)
    out = []
    for i, f in frames:
        tag = FrameTag(m.video_tag, i // m.segment_frames) if tags else None
        out.append(sv.check(f, tag, segment_tag=tags, cropped=True))
    return sv, out


def test_clip_is_what_the_test_needs():
    frames = static_clip()
    m = _manifest(frames)
    for a, b in zip(frames, frames[1:]):
        assert hamming(compute_phash(a), compute_phash(b)) <= m.threshold // 2
        hashes, contrast = tile_hashes_and_contrast(b)
        assert all(contrast[i] >= 2.0 for i in interior_tiles(4))
        assert hamming(hashes[5], compute_tile_hashes(a)[5]) > 15


def test_genuine_frames_after_a_drop_in_a_still_shot_are_ok():
    frames = static_clip()
    m = _manifest(frames)
    seq = [(i, frames[i]) for i in [*range(0, 10), *range(11, len(frames))]]
    for tags in (False, True):
        sv, got = _run(m, seq, tags)
        assert [r.status for r in got] == [OK] * len(seq), tags
        assert [r.frame_number for r in got] == [i for i, _ in seq], tags
        assert sv.failures == 0 and sv.finish()


def test_resync_reaches_only_a_few_frames():
    frames = static_clip()
    m = _manifest(frames)
    jump = RESYNC_FRAMES + 2
    seq = [(i, frames[i]) for i in [*range(0, 10), *range(10 + jump, len(frames))]]
    _, got = _run(m, seq)
    assert got[10].status == CONTENT_MISMATCH


def test_changed_interior_still_fails():
    frames = static_clip()
    m = _manifest(frames)
    rng = np.random.default_rng(99)
    seq = []
    for i, f in enumerate(frames):
        if i == 20:
            f = f.copy()
            f[PATCH] = np.clip(f[PATCH].astype(np.float64).mean() + 0.4 * (_texture(rng, 56, 76) - 128),
                               0, 255).astype(np.uint8)
        seq.append((i, f))
    _, got = _run(m, seq)
    assert got[20].status == CONTENT_MISMATCH
    assert all(r.status == OK for j, r in enumerate(got) if j != 20)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_real_codec_drop_resyncs_and_a_changed_interior_fails(tmp_path):
    """Signed at CRF 18, re-encoded at CRF 28 with a frame dropped and one interior changed."""
    _encode(static_clip(), tmp_path / "signed.mp4", 18)
    signed = _read(tmp_path / "signed.mp4")
    m = _manifest(signed)
    edited = [f.copy() for f in signed]
    edited[25][PATCH] = edited[25][PATCH][::-1, ::-1]
    keep = [i for i in range(len(signed)) if i != 10]
    _encode([edited[i] for i in keep], tmp_path / "copy.mp4", 28)
    sv = SegmentStreamVerifier(m)
    got = [sv.check(f) for f in _read(tmp_path / "copy.mp4")]
    bad = {keep[j]: r.status for j, r in enumerate(got) if r.status != OK}
    assert bad == {25: CONTENT_MISMATCH}, bad


# -- the YouTube capture ---------------------------------------------------------------------
# A front-trimmed copy on YouTube: capture starts at signed frame 150 (30 in the fixture) in a
# near-still shot. Several neighbors were within the pHash threshold; the re-sync took the
# lower of two equally near ones whose tiles passed (backwards), the stream stuck there while
# playback moved on, and a few frames later it jumped ahead: a false discontinuity.

FIXTURE = Path(__file__).parent / "fixtures" / "youtube_still_opening.json"


def _youtube():
    d = json.loads(FIXTURE.read_text())
    m = SegmentManifest.build(CreatorKey.generate(), "example.com", "yt",
                              [int(s["phash"], 16) for s in d["signed"]], fps=d["fps"],
                              segment_frames=d["segment_frames"],
                              tile_hashes=[[int(t, 16) for t in s["tiles"]] for s in d["signed"]])
    return m, d["captured"]


def test_youtube_still_opening_python(monkeypatch):
    """Python's verifier, placed where the extension's seek puts it, over the real frames
    (their hashes stand in for pixels; the fixture has no confident_mask, so every bit counts)."""
    import framemark.segments as seg

    m, frames = _youtube()
    by_id = {}
    for k, f in enumerate(frames):
        by_id[k] = (int(f["phash"], 16), [int(t, 16) for t in f["tiles"]], f["contrast"])
    monkeypatch.setattr(seg, "phash_and_mask",
                        lambda rgb, bits=256: (by_id[int(rgb[0, 0, 0])][0], (1 << bits) - 1))
    monkeypatch.setattr(seg, "tile_hashes_contrast_masks",
                        lambda rgb, grid=4, bits=64: (*by_id[int(rgb[0, 0, 0])][1:], [(1 << bits) - 1] * grid ** 2))
    sv = SegmentStreamVerifier(m, autocrop=False)
    sv.last_index = 29
    got = [sv.check(np.full((480, 1, 1), k, np.uint8), FrameTag(m.video_tag, 1), segment_tag=True, cropped=True)
           for k in range(len(frames))]
    assert [r.status for r in got] == [OK] * len(frames), [(k, r.status, r.frame_number) for k, r in enumerate(got)]
    idx = [r.frame_number for r in got]
    assert idx == sorted(idx), idx


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_youtube_still_opening_extension(tmp_path):
    """The extension's checkSampled (seek, then frame by frame) over the same frames."""
    m, frames = _youtube()
    tag = [m.video_tag, 1]
    sampled = [{"t": f["t"], "height": 480, "phash": f["phash"], "tiles": f["tiles"], "contrast": f["contrast"],
                "tag": tag, "segment_tag": True} for f in frames]
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"manifests": {"yt": m.to_dict()}, "runs": [], "selections": [],
                                "sampled": [{"name": "youtube", "manifest": "yt", "frames": sampled}]}))
    out = subprocess.run([shutil.which("node"), str(ROOT / "extension" / "tests" / "stream.mjs"), str(path)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)["sampled"][0]
    assert got["counts"] == {"ok": len(frames)}, got
