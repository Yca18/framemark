"""Signed "derived from" records, ``framemark-derived/1`` (roadmap #24; docs/trust-registry.md §4.17).

A re-publisher (Y) who clips, crops or edits a signed video (X's) signs a record saying so: which
of Y's frames came from which of X's, naming X's video by its ``video_tag`` and seal hash, like a
C2PA ingredient.  Verifiers then show "Clip of X's video" next to "Signed by Y".

Why it is built this way:

* **Bound to Y's manifest.** The record carries Y's creator id, video id and seal hash, and is
  signed with the key of Y's manifest, so it can't be moved to another video.  It travels inside
  Y's manifest JSON (``SegmentManifest.derived``), outside everything the manifest signs: the
  seal hash, the anchor and what older readers parse are unchanged, and the record goes wherever
  the manifest goes (sidecar, MP4 metadata, the registry's manifest store).
* **Manifests, not pixels.** Verifying Y's video already ties Y's signed hashes to the pixels.
  The claim is checked by comparing Y's signed hashes for the claimed frames with X's signed
  hashes (full frame, else tiles), so it is cheap and works offline from the two manifests.
* **D9: a matching claim is a neutral note.** Y's signature is the green part; X never approved
  the clip, so "Clip of X's video" adds no trust.
* **D10: a false claim is amber, never red.** Y's video is still genuinely Y's; a red badge would
  invite false-claim griefing.  A claim that can't be checked (X's manifest not found, X's key
  not trusted) is shown as not checked.

Nothing here changes a ``VerifyResult.status`` or an exit code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, Sequence

import numpy as np

from .keys import CreatorKey, CreatorPublicKey, InvalidSignatureError
from .registry import canonical_json, seal_hash
from .segments import SegmentManifest, hamming, tile_verdict

FORMAT = "framemark-derived/1"
# Domain-separates the signed bytes from every other pre-image a creator key signs.
SIG_DOMAIN = b"framemark-derived/1\x00"
# What the re-publisher says they made.  Wording only: the check is the same for every kind.
KIND_LABELS = {
    "clip": "Clip of {x}'s video",
    "crop": "Crop of {x}'s video",
    "edit": "Edit of {x}'s video",
    "compilation": "Compilation using {x}'s video",
    "reaction": "Reaction to {x}'s video",
}
KINDS = tuple(KIND_LABELS)
MAX_SOURCES = 16
MAX_RANGES = 512                # per source
MATCH_SHARE = 0.8               # of a range's frames, as for a manifest lookup (manifest_lookup)
MIN_RUN = 15                    # frames: find_ranges ignores shorter runs (half a second at 30 fps)
MAX_GAP = 5                     # unmatched frames a run may skip (a dropped or damaged frame)

_HEX64 = re.compile(r"[0-9a-f]{64}")
_TAG = re.compile(r"[0-9a-f]{4}")


class DerivedStatus(str, Enum):
    MATCH = "match"             # the claimed frames match the source's signed frames
    EDITED = "edited"           # they match except where something is drawn over them (tiles)
    MISMATCH = "mismatch"       # the source was found and checked, and the frames don't match
    UNCHECKED = "unchecked"     # the source wasn't found, or its key isn't trusted
    INVALID = "invalid"         # the record itself doesn't verify against this video


# Worst first: the overall status of a record is the worst of its sources'.
_SEVERITY = [DerivedStatus.INVALID, DerivedStatus.MISMATCH, DerivedStatus.EDITED,
             DerivedStatus.UNCHECKED, DerivedStatus.MATCH]
AMBER = (DerivedStatus.EDITED, DerivedStatus.MISMATCH, DerivedStatus.INVALID)
INVALID_LABEL = "Carries a \"derived from\" record that doesn't verify"


def _worst(statuses: Iterable[DerivedStatus]) -> DerivedStatus:
    return min(statuses, key=_SEVERITY.index)


def _span(v: object, what: str) -> tuple[int, int]:
    if (not isinstance(v, (list, tuple)) or len(v) != 2
            or not all(isinstance(x, int) and not isinstance(x, bool) for x in v)):
        raise ValueError(f"{what} must be [first, last] frame numbers")
    a, b = v
    if a < 0 or b < a:
        raise ValueError(f"{what} [{a}, {b}] is not a range of frames")
    return int(a), int(b)


@dataclass(frozen=True)
class Range:
    """Frames ``derived[0]..derived[1]`` of Y's video are frames ``source[0]..source[1]`` of X's
    (inclusive, same length: the clip keeps the source's frame rate)."""
    derived: tuple[int, int]
    source: tuple[int, int]

    def __post_init__(self) -> None:
        d, s = _span(self.derived, "derived range"), _span(self.source, "source range")
        if d[1] - d[0] != s[1] - s[0]:
            raise ValueError("a range's derived and source frames must be the same length")
        object.__setattr__(self, "derived", d)
        object.__setattr__(self, "source", s)

    def __len__(self) -> int:
        return self.derived[1] - self.derived[0] + 1

    def to_dict(self) -> dict:
        return {"derived": list(self.derived), "source": list(self.source)}

    @classmethod
    def from_dict(cls, d: object) -> "Range":
        if not isinstance(d, dict):
            raise ValueError("a range must be an object")
        return cls(_span(d.get("derived"), "derived range"), _span(d.get("source"), "source range"))


@dataclass
class Source:
    """One source video: its creator, ``video_tag`` (to find its manifest) and seal hash (to pick
    the right one), and which frames came from it."""
    creator_id: str
    video_tag: int
    seal_hash: str
    ranges: list[Range]

    @classmethod
    def of(cls, manifest: SegmentManifest, ranges: Sequence[Range]) -> "Source":
        return cls(manifest.creator_id, manifest.video_tag, seal_hash(manifest).hex(), list(ranges))

    def to_dict(self) -> dict:
        return {"creator_id": self.creator_id, "video_tag": f"{self.video_tag:04x}",
                "seal_hash": self.seal_hash, "ranges": [r.to_dict() for r in self.ranges]}

    @classmethod
    def from_dict(cls, d: object) -> "Source":
        if not isinstance(d, dict):
            raise ValueError("a source must be an object")
        cid, tag, sh, ranges = d.get("creator_id"), d.get("video_tag"), d.get("seal_hash"), d.get("ranges")
        if not isinstance(cid, str) or not cid:
            raise ValueError("a source needs a creator_id")
        if not isinstance(tag, str) or not _TAG.fullmatch(tag):
            raise ValueError("a source's video_tag must be 4 lowercase hex digits")
        if not isinstance(sh, str) or not _HEX64.fullmatch(sh):
            raise ValueError("a source's seal_hash must be 64 lowercase hex digits")
        if not isinstance(ranges, list) or not 1 <= len(ranges) <= MAX_RANGES:
            raise ValueError(f"a source needs 1 to {MAX_RANGES} ranges")
        return cls(cid, int(tag, 16), sh, [Range.from_dict(r) for r in ranges])


@dataclass
class DerivedRecord:
    """A ``framemark-derived/1`` record: Y's video (creator, video id, seal hash), its sources and
    what Y made of them, signed with the key of Y's manifest."""
    creator_id: str
    video_id: str
    seal_hash: str
    sources: list[Source]
    kind: str = "clip"
    signature: bytes = b""
    # The dict this record was read from: the signature is checked over it, so fields a later
    # writer adds are covered without this reader knowing them.
    raw: dict | None = field(default=None, compare=False, repr=False)

    def body(self) -> dict:
        if self.raw is not None:
            return {k: v for k, v in self.raw.items() if k != "signature"}
        return {"format": FORMAT,
                "derived": {"creator_id": self.creator_id, "video_id": self.video_id,
                            "seal_hash": self.seal_hash},
                "sources": [s.to_dict() for s in self.sources],
                "kind": self.kind}

    def signed_bytes(self) -> bytes:
        return SIG_DOMAIN + canonical_json(self.body())

    def to_dict(self) -> dict:
        return {**self.body(), "signature": self.signature.hex()}

    @classmethod
    def sign(cls, key: CreatorKey, manifest: SegmentManifest, sources: Sequence[Source],
             kind: str = "clip") -> "DerivedRecord":
        """A record for ``manifest`` (Y's, signed with ``key``) naming ``sources``."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not 1 <= len(sources) <= MAX_SOURCES:
            raise ValueError(f"a record names 1 to {MAX_SOURCES} sources")
        rec = cls(manifest.creator_id, manifest.video_id, seal_hash(manifest).hex(), list(sources), kind)
        rec.signature = key.sign(rec.signed_bytes())
        return rec

    @classmethod
    def from_dict(cls, d: object) -> "DerivedRecord":
        """Parse a record; ValueError if it isn't a well-formed ``framemark-derived/1``."""
        if not isinstance(d, dict) or d.get("format") != FORMAT:
            raise ValueError(f"not a {FORMAT} record")
        own, sources, kind, sig = d.get("derived"), d.get("sources"), d.get("kind"), d.get("signature")
        if not isinstance(own, dict):
            raise ValueError("a record needs the derived video")
        cid, vid, sh = own.get("creator_id"), own.get("video_id"), own.get("seal_hash")
        if not isinstance(cid, str) or not isinstance(vid, str) or not isinstance(sh, str) \
                or not _HEX64.fullmatch(sh):
            raise ValueError("the derived video needs a creator_id, video_id and seal_hash")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES:
            raise ValueError(f"a record names 1 to {MAX_SOURCES} sources")
        if not isinstance(sig, str) or not re.fullmatch(r"[0-9a-f]{128}", sig):
            raise ValueError("a record needs a 64-byte hex signature")
        return cls(cid, vid, sh, [Source.from_dict(s) for s in sources], kind, bytes.fromhex(sig), raw=dict(d))

    def errors(self, manifest: SegmentManifest) -> list[str]:
        """Why this record isn't Y's statement about ``manifest`` ([] if it is): another video,
        a bad signature, or ranges outside the video."""
        errs = []
        if (self.creator_id, self.video_id) != (manifest.creator_id, manifest.video_id) \
                or self.seal_hash != seal_hash(manifest).hex():
            errs.append("record is bound to another video (creator, video id or seal hash differ)")
        try:
            CreatorPublicKey.from_base64(manifest.public_key_b64).verify(self.signature, self.signed_bytes())
        except (InvalidSignatureError, ValueError):
            errs.append("record: bad signature (not signed with this video's key)")
        n = manifest.total_frames
        for s in self.sources:
            for r in s.ranges:
                if r.derived[1] >= n:
                    errs.append(f"record: range {list(r.derived)} is outside the video ({n} frames)")
        return errs


def attach(manifest: SegmentManifest, record: DerivedRecord) -> None:
    """Put ``record`` into ``manifest`` (``SegmentManifest.derived``); it is written with it."""
    manifest.derived = record.to_dict()


# -- comparing manifests ------------------------------------------------------

_POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint16)


