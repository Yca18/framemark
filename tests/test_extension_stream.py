"""The extension's frame-by-frame check reaches the CLI's verdict.

extension/lib/stream.mjs ports SegmentStreamVerifier (alignment, segment and frame tags, the
v3 interior check and tile fallback), SegmentVideoCheck and manifest_lookup.select_manifest.
Its per-frame hashes come from the WASM core, which tests/test_extension_parity.py checks bit
for bit; here the hashes are computed by Python and handed to both sides, so this tests the
decision logic alone, over sequences built to reach every branch: straight playback, drops,
repeats, reversal, truncation, captions drawn over the edges (partial), an edited middle,
foreign and stale tags, unrelated frames, and frames too small for the interior check; and
format 4's crop search over vertical crops (cropped, a caption over the crop, a pan, a drop, an
edited middle), with the strip windows' hashes computed by Python too.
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
from framemark.manifest_lookup import select_manifest
from framemark.segments import (
    CROP_WORK_HEIGHT, SegmentManifest, SegmentStreamVerifier, compute_crop_hashes, compute_phash,
    compute_tile_hashes, crop_strip, crop_window_width, hamming, phash_and_mask, tile_hashes_and_contrast,
    tile_hashes_contrast_masks,
)
from framemark.segment_playback import SegmentVideoCheck

from tests.test_interior_resync import PATCH, static_clip

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")

N = 75


def _texture(rng, h, w, scale=8):
    small = rng.integers(0, 256, (h // scale + 2, w // scale + 2, 3)).astype(np.float64)
    big = np.kron(small, np.ones((scale, scale, 1)))
    return big


def _video(seed, h, w, n=N):
    rng = np.random.default_rng(seed)
    bg = _texture(rng, h + 64, w + 128)
    frames = []
    for t in range(n):
        f = bg[t // 3: t // 3 + h, t: t + w].copy()
        y, x = 40 + (t * 2) % (h - 80), 30 + (t * 5) % (w - 90)
        f[y:y + 40, x:x + 60] = (255 - 3 * t) % 256
        frames.append(np.clip(f, 0, 255).astype(np.uint8))
    return frames


def _edges(rgb):
    out = rgb.copy()
    out[-rgb.shape[0] // 5:, :] = 20                     # a caption bar along the bottom
    return out


def _middle(rgb):
    out = rgb.copy()
    h, w = rgb.shape[:2]
    out[h // 4: 3 * h // 4, w // 4: 3 * w // 4] = out[h // 4: 3 * h // 4, w // 4: 3 * w // 4][::-1, ::-1]
    return out


def _noise(rgb, seed):
    rng = np.random.default_rng(seed)
    return np.clip(rgb.astype(np.int16) + rng.integers(-6, 7, rgb.shape), 0, 255).astype(np.uint8)


def _manifest(key, cid, vid, frames, tiles=True, crops=False, fps=25.0):
    ph = [compute_phash(f) for f in frames]
    th = [compute_tile_hashes(f) for f in frames] if tiles else None
    # v4 (--crops): the crop window's hashes too. The declared signed size is 16:9 like the
    # frames, so neither side takes the crop path: this is the full-frame check of a v4 video.
    ch = [compute_crop_hashes(f) for f in frames] if crops else None
    return SegmentManifest.build(key, cid, vid, ph, fps=fps, tile_hashes=th, crop_hashes=ch,
                                 source_size=(1280, 720) if crops else None)


def _feat(rgb, tag=None, seg=False, strip=False):
    hashes, contrast, masks = tile_hashes_contrast_masks(rgb)
    ph, ph_mask = phash_and_mask(rgb)
    out = {"rgb": rgb, "width": int(rgb.shape[1]), "height": int(rgb.shape[0]), "phash": f"{ph:064x}",
           "phash_mask": f"{ph_mask:064x}", "tiles": [f"{x:016x}" for x in hashes],
           "tile_masks": [f"{x:016x}" for x in masks], "contrast": contrast,
           "tag": None if tag is None else [tag.video_tag, tag.frame_number], "segment_tag": seg}
    if strip:      # every window of the crop strip, as the WASM core would hash them
        st, iw = crop_strip(rgb), crop_window_width(CROP_WORK_HEIGHT)
        wins = []
        for x in range(st.shape[1] - iw + 1):
            win = np.ascontiguousarray(st[:, x:x + iw])
            th, tc = tile_hashes_and_contrast(win)
            wins.append({"phash": f"{compute_phash(win):064x}", "tiles": [f"{t:016x}" for t in th], "contrast": tc})
        out["strip"] = {"width": int(st.shape[1]), "windows": wins}
    return out


def _cut916(rgb, dx=0):
    """The centered 9:16 cut of a landscape frame, dx px off center."""
    h, w = rgb.shape[:2]
    cw = h * 9 // 16
    x = (w - cw) // 2 + dx
    return np.ascontiguousarray(rgb[:, x:x + cw])


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    key, other_key = CreatorKey.generate(), CreatorKey.generate()
    big = _video(1, 240, 320)
    small = _video(2, 180, 320)
    unrelated = _video(3, 240, 320, 10)
    # A repeated shot around an unrelated frame: replaying frame 39 when 40 is expected matches
    # 39 and 41 equally, which checks the tie-break (the lower index wins).
    big[40], big[41] = unrelated[0].copy(), big[39].copy()
    m_big = _manifest(key, "example.com", "v-big", big)
    m_small = _manifest(key, "example.com", "v-small", small)
    m_v2 = _manifest(key, "example.com", "v-v2", big, tiles=False)
    m_v4 = _manifest(key, "example.com", "v-v4", small, crops=True)
    vt = m_big.video_tag
    foreign = (vt + 1) & 0xFFFF

    def seg(i, m=m_big):
        return FrameTag(m.video_tag, i // m.segment_frames)

    runs = {}

    def run(name, manifest, frames):
        runs[name] = (manifest, frames)

    run("straight-segtags", "big", [_feat(_noise(f, i), seg(i), True) for i, f in enumerate(big)])
    run("straight-untagged", "big", [_feat(_noise(f, i)) for i, f in enumerate(big)])
    run("frame-tags", "big", [_feat(f, FrameTag(vt, i)) for i, f in enumerate(big)])
    run("drop-and-repeat", "big", [_feat(big[i], seg(i), True) for i in [*range(0, 20), *range(30, 40), 39, 39,
                                                                         *range(40, N)]])
    run("edges", "big", [_feat(_edges(f) if 20 <= i < 40 else f, seg(i), True) for i, f in enumerate(big)])
    run("edges-untagged", "big", [_feat(_edges(f) if 20 <= i < 40 else f) for i, f in enumerate(big)])
    run("middle", "big", [_feat(_middle(f) if 30 <= i < 36 else f, seg(i), True) for i, f in enumerate(big)])
    run("foreign", "big", [_feat(f, FrameTag(foreign, i // 30) if i % 7 == 0 else seg(i), True)
                           for i, f in enumerate(big)])
    run("foreign-plain", "big", [_feat(f, FrameTag(foreign, i) if i % 9 == 0 else None) for i, f in enumerate(big)])
    run("stale-segtags", "big", [_feat(f, FrameTag(vt, max(0, i // 30 - 1)) if i % 30 < 5 else
                                       FrameTag(vt, 9) if i % 11 == 0 else seg(i), True)
                                 for i, f in enumerate(big)])
    run("truncated", "big", [_feat(f, seg(i), True) for i, f in enumerate(big[:50])])
    run("reversed", "big", [_feat(f) for f in big[::-1]])
    run("unrelated-mid", "big", [_feat(unrelated[i - 30] if 30 <= i < 40 else f) for i, f in enumerate(big)])
    run("wrong-frame-tag", "big", [_feat(_edges(big[i]) if i in (10, 11) else big[i],
                                         FrameTag(vt, 60 if i == 10 else i)) for i in range(N)])
    run("tie", "big", [_feat(big[i]) for i in [*range(0, 40), 39, 39, *range(42, N)]])
    # A 25-frame jump with captions over it: only the tile fallback's window (2 s at 25 fps)
    # reaches the new position.
    run("jump-edges", "big", [_feat(_edges(big[i]) if 35 <= i < 41 else big[i])
                              for i in [*range(0, 10), *range(35, N)]])
    run("small", "small", [_feat(_middle(f) if 30 <= i < 33 else _edges(f) if 40 <= i < 45 else f,
                                 seg(i, m_small), True) for i, f in enumerate(small)])
    run("v4", "v4", [_feat(_middle(f) if 30 <= i < 33 else _edges(f) if 40 <= i < 45 else _noise(f, i),
                           seg(i, m_v4), True) for i, f in enumerate(small)])
    run("v4-untagged", "v4", [_feat(f) for f in [*small[:20], *small[25:]]])
    run("v2", "v2", [_feat(_edges(f) if 20 <= i < 25 else f, seg(i, m_v2), True) for i, f in enumerate(big)])

    # A still shot where pHash can't tell neighboring frames apart but an interior tile can
    # (tests/test_interior_resync.py): a dropped frame must re-sync, a changed interior fail.
    still = static_clip()
    m_still = _manifest(key, "example.com", "v-still", still)
    changed = still[25].copy()
    changed[PATCH] = changed[PATCH][::-1, ::-1]
    drop = [*range(0, 10), *range(11, len(still))]
    run("still-drop", "still", [_feat(still[i]) for i in drop])
    run("still-drop-segtags", "still", [_feat(still[i], seg(i, m_still), True) for i in drop])
    run("still-changed", "still", [_feat(changed if i == 25 else still[i]) for i in drop])
    run("still-far", "still", [_feat(still[i]) for i in [*range(0, 10), *range(14, len(still))]])

    # A held opening (12 identical frames), then a cut to a moving shot: the YouTube #1 false red
    # (2026-12-04). A capture joining at frame 9 ties frames 0-11 exactly; seek must take the one
    # its media time names, or the cut at frame 12 reads as a jump.
    cut = [still[0]] * 12 + big[12:40]
    m_cut = _manifest(key, "example.com", "v-cut", cut)

    # Format 4's crop search: vertical cuts of a signed 640x360 video (declared 1280x720, the
    # same shape), so both sides take the crop path on every frame.
    wide = _video(6, 360, 640, 36)
    m_crop = _manifest(key, "example.com", "v-crop", wide, crops=True)
    vcut = lambda i, **kw: _feat(_cut916(_noise(wide[i], i), **kw), strip=True)     # noqa: E731
    run("crop", "crop", [vcut(i) for i in range(len(wide))])
    run("crop-caption", "crop", [_feat(_edges(_cut916(wide[i])), strip=True) if 10 <= i < 16 else vcut(i)
                                 for i in range(len(wide))])
    run("crop-pan", "crop", [vcut(i, dx=min(i, 12) - 6) for i in range(len(wide))])
    run("crop-drop", "crop", [vcut(i) for i in [*range(0, 12), *range(20, len(wide))]])
    run("crop-middle", "crop", [_feat(_middle(_cut916(wide[i])), strip=True) if 14 <= i < 17 else vcut(i)
                                for i in range(len(wide))])
    run("crop-unrelated", "crop", [_feat(_cut916(_video(7, 360, 640, 6)[i % 6]), strip=True) if 20 <= i < 24
                                   else vcut(i) for i in range(len(wide))])

    # A still opening with faint noise, then motion: the 720p Artemis launch false red
    # (2026-12-17). The first frame read is signed frame 20, but compression left its pHash
    # nearest frame `near5`'s (both within threshold); placed there, the motion at frame 30
    # read as a cut.
    # (The camera settles by a pixel at frame 15, so the two halves hash a few bits apart.)
    opening = ([_noise(still[0], i) for i in range(15)] + [_noise(np.roll(still[0], 1, axis=1), i) for i in range(15, 30)]
               + big[30:])
    m_open = _manifest(key, "example.com", "v-open", opening)
    oph = [compute_phash(f) for f in opening]
    near5 = 5
    assert oph[near5] not in oph[15:30] and hamming(oph[near5], oph[20]) <= m_open.threshold
    first_read = {**_feat(opening[20]), "phash": f"{oph[near5]:064x}", "phash_mask": "f" * 64}
    # The same, read at frame 35 with the tag of segment 0 (a dctmark tag is read over several
    # frames, so it can lag into the next segment): the media time wins over the stale segment.
    opening2 = ([_noise(still[0], i) for i in range(30)] + [_noise(np.roll(still[0], 1, axis=1), i) for i in range(30, 45)]
                + big[45:])
    m_open2 = _manifest(key, "example.com", "v-open2", opening2)
    oph2 = [compute_phash(f) for f in opening2]
    assert oph2[5] not in oph2[30:45] and hamming(oph2[5], oph2[35]) <= m_open2.threshold
    stale_read = {**_feat(opening2[35], seg(5, m_open2), True), "phash": f"{oph2[5]:064x}", "phash_mask": "f" * 64}

    manifests = {"big": m_big, "small": m_small, "v2": m_v2, "v4": m_v4, "still": m_still, "cut": m_cut,
                 "crop": m_crop, "open": m_open, "open2": m_open2}

    # Sampled playback (checkSampled, extension only), as on YouTube: capture starts a few
    # frames in, and one frame goes by unseen without a gap in the media times.
    def timed(idx, t, f=None, **kw):
        return {**_feat(still[idx] if f is None else f, **kw), "t": t}

    sampled = {
        "still-late-start": ("still", [timed(i, (i - 3) / 25) for i in [*range(3, 10), *range(11, len(still))]]),
        "still-late-start-segtags": ("still", [timed(i, (i - 3) / 25, tag=seg(i, m_still), seg=True)
                                               for i in [*range(3, 10), *range(11, len(still))]]),
        "still-changed": ("still", [timed(i, k / 25, changed if i == 25 else None)
                                    for k, i in enumerate([*range(0, 10), *range(11, len(still))])]),
        "held-then-cut": ("cut", [timed(i, i / 25, cut[i]) for i in range(9, len(cut))]),
        "held-then-cut-segtags": ("cut", [timed(i, i / 25, cut[i], tag=seg(i, m_cut), seg=True)
                                          for i in range(9, len(cut))]),
        "still-opening-media-time": ("open", [{**first_read, "t": 20 / 25}]
                                     + [timed(i, i / 25, opening[i]) for i in range(22, 75, 2)]),
        "still-opening-stale-segtag": ("open2", [{**stale_read, "t": 35 / 25}]
                                       + [timed(i, i / 25, opening2[i], tag=seg(i, m_open2), seg=True)
                                          for i in range(37, 75, 2)]),
        # The first 8 frames cut off, played from media time 0: the still opening places the
        # stream by media time, 8 frames early, and every still frame still matches. The shift
        # at frame 15 then moves it, which every frame before fits as well: not a cut.
        "still-opening-front-cut": ("open", [timed(i, (i - 8) / 25, opening[i]) for i in range(8, 75, 2)]),
    }
    # The player's frame times are up to a frame off what they show (YouTube, 2026-12-17), and
    # the badge reads every 3rd frame or so. Genuine playback must pass; frames removed,
    # repeated or reordered (with media times that run on as if nothing happened) must not.
    jitter = [-0.8, 0.6, -0.3, 0.45, -0.6, 0.2, 0.55, -0.45]
    plays = {
        "jitter": [(i, (i + jitter[i % len(jitter)]) / 25) for i in range(0, N, 3)],
        "jitter-dense": [(i, (i + jitter[i % len(jitter)]) / 25) for i in range(N)],
        "removed-3": [(i, k / 25) for k, i in enumerate([*range(0, 30), *range(33, N)])],
        "removed-3-sparse": [(i, k / 25) for k, i in enumerate([*range(0, 30), *range(33, N)])][::3],
        "repeated-3": [(i, k / 25) for k, i in enumerate([*range(0, 30), 27, 28, 29, *range(30, N - 3)])],
        "removed-one-at-a-time": [(i, k / 25) for k, i in enumerate([i for i in range(N) if i % 8 != 7])],
        "shuffled": [(i, k / 25) for k, i in enumerate([*range(25, 50), *range(0, 25), *range(50, 75)])],
        # The first 2 frames gone, the rest played from media time 0: 2 frames off the whole way.
        "first-2-gone": [(i, k / 25) for k, i in enumerate(range(2, N))],
        "first-2-gone-sparse": [(i, k / 25) for k, i in enumerate(range(2, N))][::3],
    }
    for name, seq in plays.items():
        sampled[name] = ("big", [{**_feat(_noise(big[i], i)), "t": t} for i, t in seq])
    # Signed at 60 fps, played as YouTube's 30 fps renditions are: each frame shown stands for
    # two signed frames, so its time is up to 2 signed frames off. 3 frames removed still fail.
    fast = [big[i * 7 % N] for i in range(N)]               # fast motion: 2 frames apart never match
    m_big60 = _manifest(key, "example.com", "v-big60", fast, fps=60.0)
    manifests["big60"] = m_big60
    plays60 = {
        "rendition-30fps": [(i, (i - 1.6 if i % 16 == 8 else i) / 60) for i in range(0, N, 4)],
        "rendition-30fps-removed-3": [(i, k / 60) for k, i in enumerate([*range(0, 30), *range(33, N)])][::2],
    }
    for name, seq in plays60.items():
        sampled[name] = ("big60", [{**_feat(_noise(fast[i], i)), "t": t} for i, t in seq])

    # select_manifest: samples from the first 40 frames; candidates that verify or don't.
    impostor = _manifest(other_key, "example.com", "v-big", unrelated * 4)       # same tag, other content
    tampered = SegmentManifest.from_dict(m_big.to_dict())
    tampered.segments[1].phashes[0] ^= 1
    other_signer = _manifest(other_key, "example.com", "v-big", big)
    samples = [{"phash": f"{compute_phash(_noise(f, i)):064x}", "tag": [vt, i // 30], "segment_tag": True}
               for i, f in enumerate(big[:40])]
    garbage = {"format": "framemark-segments/3", "creator_id": "x"}
    cands = [impostor.to_dict(), tampered.to_dict(), garbage, other_signer.to_dict(), m_big.to_dict()]
    selections = [
        {"tag": vt, "samples": samples, "candidates": cands, "reject_keys": []},
        {"tag": vt, "samples": samples, "candidates": cands, "reject_keys": [other_key.public_key.to_base64()]},
        {"tag": vt, "samples": samples, "candidates": cands[:2], "reject_keys": []},
        {"tag": vt, "samples": samples[:3], "candidates": cands, "reject_keys": [key.public_key.to_base64(),
                                                                               other_key.public_key.to_base64()]},
        {"tag": foreign, "samples": samples, "candidates": cands, "reject_keys": []},
        {"tag": vt, "samples": [], "candidates": cands, "reject_keys": []},
    ]

    # Choosing a manifest for sampled frames, as check.mjs does (the YouTube "region altered"
    # video read grey): the CLI scores the first SAMPLE_FRAMES frames by pHash, so an edit after
    # them still picks the manifest, and the full check then fails it. An embedded manifest is
    # used as is, as the CLI does.
    long = _video(5, 240, 320, 120)
    m_long = _manifest(key, "example.com", "v-long", long)

    def timed(fr, m):
        return [{**_feat(f, FrameTag(m.video_tag, i // m.segment_frames), True), "t": i / 25}
                for i, f in enumerate(fr)]

    late_edit = [_middle(f) if i >= 95 else f for i, f in enumerate(long)]    # 21 % of the frames
    early_edit = [_middle(f) if i >= 10 else f for i, f in enumerate(long)]
    late_swap = [unrelated[i % len(unrelated)] if i >= 90 else f for i, f in enumerate(long)]  # no_match
    choose = [
        {"name": "late-edit", "frames": timed(late_edit, m_long), "candidates": [m_long.to_dict()],
         "tag": m_long.video_tag, "embedded": False},
        {"name": "early-edit", "frames": timed(early_edit, m_long), "candidates": [m_long.to_dict()],
         "tag": m_long.video_tag, "embedded": False},
        {"name": "early-edit-embedded", "frames": timed(early_edit, m_long), "candidates": [m_long.to_dict()],
         "tag": m_long.video_tag, "embedded": True},
        # The badge reads 8 frames a second, so its frames are sparse: every 3rd frame of this
        # 25 fps video puts all 40 within the first 90 read, swapped ones included (25 %). The
        # CLI scores the first 90 *decoded* frames (3.6 s), before the swap: red, not grey.
        {"name": "late-swap-sparse", "frames": timed(late_swap, m_long)[::3], "candidates": [m_long.to_dict()],
         "tag": m_long.video_tag, "embedded": False, "dense": timed(late_swap, m_long)},
    ]

    cases = {
        "choose": [{k: v for k, v in c.items() if k not in ("frames", "dense")} | {
            "frames": [{x: v for x, v in f.items() if x != "rgb"} for f in c["frames"]]} for c in choose],
        "manifests": {k: m.to_dict() for k, m in manifests.items()},
        "runs": [{"name": k, "manifest": m, "frames": [{x: v for x, v in f.items() if x != "rgb"} for f in fr]}
                 for k, (m, fr) in runs.items()],
        "selections": selections,
        "sampled": [{"name": k, "manifest": m, "frames": [{x: v for x, v in f.items() if x != "rgb"} for f in fr]}
                    for k, (m, fr) in sampled.items()],
    }
    path = tmp_path_factory.mktemp("stream") / "cases.json"
    path.write_text(json.dumps(cases))
    out = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "stream.mjs"), str(path)],
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    return manifests, runs, selections, json.loads(out.stdout) | {"sampled_names": list(sampled), "choose": choose,
                                                                   "m_long": m_long}


def _py_run(manifest, frames):
    sv = SegmentStreamVerifier(manifest, autocrop=False)
    check = SegmentVideoCheck()
    got = []
    for f in frames:
        tag = None if f["tag"] is None else FrameTag(*f["tag"])
        r = sv.check(f["rgb"], tag, segment_tag=f["segment_tag"], cropped=True)
        check.counts[r.status] = check.counts.get(r.status, 0) + 1
        if r.partial:
            check.tile_shares.append(r.tile_share)
        check.checked += 1
        got.append([r.status, r.frame_number, r.distance, r.method, r.tile_share])
    check.complete = sv.finish()
    summary = [check.checked, check.bad, check.partial_frames, check.tile_share, check.complete, check.intact,
               sv.foreign, sv.foreign_marks, sv.failures, sv.partials, sv.cropped]
    return got, summary


def test_js_stream_verifier_matches_python_frame_by_frame(corpus):
    manifests, runs, _, js = corpus
    statuses = set()
    for (name, (m, frames)), out in zip(runs.items(), js["runs"]):
        want, summary = _py_run(manifests[m], frames)
        for i, (a, b) in enumerate(zip(want, out["frames"])):
            assert a == b, (name, i)
            statuses.add(a[0])
        assert len(want) == len(out["frames"])
        assert summary == out["summary"], name
    # A v4 manifest is read and its frames checked full-frame like v3 (ok, partial, failures).
    v4 = [s for (name, _), out in zip(runs.items(), js["runs"]) if name.startswith("v4")
          for s, *_ in out["frames"]]
    assert {"ok", "partial", "no_match", "discontinuity"} <= set(v4), set(v4)
    # The crop runs take the crop search: cropped frames, and failures where it must fail.
    crop = {name: [s for s, *_ in out["frames"]] for (name, _), out in zip(runs.items(), js["runs"])
            if name.startswith("crop")}
    assert set(crop["crop"]) == {"cropped"} and set(crop["crop-caption"]) == {"cropped"}, crop
    assert set(crop["crop-pan"]) == {"cropped"} and "cropped" in crop["crop-drop"], crop
    assert set(crop["crop-middle"]) - {"cropped"} and set(crop["crop-unrelated"]) - {"cropped"}, crop
    # The sequences reach every outcome.
    assert statuses == {"ok", "partial", "cropped", "no_match", "content_mismatch", "discontinuity", "foreign_tag"}


def test_js_sampled_check_resyncs_in_a_still_shot(corpus):
    """The YouTube false red: genuine frames in a still opening, sampled one position off."""
    *_, js = corpus
    got = dict(zip(js["sampled_names"], js["sampled"]))
    for name in ("still-late-start", "still-late-start-segtags"):
        assert got[name]["counts"] == {"ok": got[name]["counts"].get("ok")}, (name, got[name])
        assert got[name]["intact"], name
    assert got["still-changed"]["counts"].get("content_mismatch") == 1, got["still-changed"]


def test_js_sampled_seek_takes_the_tied_frame_its_media_time_names(corpus):
    """The YouTube #1 false red, joined at 0.3 s: signed frames 8-10 tied, seek took 8, and the
    cut that followed read as a discontinuity. Among frames tied for the best match, seek takes
    the one nearest the first frame's media time."""
    *_, js = corpus
    got = dict(zip(js["sampled_names"], js["sampled"]))
    for name in ("held-then-cut", "held-then-cut-segtags"):
        assert got[name]["counts"] == {"ok": got[name]["counts"].get("ok")}, (name, got[name])
        assert got[name]["intact"], name


