#!/usr/bin/env python3
"""
scripts/bench_soft_bits.py — do honest copies of near-blank footage pass, and do edits still fail?

Glare, a dark sky or a bright dot on black leave many pHash coefficients close to their block's
median, so a re-encode flips those bits and honest copies fail (the Artemis I launch: 17 of 18
re-encodes failed).  The verifier skips such low-confidence bits (``segments.PHASH_SOFT``
and ``TILE_SOFT``; docs/verification-markers.md, "Low-confidence bits").
This measures both sides on whole videos, end to end (``framemark sign`` with a throwaway key
and no registry, then ``segment_playback.check_segment_video``, as ``framemark verify`` runs it):

* honest: each signed video re-encoded with libx264 at three sizes (short side 1080/CRF 23,
  720/CRF 28, 480/CRF 30);
* attacks, re-encoded at short side 720/CRF 23: ``swap20``, the center 20 % x 20 % replaced
  with the picture 10 s later (a face-sized swap); ``blur30``, the center 30 % x 30 % blurred
  (sigma 10).

For each it prints the verdict and how many frames weren't ``ok``.  Run it once per checkout
to compare (e.g. main against a branch), on macOS and on CI's Ubuntu x86_64 libx264 (they drift
differently: scripts/bench_interior_tiles.py).  Sign and verify cost about a minute per 1,500
frames at 1080p each.

Usage::

    .venv/bin/python scripts/bench_soft_bits.py --out /tmp/softbits clip1.mp4 clip2.mp4 \\
        --json docs/bench/soft-bits.json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framemark.segment_playback import check_segment_video  # noqa: E402
from framemark.segments import SegmentManifest  # noqa: E402

STYLES = ("dctmark", "edgestrip")
HONEST = {"1080": (1080, 23), "720": (720, 28), "480": (480, 30)}
ENV = {**os.environ, "FRAMEMARK_REGISTRY_URL": "off"}


def _cli(*args: str) -> None:
    subprocess.run([sys.executable, "-c", "from framemark.cli import cli; cli()", *args],
                   check=True, env=ENV, cwd=ROOT, stdout=subprocess.DEVNULL)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def _short_side(s: int) -> str:
    """scale= filter putting the shorter side at *s* px, whichever way the video is turned."""
    return f"scale='if(gt(iw,ih),-2,{s})':'if(gt(iw,ih),{s},-2)'"


def _x264(crf: int) -> list[str]:
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-an", "-map_metadata", "-1"]


def renditions(signed: Path, out: Path) -> dict[str, Path]:
    got = {}
    for name, (side, crf) in HONEST.items():
        p = out / f"{signed.stem}-{name}.mp4"
        if not p.exists():
            _ffmpeg("-i", str(signed), "-vf", _short_side(side), *_x264(crf), str(p))
        got[name] = p
    p = out / f"{signed.stem}-swap20.mp4"
    if not p.exists():
        _ffmpeg("-i", str(signed), "-stream_loop", "-1", "-ss", "10", "-i", str(signed), "-filter_complex",
                "[1:v]crop=iw*0.2:ih*0.2:iw*0.4:ih*0.4[c];[0:v][c]overlay=W*0.4:H*0.4:shortest=1,"
                + _short_side(720), *_x264(23), str(p))
    got["swap20"] = p
    p = out / f"{signed.stem}-blur30.mp4"
    if not p.exists():
        _ffmpeg("-i", str(signed), "-filter_complex",
                "[0:v]crop=iw*0.3:ih*0.3:iw*0.35:ih*0.35,gblur=sigma=10[c];[0:v][c]overlay=W*0.35:H*0.35,"
                + _short_side(720), *_x264(23), str(p))
    got["blur30"] = p
    return got


def verdict(path: Path, manifest: SegmentManifest) -> dict:
    res = check_segment_video(path, manifest)
    status = "PASS" if res.intact and not res.partial_frames else (
        "PARTIAL" if res.intact else "FAIL")
    return {"verdict": status, "frames": res.checked, "not_ok": res.checked - res.counts.get("ok", 0),
            "counts": dict(res.counts)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("clips", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True, help="work directory (kept: reruns reuse it)")
    ap.add_argument("--json", type=Path, default=None)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    key = a.out / "bench.pem"
    if not key.exists():
        _cli("keygen", "--no-password", "-o", str(key))
    rows = []
    for clip in a.clips:
        for style in STYLES:
            signed = a.out / f"{clip.stem}-{style}.mp4"
            if not signed.exists():
                _cli("sign", "-k", str(key), "--creator-id", "bench.example.test", "--video-id",
                     f"bench-{clip.stem}-{style}", "--style", style, "--no-anchor", "-o", str(signed), str(clip))
            manifest = SegmentManifest.from_dict(json.loads(signed.with_suffix(".segments.json").read_text()))
            for name, path in renditions(signed, a.out).items():
                r = verdict(path, manifest) | {"clip": clip.stem, "style": style, "rendition": name,
                                               "kind": "attack" if name in ("swap20", "blur30") else "honest"}
                rows.append(r)
                print(f"{clip.stem:<32} {style:<9} {name:<7} {r['verdict']:<8} not ok {r['not_ok']:>5} / {r['frames']}",
                      flush=True)
    if a.json:
        a.json.write_text(json.dumps(rows, indent=1) + "\n")


if __name__ == "__main__":
    main()