class _Hashes:
    def __init__(self, m: SegmentManifest) -> None:
        self.m, self.ph, self.tiles = m, m.all_phashes(), m.all_tiles()
        self.nbytes = m.hash_bits // 8
        self._table: np.ndarray | None = None

    def table(self) -> np.ndarray:
        if self._table is None:
            self._table = np.frombuffer(b"".join(p.to_bytes(self.nbytes, "big") for p in self.ph),
                                        dtype=np.uint8).reshape(len(self.ph), self.nbytes)
        return self._table

    def nearest(self, ph: int) -> tuple[int, int]:
        q = np.frombuffer(ph.to_bytes(self.nbytes, "big"), dtype=np.uint8)
        d = _POP[np.bitwise_xor(self.table(), q)].sum(axis=1)
        j = int(np.argmin(d))
        return j, int(d[j])


def _comparable(d: SegmentManifest, s: SegmentManifest) -> bool:
    return d.hash_bits == s.hash_bits


def _frame(d: _Hashes, i: int, s: _Hashes, j: int) -> DerivedStatus | None:
    """MATCH if Y's frame ``i`` has X's frame ``j``'s full-frame hash, EDITED if only the tiles
    say so (format v3: something drawn over the edges), else None."""
    if hamming(d.ph[i], s.ph[j]) <= s.m.threshold:
        return DerivedStatus.MATCH
    if d.tiles and s.tiles and (d.m.tile_grid, d.m.tile_bits) == (s.m.tile_grid, s.m.tile_bits):
        thr = s.m.tile_threshold
        hits = [hamming(a, b) <= thr for a, b in zip(d.tiles[i], s.tiles[j])]
        if tile_verdict(hits, s.m.tile_grid).partial:
            return DerivedStatus.EDITED
    return None