def test_js_choice_for_sampled_frames_matches_the_cli(corpus):
    """The CLI's lookup (sample_video + select_manifest) scores the first SAMPLE_FRAMES frames;
    the extension's choice agrees, and an edit after them reads red, not "no signature"."""
    from framemark.manifest_lookup import SAMPLE_FRAMES

    *_, js = corpus
    m = js["m_long"]
    for case, got in zip(js["choose"], js["chosen"]):
        if case["embedded"]:
            want = 0                                   # find_manifest: used as is
        else:
            decoded = case.get("dense", case["frames"])         # what the CLI would decode
            samples = [(int(f["phash"], 16), FrameTag(*f["tag"]), f["segment_tag"])
                       for f in decoded[:SAMPLE_FRAMES]]
            want = 0 if select_manifest(samples, [m], case["tag"]) is m else None
        assert got["pick"] == want, (case["name"], got)
        if want is not None:
            assert set(got["counts"]) - {"ok", "partial"}, (case["name"], got)      # frames fail: red
    assert [g["pick"] for g in js["chosen"]] == [0, None, 0, 0]


def test_js_select_manifest_matches_python(corpus):
    _, _, selections, js = corpus
    picks = []
    for sel, got in zip(selections, js["selections"]):
        cands = []
        for i, d in enumerate(sel["candidates"]):
            try:
                cands.append((i, SegmentManifest.from_dict(d)))
            except Exception:  # noqa: BLE001 - as parse_candidates skips it
                continue
        samples = [(int(s["phash"], 16), FrameTag(*s["tag"]), s["segment_tag"]) for s in sel["samples"]]
        reject = set(sel["reject_keys"])
        m = select_manifest(samples, [c for _, c in cands], sel["tag"], key_ok=lambda c: c.public_key_b64 not in reject)
        want = next((i for i, c in cands if c is m), None)
        assert got == want, sel["reject_keys"]
        picks.append(want)
    assert picks[0] is not None and picks[-1] is None


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_js_reads_the_manifest_embedded_in_an_mp4(tmp_path):
    """segments.embed_in_mp4 output, with moov at the end (ffmpeg's default) and at the front
    (faststart), is read by extension/lib/mp4.mjs with a handful of ranged reads; a file
    without one, or with a damaged one, gives null."""
    import cv2

    from framemark.segments import MP4_METADATA_KEY, embed_in_mp4

    src = tmp_path / "src.mp4"
    frames = _video(4, 120, 160, 12)
    w = cv2.VideoWriter(str(src), cv2.VideoWriter_fourcc(*"mp4v"), 25, (160, 120))
    for f in frames:
        w.write(f[:, :, ::-1])
    w.release()
    m = _manifest(CreatorKey.generate(), "example.com", "mp4", frames)
    tail, front, damaged = tmp_path / "tail.mp4", tmp_path / "front.mp4", tmp_path / "damaged.mp4"
    embed_in_mp4(src, m, tail)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(tail), "-map", "0", "-c", "copy", "-movflags",
                    "+faststart+use_metadata_tags", str(front)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0", "-c", "copy", "-movflags",
                    "use_metadata_tags", "-metadata", f"{MP4_METADATA_KEY}=bm90IGd6aXA=", str(damaged)],
                   check=True)
    out = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "mp4.mjs"), str(tail), str(front), str(src),
                          str(damaged)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got[0]["manifest"] == m.to_dict() and got[1]["manifest"] == m.to_dict()
    assert got[2]["manifest"] is None and got[3]["manifest"] is None
    assert all(r["reads"] <= 6 for r in got)


