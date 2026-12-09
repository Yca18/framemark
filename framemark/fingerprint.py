""""First signed by" fingerprints: spot a re-signed copy of a video someone else anchored first.

A re-encoded copy of a signed video, re-signed under another creator's key, verifies as that
creator's video: its signatures are genuine.  Its pHashes, though, still match the original's
(threat-model-adoption §1: 100 % of frames after a re-encode).  So when a segment manifest is
anchored, the registry keeps a small, evenly spaced sample of its pHashes (a *fingerprint*),
and verifiers ask it for earlier fingerprints that match theirs (docs §4.15).

Privacy (k-anonymity): a lookup sends only the top ``PREFIX_BITS`` bits of a few sampled
pHashes.  The registry answers with every fingerprint in those buckets, and the client compares
full hashes locally, within the manifest's own pHash threshold.  The registry never sees a full
hash of the video being checked.

The result is *evidence of an earlier signature*, never of authorship: anyone can anchor stolen
footage before its author does.  ``FirstSigned.label`` says so, and every display uses it.

Phase 1 survives re-encodes and downscales, not crops or trims that shift the sampled frames
(phase 2, docs/TODO.md P7).  This module is core: no web dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass

from .segments import THRESHOLDS, SegmentManifest, hamming

FORMAT = "framemark-fingerprint/1"
SAMPLE_SIZE = 16          # pHashes kept per anchored manifest
PREFIX_BITS = 16          # bits of each pHash a lookup reveals (65 536 buckets)
MAX_QUERY_PREFIXES = 32   # most buckets one lookup may name (server-enforced too)
MIN_MATCHES = 4           # sampled frames that must match, at least ...
MATCH_FRACTION = 0.5      # ... and at least this share of the candidate's sample

CAVEAT = ("evidence of an earlier signature, not of who made it: "
          "someone may have anchored copied footage first")


def sample_positions(total_frames: int, n: int = SAMPLE_SIZE) -> list[int]:
    """Evenly spaced frame positions (as a share of the video, so the same for a copy at another
    frame count of the same length).  Deterministic: index and lookup must pick the same frames."""
    if total_frames <= 0:
        return []
    n = min(n, total_frames)
    return sorted({(2 * i + 1) * total_frames // (2 * n) for i in range(n)})


def sample(manifest: SegmentManifest, n: int = SAMPLE_SIZE) -> list[int]:
    """The fingerprint the registry stores for ``manifest``: its pHashes at ``sample_positions``."""
    hashes = manifest.all_phashes()
    return [hashes[p] for p in sample_positions(len(hashes), n)]


def prefix(phash: int, hash_bits: int) -> str:
    """The bucket of one pHash: its top ``PREFIX_BITS`` bits, as 4 lowercase hex digits."""
    return format(phash >> (hash_bits - PREFIX_BITS), "04x")


def query_prefixes(manifest: SegmentManifest) -> list[str]:
    """What a lookup sends: the buckets of this manifest's sample, nothing more."""
    return sorted({prefix(p, manifest.hash_bits) for p in sample(manifest)})[:MAX_QUERY_PREFIXES]


def matches(manifest: SegmentManifest, candidate: list[int], hash_bits: int) -> bool:
    """Does a candidate fingerprint come from (a re-encode of) the same footage?  Each sampled
    hash is compared with every frame of ``manifest`` (so small shifts still line up), within
    the pHash threshold the manifest format uses."""
    if hash_bits != manifest.hash_bits or not candidate:
        return False
    threshold = THRESHOLDS[hash_bits]
    frames = manifest.all_phashes()
    hits = sum(1 for c in candidate if any(hamming(c, f) <= threshold for f in frames))
    return hits >= max(MIN_MATCHES if len(candidate) >= MIN_MATCHES else len(candidate),
                       MATCH_FRACTION * len(candidate))


@dataclass
class FirstSigned:
    """An earlier anchored manifest, by another creator, that matches this video.  Shown amber."""
    creator_id: str
    logged_at: str      # the earlier anchor's trusted time (ISO-8601)
    index: int          # its log index
    seal_hash: str      # hex

    @property
    def date(self) -> str:
        return self.logged_at[:10]

    def label(self) -> str:
        return f"First signed by {self.creator_id} on {self.date}"

    def notice(self) -> str:
        return f"{self.label()} ({CAVEAT})"

    def to_dict(self) -> dict:
        return {**self.__dict__, "label": self.label(), "notice": self.notice()}


def parse_candidates(data: object) -> list[dict]:
    """Validate a ``GET /v1/fingerprints`` answer; drop entries that don't parse (a bad entry
    can only hide a notice, never create one: every match is checked against the log)."""
    out = []
    items = data.get("candidates") if isinstance(data, dict) else None
    for c in items if isinstance(items, list) else []:
        try:
            bits = int(c["hash_bits"])
            if bits not in THRESHOLDS:
                continue
            hashes = [int(h, 16) for h in c["hashes"]][:SAMPLE_SIZE]
            if any(h >> bits for h in hashes):
                continue
            out.append({"creator_id": str(c["creator_id"]), "seal_hash": str(c["seal_hash"]).lower(),
                        "public_key_b64": str(c["public_key_b64"]), "index": int(c["index"]),
                        "logged_at": str(c["logged_at"]), "hash_bits": bits, "hashes": hashes})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def lookup(resolver: object, manifest: object) -> FirstSigned | None:
    """``first_signed`` through a ``RegistryResolver`` (or anything with a ``.client`` that has
    it), for the SDK, CLI, player and viewer.  A notice, not a verdict: if the registry can't
    be asked, there is simply no notice (the trust status is decided elsewhere, fail-closed)."""
    ask = getattr(getattr(resolver, "client", None), "first_signed", None)
    if not callable(ask) or not isinstance(manifest, SegmentManifest):
        return None
    try:
        return ask(manifest)
    except Exception:
        return None
