#!/usr/bin/env python3
"""
scripts/bench_markers.py — repeatable robustness / intrusiveness benchmark for
every per-frame verification marker framemark has.

Pipeline (per scheme):

1. Read ``--frames`` frames of the sample clip and upscale them to a
   ``--height`` master (default 720p, so the 480p/360p renditions below are
   real downscales of what a creator would upload).
2. Mark them and encode the *as-signed master*
   exactly as ``framemark sign`` does: libx264 ``-preset medium -crf 18``, or
   the ``--encoder`` / ``--preset`` being evaluated (``segment_sign.encoder_args``).
3. Derive platform-style renditions from that master (``CONDITIONS`` below):
   CRF 28/35/40 re-encodes, 480p and 360p downscales, and two YouTube-like
   bitrate-capped encodes.
4. Decode every frame of every rendition and count frames that *verify*:

   * qr / chromawave / pixelcode: the in-frame FrameSignature decodes, its
     Ed25519 signature verifies, and it is the expected frame number.
     These schemes are bound to the master's pixel geometry, so for the
     downscaled renditions they get an *oracle assist*: the frame is resized
     back to the master resolution before decoding (a real verifier would
     have to guess it). Without the assist they score 0 on every downscale.
   * dctmark / edgestrip: the FrameTag decodes at the rendition's own
     resolution (no assist), names the expected frame, *and* the frame's
     pHash matches the signed SegmentManifest entry. ``tag%`` reports tag
     decoding alone.
   * phash (no marker): SegmentStreamVerifier aligns each frame to the
     manifest by pHash alone; verified if it lands on the expected frame (or
     one with an identical signed pHash — indistinguishable content).

Also reported: visible footprint (% of frame area the marker occludes),
PSNR/SSIM of marked vs. unmarked frames *before* encoding (the marker's own
distortion), and per-frame embed and verify cost (including amortized
signing).

Usage::

    .venv/bin/python scripts/bench_markers.py                       # 300 frames, all schemes
    .venv/bin/python scripts/bench_markers.py --frames 60 --schemes dctmark,phash
    .venv/bin/python scripts/bench_markers.py --json docs/bench/markers.json --md docs/bench/markers.md
    .venv/bin/python scripts/bench_markers.py --schemes dctmark --preset veryfast   # a faster x264 preset
    .venv/bin/python scripts/bench_markers.py --schemes dctmark --encoder videotoolbox --vt-quality 65
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framemark import chromawave, dctmark, edgestrip, pixelcode  # noqa: E402
from framemark.exceptions import QRDecodeError  # noqa: E402
from framemark.frame import FrameSigner, FrameVerifier  # noqa: E402
from framemark import segment_sign  # noqa: E402
from framemark.keys import CreatorKey  # noqa: E402
from framemark.qr import decode_qr_payload, extract_qr_region, overlay_qr_on_frame  # noqa: E402
from framemark.segments import (  # noqa: E402
    SegmentManifest, SegmentStreamVerifier, compute_phash, hamming,
)

SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
CREATOR, VIDEO = "bench.example.com", "bench-video"

# name -> (ffmpeg -vf scale or None, extra encoder args)
CONDITIONS: dict[str, tuple[str | None, list[str]]] = {
    "master":  (None, []),   # the as-signed file itself (crf18)
    "crf28":   (None, ["-crf", "28"]),
    "crf35":   (None, ["-crf", "35"]),
    "crf40":   (None, ["-crf", "40"]),
    "480p":    ("854:480", ["-crf", "23"]),
    "360p":    ("640:360", ["-crf", "23"]),
    "yt720":   (None, ["-b:v", "1500k", "-maxrate", "1500k", "-bufsize", "3000k",
                       "-preset", "fast", "-g", "60", "-bf", "2"]),
    "yt360":   ("640:360", ["-b:v", "500k", "-maxrate", "500k", "-bufsize", "1000k",
                            "-preset", "fast", "-g", "60", "-bf", "2"]),
}


# ---------------------------------------------------------------------------
# Video I/O
# ---------------------------------------------------------------------------

def load_frames(n: int, height: int) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(SAMPLE))
    frames = []
    while len(frames) < n:
        ok, bgr = cap.read()
        if not ok:
            break
        h, w = bgr.shape[:2]
        tw = int(round(w * height / h / 2)) * 2
        if (tw, height) != (w, h):
            bgr = cv2.resize(bgr, (tw, height), interpolation=cv2.INTER_CUBIC)
        frames.append(bgr[:, :, ::-1].copy())
    cap.release()
    return frames


def encode(frames: list[np.ndarray], out: Path, fps: int = 30,
           codec: list[str] | None = None) -> None:
    """The as-signed master: ``codec`` (default libx264 medium CRF 18, as ``framemark sign``)."""
    h, w = frames[0].shape[:2]
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
           *(codec or segment_sign.encoder_args()), "-pix_fmt", "yuv420p", str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(np.ascontiguousarray(f).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg encode failed")


def transcode(src: Path, out: Path, scale: str | None, args: list[str]) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    if scale:
        cmd += ["-vf", f"scale={scale}:flags=bicubic"]
    base = ["-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p"]
    cmd += base + args + [str(out)]
    subprocess.run(cmd, check=True)


def read_video(path: Path) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    out = []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        out.append(bgr[:, :, ::-1].copy())
    cap.release()
    return out


# ---------------------------------------------------------------------------
# Quality metrics
# ---------------------------------------------------------------------------

def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return 99.0 if mse == 0 else 10 * math.log10(255.0 ** 2 / mse)


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Standard single-scale SSIM on luma (Gaussian 11x11, sigma 1.5)."""
    def y(x):
        x = x.astype(np.float64)
        return x[..., 0] * 0.299 + x[..., 1] * 0.587 + x[..., 2] * 0.114
    x, z = y(a), y(b)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    g = lambda m: cv2.GaussianBlur(m, (11, 11), 1.5)  # noqa: E731
    mx, mz = g(x), g(z)
    sxx, szz, sxz = g(x * x) - mx * mx, g(z * z) - mz * mz, g(x * z) - mx * mz
    s = ((2 * mx * mz + c1) * (2 * sxz + c2)) / ((mx * mx + mz * mz + c1) * (sxx + szz + c2))
    return float(s.mean())