def find_ranges(derived: SegmentManifest, source: SegmentManifest) -> list[Range]:
    """The frames of ``derived`` (Y's manifest) that are frames of ``source`` (X's), as ranges.

    Each of Y's frames is matched by its signed full-frame hash: first against the frame after
    the previous match (cheap, and right for any continuous clip), else against all of X's.
    Runs of matches at one offset become ranges; runs shorter than ``MIN_RUN`` are dropped, and
    up to ``MAX_GAP`` unmatched frames inside a run are absorbed."""
    if not _comparable(derived, source):
        return []
    d, s = _Hashes(derived), _Hashes(source)
    thr = source.threshold
    runs: list[list[int]] = []              # [first, last, offset]
    prev: int | None = None
    misses = 0
    for i, ph in enumerate(d.ph):
        j = None
        if prev is not None and prev + 1 < len(s.ph) and _frame(d, i, s, prev + 1) is not None:
            j = prev + 1
        else:
            k, dist = s.nearest(ph)
            if dist <= thr:
                j = k
        if j is None:
            misses += 1
            if prev is not None and misses <= MAX_GAP:
                prev += 1
            else:
                prev = None
            continue
        misses, prev = 0, j
        off = j - i
        if runs and runs[-1][2] == off and i - runs[-1][1] <= MAX_GAP + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i, off])
    return [Range((a, b), (a + off, b + off)) for a, b, off in runs if b - a + 1 >= MIN_RUN]


