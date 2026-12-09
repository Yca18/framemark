#!/usr/bin/env python3
"""
scripts/bench_interior_tiles.py — does requiring the interior tiles catch face-sized swaps?

The full-frame 256-bit pHash reports OK for most frames with a 20 % x 20 % central swap
(scripts/bench_tile_hashes.py, docs/TODO.md #16).  Format v3 also signs a 4x4 grid of 64-bit
tile pHashes, so a frame whose full pHash passes can be held to its interior tiles too.  This
runs ``SegmentStreamVerifier`` end to end (letterbox crop, alignment, tile fallback) over:

* honest renditions: libx264 at several CRFs, 720p/480p/360p/240p/180p downscales, YouTube-like caps, a
  pillarboxed 1080x1920 copy (bars cropped by the verifier), and edge overlays (captions,
  buttons, a top bar) re-encoded at 480p;
* attacks: the centre 20 % x 20 %, 30 % x 30 % and 30 % x 40 % replaced with another frame, and the
  20 % swap downscaled to 360p, 240p and 180p.

Run it on both encoders that matter: macOS (arm64) and CI's Ubuntu x86_64 libx264 (e.g. in
``docker run --platform linux/amd64 ubuntu:24.04`` with apt ffmpeg); they drift differently.

For every frame it records the verifier's status *and* the per-tile Hamming distances to the
matched frame's signed tiles, then scores candidate interior rules (which tiles, threshold,
how many may miss) offline, so one run compares them all.  ``status`` columns are what the
verifier in this checkout reports.

Usage::

    .venv/bin/python scripts/bench_interior_tiles.py --frames 150 --json docs/bench/interior-1080p-150f.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import bench_markers as bm  # noqa: E402
from framemark import segments as sg  # noqa: E402
from framemark.keys import CreatorKey  # noqa: E402

HONEST = {
    "crf23": (None, ["-crf", "23"]),
    "crf28": (None, ["-crf", "28"]),
    "crf35": (None, ["-crf", "35"]),
    "720p": ("1280:720", ["-crf", "23"]),
    "480p": ("854:480", ["-crf", "23"]),
    "360p": ("640:360", ["-crf", "23"]),
    "240p": ("426:240", ["-crf", "23"]),       # INTERIOR_MIN_HEIGHT: the smallest size checked
    "180p": ("320:180", ["-crf", "23"]),       # below it: full pHash only
    "yt720": ("1280:720", bm.CONDITIONS["yt720"][1]),
    "yt360": bm.CONDITIONS["yt360"],
}
OVERLAYS = ["caption", "buttons", "topbar", "caption+buttons"]
SWAPS = {"swap20": (0.4, 0.6, 0.4, 0.6), "swap30": (0.35, 0.65, 0.35, 0.65),
         "swap30x40": (0.3, 0.7, 0.35, 0.65)}

# Candidate rules: (name, tile indices in a 4x4 grid, threshold, misses allowed)
CENTRE = [5, 6, 9, 10]
RULES = [(f"centre2x2 T={t} miss<={m}", CENTRE, t, m) for t in (11, 13, 15, 17, 19) for m in (0, 1)]


def overlay(rgb: np.ndarray, kind: str) -> np.ndarray:
    import bench_tile_hashes as bt
    return bt.overlay(rgb, kind, rgb)


def swap(rgb: np.ndarray, other: np.ndarray, box) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    y0, y1, x0, x1 = int(h * box[0]), int(h * box[1]), int(w * box[2]), int(w * box[3])
    out[y0:y1, x0:x1] = other[y0:y1, x0:x1]
    return out


def pillarbox(src: Path, out: Path) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf",
                    "scale=1080:-2,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black",
                    "-c:v", "libx264", "-crf", "23", "-pix_fmt", "yuv420p", str(out)], check=True)


def measure(manifest: sg.SegmentManifest, frames: list[np.ndarray]) -> dict:
    """Raw pass with the interior rule off (``_statuses``: what the full pHash and tile fallback
    say), plus ``status``: the verifier as shipped in this checkout."""
    real = sg.SegmentStreamVerifier(manifest)
    shipped = Counter(real.check(f).status for f in frames)
    saved, sg.INTERIOR_MAX_MISSES = sg.INTERIOR_MAX_MISSES, 99
    try:
        return _measure_raw(manifest, frames, shipped)
    finally:
        sg.INTERIOR_MAX_MISSES = saved


def _measure_raw(manifest, frames, shipped) -> dict:
    sv = sg.SegmentStreamVerifier(manifest)
    signed = manifest.all_tiles()
    statuses, dists = [], []
    t_extra = 0.0
    for f in frames:
        rgb = sv.crop(f)
        fc = sv.check(rgb, cropped=True)
        statuses.append(fc.status)
        if fc.frame_number is not None:
            t0 = time.perf_counter()
            got, con = sg.tile_hashes_and_contrast(rgb, manifest.tile_grid, manifest.tile_bits)
            t_extra += time.perf_counter() - t0
            # Flat tiles are skipped by the verifier (INTERIOR_FLAT_STD): count them as 0.
            dists.append([0 if c < sg.INTERIOR_FLAT_STD else sg.hamming(a, b)
                          for a, b, c in zip(got, signed[fc.frame_number], con)])
        else:
            dists.append(None)
    return {"status": dict(shipped), "full_only": dict(Counter(statuses)), "_statuses": statuses, "_dists": dists,
            "tile_ms": 1000 * t_extra / max(1, sum(d is not None for d in dists))}


def score(m: dict, idx: list[int], t: int, miss: int) -> dict:
    """Statuses after applying the rule to frames the verifier reported OK."""
    out = Counter()
    for s, d in zip(m["_statuses"], m["_dists"]):
        if s == sg.OK and d is not None and sum(d[i] > t for i in idx) > miss:
            s = sg.CONTENT_MISMATCH
        out[s] += 1
    n = sum(out.values())
    return {"ok": out[sg.OK] / n, "partial": out[sg.PARTIAL] / n,
            "fail": 1 - (out[sg.OK] + out[sg.PARTIAL]) / n}


def run(args) -> dict:
    frames = bm.load_frames(args.frames, args.height)
    n = len(frames)
    print(f"{n} frames at {frames[0].shape[1]}x{frames[0].shape[0]}", flush=True)
    res: dict = {"frames": n, "height": args.height, "renditions": {}}
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        master = tdp / "master.mp4"
        bm.encode(frames, master)
        ref = bm.read_video(master)[:n]
        del frames
        key = CreatorKey.generate()
        manifest = sg.SegmentManifest.build(
            key, "c", "v", [sg.compute_phash(f) for f in ref],
            tile_hashes=[sg.compute_tile_hashes(f) for f in ref])

        def add(name: str, kind: str, fr: list[np.ndarray]) -> None:
            m = measure(manifest, fr[:n])
            m["kind"] = kind
            m["rules"] = {r[0]: score(m, *r[1:]) for r in RULES}
            worst = [max(d[i] for i in CENTRE) for s, d in zip(m["_statuses"], m["_dists"])
                     if s == sg.OK and d is not None]
            # Honest: the largest worst-interior-tile distance on full-pHash-OK frames (must stay
            # under the threshold).  Attack: the smallest (must stay over it).
            m["centre_worst_max"] = max(worst, default=None)
            m["centre_worst_min"] = min(worst, default=None)
            res["renditions"][name] = m
            print(name, "full-only", m["full_only"], "shipped", m["status"],
                  "centre worst", m["centre_worst_min"], m["centre_worst_max"], f"tile {m['tile_ms']:.2f} ms", flush=True)

        add("master", "honest", ref)
        for name, (scale, extra) in HONEST.items():
            p = tdp / f"{name}.mp4"
            bm.transcode(master, p, scale, extra)
            add(name, "honest", bm.read_video(p))
        p = tdp / "pillarbox.mp4"
        pillarbox(master, p)
        add("pillarbox", "honest", bm.read_video(p))
        for kind in OVERLAYS:
            p, q = tdp / f"ov_{kind}.mp4", tdp / f"ov_{kind}_480.mp4"
            bm.encode([overlay(f, kind) for f in ref], p)
            bm.transcode(p, q, "854:480", ["-crf", "23"])
            add(kind, "honest", bm.read_video(q))
        for name, box in SWAPS.items():
            p = tdp / f"{name}.mp4"
            bm.encode([swap(f, ref[(i + n // 2) % n][::-1, ::-1], box) for i, f in enumerate(ref)], p)
            add(name, "attack", bm.read_video(p))
            if name == "swap20":          # the same swap, downscaled like a platform copy
                for tag, scale in (("360p", "640:360"), ("240p", "426:240"), ("180p", "320:180")):
                    q = tdp / f"{name}_{tag}.mp4"
                    bm.transcode(p, q, scale, ["-crf", "23"])
                    add(f"{name} {tag}", "attack", bm.read_video(q))
    for m in res["renditions"].values():
        del m["_statuses"], m["_dists"]
    return res


def table(res: dict) -> str:
    rows = ["| rendition | kind | before (full pHash only) | after (shipped) | interior worst min–max | " + " | ".join(r[0] for r in RULES) + " |",
            "|---|---|---|---|---|" + "---|" * len(RULES)]
    for name, m in res["renditions"].items():
        st = " | ".join(", ".join(f"{k} {v}" for k, v in sorted(m[c].items()))
                        for c in ("full_only", "status"))
        st += f" | {m['centre_worst_min']}–{m['centre_worst_max']}"
        cells = [f"ok {r['ok']:.0%} / amber {r['partial']:.0%} / fail {r['fail']:.0%}"
                 for r in m["rules"].values()]
        rows.append(f"| {name} | {m['kind']} | {st} | " + " | ".join(cells) + " |")
    return "\n".join(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--frames", type=int, default=150)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()
    res = run(args)
    print(table(res))
    if args.json:
        args.json.write_text(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
