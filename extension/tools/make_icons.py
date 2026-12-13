"""Writes extension/icons/icon-{16,32,48,128}.png: the toolbar and Chrome Web Store icons.

Drawn here in plain Python (no image library, so the core's dependency list stays as it is):
a video frame with a check mark, in the web app's accent blue. tests/test_extension_package.py
checks the files match this script, so change the drawing here and re-run it:

    python extension/tools/make_icons.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

EXT = Path(__file__).resolve().parent.parent
SIZES = (16, 32, 48, 128)
ACCENT = (0x3B, 0x4F, 0xD8)  # --accent on the registry's web pages
WHITE = (0xFF, 0xFF, 0xFF)
SS = 4  # samples per pixel per axis


def _rounded_box(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float) -> float:
    """Signed distance to a rounded rectangle (negative inside)."""
    cx, cy, hx, hy = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2 - r, (y1 - y0) / 2 - r
    dx, dy = abs(x - cx) - hx, abs(y - cy) - hy
    return math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0) - r


def _segment(x: float, y: float, ax: float, ay: float, bx: float, by: float) -> float:
    px, py, vx, vy = x - ax, y - ay, bx - ax, by - ay
    t = max(0.0, min(1.0, (px * vx + py * vy) / (vx * vx + vy * vy)))
    return math.hypot(px - t * vx, py - t * vy)


def _sample(x: float, y: float) -> tuple[float, bool]:
    """(background coverage, white?) at unit coordinates."""
    if _rounded_box(x, y, 0.02, 0.02, 0.98, 0.98, 0.22) > 0:
        return 0.0, False
    frame = abs(_rounded_box(x, y, 0.17, 0.24, 0.83, 0.76, 0.08)) < 0.045
    check = min(_segment(x, y, 0.34, 0.50, 0.46, 0.61), _segment(x, y, 0.46, 0.61, 0.67, 0.39)) < 0.055
    return 1.0, frame or check


def pixels(size: int) -> list[list[tuple[int, int, int, int]]]:
    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            cover = white = 0
            for sy in range(SS):
                for sx in range(SS):
                    c, w = _sample((px + (sx + 0.5) / SS) / size, (py + (sy + 0.5) / SS) / size)
                    cover += c
                    white += w
            n = SS * SS
            if cover == 0:
                row.append((0, 0, 0, 0))
                continue
            f = white / cover
            rgb = tuple(round(a * (1 - f) + b * f) for a, b in zip(ACCENT, WHITE))
            row.append((*rgb, round(255 * cover / n)))
        rows.append(row)
    return rows


def png(size: int) -> bytes:
    raw = b"".join(b"\0" + bytes(c for px in row for c in px) for row in pixels(size))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main() -> None:
    (EXT / "icons").mkdir(exist_ok=True)
    for size in SIZES:
        (EXT / "icons" / f"icon-{size}.png").write_bytes(png(size))
        print(f"wrote extension/icons/icon-{size}.png")


if __name__ == "__main__":
    main()