# ---------------------------------------------------------------------------
# Schemes
# ---------------------------------------------------------------------------

@dataclass
class Scheme:
    name: str
    footprint_pct: float = 0.0
    embed_ms: float = 0.0
    sign_ms: float = 0.0
    ctx: dict = field(default_factory=dict)

    def embed(self, frames: list[np.ndarray], key: CreatorKey) -> list[np.ndarray]:
        raise NotImplementedError

    def verify_all(self, frames: list[np.ndarray], master_size: tuple[int, int]) -> dict:
        raise NotImplementedError


class _LegacyScheme(Scheme):
    """Full FrameSignature in every frame (qr / chromawave / pixelcode)."""

    def _overlay(self, img: Image.Image, sig) -> Image.Image:
        raise NotImplementedError

    def _decode(self, rgb: np.ndarray):
        raise NotImplementedError

    def embed(self, frames, key):
        signer = FrameSigner(key, CREATOR, VIDEO)
        out, t_sign, t_emb = [], 0.0, 0.0
        for i, f in enumerate(frames):
            img = Image.fromarray(f)
            t0 = time.perf_counter()
            sig = signer.sign_frame(img, i, i / 30)
            t1 = time.perf_counter()
            out.append(np.array(self._overlay(img, sig)))
            t2 = time.perf_counter()
            t_sign += t1 - t0
            t_emb += t2 - t1
        self.sign_ms = 1000 * t_sign / len(frames)
        self.embed_ms = 1000 * t_emb / len(frames)
        self.ctx["verifier"] = FrameVerifier(key.public_key)
        return out

    def verify_all(self, frames, master_size):
        verifier = self.ctx["verifier"]
        ok, t = 0, 0.0
        for i, f in enumerate(frames):
            t0 = time.perf_counter()
            if (f.shape[1], f.shape[0]) != master_size:      # oracle assist, see module doc
                f = cv2.resize(f, master_size, interpolation=cv2.INTER_CUBIC)
            sig = self._decode(f)
            good = (sig is not None and getattr(sig, "frame_number", None) == i
                    and verifier.verify_signature(sig).valid)
            t += time.perf_counter() - t0
            ok += bool(good)
        return {"verified": ok / len(frames), "verify_ms": 1000 * t / len(frames)}


class QRScheme(_LegacyScheme):
    def _overlay(self, img, sig):
        return overlay_qr_on_frame(img, sig, box_size=3)

    def _decode(self, rgb):
        try:
            return decode_qr_payload(extract_qr_region(Image.fromarray(rgb)))
        except (QRDecodeError, Exception):
            return None


class ChromawaveScheme(_LegacyScheme):
    def _overlay(self, img, sig):
        return chromawave.overlay_on_frame(img, sig)

    def _decode(self, rgb):
        return chromawave.decode_from_bgr(np.ascontiguousarray(rgb[:, :, ::-1]))


class PixelcodeScheme(_LegacyScheme):
    def _overlay(self, img, sig):
        return pixelcode.overlay_on_frame(img, sig)

    def _decode(self, rgb):
        return pixelcode.decode_from_bgr(rgb[:, :, ::-1])


