#!/usr/bin/env python3
"""Forensic probe: what traces of *earlier* signers does a video still carry?

Used by ``scripts/experiment_crop_resign.sh`` (docs/threat-model-adoption.md, question 1).
For every frame of VIDEO it reports

* the edgestrip tag (if one decodes) and which manifest's ``video_tag`` it belongs to,
* the dctmark segment tag (8-frame soft accumulation, as ``framemark verify`` does) and
  which manifest it belongs to,
* a per-frame payload (qr/chromawave/pixelcode, with ``--qr``) and its ``creator_id``,
* for each ``--manifest`` given: the share of frames whose 256-bit pHash is within the
  manifest's threshold of *some* signed frame (the "derived from a known-signed video" test)
  and the median nearest distance.

Analysis only; it does not change any verification behaviour.

    python scripts/probe_provenance.py VIDEO --manifest A.segments.json --manifest B.segments.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from framemark import dctmark, edgestrip  # noqa: E402
from framemark.segments import SegmentManifest, compute_phash  # noqa: E402


def _payload_creator(bgr: np.ndarray) -> str | None:
    """creator_id of a per-frame payload (QR, chromawave or pixelcode) in the frame, else None."""
    from PIL import Image

    from framemark.sdk import _decode_payload
    try:
        payload = _decode_payload(Image.fromarray(np.ascontiguousarray(bgr[:, :, ::-1])))
    except Exception:
        return None
    return None if payload is None else getattr(payload, "creator_id", "?")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video")
    ap.add_argument("--manifest", "-m", action="append", default=[],
                    help="label=path or path of a SegmentManifest (repeatable)")
    ap.add_argument("--qr", action="store_true", help="also decode per-frame payloads (qr/chromawave/pixelcode; slow)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    manifests: dict[str, SegmentManifest] = {}
    for spec in args.manifest:
        label, _, path = spec.rpartition("=")
        manifests[label or Path(path).name] = SegmentManifest.load(path)
    by_vtag = {m.video_tag: label for label, m in manifests.items()}
    tables = {label: (m, np.array([np.frombuffer(p.to_bytes(m.hash_bits // 8, "big"), dtype=np.uint8)
                                   for p in m.all_phashes()]))
              for label, m in manifests.items()}

    acc = dctmark.TagAccumulator()
    counts = {"frames": 0, "edgestrip": {}, "dctmark": {}, "payload": {}}
    nearest = {label: [] for label in manifests}
    cap = cv2.VideoCapture(args.video)
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        counts["frames"] += 1
        rgb = np.ascontiguousarray(bgr[:, :, ::-1])
        for name, tag in (("edgestrip", edgestrip.decode_tag_rgb(rgb)), ("dctmark", acc.push_rgb(rgb))):
            key = "none" if tag is None else by_vtag.get(tag.video_tag, f"other:{tag.video_tag:04x}")
            counts[name][key] = counts[name].get(key, 0) + 1
        if args.qr:
            who = _payload_creator(bgr) or "none"
            counts["payload"][who] = counts["payload"].get(who, 0) + 1
        for label, (m, table) in tables.items():
            q = np.frombuffer(compute_phash(rgb, m.hash_bits).to_bytes(m.hash_bits // 8, "big"), dtype=np.uint8)
            nearest[label].append(int(np.unpackbits(np.bitwise_xor(table, q), axis=1).sum(axis=1).min()))
    cap.release()

    report = dict(counts)
    report["phash_vs_manifest"] = {
        label: {"threshold": tables[label][0].threshold,
                "within_threshold": round(float(np.mean(np.array(d) <= tables[label][0].threshold)), 3),
                "median_nearest": int(np.median(d)) if d else None,
                "creator_id": tables[label][0].creator_id}
        for label, d in nearest.items()}
    if args.json:
        print(json.dumps(report))
        return
    print(f"{args.video}: {counts['frames']} frames")
    for name in ("edgestrip", "dctmark", "payload"):
        if counts[name]:
            print(f"  {name:9} tags: " + ", ".join(f"{k}={v}" for k, v in sorted(counts[name].items())))
    for label, r in report["phash_vs_manifest"].items():
        print(f"  pHash vs {label} ({r['creator_id']}): {r['within_threshold']:.0%} of frames within "
              f"threshold {r['threshold']}, median nearest distance {r['median_nearest']}")


if __name__ == "__main__":
    main()
