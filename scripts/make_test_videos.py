#!/usr/bin/env python3
"""
Generate three test videos for the framemark monitor demo.

Outputs (all on ~/Desktop):
  test_vid_signed.mp4      — fully valid  (chromawave encoding)
  test_vid_bad_seal.mp4    — seal frame 0 has a corrupted signature
  test_vid_bad_frames.mp4  — frames 30-44 strip painted white (unreadable)
                             frames 80-94 strip replaced from frame 150 (broken chain)
"""

import dataclasses
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

FRAMEMARK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRAMEMARK))
VENV_PYTHON = FRAMEMARK / ".venv/bin/python"
FRAMEMARK_CMD = FRAMEMARK / ".venv/bin/framemark"

DESKTOP = Path.home() / "Desktop"
SOURCE  = DESKTOP / "test_vid.mov"

KEY_PRIV = DESKTOP / "test_creator.pem"
KEY_PUB  = DESKTOP / "test_creator.pub.pem"

SIGNED      = DESKTOP / "test_vid_signed.mp4"
BAD_SEAL    = DESKTOP / "test_vid_bad_seal.mp4"
BAD_FRAMES  = DESKTOP / "test_vid_bad_frames.mp4"

# Frames to corrupt for bad_frames video
UNREADABLE_RANGE = range(30, 45)   # paint QR white → amber in monitor
BAD_CHAIN_RANGE  = range(80, 95)   # replace QR from distant frame → red in monitor
DONOR_FRAME      = 150             # frame whose QR is transplanted into bad_chain range


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run(*cmd: str) -> None:
    print("$", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True)


def video_writer(path: Path, cap: cv2.VideoCapture) -> cv2.VideoWriter:
    fps    = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    return cv2.VideoWriter(str(path), fourcc, fps, (width, height))


def chromawave_seal_box(width: int, height: int) -> tuple[int, int, int, int]:
    """Return (x0, y0, x1, y1) for the chromawave seal in the frame's corner."""
    from framemark.chromawave import seal_bbox
    return seal_bbox(width, height)


# ---------------------------------------------------------------------------
# Step 1 — generate key + sign
# ---------------------------------------------------------------------------

def step_sign() -> None:
    print("\n=== Step 1: keygen + sign ===")
    if not KEY_PRIV.exists():
        run(FRAMEMARK_CMD, "keygen", "--no-password", "--output", KEY_PRIV)
    else:
        print(f"  Key already exists: {KEY_PRIV}")

    run(
        FRAMEMARK_CMD, "sign", SOURCE,
        "--key", KEY_PRIV,
        "--creator-id", "test_creator",
        "--video-id", "test_vid_001",
        "--output", SIGNED,
        "--style", "chromawave",
    )
    print(f"  → {SIGNED}")


# ---------------------------------------------------------------------------
# Step 2 — bad seal: corrupt the VideoSeal signature on frame 0
# ---------------------------------------------------------------------------

def step_bad_seal() -> None:
    print("\n=== Step 2: bad seal ===")
    from framemark.exceptions import QRDecodeError
    from framemark.frame import VideoSeal
    from framemark.qr import decode_qr_payload, make_seal_frame

    cap = cv2.VideoCapture(str(SIGNED))
    writer = video_writer(BAD_SEAL, cap)

    frame_idx = 0
    while True:
        ret, bgr = cap.read()
        if not ret:
            break

        if frame_idx == 0:
            pil = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            try:
                payload = decode_qr_payload(pil)
            except QRDecodeError as exc:
                print(f"  WARNING: could not decode seal QR: {exc}")
                writer.write(bgr)
                frame_idx += 1
                continue

            if not isinstance(payload, VideoSeal):
                print("  WARNING: frame 0 is not a VideoSeal — skipping corruption")
                writer.write(bgr)
                frame_idx += 1
                continue

            # Flip the first 8 bytes of the signature to invalidate it.
            bad_sig = bytearray(payload.signature)
            for i in range(8):
                bad_sig[i] ^= 0xFF
            bad_seal = dataclasses.replace(payload, signature=bytes(bad_sig))

            # Re-render the seal frame with the corrupted seal.
            w, h = pil.size
            new_frame = make_seal_frame(bad_seal, w, h)
            bgr = cv2.cvtColor(np.array(new_frame.convert("RGB")), cv2.COLOR_RGB2BGR)
            print(f"  ✓ frame 0 seal signature corrupted")

        writer.write(bgr)
        frame_idx += 1

    cap.release()
    writer.release()
    _remux(BAD_SEAL)
    print(f"  → {BAD_SEAL}")


