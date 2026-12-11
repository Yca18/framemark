#!/usr/bin/env python3
"""
scripts/bench_crops.py — would signing standard crops let vertical re-cuts verify? (roadmap #24)

A landscape video re-posted as a center-cropped 9:16 (Reels, Shorts, TikTok "fill") fails every
frame today: the full-frame pHash of a third of the picture is unrelated to the signed one
(docs/threat-model-adoption.md §4). The proposal is to also sign the pHash and tile hashes of
the center 9:16 and 1:1 crops of each frame (a manifest format addition) and let verifiers try
them when the full frame fails, reporting "vertical crop of <creator>'s video" in amber.

Before changing a signed format, this measures, per source clip and over all clips together:

* **survival**: share of frames whose crop pHash is within the pHash threshold (and whose crop
  tiles pass ``segments.tile_verdict``) after realistic crop renditions: 9:16 at 1080x1920,
  720x1280 and 360x640 bitrates, 1:1, and crops that are off-center by 3, 5 and 10 % of the
  frame width, and finer (0.5, 1 and 2 %) to find the tolerance (creators and apps don't always crop
  exactly in the middle);
* **the baseline**: the same frames against the full-frame hashes signed today;
* **false matches**: how often a crop rendition frame's pHash falls within the threshold of a
  crop hash from unrelated content (frames of the same clip more than 2 s away, and every
  frame of the other clips), and how often an unrelated frame passes the tile rule;
* **edits**: a face-sized center region of the cropped frame replaced with other pixels (must
  fail), and a caption drawn over the cropped frame (should be PARTIAL, as for full frames);
* **tags**: whether dctmark's and edgestrip's in-picture tags still read on a 9:16 crop. If not,
  a stripped crop can't be looked up by tag, only verified against a manifest the viewer has;
* **cost**: ms per frame to compute the extra hashes, and manifest bytes per frame (gzip).

Usage::

    .venv/bin/python scripts/bench_crops.py --frames 300 --source samples/apollo11_one_small_step.mp4 \\
        --source earth-a.mp4 --json docs/bench/crops.json --markdown docs/bench/crops.md
"""

from __future__ import annotations

import argparse
import gzip
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import bench_markers as bm  # noqa: E402
from framemark import dctmark, edgestrip  # noqa: E402
from framemark import segments as sg  # noqa: E402
from framemark.frametag import FrameTag  # noqa: E402

GAP = 60
T_FULL = sg.THRESHOLDS[sg.HASH_BITS]
T_TILE = sg.TILE_THRESHOLDS[sg.TILE_BITS]

# name: (aspect w:h of the crop, horizontal offset as a share of the frame width, output size,
#        bitrate).  Offsets move the crop window right of center.
RENDITIONS: dict[str, tuple[tuple[int, int], float, str, str]] = {
    "9:16 1080x1920 3M":   ((9, 16), 0.00, "1080:1920", "3000k"),
    "9:16 720x1280 1.2M":  ((9, 16), 0.00, "720:1280", "1200k"),
    "9:16 360x640 400k":   ((9, 16), 0.00, "360:640", "400k"),
    "1:1 1080x1080 2M":    ((1, 1), 0.00, "1080:1080", "2000k"),
    "9:16 off 0.5%":       ((9, 16), 0.005, "720:1280", "1200k"),
    "9:16 off 1%":         ((9, 16), 0.01, "720:1280", "1200k"),
    "9:16 off 2%":         ((9, 16), 0.02, "720:1280", "1200k"),
    "9:16 off 3%":         ((9, 16), 0.03, "720:1280", "1200k"),
    "9:16 off 5%":         ((9, 16), 0.05, "720:1280", "1200k"),
    "9:16 off 10%":        ((9, 16), 0.10, "720:1280", "1200k"),
}
ASPECTS = [(9, 16), (1, 1)]
# The shift-tolerant variant as shipped (format 4, `sign --crops`): the signed crop window
# (segments.crop_window) searched on the received frame's crop strip at every pixel, as
# SegmentStreamVerifier.check_crop_strip does. Measured on every SAMPLE-th frame.
INNER = sg.CROP_INNER_PERMILLE / 1000
SAMPLE = 5