class _SegmentScheme(Scheme):
    """Segment-signed manifest + optional 64-bit in-frame FrameTag."""
    marker = None   # module with embed_bits / decode_tag_rgb, or None
    segment_tag = False   # tag carries the segment index (constant per segment), not the frame

    def _tag_value(self, i: int) -> int:
        return i // 30 if self.segment_tag else i

    def embed(self, frames, key):
        vt = SegmentManifest.build(key, CREATOR, VIDEO, [0]).video_tag
        from framemark.frametag import FrameTag
        out, phashes, t_emb, t_ph = [], [], 0.0, 0.0
        for i, f in enumerate(frames):
            t0 = time.perf_counter()
            m = self.marker.embed_bits(f, FrameTag(vt, self._tag_value(i)).to_bits()) if self.marker else f
            t1 = time.perf_counter()
            phashes.append(compute_phash(m))
            t2 = time.perf_counter()
            out.append(m)
            t_emb += t1 - t0
            t_ph += t2 - t1
        t0 = time.perf_counter()
        manifest = SegmentManifest.build(key, CREATOR, VIDEO, phashes)
        t_build = time.perf_counter() - t0
        self.embed_ms = 1000 * t_emb / len(frames)
        self.sign_ms = 1000 * (t_ph + t_build) / len(frames)
        self.ctx["manifest"] = manifest
        return out

    def verify_all(self, frames, master_size):
        manifest: SegmentManifest = self.ctx["manifest"]
        t0 = time.perf_counter()
        assert manifest.verify().valid
        t_manifest = time.perf_counter() - t0
        sv = SegmentStreamVerifier(manifest)
        acc = dctmark.TagAccumulator() if self.segment_tag else None
        signed = manifest.all_phashes()
        ok = tag_ok = 0
        dists = []
        t = 0.0
        for i, f in enumerate(frames):
            t0 = time.perf_counter()
            if acc is not None:
                tag = acc.push_rgb(f)
            else:
                tag = self.marker.decode_tag_rgb(f) if self.marker else None
            r = sv.check(f, tag, segment_tag=self.segment_tag)
            t += time.perf_counter() - t0
            tag_ok += bool(tag is not None and tag.frame_number == self._tag_value(i))
            if r.frame_number is not None and r.distance is not None:
                dists.append(r.distance)
            same = r.frame_number is not None and r.frame_number < len(signed) and (
                r.frame_number == i or signed[r.frame_number] == signed[i])
            ok += bool(r.valid and same)
        res = {
            "verified": ok / len(frames),
            "verify_ms": 1000 * (t + t_manifest) / len(frames),
            "phash_mean_dist": float(np.mean(dists)) if dists else None,
        }
        if self.marker:
            res["tag"] = tag_ok / len(frames)
        return res


class DctmarkScheme(_SegmentScheme):
    marker = dctmark
    segment_tag = True


class EdgestripScheme(_SegmentScheme):
    marker = edgestrip


class PhashScheme(_SegmentScheme):
    marker = None


SCHEMES = {
    "qr": QRScheme, "chromawave": ChromawaveScheme, "pixelcode": PixelcodeScheme,
    "dctmark": DctmarkScheme, "edgestrip": EdgestripScheme, "phash": PhashScheme,
}