# ---------------------------------------------------------------------------
# Step 3 — bad frames: unreadable + broken-chain frames in the middle
# ---------------------------------------------------------------------------

def step_bad_frames() -> None:
    print("\n=== Step 3: bad frames ===")

    cap = cv2.VideoCapture(str(SIGNED))
    width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    writer = video_writer(BAD_FRAMES, cap)

    sx0, sy0, sx1, sy1 = chromawave_seal_box(width, height)

    # --- First pass: collect the donor chromawave seal ---
    print(f"  Collecting donor seal from frame {DONOR_FRAME}…")
    donor_bgr = None
    cap.set(cv2.CAP_PROP_POS_FRAMES, DONOR_FRAME)
    ret, bgr = cap.read()
    if ret:
        donor_bgr = bgr[sy0:sy1, sx0:sx1].copy()
    else:
        print(f"  WARNING: could not read donor frame {DONOR_FRAME}")

    # --- Second pass: write modified video ---
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    frame_idx = 0
    while True:
        ret, bgr = cap.read()
        if not ret:
            break

        if frame_idx in UNREADABLE_RANGE:
            # Paint chromawave seal white → CRC fails → unreadable
            bgr[sy0:sy1, sx0:sx1] = 255
        elif frame_idx in BAD_CHAIN_RANGE and donor_bgr is not None:
            # Transplant seal from distant frame → wrong chain hash → invalid
            bgr[sy0:sy1, sx0:sx1] = donor_bgr

        writer.write(bgr)
        frame_idx += 1

    cap.release()
    writer.release()
    _remux(BAD_FRAMES)
    print(f"  Painted frames {list(UNREADABLE_RANGE)[:3]}…{list(UNREADABLE_RANGE)[-1]} strip white (unreadable)")
    print(f"  Transplanted donor strip into frames {list(BAD_CHAIN_RANGE)[:3]}…{list(BAD_CHAIN_RANGE)[-1]} (broken chain)")
    print(f"  → {BAD_FRAMES}")


# ---------------------------------------------------------------------------
# Remux to fix timestamps (mp4v codec doesn't write correct pts)
# ---------------------------------------------------------------------------

def _remux(path: Path) -> None:
    tmp = path.with_suffix(".tmp.mp4")
    path.rename(tmp)
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(tmp), "-c", "copy", str(path)],
        capture_output=True, check=True,
    )
    tmp.unlink()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if not SOURCE.exists():
        print(f"ERROR: source video not found: {SOURCE}", file=sys.stderr)
        sys.exit(1)

    step_sign()
    step_bad_seal()
    step_bad_frames()

    print("\n=== Done ===")
    print(f"  {SIGNED}")
    print(f"  {BAD_SEAL}    ← seal signature invalid (detected at end of video)")
    print(f"  {BAD_FRAMES}  ← frames 30-44 unreadable, frames 80-94 broken chain")
    print(f"\nRun with:")
    print(f"  framemark-monitor --video ~/Desktop/test_vid_signed.mp4    --key {KEY_PUB}")
    print(f"  framemark-monitor --video ~/Desktop/test_vid_bad_seal.mp4  --key {KEY_PUB}")
    print(f"  framemark-monitor --video ~/Desktop/test_vid_bad_frames.mp4 --key {KEY_PUB}")