def crop_box(w: int, h: int, aspect: tuple[int, int], offset: float = 0.0) -> tuple[int, int, int, int]:
    """(x, y, cw, ch): the largest full-height window of *aspect*, centered, moved right by
    *offset* x w and clamped to the frame. Even sizes, as encoders need."""
    aw, ah = aspect
    cw = min(w, int(h * aw / ah) // 2 * 2)
    x = int(round((w - cw) / 2 + offset * w))
    x = max(0, min(w - cw, x)) // 2 * 2
    return x, 0, cw, h


def crop(rgb: np.ndarray, aspect: tuple[int, int], offset: float = 0.0) -> np.ndarray:
    h, w = rgb.shape[:2]
    x, y, cw, ch = crop_box(w, h, aspect, offset)
    return rgb[y:y + ch, x:x + cw]


def popcount(x: int) -> int:
    return bin(x).count("1")


def hashes(frames: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """(pHash bits (n, 256), tile bits (n, 16, 64)) as uint8 arrays."""
    ph = np.array([[(h >> k) & 1 for k in range(sg.HASH_BITS)]
                   for h in (sg.compute_phash(f) for f in frames)], dtype=np.uint8)
    tl = np.array([[[(t >> k) & 1 for k in range(sg.TILE_BITS)] for t in sg.compute_tile_hashes(f)]
                   for f in frames], dtype=np.uint8)
    return ph, tl


def transcode_crop(src: Path, out: Path, box: tuple[int, int, int, int], size: str, rate: str) -> None:
    x, y, cw, ch = box
    vf = f"crop={cw}:{ch}:{x}:{y},scale={size}:flags=bicubic"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-map_metadata", "-1",
                    "-an", "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                    "-b:v", rate, "-maxrate", rate, "-bufsize", str(2 * int(rate[:-1])) + "k",
                    "-g", "60", "-bf", "2", str(out)], check=True)


def load(path: Path, n: int, height: int) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    out = []
    while len(out) < n:
        ok, bgr = cap.read()
        if not ok:
            break
        h, w = bgr.shape[:2]
        tw = int(round(w * height / h / 2)) * 2
        out.append(cv2.resize(bgr, (tw, height), interpolation=cv2.INTER_AREA)[:, :, ::-1].copy())
    cap.release()
    return out


def tile_pass(ref: np.ndarray, got: np.ndarray) -> bool:
    return sg.tile_verdict(list((ref != got).sum(axis=-1) <= T_TILE)).partial


def caption(rgb: np.ndarray) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    out[int(h * 0.80):int(h * 0.92), int(w * 0.06):int(w * 0.94)] = 20
    out[int(h * 0.83):int(h * 0.86), int(w * 0.12):int(w * 0.8)] = 235
    return out


def centre_swap(rgb: np.ndarray, other: np.ndarray) -> np.ndarray:
    """A face-sized patch (20 % x 20 % of the cropped frame) from another frame, mirrored."""
    out = rgb.copy()
    h, w = out.shape[:2]
    y0, y1, x0, x1 = int(h * 0.4), int(h * 0.6), int(w * 0.4), int(w * 0.6)
    out[y0:y1, x0:x1] = other[::-1, ::-1][y0:y1, x0:x1]
    return out


def search_positions(frame: np.ndarray) -> tuple[np.ndarray, list]:
    """The verifier's search (``SegmentStreamVerifier.check_crop_strip``): the received frame's
    crop strip, and the pHash of the signed-window-wide cut at every 1-px position. Returns
    (bits (k, 256), windows)."""
    strip = sg.crop_strip(frame)
    iw = sg.crop_window_width(sg.CROP_WORK_HEIGHT)
    wins = [np.ascontiguousarray(strip[:, x:x + iw]) for x in range(strip.shape[1] - iw + 1)]
    return hashes(wins)[0], wins


def crop_tile_pass(ref: np.ndarray, got: np.ndarray, overlay: bool = False) -> bool:
    """The verifier's crop tile rule (``_crop_tiles_pass``, flat tiles not skipped): the worst
    interior tile within CROP_INTERIOR_WORST, the others within CROP_INTERIOR_REST, and edge
    tiles as in ``tile_verdict``."""
    d = (ref != got).sum(axis=-1)
    inner = sg.interior_tiles(sg.TILE_GRID)
    di = sorted((int(d[i]) for i in inner), reverse=True)
    if di[0] > sg.CROP_INTERIOR_WORST or any(x > sg.CROP_INTERIOR_REST for x in di[1:]):
        return False
    v = sg.tile_verdict([k in inner or d[k] <= T_TILE for k in range(len(d))])
    return v.partial and not (overlay and v.share >= 1.0)    # the fallback needs an edge miss


