#!/usr/bin/env python3
"""
scripts/bench_hashes.py — which perceptual hash should the segment manifest sign?

The segment styles (dctmark / edgestrip / phash) bind each frame's *content*
to the signature through a perceptual hash.  A good hash for that job needs
two things at once:

1. **Low drift** — a platform re-encode / downscale must move a frame's hash
   only a little (else genuine copies fail).
2. **High discrimination** — *other* frames, especially other frames of the
   same video, must be far away (else splices and swaps pass).

The match threshold has to sit above (1) and below (2).  This script measures
both, per hash, on the same encodes scripts/bench_markers.py uses:

* drift: Hamming distance between a frame's hash on the CRF 18 master and on
  each rendition (mean / p99 / max), as a fraction of the hash length;
* threshold T = max drift over all renditions + 1 bit of margin (and, for
  reference, each hash's conventional threshold);
* same-video collision rate at T: share of frames with some *other* frame more
  than 2 s away whose hash is within T (the number that was 84-99.7 % for the
  64-bit pHash at its threshold of 10);
* adjacent-frame resolution at T: share of frames whose next frame is
  farther than T (can the hash alone tell frame i from i+1?);
* PDQ only: quality score distribution, and the collision rate restricted to
  frames with quality >= 50 (Meta's suggested cut-off for trusting a hash).

Hashes: ``phash64`` (imagehash.phash, what framemark signs today), ``phash256``
(imagehash.phash with hash_size=16 — same algorithm, 4x the bits, to separate
"more bits" from "better algorithm"), and ``pdq`` (Meta's PDQ, via the
``pdqhash`` package; skipped if not installed).

Usage::

    .venv/bin/python scripts/bench_hashes.py                 # all 600 frames
    .venv/bin/python scripts/bench_hashes.py --frames 300 --json out.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import imagehash
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import bench_markers as bm  # noqa: E402

try:
    import pdqhash  # type: ignore
except ImportError:  # pragma: no cover
    pdqhash = None

GAP = 60                 # "far" = more than 2 s apart at 30 fps
CONVENTIONAL = {"phash64": 10, "phash256": 40, "pdq": 31}


def _bits_from_imagehash(h) -> np.ndarray:
    return np.asarray(h.hash, dtype=np.uint8).reshape(-1)


def h_phash64(rgb: np.ndarray) -> tuple[np.ndarray, int | None]:
    return _bits_from_imagehash(imagehash.phash(Image.fromarray(rgb))), None


def h_phash256(rgb: np.ndarray) -> tuple[np.ndarray, int | None]:
    return _bits_from_imagehash(imagehash.phash(Image.fromarray(rgb), hash_size=16)), None


def h_pdq(rgb: np.ndarray) -> tuple[np.ndarray, int | None]:
    bits, quality = pdqhash.compute(np.ascontiguousarray(rgb))
    return bits.astype(np.uint8), int(quality)


HASHES = {"phash64": h_phash64, "phash256": h_phash256}
if pdqhash is not None:
    HASHES["pdq"] = h_pdq


def hash_all(fn, frames):
    t0 = time.perf_counter()
    out = [fn(f) for f in frames]
    ms = 1000 * (time.perf_counter() - t0) / len(frames)
    bits = np.stack([b for b, _ in out])
    qual = None if out[0][1] is None else np.array([q for _, q in out])
    return bits, qual, ms


def pairwise(bits: np.ndarray) -> np.ndarray:
    b = bits.astype(np.int32)
    return b @ (1 - b).T + (1 - b) @ b.T


def collision_rate(D: np.ndarray, t: int, mask: np.ndarray | None = None) -> float:
    n = len(D)
    idx = np.arange(n)
    far = np.abs(idx[:, None] - idx[None, :]) > GAP
    hit = ((D <= t) & far).any(axis=1)
    if mask is not None:
        if not mask.any():
            return float("nan")
        return float(hit[mask].mean())
    return float(hit.mean())


def adjacent_resolution(D: np.ndarray, t: int) -> float:
    return float((np.diag(D, 1) > t).mean())


def run(args) -> dict:
    frames = bm.load_frames(args.frames, args.height)
    h, w = frames[0].shape[:2]
    print(f"{len(frames)} frames at {w}x{h}; hashes: {', '.join(HASHES)}", flush=True)
    res: dict = {"frames": len(frames), "width": w, "height": h, "hashes": {}}

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        master = tdp / "master.mp4"
        bm.encode(frames, master)
        renditions = {"master": bm.read_video(master)[: len(frames)]}
        for cond, (scale, extra) in bm.CONDITIONS.items():
            if cond == "master":
                continue
            p = tdp / f"{cond}.mp4"
            bm.transcode(master, p, scale, extra)
            renditions[cond] = bm.read_video(p)[: len(frames)]
            print(f"  encoded {cond}", flush=True)

        for name, fn in HASHES.items():
            ref, qual, ms = hash_all(fn, renditions["master"])
            nbits = ref.shape[1]
            drift = {}
            worst = 0
            for cond, fr in renditions.items():
                if cond == "master":
                    continue
                got, _, _ = hash_all(fn, fr)
                d = (got != ref).sum(axis=1)
                drift[cond] = {"mean": float(d.mean()), "p99": float(np.percentile(d, 99)),
                               "max": int(d.max())}
                worst = max(worst, int(d.max()))
            t = worst + 1
            D = pairwise(ref)
            row = {
                "bits": nbits, "ms_per_frame": ms, "drift": drift, "max_drift": worst,
                "threshold": t,
                "collision_at_threshold": collision_rate(D, t),
                "adjacent_resolved_at_threshold": adjacent_resolution(D, t),
                "conventional_threshold": CONVENTIONAL[name],
                "collision_at_conventional": collision_rate(D, CONVENTIONAL[name]),
                "far_min_distance_median": float(np.median(
                    np.where(np.abs(np.arange(len(D))[:, None] - np.arange(len(D))[None, :]) > GAP,
                             D, nbits).min(axis=1))),
            }
            if qual is not None:
                good = qual >= 50
                row["quality"] = {"min": int(qual.min()), "median": float(np.median(qual)),
                                  "share_ge_50": float(good.mean())}
                row["collision_at_threshold_quality_ge_50"] = collision_rate(D, t, good)
            res["hashes"][name] = row
            print(f"{name}: {nbits} bits, {ms:.1f} ms/frame, max drift {worst} "
                  f"({100 * worst / nbits:.1f}%), collisions@{t} {row['collision_at_threshold']:.1%}, "
                  f"adjacent resolved {row['adjacent_resolved_at_threshold']:.1%}", flush=True)
    return res


def to_markdown(res: dict) -> str:
    conds = [c for c in bm.CONDITIONS if c != "master"]
    out = [f"Hash benchmark: {res['frames']} frames of the Apollo 11 sample at "
           f"{res['width']}x{res['height']} (hash of each rendition vs. the CRF 18 master).", "",
           "| hash | bits | ms/frame | max drift | threshold T | same-video collisions @T | "
           "next frame resolved @T | collisions @conventional | median distance to nearest frame >2 s away |",
           "|---|---|---|---|---|---|---|---|---|"]
    for name, r in res["hashes"].items():
        out.append(
            f"| {name} | {r['bits']} | {r['ms_per_frame']:.1f} | {r['max_drift']} "
            f"({100 * r['max_drift'] / r['bits']:.1f}%) | {r['threshold']} | "
            f"{r['collision_at_threshold']:.1%} | {r['adjacent_resolved_at_threshold']:.1%} | "
            f"{r['collision_at_conventional']:.1%} (T={r['conventional_threshold']}) | "
            f"{r['far_min_distance_median']:.0f} |")
    out += ["", "Drift per rendition (mean / p99 / max bits):", "",
            "| hash | " + " | ".join(conds) + " |", "|---|" + "---|" * len(conds)]
    for name, r in res["hashes"].items():
        out.append(f"| {name} | " + " | ".join(
            f"{r['drift'][c]['mean']:.1f} / {r['drift'][c]['p99']:.0f} / {r['drift'][c]['max']}"
            for c in conds) + " |")
    pdq = res["hashes"].get("pdq")
    if pdq and "quality" in pdq:
        q = pdq["quality"]
        out += ["", f"PDQ quality: min {q['min']}, median {q['median']:.0f}, "
                    f"{q['share_ge_50']:.0%} of frames >= 50; collisions @T among those: "
                    f"{pdq['collision_at_threshold_quality_ge_50']:.1%}."]
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--frames", type=int, default=600)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--md", type=Path, default=None)
    args = ap.parse_args()
    if pdqhash is None:
        print("note: pdqhash not installed (pip install pdqhash) -- PDQ skipped", file=sys.stderr)
    res = run(args)
    md = to_markdown(res)
    print("\n" + md)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(res, indent=2))
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(md)


if __name__ == "__main__":
    main()
