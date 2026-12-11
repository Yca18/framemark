"""Position-free frame index: find a signed manifest from a video's pixels (roadmap #24, P7 phase 2).

The ``video_tag`` lookup (:mod:`framemark.manifest_lookup`) needs an in-picture tag, and no tag
survives a vertical crop.  The fingerprint index (:mod:`framemark.fingerprint`) samples frames at
fixed shares of the video's length, so a trimmed copy samples other frames.  This index has
neither limit: for every manifest published to the registry it keeps one row per
``FRAME_STEP``-th frame, (kind, bucket, seal hash, video tag, frame), where the bucket is the top
``PREFIX_BITS`` bits of that frame's signed pHash:

* kind ``"full"``: the full-frame pHash (any manifest);
* kind ``"crop"``: the crop-window pHash (format 4, the default from 720p).

A lookup sends only buckets: ``QUERY_FRAMES`` frames spread over what the client has, each as
the full-frame pHash, or for a crop the window at the center of the crop strip and
``CROP_QUERY_SHIFTS`` pixels either side.  Any query frame may match any indexed frame, so a
trimmed copy works.  The answer is rows (seal hash, video tag, frame), never hashes: the client
ranks candidates by how many query frames hit them in a plausible order (:func:`rank`), fetches
the few best manifests by tag, and decides with full hashes, signatures and the key check, as for
a tag lookup.  The registry can hide a manifest this way but never make one verify.

Measured (``scripts/bench_frame_index.py``, docs/bench/frame-index.md): a centered crop's bucket
matches the signed one on 85-93 % of frames, and the nearest indexed frame's (every 6th) on
71-85 %; a lookup hits 8-10 of its 10 query frames.  A bucket survives about 2 px of shift at 720
rows, so ±3 px covers crops within ~0.5 % of center reliably (platform auto-crops are centered);
from ~1 % off center a crop may not be found from its pixels, though it still verifies with a
manifest found another way.

Privacy: as for fingerprints, the registry sees at most ``MAX_QUERY_PREFIXES`` 16-bit buckets per
lookup, each shared by many frames of many videos.  Together they do point at the likeliest
video, as any content lookup must; a sidecar, metadata or proof bundle avoids the lookup.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .segments import (CROP_WORK_HEIGHT, HASH_BITS, SegmentManifest, compute_phash, crop_window_width)

FORMAT = "framemark-frames/1"
KINDS = ("full", "crop")
FRAME_STEP = 6                  # every 6th frame is indexed (5 a second at 30 fps)
PREFIX_BITS = 16
QUERY_FRAMES = 10
CROP_QUERY_SHIFTS = (0, -3, 3)  # strip pixels (720-row scale) around the center
MAX_QUERY_PREFIXES = 32         # server-enforced too
MAX_ROWS = 2000                 # most rows one lookup returns
MIN_MATCHES = 4                 # query frames that must hit one manifest, in order
MAX_CANDIDATES = 5              # manifests fetched per lookup at most


def prefix(phash: int, hash_bits: int = HASH_BITS) -> str:
    """The bucket of one pHash: its top PREFIX_BITS bits, as 4 lowercase hex digits."""
    return format(phash >> (hash_bits - PREFIX_BITS), "04x")


def index_rows(manifest: SegmentManifest) -> list[tuple[str, str, int]]:
    """(kind, bucket, frame) for every FRAME_STEP-th frame: what the registry stores when
    ``manifest`` is published.  Crop rows only for format 4.  256-bit pHashes only."""
    if manifest.hash_bits != HASH_BITS:
        return []
    rows = [("full", prefix(p), i) for i, p in enumerate(manifest.all_phashes()) if i % FRAME_STEP == 0]
    rows += [("crop", prefix(p), i) for i, p in enumerate(manifest.all_crop_phashes()) if i % FRAME_STEP == 0]
    return rows


def query_positions(n: int, k: int = QUERY_FRAMES) -> list[int]:
    """Which of ``n`` captured frames to query: ``k`` evenly spread, deterministic."""
    if n <= 0:
        return []
    k = min(k, n)
    return sorted({(2 * i + 1) * n // (2 * k) for i in range(k)})


@dataclass
class Query:
    """What a lookup sends (``buckets``) and keeps to itself (which captured frame each bucket
    came from, for :func:`rank`)."""
    kind: str
    hits: dict[str, list[int]] = field(default_factory=dict)    # bucket -> captured frame numbers

    def add(self, bucket: str, frame: int) -> None:
        self.hits.setdefault(bucket, [])
        if frame not in self.hits[bucket]:
            self.hits[bucket].append(frame)

    @property
    def buckets(self) -> list[str]:
        return sorted(self.hits)[:MAX_QUERY_PREFIXES]


def full_query(phashes: list[int]) -> Query:
    """A lookup for full frames: the pHashes of the captured frames, in order."""
    q = Query("full")
    for i in query_positions(len(phashes)):
        q.add(prefix(phashes[i]), i)
    return q


def crop_window_hash(strip: np.ndarray, shift: int = 0) -> int | None:
    """pHash of the signed-window-wide cut of a crop strip, ``shift`` pixels from its center
    (None if it doesn't fit)."""
    iw = crop_window_width(CROP_WORK_HEIGHT)
    x = (strip.shape[1] - iw) // 2 + shift
    if iw > strip.shape[1] or not 0 <= x <= strip.shape[1] - iw:
        return None
    return compute_phash(np.ascontiguousarray(strip[:, x:x + iw]))


def crop_query(strips: list[np.ndarray]) -> Query:
    """A lookup for a crop: :func:`~framemark.segments.crop_strip` of the captured frames, in order."""
    q = Query("crop")
    for i in query_positions(len(strips)):
        for s in CROP_QUERY_SHIFTS:
            ph = crop_window_hash(strips[i], s)
            if ph is not None:
                q.add(prefix(ph), i)
    return q


def parse_rows(data: object, *, buckets: "set[str] | None" = None, max_rows: int = MAX_ROWS) -> list[dict]:
    """Validate a ``GET /v1/fingerprints/frames`` answer.  Bad rows are dropped: a row can only
    point at a manifest, which is then checked in full.  With ``buckets``, only rows in them are
    kept (a bucketed lookup, roadmap #26, gets every row under a shorter prefix), at most
    ``max_rows`` of those."""
    out = []
    items = data.get("rows") if isinstance(data, dict) and data.get("format") == FORMAT else None
    for r in (items if isinstance(items, list) else []):
        if len(out) >= max_rows:
            break
        try:
            seal = str(r["seal_hash"]).lower()
            tag = int(r["video_tag"])
            bucket = str(r["prefix"]).lower()
            frame = int(r["frame"])
            if len(seal) != 64 or int(seal, 16) < 0 or not 0 <= tag <= 0xFFFF or frame < 0 \
                    or len(bucket) != PREFIX_BITS // 4:
                continue
            int(bucket, 16)
            if buckets is not None and bucket not in buckets:
                continue
            out.append({"seal_hash": seal, "video_tag": tag, "prefix": bucket, "frame": frame,
                        "creator_id": str(r.get("creator_id") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def lookup_params(query: "Query", chars: int = PREFIX_BITS // 4) -> list[tuple[str, str]]:
    """The query string a frame lookup sends: the kind and its buckets cut to ``chars`` hex
    digits (``framemark.buckets.lookup_chars``)."""
    from .buckets import shorten
    return [("kind", query.kind)] + [("prefix", p) for p in shorten(query.buckets, chars)]


@dataclass
class Candidate:
    seal_hash: str
    video_tag: int
    creator_id: str
    hits: int           # query frames matched in a consistent order


def _chain(pairs: list[tuple[int, int]]) -> int:
    """Longest run of (captured frame, signed frame) pairs increasing in both, with signed gaps
    plausible for the captured gaps (0.5-2x, plus a FRAME_STEP of slack each way)."""
    pairs = sorted(set(pairs))
    best = [1] * len(pairs)
    for j, (qj, fj) in enumerate(pairs):
        for i in range(j):
            qi, fi = pairs[i]
            dq, df = qj - qi, fj - fi
            if dq > 0 and 0.5 * dq - FRAME_STEP <= df <= 2 * dq + FRAME_STEP:
                best[j] = max(best[j], best[i] + 1)
    return max(best, default=0)


def rank(query: Query, rows: list[dict]) -> list[Candidate]:
    """Manifests that at least MIN_MATCHES query frames hit in a plausible order, best first
    (at most MAX_CANDIDATES)."""
    pairs: dict[str, list[tuple[int, int]]] = {}
    meta: dict[str, tuple[int, str]] = {}
    for r in rows:
        for q in query.hits.get(r["prefix"], []):
            pairs.setdefault(r["seal_hash"], []).append((q, r["frame"]))
            meta[r["seal_hash"]] = (r["video_tag"], r["creator_id"])
    out = []
    for seal, ps in pairs.items():
        n = _chain(ps)
        if n >= MIN_MATCHES:
            out.append(Candidate(seal, meta[seal][0], meta[seal][1], n))
    out.sort(key=lambda c: (-c.hits, c.seal_hash))
    return out[:MAX_CANDIDATES]