def test_js_sampled_seek_places_a_still_opening_by_media_time(corpus):
    """The 720p Artemis launch false red: in a still opening the closest pHash was half a second
    from the frame's media time; seek takes a match at the media time when there is one."""
    *_, js = corpus
    got = dict(zip(js["sampled_names"], js["sampled"]))
    for name in ("still-opening-media-time", "still-opening-stale-segtag"):
        assert got[name]["counts"] == {"ok": got[name]["counts"].get("ok")}, (name, got[name])


def test_js_sampled_check_moves_a_still_placement_without_counting_a_cut(corpus):
    """A copy with its opening cut off, in a still shot (the Artemis launch pad): no media time
    to place it by, so it was placed among frames that look the same, and the first frame that
    told them apart read as a cut: red on an excerpt (0.2.8's local test). Every frame since the
    placement fits the new one too, so it moves the placement. A cut after motion still counts
    (the shuffled and removed-frame cases below)."""
    *_, js = corpus
    got = dict(zip(js["sampled_names"], js["sampled"]))
    r = got["still-opening-front-cut"]
    assert r["counts"] == {"ok": r["counts"].get("ok")}, r


def test_js_sampled_check_keeps_a_placement_further_off_than_the_slack(corpus):
    """A copy that lost its first 2 frames is placed 2 frames off its media time, which is within
    RESYNC_FRAMES but more than the 1-frame slack at 25 fps. Taking that placement as the media
    time put every frame after it 2 frames off: all red (the platform's trims test, "within
    slack"). Only a placement within the slack is the player's timing."""
    *_, js = corpus
    got = dict(zip(js["sampled_names"], js["sampled"]))
    for name in ("first-2-gone", "first-2-gone-sparse"):
        assert got[name]["counts"] == {"ok": got[name]["counts"].get("ok")}, (name, got[name])


def test_js_sampled_check_allows_a_frame_of_timing_and_no_more(corpus):
    """Frame times a frame off pass; frames removed or repeated fail, even one at a time and
    with media times that run on as if nothing happened (the slack is from the media time, not
    the last match, so it doesn't add up)."""
    *_, js = corpus
    got = dict(zip(js["sampled_names"], js["sampled"]))
    for name in ("jitter", "jitter-dense", "rendition-30fps"):
        assert got[name]["counts"] == {"ok": got[name]["counts"].get("ok")}, (name, got[name])
    for name in ("removed-3", "removed-3-sparse", "repeated-3", "rendition-30fps-removed-3"):
        assert got[name]["counts"].get("discontinuity", 0) >= 1, (name, got[name])
        assert not got[name]["intact"], name
    assert got["removed-one-at-a-time"]["counts"].get("discontinuity", 0) >= 3, got["removed-one-at-a-time"]
    assert got["shuffled"]["counts"].get("discontinuity", 0) >= 2, got["shuffled"]