def footprint(name: str, w: int, h: int, marked: np.ndarray, orig: np.ndarray) -> float:
    """% of frame area the marker visibly occludes (invisible schemes: 0)."""
    if name == "chromawave":
        return 100 * math.pi * chromawave.VISIBLE_RADIUS ** 2 / (w * h)
    if name == "edgestrip":
        x0, y0, x1, y1 = edgestrip.strip_bbox(w, h)
        return 100 * (x1 - x0) * (y1 - y0) / (w * h)
    if name == "qr":
        # QR + white quiet zone: every pixel the overlay replaced outright.
        diff = np.abs(marked.astype(int) - orig.astype(int)).max(axis=2) > 24
        ys, xs = np.nonzero(diff[h // 2:, w // 2:])
        if len(ys) == 0:
            return 0.0
        return 100 * (ys.max() - ys.min() + 1) * (xs.max() - xs.min() + 1) / (w * h)
    return 0.0


def phash_collision_rate(phashes: list[int], gap: int = 60, threshold: int = 10) -> float:
    """Share of frames whose pHash is within *threshold* of some signed frame >gap frames away."""
    n, hits = len(phashes), 0
    for i in range(n):
        if any(hamming(phashes[i], phashes[j]) <= threshold
               for j in range(n) if abs(i - j) > gap):
            hits += 1
    return hits / n


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run(args) -> dict:
    frames = load_frames(args.frames, args.height)
    h, w = frames[0].shape[:2]
    print(f"{len(frames)} frames at {w}x{h}; conditions: {', '.join(CONDITIONS)}", flush=True)
    key = CreatorKey.generate()
    results: dict = {"frames": len(frames), "width": w, "height": h,
                     "master_codec": " ".join(args.codec), "schemes": {}}

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        for name in args.schemes:
            scheme = SCHEMES[name](name)
            t0 = time.perf_counter()
            marked = scheme.embed(frames, key)
            idx = list(range(0, len(frames), max(1, len(frames) // 20)))
            q_psnr = float(np.mean([psnr(marked[i], frames[i]) for i in idx]))
            q_ssim = float(np.mean([ssim(marked[i], frames[i]) for i in idx]))
            fp = footprint(name, w, h, marked[0], frames[0])
            master = tdp / f"{name}_master.mp4"
            encode(marked, master, codec=args.codec)
            row = {"footprint_pct": fp, "psnr_db": q_psnr, "ssim": q_ssim,
                   "embed_ms": scheme.embed_ms, "sign_ms": scheme.sign_ms, "conditions": {}}
            for cond, (scale, extra) in CONDITIONS.items():
                if cond == "master":
                    path = master
                else:
                    path = tdp / f"{name}_{cond}.mp4"
                    transcode(master, path, scale, extra)
                decoded = read_video(path)[: len(frames)]
                r = scheme.verify_all(decoded, (w, h))
                r["bytes"] = path.stat().st_size
                row["conditions"][cond] = r
                extra_s = f" tag={r['tag']:.0%}" if "tag" in r else ""
                print(f"  {name:10s} {cond:7s} verified={r['verified']:6.1%}{extra_s}"
                      f"  verify={r['verify_ms']:.1f}ms", flush=True)
            if name == "phash":
                m = scheme.ctx["manifest"]
                row["phash_collision_rate"] = phash_collision_rate(m.all_phashes(), threshold=m.threshold)
                row["phash_bits"], row["phash_threshold"] = m.hash_bits, m.threshold
            print(f"{name}: footprint={fp:.2f}% psnr={q_psnr:.1f}dB ssim={q_ssim:.4f} "
                  f"embed={scheme.embed_ms:.1f}ms sign={scheme.sign_ms:.2f}ms "
                  f"({time.perf_counter() - t0:.0f}s)", flush=True)
            results["schemes"][name] = row
    return results


def to_markdown(res: dict) -> str:
    conds = list(CONDITIONS)
    lines = [
        f"Benchmark: {res['frames']} frames of the Apollo 11 sample, master {res['width']}x{res['height']}"
        f" ({res.get('master_codec') or 'libx264 -preset medium -crf 18'}).",
        "",
        "| scheme | footprint | PSNR | SSIM | sign ms/f | embed ms/f | verify ms/f | "
        + " | ".join(conds) + " |",
        "|---|---|---|---|---|---|---|" + "---|" * len(conds),
    ]
    for name, r in res["schemes"].items():
        cells = []
        for c in conds:
            cr = r["conditions"][c]
            s = f"{cr['verified']:.0%}"
            if "tag" in cr and abs(cr["tag"] - cr["verified"]) >= 0.005:
                s += f" (tag {cr['tag']:.0%})"
            cells.append(s)
        vms = np.mean([cr["verify_ms"] for cr in r["conditions"].values()])
        lines.append(
            f"| {name} | {r['footprint_pct']:.2f}% | {r['psnr_db']:.1f} dB | {r['ssim']:.4f} | "
            f"{r['sign_ms']:.2f} | {r['embed_ms']:.1f} | {vms:.1f} | " + " | ".join(cells) + " |"
        )
    ph = res["schemes"].get("phash", {}).get("phash_collision_rate")
    if ph is not None:
        r = res["schemes"]["phash"]
        lines += ["", f"pHash same-video collision rate (frames whose {r.get('phash_bits', 64)}-bit pHash "
                      f"is within {r.get('phash_threshold', 10)} bits of a signed frame >2 s away): {ph:.1%}"]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--schemes", default=",".join(SCHEMES),
                    type=lambda s: [x.strip() for x in s.split(",") if x.strip()])
    ap.add_argument("--encoder", default="libx264", choices=segment_sign.ENCODERS,
                    help="encoder for the as-signed master (default: framemark sign's)")
    ap.add_argument("--preset", default="medium", help="x264 preset for the master")
    ap.add_argument("--vt-quality", type=int, default=None,
                    help="VideoToolbox -q:v for the master (default: segment_sign's)")
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--md", type=Path, default=None)
    args = ap.parse_args()
    if args.encoder == "libx264":
        segment_sign.X264_PRESETS += tuple(p for p in (args.preset,) if p not in segment_sign.X264_PRESETS)
    args.codec = segment_sign.encoder_args(args.encoder, args.preset)
    if args.vt_quality is not None and args.encoder == "videotoolbox":
        args.codec[-1] = str(args.vt_quality)
    for s in args.schemes:
        if s not in SCHEMES:
            ap.error(f"unknown scheme {s!r}; choose from {', '.join(SCHEMES)}")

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