def run(args) -> dict:
    res: dict = {"frames_per_clip": args.frames, "height": args.height, "threshold": T_FULL,
                 "tile_threshold": T_TILE, "clips": {}}
    refs: dict[str, dict] = {}         # clip -> aspect -> (ph, tl); plus "full"
    received: dict[str, dict] = {}     # clip -> rendition -> (ph, tl)
    inner: dict[str, tuple] = {}       # clip -> signed inner-window (ph, tl)
    searched: dict[str, dict] = {}     # clip -> 9:16 rendition -> [(frame index, bits (k, 256), windows)]
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        for src in args.source:
            name = Path(src).stem
            frames = load(Path(src), args.frames, args.height)
            n = len(frames)
            print(f"{name}: {n} frames at {frames[0].shape[1]}x{frames[0].shape[0]}", flush=True)
            master = tdp / f"{name}.mp4"
            bm.encode(frames, master)
            signed = bm.read_video(master)[:n]
            h, w = signed[0].shape[:2]

            t0 = time.perf_counter()
            r = {"full": hashes(signed)}
            t_full = time.perf_counter() - t0
            t0 = time.perf_counter()
            for a in ASPECTS:
                r[a] = hashes([crop(f, a) for f in signed])
            t_crops = time.perf_counter() - t0
            refs[name] = r

            got: dict[str, tuple] = {}
            for rname, (aspect, off, size, rate) in RENDITIONS.items():
                p = tdp / f"{name}-{rname.replace(' ', '_').replace(':', '-')}.mp4"
                transcode_crop(master, p, crop_box(w, h, aspect, off), size, rate)
                rec = bm.read_video(p)[:n]
                got[rname] = hashes(rec)
                if aspect == (9, 16):
                    searched.setdefault(name, {})[rname] = [
                        (i, *search_positions(rec[i])) for i in range(0, n, SAMPLE)]
            inner[name] = hashes([sg.crop_window(f) for f in signed])     # what --crops signs
            # Edits on the 9:16 crop, then a 720x1280 platform encode.
            crops916 = [crop(f, (9, 16)) for f in signed]
            for ename, drawn in (("9:16 + caption", [caption(f) for f in crops916]),
                                 ("9:16 + face-sized swap",
                                  [centre_swap(f, crops916[(i + n // 2) % n]) for i, f in enumerate(crops916)])):
                raw = tdp / f"{name}-{ename[:6]}-raw.mp4"
                bm.encode(drawn, raw)
                p = tdp / f"{name}-{ename[:6]}.mp4"
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-vf",
                                "scale=720:1280:flags=bicubic", "-c:v", "libx264", "-preset", "fast",
                                "-b:v", "1200k", "-maxrate", "1200k", "-bufsize", "2400k",
                                "-pix_fmt", "yuv420p", str(p)], check=True)
                rec = bm.read_video(p)[:n]
                got[ename] = hashes(rec)
                searched.setdefault(name, {})[ename] = [
                    (i, *search_positions(rec[i])) for i in range(0, n, SAMPLE)]
            received[name] = got

            # Tags on the 9:16 crop: embed in the signed frames, crop, platform-encode, decode.
            tags = {}
            for mname, mod in (("dctmark", dctmark), ("edgestrip", edgestrip)):
                marked = [mod.embed_bits(f, FrameTag(0x1234, i).to_bits()) for i, f in enumerate(signed)]
                mp = tdp / f"{name}-{mname}.mp4"
                bm.encode(marked, mp)
                plain = sum(mod.decode_tag_rgb(f) == FrameTag(0x1234, i)
                            for i, f in enumerate(bm.read_video(mp)[:n]))
                cp = tdp / f"{name}-{mname}-916.mp4"
                transcode_crop(mp, cp, crop_box(w, h, (9, 16)), "720:1280", "1200k")
                cropped = sum(mod.decode_tag_rgb(f) == FrameTag(0x1234, i)
                              for i, f in enumerate(bm.read_video(cp)[:n]))
                tags[mname] = {"uncropped": plain / n, "9:16 crop": cropped / n}

            raw_full = len(r["full"][0][0]) // 8 + 16 * sg.TILE_BITS // 8
            res["clips"][name] = {
                "frames": n, "size": f"{w}x{h}", "tags": tags,
                "ms_per_frame": {"full_frame_hashes": 1000 * t_full / n,
                                 "both_crops_extra": 1000 * t_crops / n},
                "raw_bytes_per_frame": {"full_frame": raw_full, "both_crops_extra": 2 * raw_full},
                "gzip_bytes_per_frame_extra": len(gzip.compress(b"".join(
                    np.packbits(r[a][0], axis=1).tobytes() + np.packbits(r[a][1], axis=2).tobytes()
                    for a in ASPECTS))) / n,
            }

    # Survival and the full-frame baseline, per clip and rendition.
    for name, got in received.items():
        r = refs[name]
        out = {}
        for rname, (ph, tl) in got.items():
            aspect = RENDITIONS[rname][0] if rname in RENDITIONS else (9, 16)
            cph, ctl = r[aspect]
            d = (cph != ph).sum(axis=1)
            dfull = (r["full"][0] != ph).sum(axis=1)
            tiles = [tile_pass(ctl[i], tl[i]) for i in range(len(ph))]
            out[rname] = {"crop_phash_pass": float((d <= T_FULL).mean()),
                          "crop_tiles_pass": float(np.mean(tiles)),
                          "full_frame_pass": float((dfull <= T_FULL).mean()),
                          "crop_dist_p50": float(np.median(d)), "crop_dist_max": int(d.max())}
        res["clips"][name]["renditions"] = out

    # False matches: each 9:16 rendition frame against crop hashes of unrelated content.
    fm = {"same_clip_far": [0, 0], "other_clips": [0, 0], "tiles_other_clips": [0, 0]}
    names = list(received)
    for name in names:
        ph, tl = received[name]["9:16 720x1280 1.2M"]
        n = len(ph)
        own = refs[name][(9, 16)][0]
        D = (own[None, :, :] != ph[:, None, :]).sum(axis=2)       # rendition i vs signed j
        far = np.abs(np.arange(n)[:, None] - np.arange(n)[None, :]) > GAP
        best_far = np.where(far, D, 10 ** 6).min(axis=1)
        fm["same_clip_far"][0] += int((best_far <= T_FULL).sum())
        fm["same_clip_far"][1] += n
        for other in names:
            if other == name:
                continue
            for aspect in ASPECTS:
                oph, otl = refs[other][aspect]
                Do = (oph[None, :, :] != ph[:, None, :]).sum(axis=2)
                fm["other_clips"][0] += int((Do <= T_FULL).sum())
                fm["other_clips"][1] += Do.size
                step = max(1, len(otl) // 30)      # tile rule against a sample of frames
                for i in range(0, n, 10):
                    for j in range(0, len(otl), step):
                        fm["tiles_other_clips"][0] += tile_pass(otl[j], tl[i])
                        fm["tiles_other_clips"][1] += 1
    res["false_matches"] = {k: {"hits": v[0], "pairs": v[1], "rate": v[0] / max(1, v[1])}
                            for k, v in fm.items()}

    # The shift-tolerant variant: survival per offset, and false matches with the search.
    sres: dict = {"inner": INNER, "sample": SAMPLE, "renditions": {}}
    for name, per in searched.items():
        iph, itl = inner[name]
        for rname, rows in per.items():
            ok_ph = ok_both = 0
            for i, bits, wins in rows:
                d = (bits != iph[i]).sum(axis=1)
                k = int(d.argmin())
                if d[k] <= T_FULL:
                    ok_ph += 1
                    tl = hashes([wins[k]])[1][0]
                    ok_both += crop_tile_pass(itl[i], tl)
                else:      # the verifier's tile fallback: the expected frame near the center
                    c = (len(wins) - 1) // 2
                    near = [x for x in range(c - sg.CROP_LOCK_PX, c + sg.CROP_LOCK_PX + 1) if 0 <= x < len(wins)]
                    tls = hashes([wins[x] for x in near])[1]
                    ok_both += any(crop_tile_pass(itl[i], t, overlay=True) for t in tls)
            agg = sres["renditions"].setdefault(rname, {"frames": 0, "phash": 0, "phash_and_tiles": 0})
            agg["frames"] += len(rows)
            agg["phash"] += ok_ph
            agg["phash_and_tiles"] += ok_both
    sfm = {"same_clip_far": [0, 0], "other_clips": [0, 0]}
    for name, per in searched.items():
        rows = per["9:16 720x1280 1.2M"]
        for i, bits, _ in rows:
            for other in searched:
                oph = inner[other][0]
                D = (oph[:, None, :] != bits[None, :, :]).sum(axis=2).min(axis=1)    # best position
                if other == name:
                    far = np.abs(np.arange(len(oph)) - i) > GAP
                    sfm["same_clip_far"][0] += int((D[far] <= T_FULL).sum())
                    sfm["same_clip_far"][1] += int(far.sum())
                else:
                    sfm["other_clips"][0] += int((D <= T_FULL).sum())
                    sfm["other_clips"][1] += len(D)
    sres["false_matches"] = {k: {"hits": v[0], "pairs": v[1], "rate": v[0] / max(1, v[1])}
                             for k, v in sfm.items()}
    res["inner_search"] = sres
    return res


def to_markdown(res: dict) -> str:
    clips = res["clips"]
    lines = ["# Vertical and square crops (roadmap #24)", "",
             f"`scripts/bench_crops.py`, {res['frames_per_clip']} frames per clip at "
             f"{res['height']}p; pHash threshold {res['threshold']} of 256 bits, tile threshold "
             f"{res['tile_threshold']} of 64.", "",
             "## Frames that verify against the signed crop hashes (pHash / tiles), and against "
             "today's full-frame hash", "",
             "| Rendition | " + " | ".join(clips) + " |", "|---|" + "---|" * len(clips)]
    for rname in next(iter(clips.values()))["renditions"]:
        cells = []
        for c in clips.values():
            r = c["renditions"][rname]
            cells.append(f"{r['crop_phash_pass']:.0%} / {r['crop_tiles_pass']:.0%} "
                         f"(full: {r['full_frame_pass']:.0%}; d p50 {r['crop_dist_p50']:.0f}, "
                         f"max {r['crop_dist_max']})")
        lines.append(f"| {rname} | " + " | ".join(cells) + " |")
    lines += ["", "## False matches (9:16 720x1280 rendition against unrelated crop hashes)", "",
              "| Against | Hits | Pairs | Rate |", "|---|---|---|---|"]
    for k, v in res["false_matches"].items():
        lines.append(f"| {k} | {v['hits']} | {v['pairs']} | {v['rate']:.2e} |")
    s = res.get("inner_search")
    if s:
        lines += ["", f"## Format 4 as shipped: the middle {s['inner']:.0%} of the 9:16 crop, searched on "
                  f"the crop strip at every pixel (pHash, then the verifier's crop tile rule; with no pHash "
                  f"match, the tiles near the center if an edge tile differs)", "",
                  f"Every {s['sample']}th frame of every clip.", "",
                  "| Rendition | pHash passes | Verifier accepts |", "|---|---|---|"]
        for rname, v in s["renditions"].items():
            lines.append(f"| {rname} | {v['phash'] / v['frames']:.0%} | {v['phash_and_tiles'] / v['frames']:.0%} |")
        lines += ["", "| False matches with the search, against | Hits | Pairs | Rate |", "|---|---|---|---|"]
        for k, v in s["false_matches"].items():
            lines.append(f"| {k} | {v['hits']} | {v['pairs']} | {v['rate']:.2e} |")
    lines += ["", "## In-picture tags after a 9:16 crop (share of frames read correctly)", "",
              "| Clip | dctmark uncropped | dctmark 9:16 | edgestrip uncropped | edgestrip 9:16 |",
              "|---|---|---|---|---|"]
    for name, c in clips.items():
        t = c["tags"]
        lines.append(f"| {name} | {t['dctmark']['uncropped']:.0%} | {t['dctmark']['9:16 crop']:.0%} | "
                     f"{t['edgestrip']['uncropped']:.0%} | {t['edgestrip']['9:16 crop']:.0%} |")
    lines += ["", "## Cost", "", "| Clip | Full-frame hashes ms/frame | Both crops, extra ms/frame | "
              "Extra bytes/frame raw | Extra bytes/frame gzip |", "|---|---|---|---|---|"]
    for name, c in clips.items():
        lines.append(f"| {name} | {c['ms_per_frame']['full_frame_hashes']:.1f} | "
                     f"{c['ms_per_frame']['both_crops_extra']:.1f} | "
                     f"{c['raw_bytes_per_frame']['both_crops_extra']} | "
                     f"{c['gzip_bytes_per_frame_extra']:.0f} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--source", action="append", default=None,
                    help="clip to measure (repeatable); default: the Apollo sample")
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--markdown", type=Path)
    args = ap.parse_args()
    args.source = args.source or [str(bm.SAMPLE)]
    res = run(args)
    md = to_markdown(res)
    print(md)
    if args.json:
        args.json.write_text(json.dumps(res, indent=2) + "\n")
    if args.markdown:
        args.markdown.write_text(md)


if __name__ == "__main__":
    main()
