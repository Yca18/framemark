#!/usr/bin/env python3
"""Benchmark segment signing: per-stage and end-to-end time at several resolutions (docs/TODO.md #21).

For each ``--heights`` value the sample is scaled to that height (a short CRF 16 master), then:

1. **Stages.** The per-frame steps of ``segment_sign.sign_segment_video`` (decode, badge,
   the ``--style`` embed (dctmark or edgestrip), pHash, tile hashes, frame to bytes, manifest
   signing), each timed on its own, in one process.
2. **End to end.** ``sign_segment_video`` itself, writing a signed MP4, once per ``--codecs``
   value (``libx264:medium``, ``libx264:veryfast``, ``videotoolbox``) and ``--workers`` value.
   Each output is then verified with the stock verifier
   (``segment_playback.check_segment_video``) and compared with the first run's with the same
   codec (``identical``): the signed manifest (every frame's pHash and tile hashes, so the
   marked pixels) must match, and for libx264, which is deterministic, the file's SHA-256 too.
   VideoToolbox, a hardware encoder, doesn't give the same bytes twice.
3. **Encoders.** ffmpeg alone, fed the marked frames from memory, per ``--encoders`` value
   (that cost overlaps the Python work when signing).

Wall times are the best of ``--repeat`` runs, so another program's load inflates them less.
Nothing is anchored and no registry is contacted.

    python scripts/bench_sign.py samples/apollo11_one_small_step.mp4 --frames 300 \\
        --heights 480,720,1080 --workers 1,4,8 --json docs/bench/sign-300f.json

    python scripts/bench_sign.py samples/apollo11_one_small_step.mp4 --style edgestrip ...

For a whole-program profile instead:

    FRAMEMARK_REGISTRY_URL=off python -m cProfile -s cumulative -m framemark.cli sign \\
        samples/apollo11_one_small_step.mp4 -k key.pem --creator-id alice.test \\
        --style dctmark --no-anchor -o /tmp/out.mp4
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from framemark import dctmark, edgestrip  # noqa: E402
from framemark.frameio import read_bgr  # noqa: E402
from framemark.frametag import FrameTag  # noqa: E402
from framemark.keys import CreatorKey  # noqa: E402
from framemark.segment_playback import check_segment_video  # noqa: E402
from framemark.segment_sign import sign_segment_video, sign_workers, video_format_args  # noqa: E402
from framemark.segments import SegmentManifest, compute_phash, compute_tile_hashes  # noqa: E402

CREATOR = "alice.test"
MARKERS = {"dctmark": dctmark, "edgestrip": edgestrip}


def make_master(src: Path, out: Path, height: int, frames: int) -> tuple[int, int, float]:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-frames:v", str(frames),
                    "-vf", f"scale=-2:{height}:flags=bicubic", "-an", "-c:v", "libx264",
                    "-crf", "16", "-preset", "fast", "-pix_fmt", "yuv420p", str(out)], check=True)
    cap = cv2.VideoCapture(str(out))
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.release()
    return w, h, fps


def stage_times(path: Path, key: CreatorKey,
                style: str = "dctmark") -> tuple[dict[str, float], list[np.ndarray]]:
    """Seconds per stage over the whole clip, and the marked frames (for the encoder timings)."""
    vtag = SegmentManifest.build(key, CREATOR, "bench", [0]).video_tag
    cap = cv2.VideoCapture(str(path))
    t: dict[str, float] = defaultdict(float)
    marked: list[np.ndarray] = []
    phashes, tiles = [], []

    def timed(name, fn, *args):
        s = time.perf_counter()
        r = fn(*args)
        t[name] += time.perf_counter() - s
        return r

    while (bgr := timed("decode (OpenCV)", read_bgr, cap)) is not None:
        n = len(marked)
        rgb = timed("BGR to RGB", cv2.cvtColor, bgr, cv2.COLOR_BGR2RGB)
        # As segment_sign._mark_frame: dctmark carries the segment index, edgestrip the frame's.
        value = n // 30 if style == "dctmark" else n
        rgb = timed(f"{style} embed", MARKERS[style].embed_bits, rgb, FrameTag(vtag, value).to_bits())
        phashes.append(timed("pHash-256 (imagehash)", compute_phash, rgb))
        tiles.append(timed("tile hashes 4x4", compute_tile_hashes, rgb))
        timed("frame to bytes", lambda: np.ascontiguousarray(rgb).tobytes())
        marked.append(rgb)
    cap.release()
    timed("manifest build + sign", lambda: SegmentManifest.build(
        key, CREATOR, "bench", phashes, fps=30.0, segment_frames=30, tile_hashes=tiles))
    return dict(t), marked


def encode_time(frames: list[np.ndarray], fps: float, encoder: str) -> float:
    name, _, preset = encoder.partition(":")
    h, w = frames[0].shape[:2]
    args = ["-c:v", name]
    args += ["-preset", preset or "medium", "-crf", "18"] if name == "libx264" else ["-b:v", "8M"]
    with tempfile.TemporaryDirectory() as d:
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0", *args,
               *video_format_args(w, h), str(Path(d) / "o.mp4")]
        s = time.perf_counter()
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        for f in frames:
            p.stdin.write(np.ascontiguousarray(f).tobytes())
        p.stdin.close()
        return time.perf_counter() - s if p.wait() == 0 else float("nan")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def end_to_end(master: Path, out: Path, key: CreatorKey, size: tuple[int, int, float],
               workers: int, codec: str = "libx264:medium", repeat: int = 1,
               style: str = "dctmark") -> dict:
    w, h, fps = size
    encoder, _, preset = codec.partition(":")
    wall = float("inf")
    for _ in range(repeat):
        s = time.perf_counter()
        manifest = sign_segment_video(master, out, key, CREATOR, "bench", style, width=w,
                                      height=h, fps=fps, has_audio=False, workers=workers,
                                      encoder=encoder, preset=preset or "medium")
        wall = min(wall, time.perf_counter() - s)
    check = check_segment_video(out, manifest)
    n = manifest.total_frames
    return {"style": style, "codec": codec, "workers": workers, "bytes": out.stat().st_size,
            "manifest_sha256": hashlib.sha256(manifest.to_compact().encode()).hexdigest(),
            "wall_s": round(wall, 2), "ms_per_frame": round(1000 * wall / n, 2),
            "x_realtime": round(n / fps / wall, 2), "sha256": sha256(out),
            "verified": f"{check.counts.get('ok', 0)}/{n}" + (" intact" if check.intact else " NOT INTACT"),
            "intact": check.intact}


def run(a: argparse.Namespace) -> dict:
    key = CreatorKey.generate()
    res: dict = {
        "video": a.video.name, "frames": a.frames, "style": a.style,
        "machine": f"{platform.machine()} {platform.processor() or ''} {os.cpu_count()} CPUs".strip(),
        "python": platform.python_version(), "numpy": np.__version__, "opencv": cv2.__version__,
        "results": [],
    }
    with tempfile.TemporaryDirectory() as tmp:
        for height in a.heights:
            master = Path(tmp) / f"master{height}.mp4"
            size = make_master(a.video, master, height, a.frames)
            stages, marked = stage_times(master, key, a.style)
            n = len(marked)
            row = {"height": height, "width": size[0], "fps": size[2], "frames": n,
                   "stages_ms_per_frame": {k: round(1000 * v / n, 2) for k, v in
                                           sorted(stages.items(), key=lambda kv: -kv[1])},
                   "python_stages_ms_per_frame": round(1000 * sum(stages.values()) / n, 2),
                   "encode_ms_per_frame": {e: round(1000 * encode_time(marked, size[2], e) / n, 2)
                                           for e in a.encoders},
                   "runs": []}
            del marked
            for codec, wk in ((c, w) for c in a.codecs for w in a.workers):
                run_ = end_to_end(master, Path(tmp) / f"signed{height}-{wk}.mp4", key, size, wk,
                                  codec, a.repeat, a.style)
                first = next((r for r in row["runs"] if r["codec"] == codec), run_)
                run_["identical"] = run_["manifest_sha256"] == first["manifest_sha256"] and (
                    not codec.startswith("libx264") or run_["sha256"] == first["sha256"])
                row["runs"].append(run_)
                print(f"{a.style} {height}p {codec} workers={wk}: {run_['wall_s']} s, "
                      f"{run_['ms_per_frame']} ms/frame, "
                      f"{run_['x_realtime']}x real time, {run_['verified']}, "
                      f"identical={run_['identical']}", flush=True)
            res["results"].append(row)
    return res


def to_markdown(res: dict) -> str:
    style = res.get("style", "dctmark")
    lines = [f"`{res['video']}`, {res['frames']} frames, {res['machine']}, Python {res['python']}.", "",
             "| style | height | encoder | workers | wall | ms/frame | × real time | file | verifies "
             "| same bytes as first |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for row in res["results"]:
        for r in row["runs"]:
            lines.append(f"| {style} | {row['height']}p | {r.get('codec', 'libx264:medium')} | "
                         f"{r['workers']} | "
                         f"{r['wall_s']} s | {r['ms_per_frame']} | {r['x_realtime']}× | "
                         f"{r.get('bytes', 0) / 1e6:.1f} MB | {r['verified']} | "
                         f"{'yes' if r['identical'] else '**no**'} |")
    lines += ["", "| stage (one process), ms/frame | " + " | ".join(f"{r['height']}p" for r in res["results"]) + " |",
              "|---|" + "---|" * len(res["results"])]
    stages = list(res["results"][0]["stages_ms_per_frame"])
    for st in stages + ["python stages total"]:
        vals = [r["python_stages_ms_per_frame"] if st == "python stages total"
                else r["stages_ms_per_frame"].get(st, 0) for r in res["results"]]
        lines.append(f"| {st} | " + " | ".join(f"{v:.2f}" for v in vals) + " |")
    for enc in res["results"][0]["encode_ms_per_frame"]:
        lines.append(f"| ffmpeg {enc} (separate process) | " + " | ".join(
            f"{r['encode_ms_per_frame'][enc]:.2f}" for r in res["results"]) + " |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("video", type=Path, nargs="?", default=ROOT / "samples" / "apollo11_one_small_step.mp4")
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--style", choices=sorted(MARKERS), default="dctmark",
                    help="segment style to sign with (phash adds no marker, so it is not timed)")
    ap.add_argument("--heights", default="480,720,1080")
    ap.add_argument("--workers", default=f"1,{sign_workers()}",
                    help="comma-separated worker counts; the first is the baseline for 'identical'")
    ap.add_argument("--codecs", default="libx264:medium",
                    help="comma-separated encoders for the end-to-end runs: libx264:<preset>, videotoolbox")
    ap.add_argument("--encoders", default="libx264:medium,libx264:veryfast",
                    help="ffmpeg encoders timed alone on the marked frames")
    ap.add_argument("--repeat", type=int, default=1, help="end-to-end runs per setting; best is kept")
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--md", type=Path, default=None)
    a = ap.parse_args()
    a.heights = [int(h) for h in a.heights.split(",")]
    a.workers = list(dict.fromkeys(int(w) for w in a.workers.split(",")))
    a.encoders = [e for e in a.encoders.split(",") if e]
    a.codecs = [c for c in a.codecs.split(",") if c]
    res = run(a)
    md = to_markdown(res)
    print("\n" + md)
    if a.json:
        a.json.write_text(json.dumps(res, indent=2) + "\n")
    if a.md:
        a.md.write_text(md)
    if not all(r["intact"] and r["identical"] for row in res["results"] for r in row["runs"]):
        sys.exit("some output did not verify, or differed between worker counts")


if __name__ == "__main__":
    main()
