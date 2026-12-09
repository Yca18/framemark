#!/usr/bin/env python3
"""
scripts/bench_tile_hashes.py — can per-tile pHashes tolerate UI overlays without passing edits?

docs/threat-model-adoption.md §4 found that captions and buttons drawn over the picture make
every frame fail the full-frame pHash while most 4x4 tile hashes still match.  Before signing
tile hashes (manifest format v3, docs/TODO.md P8b(b)) this measures, per grid and tile-hash
size, on the same encodes as scripts/bench_hashes.py:

* **drift**: worst per-tile Hamming distance between the CRF 18 master and each rendition
  (sets the tile threshold T = max drift + 1);
* **false matches**: for every frame, the best tile-match share against any frame more than
  2 s away (unrelated content) and against frames 1–5 frames away (nearby content), and how
  often those pass the partial-match rule of ``segments.tile_verdict``;
* **overlays**: tile shares and rule outcome for a bottom caption bar, a right-hand button
  column, a top bar, and a *central* region replaced with another frame's pixels (a face-swap
  stand-in: must fail);
* **size**: gzip+base64 bytes per frame of the compact manifest with and without tiles.

Usage::

    .venv/bin/python scripts/bench_tile_hashes.py --frames 300
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import bench_markers as bm  # noqa: E402
from framemark import segments as sg  # noqa: E402

GAP = 60
NEAR = range(1, 6)
CONFIGS = [(3, 64), (4, 16), (4, 64)]      # (grid, bits per tile)
# Threshold = max drift over these + 1.  crf35/crf40 are reported but excluded: a tile that drifts
# further there simply fails, which leaves the frame red (fail closed), not a false pass.
REALISTIC = ("crf28", "480p", "360p", "yt720", "yt360")


def bits_of(tiles: list[int], nbits: int) -> np.ndarray:
    return np.array([[(t >> k) & 1 for k in range(nbits)] for t in tiles], dtype=np.uint8)


def tile_dists(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """a: (g*g, bits), b: (..., g*g, bits) -> (..., g*g) Hamming distances."""
    return (a != b).sum(axis=-1)


def overlay(rgb: np.ndarray, kind: str, other: np.ndarray) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    if kind == "caption":            # two lines of white-on-black caption, bottom 16 %
        y0 = int(h * 0.82)
        out[y0:int(h * 0.97), int(w * 0.1):int(w * 0.9)] = 20
        out[y0 + 8:y0 + 20, int(w * 0.15):int(w * 0.8)] = 240
    elif kind == "buttons":          # TikTok-style right-hand column of round icons
        for k in range(5):
            cy, cx, r = int(h * (0.35 + 0.12 * k)), int(w * 0.93), int(h * 0.035)
            yy, xx = np.ogrid[:h, :w]
            out[(yy - cy) ** 2 + (xx - cx) ** 2 <= r * r] = 250
    elif kind == "topbar":
        out[: int(h * 0.08)] = 30
    elif kind == "caption+buttons":
        out = overlay(overlay(rgb, "caption", other), "buttons", other)
    elif kind == "center_swap":      # middle 30 % x 40 % replaced with another frame
        y0, y1, x0, x1 = int(h * 0.3), int(h * 0.7), int(w * 0.35), int(w * 0.65)
        out[y0:y1, x0:x1] = other[y0:y1, x0:x1]
    elif kind == "center_swap_small":   # a face-sized patch, 20 % x 20 %
        y0, y1, x0, x1 = int(h * 0.4), int(h * 0.6), int(w * 0.4), int(w * 0.6)
        out[y0:y1, x0:x1] = other[y0:y1, x0:x1]
    return out


OVERLAYS = ["caption", "buttons", "topbar", "caption+buttons", "center_swap", "center_swap_small"]


def run(args) -> dict:
    frames = bm.load_frames(args.frames, args.height)
    n = len(frames)
    print(f"{n} frames at {frames[0].shape[1]}x{frames[0].shape[0]}", flush=True)
    res: dict = {"frames": n, "configs": {}}
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        master = tdp / "master.mp4"
        bm.encode(frames, master)
        rend = {"master": bm.read_video(master)[:n]}
        for cond, (scale, extra) in bm.CONDITIONS.items():
            if cond == "master":
                continue
            p = tdp / f"{cond}.mp4"
            bm.transcode(master, p, scale, extra)
            rend[cond] = bm.read_video(p)[:n]
        # Overlays are drawn on the master, then re-encoded at CRF 23 like a screen recording.
        ov = {}
        # Swap source: a mirrored frame from elsewhere in the video, so the pasted region really
        # differs (the Apollo shot is nearly static; an unmirrored frame would barely change it).
        for kind in OVERLAYS:
            drawn = [overlay(f, kind, rend["master"][(i + n // 2) % n][::-1, ::-1])
                     for i, f in enumerate(rend["master"])]
            p = tdp / f"ov_{kind}.mp4"
            bm.encode(drawn, p)
            q = tdp / f"ov_{kind}_480.mp4"
            bm.transcode(p, q, "854:480", ["-crf", "23"])
            ov[kind] = bm.read_video(q)[:n]

        full_ref = [sg.compute_phash(f) for f in rend["master"]]
        for grid, tbits in CONFIGS:
            name = f"{grid}x{grid}/{tbits}"
            t0 = time.perf_counter()
            ref = np.stack([bits_of(sg.compute_tile_hashes(f, grid, tbits), tbits) for f in rend["master"]])
            ms = 1000 * (time.perf_counter() - t0) / n
            drift = {}
            worst = 0
            for cond, fr in rend.items():
                if cond == "master":
                    continue
                got = np.stack([bits_of(sg.compute_tile_hashes(f, grid, tbits), tbits) for f in fr])
                d = tile_dists(ref, got)
                drift[cond] = {"p99": float(np.percentile(d, 99)), "max": int(d.max())}
                if cond in REALISTIC:
                    worst = max(worst, int(d.max()))
            t = args.threshold.get(name, worst + 1)
            # pairwise per-tile matches: M[i, j] = tiles of j within t of i's tiles
            M = np.stack([(tile_dists(ref[i], ref) <= t) for i in range(n)])   # (n, n, g*g)
            share = M.mean(axis=2)
            idx = np.arange(n)
            far = np.abs(idx[:, None] - idx[None, :]) > GAP
            far_best = np.where(far, share, 0).max(axis=1)
            far_rule = np.array([any(sg.tile_verdict(M[i, j].tolist(), grid).partial
                                     for j in np.nonzero(far[i])[0]) for i in range(n)])
            near_share = np.array([[share[i, i + k] for k in NEAR if i + k < n] for i in range(n - 5)])
            near_rule = np.array([[sg.tile_verdict(M[i, i + k].tolist(), grid).partial for k in NEAR]
                                  for i in range(n - 5)])
            # Unrelated pictures: the mirrored master (same statistics, different layout).
            mir = np.stack([bits_of(sg.compute_tile_hashes(f[:, ::-1], grid, tbits), tbits)
                            for f in rend["master"]])
            U = np.stack([(tile_dists(mir[i], ref) <= t) for i in range(n)])
            unrel_share = U.mean(axis=2).max(axis=1)
            unrel_rule = np.array([any(sg.tile_verdict(U[i, j].tolist(), grid).partial for j in range(n))
                                   for i in range(n)])
            ovr = {}
            for kind, fr in ov.items():
                got = np.stack([bits_of(sg.compute_tile_hashes(f, grid, tbits), tbits) for f in fr])
                m = tile_dists(ref, got) <= t
                fullfail = np.array([sg.hamming(sg.compute_phash(f), full_ref[i]) > sg.PHASH_THRESHOLD
                                     for i, f in enumerate(fr)])
                verdicts = [sg.tile_verdict(m[i].tolist(), grid) for i in range(n)]
                ovr[kind] = {"full_fail": float(fullfail.mean()),
                             "share_median": float(np.median(m.mean(axis=1))),
                             "share_min": float(m.mean(axis=1).min()),
                             "partial": float(np.mean([v.partial for v in verdicts]))}
            # size: per-frame tiles gzip cost, measured on the real compact form
            from framemark.keys import CreatorKey
            key = CreatorKey.generate()
            tiles = [sg.compute_tile_hashes(f, grid, tbits) for f in rend["master"]]
            base = sg.SegmentManifest.build(key, "c", "v", full_ref)
            withd = sg.SegmentManifest.build(key, "c", "v", full_ref, tile_hashes=tiles,
                                             tile_grid=grid, tile_bits=tbits)
            sz = {"v2": len(base.to_compact()) / n, "v3": len(withd.to_compact()) / n}
            row = {"ms_per_frame": ms, "drift": drift, "max_drift": worst, "threshold": t,
                   "far_best_share_median": float(np.median(far_best)),
                   "far_best_share_p99": float(np.percentile(far_best, 99)),
                   "far_rule_pass": float(far_rule.mean()),
                   "near_share_median": float(np.median(near_share)),
                   "near_rule_pass": float(near_rule.mean()),
                   "unrelated_best_share_median": float(np.median(unrel_share)),
                   "unrelated_rule_pass": float(unrel_rule.mean()),
                   "overlays": ovr, "bytes_per_frame": sz}
            res["configs"][name] = row
            print(json.dumps({name: row}, indent=1), flush=True)
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--threshold", type=json.loads, default={},
                    help='override thresholds, e.g. \'{"4x4/64": 12}\'')
    args = ap.parse_args()
    res = run(args)
    if args.json:
        args.json.write_text(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
