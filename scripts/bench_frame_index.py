"""Does the frame index find vertical crops from their pixels? (roadmap #24, P7 phase 2)

For each clip (300 frames at 1280x720, signed with crop hashes), re-cut to 9:16 at a few offsets
from centre and trims, re-encoded at CRF 26:

* bucket survival: share of frames whose centre-window bucket equals the signed window's, and
  the nearest indexed frame's (every ``frame_index.FRAME_STEP``-th);
* lookup: how many of the ``QUERY_FRAMES`` query frames hit the right manifest in order
  (``frame_index.rank`` needs ``MIN_MATCHES``).

    python scripts/bench_frame_index.py [--source clip.mp4 ...] [--markdown out.md]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from framemark import frame_index as fi  # noqa: E402
from framemark import segments as sg  # noqa: E402
from framemark.keys import CreatorKey  # noqa: E402
from framemark.manifest_lookup import fetch_frame_rows, sample_pixels  # noqa: E402
from framemark.registry import seal_hash  # noqa: E402
from tests.test_tile_hashes import _encode, _read  # noqa: E402

OFFSETS = (0.0, 0.003, 0.005, 0.01)
TRIMS = (0, 37, 150)


def crop916(frames, off):
    h, w = frames[0].shape[:2]
    cw = int(h * 9 / 16) // 2 * 2
    x = int(round((w - cw) / 2 + off * w)) // 2 * 2
    return [np.ascontiguousarray(f[:, x:x + cw]) for f in frames]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", action="append")
    ap.add_argument("--markdown")
    args = ap.parse_args()
    sources = args.source or ["samples/apollo11_one_small_step.mp4"]
    lines = ["| Clip | Offset | Bucket = signed | Bucket = nearest indexed | Query hits (trim 0 / 37 / 150) |",
             "|---|---|---|---|---|"]
    for src in sources:
        d = Path(tempfile.mkdtemp())
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-frames:v", "300", "-vf", "scale=1280:720",
                        "-an", "-c:v", "libx264", "-crf", "18", str(d / "s.mp4")], check=True)
        frames = _read(d / "s.mp4")
        m = sg.SegmentManifest.build(
            CreatorKey.generate(), "bench.example", "v", [sg.compute_phash(f) for f in frames],
            tile_hashes=[sg.compute_tile_hashes(f) for f in frames],
            crop_hashes=[sg.compute_crop_hashes(f) for f in frames], source_size=(1280, 720))
        signed = m.all_crop_phashes()
        rows = fi.index_rows(m)

        def registry(url):
            q = parse_qs(urlparse(url).query)
            b = set(q["prefix"])
            out = [{"prefix": p, "seal_hash": seal_hash(m).hex(), "video_tag": m.video_tag, "frame": f}
                   for k, p, f in rows if k == q["kind"][0] and p in b]
            return 200, json.dumps({"format": fi.FORMAT, "rows": out}).encode()

        for off in OFFSETS:
            _encode(crop916(frames, off), d / "c.mp4", 26)
            same = near = 0
            got = _read(d / "c.mp4")
            for i, f in enumerate(got):
                q = fi.crop_window_hash(sg.crop_strip(f))
                j = min(len(signed) - 1, round(i / fi.FRAME_STEP) * fi.FRAME_STEP)
                same += fi.prefix(q) == fi.prefix(signed[i])
                near += fi.prefix(q) == fi.prefix(signed[j])
            hits = []
            for trim in TRIMS:
                _encode(crop916(frames[trim:], off), d / "t.mp4", 26)
                _, strips = sample_pixels(d / "t.mp4")
                q = fi.crop_query(strips)
                c = fi.rank(q, fetch_frame_rows("https://bench", q, http_get=registry))
                hits.append(str(c[0].hits if c else 0))
            n = len(got)
            lines.append(f"| {Path(src).stem} | {off:.1%} | {same / n:.0%} | {near / n:.0%} | {' / '.join(hits)} |")
            print(lines[-1], flush=True)
    if args.markdown:
        Path(args.markdown).write_text("\n".join(["# Frame index: finding crops by their pixels", "",
                                                  "`scripts/bench_frame_index.py`. A lookup needs "
                                                  f"{fi.MIN_MATCHES} of {fi.QUERY_FRAMES} query frames.", "",
                                                  *lines, ""]))


if __name__ == "__main__":
    main()
