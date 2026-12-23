#!/usr/bin/env python3
"""
Generate four "invalid" variants of a signed local-testing video, to
demonstrate framemark actually catching tampering:

  <name>.invalid_missing_start.mp4   — frames dropped from the start
  <name>.invalid_missing_middle.mp4  — frames dropped from the middle
  <name>.invalid_missing_end.mp4     — frames dropped from the end
  <name>.invalid_wrong_key.mp4       — resigned with an unrelated key (every signature invalid)

The baseline is signed with --style dctmark, so the trimmed copies are checked
against the baseline's segment manifest (<name>.signed.segments.json).

Invoked via scripts/make_invalid_test_videos.sh, which signs the sample
first if needed and resolves the source/signed video paths.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
KEYS = ROOT / "local_testing" / "keys"


def run(*cmd: str | Path) -> None:
    print("$", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True)


def video_writer(path: Path, cap: cv2.VideoCapture) -> cv2.VideoWriter:
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    return cv2.VideoWriter(str(path), fourcc, fps, (width, height))


def remux(path: Path) -> None:
    """cv2's mp4v writer doesn't set correct timestamps — fix with an ffmpeg remux."""
    tmp = path.with_suffix(".tmp.mp4")
    path.rename(tmp)
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(tmp), "-c", "copy", str(path)],
        capture_output=True, check=True,
    )
    tmp.unlink()


def count_frames(path: Path) -> int:
    cap = cv2.VideoCapture(str(path))
    n = 0
    while cap.read()[0]:
        n += 1
    cap.release()
    return n


def drop_frames(source: Path, dest: Path, drop: set[int]) -> None:
    cap = cv2.VideoCapture(str(source))
    writer = video_writer(dest, cap)
    idx = 0
    kept = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx not in drop:
            writer.write(frame)
            kept += 1
        idx += 1
    cap.release()
    writer.release()
    remux(dest)
    print(f"  kept {kept}/{idx} frames -> {dest.name}")


def make_wrong_key(source_video: Path, dest: Path, manifest: Path, creator_id: str, video_id: str) -> None:
    """Sign *source_video* fresh with an unrelated key, claiming the same identity."""
    rogue_key = KEYS / "rogue.pem"
    if not rogue_key.exists():
        run("framemark", "keygen", "--no-password", "--output", rogue_key)

    run(
        "framemark", "sign", source_video,
        "--key", rogue_key,
        "--creator-id", creator_id,
        "--video-id", video_id,
        "--output", dest,
        "--manifest", manifest,
        "--style", "dctmark",
    )


def verify(video: Path, pubkey: Path, segments: Path | None = None) -> bool:
    cmd = ["framemark", "verify", str(video), "--key", str(pubkey)]
    if segments is not None:
        cmd += ["--segments", str(segments)]
    result = subprocess.run(cmd)
    return result.returncode == 0


def main() -> None:
    if len(sys.argv) != 4:
        print("usage: make_invalid_test_videos.py <source_video> <signed_video> <name>", file=sys.stderr)
        sys.exit(2)

    # Interleave correctly with the subprocess output below even when stdout
    # isn't a tty (piped, redirected to a log file, etc).
    sys.stdout.reconfigure(line_buffering=True)

    source_video = Path(sys.argv[1])
    signed = Path(sys.argv[2])
    name = sys.argv[3]
    output_dir = signed.parent
    pubkey = KEYS / "key.pub.pem"

    total = count_frames(signed)
    start_n = max(3, total // 40)
    middle_n = max(3, total // 30)
    middle_start = max(0, total // 2 - middle_n // 2)
    end_n = max(3, total // 40)

    variants: dict[str, Path] = {
        "missing_start":  output_dir / f"{name}.invalid_missing_start.mp4",
        "missing_middle": output_dir / f"{name}.invalid_missing_middle.mp4",
        "missing_end":    output_dir / f"{name}.invalid_missing_end.mp4",
        "wrong_key":      output_dir / f"{name}.invalid_wrong_key.mp4",
    }

    print(f"\n=== Generating invalid test videos ({total} frames in the signed baseline) ===")

    print(f"\n-- missing frames: start (dropping first {start_n}, including the seal) --")
    drop_frames(signed, variants["missing_start"], set(range(start_n)))

    print(f"\n-- missing frames: middle (dropping {middle_n} around frame {middle_start}) --")
    drop_frames(signed, variants["missing_middle"], set(range(middle_start, middle_start + middle_n)))

    print(f"\n-- missing frames: end (dropping last {end_n}) --")
    drop_frames(signed, variants["missing_end"], set(range(total - end_n, total)))

    print("\n-- wrong signing key (resigned with an unrelated key pair) --")
    wrong_key_manifest = output_dir / f"{name}.invalid_wrong_key.manifest.json"
    make_wrong_key(source_video, variants["wrong_key"], wrong_key_manifest, "local-test", name)

    print("\n=== Verifying against the legitimate public key (all should FAIL) ===")
    all_expected = True
    print(f"\n[signed (valid baseline)] {signed.name}")
    if not verify(signed, pubkey):
        all_expected = False
        print("  ** UNEXPECTED: baseline signed video failed verification **")

    # Segment styles (dctmark, the default here) keep signatures in a manifest
    # that rewriting the file strips. Check the trimmed copies against the
    # baseline's manifest, as a verifier fetching it from the creator would.
    baseline_segments = signed.with_suffix(".segments.json")
    for kind, path in variants.items():
        print(f"\n[{kind}] {path.name}")
        segs = baseline_segments if kind != "wrong_key" and baseline_segments.exists() else None
        passed = verify(path, pubkey, segs)
        if passed:
            all_expected = False
            print(f"  ** UNEXPECTED: {path.name} verified as valid **")

    print(f"\nAll videos written to: {output_dir}")
    if not all_expected:
        print("WARNING: one or more videos did not fail verification as expected.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