def compare(derived: SegmentManifest, source: SegmentManifest, rng: Range) -> DerivedStatus:
    """MATCH if at least ``MATCH_SHARE`` of the range's frames have the source frame's full-frame
    hash, EDITED if that many match at least by tiles, else MISMATCH."""
    if not _comparable(derived, source) or rng.derived[1] >= derived.total_frames \
            or rng.source[1] >= source.total_frames:
        return DerivedStatus.MISMATCH
    d, s = _Hashes(derived), _Hashes(source)
    full = edited = 0
    for k in range(len(rng)):
        hit = _frame(d, rng.derived[0] + k, s, rng.source[0] + k)
        full += hit == DerivedStatus.MATCH
        edited += hit is not None
    need = MATCH_SHARE * len(rng)
    if full >= need:
        return DerivedStatus.MATCH
    return DerivedStatus.EDITED if edited >= need else DerivedStatus.MISMATCH


# -- checking a record ---------------------------------------------------------

@dataclass
class SourceCheck:
    creator_id: str
    seal_hash: str
    status: DerivedStatus
    kind: str = "clip"

    def label(self) -> str:
        x = self.creator_id
        what = KIND_LABELS.get(self.kind, KIND_LABELS["clip"]).format(x=x)
        if self.status == DerivedStatus.MATCH:
            return what
        if self.status == DerivedStatus.EDITED:
            return f"Edited {what[0].lower()}{what[1:]}"
        if self.status == DerivedStatus.MISMATCH:
            return f"Claims to use {x}'s video; the frames don't match it"
        return f"Says it uses {x}'s video (not checked)"

    def to_dict(self) -> dict:
        return {"creator_id": self.creator_id, "seal_hash": self.seal_hash,
                "status": self.status.value, "label": self.label()}


