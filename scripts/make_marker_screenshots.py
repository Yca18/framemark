#!/usr/bin/env python3
"""Render example screenshots of every signing style for the docs.

Signs a source video once per style (qr, chromawave, pixelcode, dctmark,
edgestrip, phash) with a throwaway key, verifies each one, then writes for
every style:

  <style>.jpg         the signed frame exactly as a normal video player shows it
  <style>-detail.*    styles that cover one area (.png): that area zoomed 4x;
                      whole-picture styles (.jpg): |signed - original| amplified 20x.
                      The difference includes ordinary re-encode noise; 'phash'
                      adds no marker, so its difference image is the baseline.
  <style>-player.jpg  the framemark player's view (markers painted over, status
                      bar underneath), using the real `framemark verify` result

plus overview.jpg, a labeled grid of all six signed frames.

Usage:
  python scripts/make_marker_screenshots.py                       # sample video, frame 300
  python scripts/make_marker_screenshots.py --frame 120 --out docs/screenshots/markers
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

from framemark import chromawave, edgestrip, hud

ROOT = Path(__file__).resolve().parent.parent
STYLES = ("qr", "chromawave", "pixelcode", "dctmark", "edgestrip", "phash")
ONE_AREA = {"qr", "chromawave", "edgestrip"}  # the marker covers one area of the frame
IN_PICTURE = {"qr": "corner code", "chromawave": "corner seal", "pixelcode": "fine grain",
              "dctmark": "texture", "edgestrip": "edge strip", "phash": "no mark"}
QR_CROP = 140  # px from the bottom-right corner; covers the default QR overlay
CREATOR = "demo.example"
JPG = [cv2.IMWRITE_JPEG_QUALITY, 90]


def run(cmd: list[str], check: bool = True) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{res.stdout}\n{res.stderr}")
    return res.stdout


def read_frame(path: Path, index: int) -> np.ndarray:
    cap = cv2.VideoCapture(str(path))
    cap.set(cv2.CAP_PROP_POS_FRAMES, index)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        sys.exit(f"could not read frame {index} of {path}")
    return frame


def marker_box(style: str, w: int, h: int) -> tuple[int, int, int, int] | None:
    if style == "qr":
        return (w - QR_CROP, h - QR_CROP, w, h)
    if style == "chromawave":
        x0, y0, _, _ = chromawave.seal_bbox(w, h)
        d = chromawave.SEAL_DIAMETER
        return (x0, y0, x0 + d, y0 + d)
    if style == "edgestrip":
        x0, y0, x1, y1 = edgestrip.strip_bbox(w, h)
        # Strip is very thin; take a short, readable slice of it with context.
        cy = (y0 + y1) // 2
        return (x0, max(0, cy - 30), min(x1, x0 + 240), min(h, cy + 30))
    return None


def detail_image(style: str, signed: np.ndarray, original: np.ndarray) -> np.ndarray:
    h, w = signed.shape[:2]
    box = marker_box(style, w, h)
    if box is not None:
        x0, y0, x1, y1 = box
        crop = signed[y0:y1, x0:x1]
        return cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
    diff = cv2.absdiff(signed, original).astype(np.float32) * 20
    return np.clip(diff, 0, 255).astype(np.uint8)


def label(img: np.ndarray, text: str) -> np.ndarray:
    bar = np.full((28, img.shape[1], 3), 24, np.uint8)
    cv2.putText(bar, text, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (235, 235, 235), 1, cv2.LINE_AA)
    return np.vstack([bar, img])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", type=Path, default=ROOT / "samples" / "apollo11_one_small_step.mp4")
    ap.add_argument("--frame", type=int, default=300)
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshots" / "markers")
    ap.add_argument("--keep", type=Path, default=None,
                    help="Also keep the signed videos and key in this folder.")
    args = ap.parse_args()

    if shutil.which("framemark") is None:
        sys.exit("framemark CLI not on PATH; install with `pip install -e .`")
    args.out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="framemark-shots-"))
    key, pub = work / "key.pem", work / "key.pub.pem"
    run(["framemark", "keygen", "--no-password", "--output", str(key)])

    original = read_frame(args.video, args.frame)
    tiles = []
    for style in STYLES:
        signed_path = work / f"{args.video.stem}.{style}.mp4"
        print(f"[{style}] signing ...")
        run(["framemark", "sign", str(args.video), "--key", str(key), "--creator-id", CREATOR,
             "--video-id", args.video.stem, "--style", style, "--output", str(signed_path),
             "--manifest", str(work / f"{args.video.stem}.{style}.manifest.json")])
        # Don't abort on a failed verify: the screenshot should show the real result.
        report = run(["framemark", "verify", str(signed_path), "--key", str(pub)], check=False)
        verified = "PASS" in report and "FAIL" not in report
        print(f"[{style}] verify: {'PASS' if verified else 'FAIL'}")
        if not verified:
            print(report.strip())

        signed = read_frame(signed_path, args.frame)
        cv2.imwrite(str(args.out / f"{style}.jpg"), signed, JPG)
        detail_ext = "png" if style in ONE_AREA else "jpg"
        cv2.imwrite(str(args.out / f"{style}-detail.{detail_ext}"),
                    detail_image(style, signed, original), JPG if detail_ext == "jpg" else [])

        kind = style if style in ("chromawave", "edgestrip") else None
        status = hud.Status("verified" if verified else "invalid", CREATOR,
                            f"style {style}  |  framemark verify: {'PASS' if verified else 'FAIL'}")
        cv2.imwrite(str(args.out / f"{style}-player.jpg"),
                    hud.compose(hud.hide_markers(signed, kind), status), JPG)

        tiles.append(label(signed, f"{style}  ({IN_PICTURE[style]})"))

    rows = [np.hstack(tiles[i:i + 3]) for i in range(0, len(tiles), 3)]
    overview = np.vstack(rows)
    scale = min(1.0, 1800 / overview.shape[1])
    overview = cv2.resize(overview, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(args.out / "overview.jpg"), overview, JPG)

    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=True)
        for f in work.iterdir():
            shutil.copy2(f, args.keep / f.name)
    shutil.rmtree(work)
    print(f"Wrote screenshots to {args.out}")


if __name__ == "__main__":
    main()
