"""How far the crop window's interior tiles drift on honest 9:16 crops vs. face-sized swaps.

Behind ``segments.CROP_INTERIOR_WORST`` / ``CROP_INTERIOR_REST`` (docs/bench/crops.md, "Verifier
rule"). Signs the crop window of 150 frames of a 720p clip, re-cuts them to a centered 9:16 crop
(honest, or with a swapped rectangle in the middle), re-encodes, finds the window at its best
pixel offset on the received frame's crop strip (as the verifier does), and reports the worst
and second-worst interior tile distance per frame.

    python scripts/bench_crop_interior.py [--source samples/apollo11_one_small_step.mp4]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from framemark import segments as sg  # noqa: E402
from tests.test_tile_hashes import _encode, _read  # noqa: E402


def crop916(f: np.ndarray) -> np.ndarray:
    h, w = f.shape[:2]
    cw = int(h * 9 / 16) // 2 * 2
    x = (w - cw) // 2 // 2 * 2
    return np.ascontiguousarray(f[:, x:x + cw])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="samples/apollo11_one_small_step.mp4")
    ap.add_argument("--frames", type=int, default=150)
    args = ap.parse_args()
    d = Path(tempfile.mkdtemp())
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "5", "-i", args.source, "-frames:v",
                    str(args.frames), "-vf", "scale=1280:720", "-an", "-c:v", "libx264", "-crf", "18",
                    str(d / "s.mp4")], check=True)
    frames = _read(d / "s.mp4")
    signed = [sg.compute_crop_hashes(f) for f in frames]
    inner = sg.interior_tiles(sg.TILE_GRID)
    rng = np.random.default_rng(3)

    def swap(f: np.ndarray, k: int, fw: float, fh: float) -> np.ndarray:
        """A rectangle fw x fh of the crop, near the middle, from a frame 2.5 s away."""
        f = f.copy()
        h, w = f.shape[:2]
        o = frames[(k + len(frames) // 2) % len(frames)]
        sw, sh = int(w * fw), int(h * fh)
        y, x = int(h * rng.uniform(0.3, 0.6)), int((w - sw) / 2 + rng.uniform(-0.1, 0.1) * w)
        f[y:y + sh, x:x + sw] = o[y:y + sh, 400:400 + sw]
        return f

    print("| Copy | CRF | pHash passes | worst interior tile p95 / max | 2nd worst p95 / max "
          f"| frames passing (worst <= {sg.CROP_INTERIOR_WORST}, rest <= {sg.CROP_INTERIOR_REST}, pHash) |")
    print("|---|---|---|---|---|---|")
    for name, crf, edit in [("honest", 26, None), ("honest", 32, None), ("swap 30% x 20%", 26, (0.30, 0.20)),
                            ("swap 20% x 15%", 26, (0.20, 0.15)), ("swap 15% x 10%", 26, (0.15, 0.10))]:
        src = [swap(c, k, *edit) if edit else c for k, c in enumerate(map(crop916, frames))]
        _encode(src, d / "c.mp4", crf)
        worst, ok_ph, passing = [], 0, 0
        for i, f in enumerate(_read(d / "c.mp4")):
            strip = sg.crop_strip(f)
            iw = sg.crop_window_width(sg.CROP_WORK_HEIGHT)
            x = min(range(strip.shape[1] - iw + 1), key=lambda x: sg.hamming(
                sg.compute_phash(np.ascontiguousarray(strip[:, x:x + iw])), signed[i][0]))
            win = np.ascontiguousarray(strip[:, x:x + iw])
            ph = sg.hamming(sg.compute_phash(win), signed[i][0]) <= sg.PHASH_THRESHOLD
            tl = sg.compute_tile_hashes(win)
            ds = sorted((sg.hamming(tl[k], signed[i][1][k]) for k in inner), reverse=True)
            worst.append(ds[:2])
            ok_ph += ph
            passing += ph and ds[0] <= sg.CROP_INTERIOR_WORST and ds[1] <= sg.CROP_INTERIOR_REST
        w = np.array(worst)
        n = len(w)
        print(f"| {name} | {crf} | {ok_ph / n:.0%} | {np.percentile(w[:, 0], 95):.0f} / {w[:, 0].max()} "
              f"| {np.percentile(w[:, 1], 95):.0f} / {w[:, 1].max()} | {passing / n:.0%} |")


if __name__ == "__main__":
    main()