@dataclass
class DerivedCheck:
    """The outcome of checking a video's "derived from" record (``check``)."""
    status: DerivedStatus
    kind: str = "clip"
    sources: list[SourceCheck] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def amber(self) -> bool:
        """Shown amber (level "noted": exit 0, never red): an edited clip or a false claim (D10).
        A matching or unchecked claim is a neutral note (D9)."""
        return self.status in AMBER

    @property
    def level(self) -> str:
        return "noted" if self.amber else "neutral"

    def label(self) -> str:
        if self.status == DerivedStatus.INVALID:
            return INVALID_LABEL
        return "; ".join(s.label() for s in self.sources)

    def declares(self, creator_id: str) -> bool:
        """True if this video checkably declares ``creator_id``'s footage as its source: their
        "first signed by" notice is then replaced by this note (design #24, piece 4)."""
        return any(s.creator_id == creator_id and s.status in (DerivedStatus.MATCH, DerivedStatus.EDITED)
                   for s in self.sources)

    def to_dict(self) -> dict:
        d = {"format": FORMAT, "status": self.status.value, "kind": self.kind, "level": self.level,
             "label": self.label(), "sources": [s.to_dict() for s in self.sources]}
        if self.errors:
            d["errors"] = list(self.errors)
        return d


Fetch = Callable[[int, str], "SegmentManifest | None"]     # (video_tag, seal hash hex) -> manifest
KeyOk = Callable[[SegmentManifest], bool]


def check(manifest: SegmentManifest, *, fetch: Fetch | None, key_ok: KeyOk) -> DerivedCheck | None:
    """Check the record in ``manifest`` (Y's, already verified by the caller), or None if it has
    none.  ``fetch(video_tag, seal_hash)`` finds a source manifest (None if not found); it is
    used only if its seal hash and creator are the ones named, its signatures verify and
    ``key_ok`` accepts its key (the same key check the verifier applies to Y)."""
    if manifest.derived is None:
        return None
    try:
        rec = DerivedRecord.from_dict(manifest.derived)
    except ValueError as exc:
        return DerivedCheck(DerivedStatus.INVALID, errors=[str(exc)])
    errs = rec.errors(manifest)
    if errs:
        return DerivedCheck(DerivedStatus.INVALID, rec.kind, errors=errs)
    out = []
    for src in rec.sources:
        sm = None
        if fetch is not None:
            try:
                sm = fetch(src.video_tag, src.seal_hash)
            except Exception:       # a lookup failure leaves the claim unchecked, never worse
                sm = None
        if sm is None or seal_hash(sm).hex() != src.seal_hash or sm.creator_id != src.creator_id \
                or not sm.verify().valid or not key_ok(sm):
            status = DerivedStatus.UNCHECKED
        else:
            status = _worst(compare(manifest, sm, r) for r in src.ranges)
        out.append(SourceCheck(src.creator_id, src.seal_hash, status, rec.kind))
    return DerivedCheck(_worst(s.status for s in out), rec.kind, out)


def fetcher(sources: Sequence[str] = (), *, http_get=None, local: Sequence[SegmentManifest] = (),
            lookups: Sequence[Callable[[int], list]] = ()) -> Fetch:
    """A ``fetch`` for ``check``: the ``local`` manifests first, then each ``lookups`` callable
    (``video_tag`` -> manifests, e.g. ``RegistryClient.manifest_candidates``), then each manifest
    store in ``sources`` (registry or mirror URLs or directories, docs §4.14), keeping the one
    with the named seal hash.  None of them is trusted: ``check`` verifies what they return."""
    def fetch(tag: int, sh: str) -> SegmentManifest | None:
        for m in local:
            if seal_hash(m).hex() == sh:
                return m
        from .manifest_lookup import default_http_get, fetch_candidates
        finds = [*lookups, *(lambda t, s=s: fetch_candidates(s, t, http_get=http_get or default_http_get)
                            for s in sources)]
        for find in finds:
            try:
                for m in find(tag) or []:
                    if isinstance(m, SegmentManifest) and seal_hash(m).hex() == sh:
                        return m
            except Exception:
                continue
        return None
    return fetch
