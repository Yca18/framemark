"""
framemark.mirror — static mirrors of the trust registry log (registry longevity).

``sync_mirror`` copies the full log (every entry, the latest signed tree head with its
cosignatures, and the newest witnessed head) into a directory of static JSON files that any
web server or bucket can host.  Each sync checks the head against the pinned log key, that the
entries hash to it, that every record replays, and that the new head is consistent with the one
already mirrored; a fork or rollback is refused and the mirror is left as it was.

    sync_mirror("https://registry.example", "mirror/", PINNED_LOG_KEY)

``RegistryClient.from_mirror(url_or_dir, PINNED_LOG_KEY)`` (via ``MirrorTransport``) reads a
mirror the way it reads the registry: the transport answers the registry's API from the static
files, computing inclusion and consistency proofs locally, and the client checks them all
against the signed head.  A mirror is untrusted storage: it can withhold or lag, never forge.

``FallbackGet`` (``with_fallback``) puts a mirror behind a registry: reads go to the registry,
and to the mirror only when the registry fails (roadmap #26, D6).

Layout (``MIRROR_FORMAT``)::

    mirror.json               format, origin, log key, page size, tree size, source, synced_at
    checkpoint.json           latest signed tree head (with witness cosignatures, if any)
    witnessed.json            newest head with witness cosignatures (absent if none)
    entries/00000000.json     {"start": 0, "entries": [{"leaf_b64", "seal_hashes"?}, ...]}
                              PAGE_SIZE entries per page; the last page grows in place.
    manifests.json            {"format", "tags": {"<tag>": count}}: what was copied (docs §4.14)
    v1/manifests/<tag>        every signed segment manifest for the tag, in the registry's
                              list format (one page, "next": null), so manifest lookup reads
                              a mirror at the same path as the registry
    v1/manifest-buckets/<p>   the same for every tag starting with hex prefix <p> (1-3
                              digits), and v1/manifest-buckets/all for every tag: what a
                              k-anonymous lookup asks for (framemark.buckets, roadmap #26)

A mirror synced with ``manifests=False`` holds only the log: it is how a verifier keeps its own
verified copy for key checks (:mod:`framemark.local_log`), without asking about each creator.

Manifests are copied, not trusted: sync drops any whose signatures don't verify, and every
reader re-verifies them (signatures, the key against the log, the frames), so a tampered
mirror can hide a manifest but never make a video pass.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .registry import UNCHAINED_TYPES, CreatorState, RegistryError, anchor_tree, apply_entry
from .translog import Checkpoint, MerkleTree, ProofError, b64d, b64e, key_id_for, leaf_hash, verify_consistency

MIRROR_FORMAT = "framemark-mirror/1"
PAGE_SIZE = 256

HttpGet = Callable[[str], "tuple[int, bytes]"]


class MirrorError(Exception):
    """The registry (or the existing mirror) failed a check; nothing was written."""


def _page_name(n: int) -> str:
    return f"entries/{n:08d}.json"


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    os.replace(tmp, path)


def _get(http_get: HttpGet, url: str, what: str, *, missing_ok: bool = False) -> dict | None:
    try:
        status, body = http_get(url)
    except OSError as exc:
        raise MirrorError(f"could not reach the registry for {what}: {exc}") from exc
    if status == 404 and missing_ok:
        return None
    try:
        data = json.loads(body) if body else None
    except json.JSONDecodeError:
        data = None
    if status != 200 or not isinstance(data, dict):
        raise MirrorError(f"{what}: HTTP {status}")
    return data


def _log_signed(cp: Checkpoint, log_key_b64: str, origin: str | None) -> None:
    from .keys import CreatorPublicKey
    try:
        cp.verify(CreatorPublicKey.from_base64(log_key_b64), origin=origin)
    except ProofError as exc:
        raise MirrorError(f"tree head: {exc}") from exc


def _read_local(out: Path, log_key_b64: str) -> tuple[Checkpoint | None, list[dict]]:
    """The mirror already in ``out``: (its head, its entries).  Raises MirrorError if it belongs
    to another log or is damaged."""
    meta_path = out / "mirror.json"
    if not meta_path.exists():
        return None, []
    meta = json.loads(meta_path.read_text())
    if meta.get("format") != MIRROR_FORMAT:
        raise MirrorError(f"{out} is not a {MIRROR_FORMAT} mirror")
    if meta.get("log_public_key_b64") != log_key_b64:
        raise MirrorError(f"{out} mirrors another log (key {meta.get('log_public_key_b64')})")
    cp = Checkpoint.from_dict(json.loads((out / "checkpoint.json").read_text()))
    page_size = int(meta.get("page_size", PAGE_SIZE))
    entries: list[dict] = []
    for n in range((cp.tree_size + page_size - 1) // page_size):
        entries += json.loads((out / _page_name(n)).read_text())["entries"]
    entries = entries[:cp.tree_size]
    if len(entries) != cp.tree_size:
        raise MirrorError(f"{out} is incomplete: {len(entries)} entries for a head of size {cp.tree_size}")
    return cp, entries


def sync_mirror(registry_url: str, out_dir: str | Path, log_public_key_b64: str, *,
                origin: str | None = None, http_get: HttpGet | None = None,
                clock: Callable[[], float] = time.time, page_limit: int = 1000,
                manifests: bool = True) -> dict:
    """Bring the mirror in ``out_dir`` up to the registry's latest head.  Returns
    ``{"tree_size", "previous_size", "new_entries", "witnessed_size"}``.  Raises MirrorError
    (fork, rollback, bad signature, entries that don't match the head) without writing."""
    from .registry_client import _urllib_get

    get = http_get or _urllib_get
    base = registry_url.rstrip("/")
    out = Path(out_dir)
    old_cp, entries = _read_local(out, log_public_key_b64)

    cp = Checkpoint.from_dict(_get(get, base + "/v1/registry/checkpoint", "checkpoint"))
    _log_signed(cp, log_public_key_b64, origin or (old_cp.origin if old_cp else None))
    if old_cp is not None:
        if cp.tree_size < old_cp.tree_size:
            raise MirrorError(f"rollback: registry head {cp.tree_size} is smaller than mirrored {old_cp.tree_size}")
        if cp.tree_size == old_cp.tree_size and cp.root_hash != old_cp.root_hash:
            raise MirrorError(f"fork: a second root for tree size {cp.tree_size}")
        if cp.tree_size > old_cp.tree_size and old_cp.tree_size > 0:
            data = _get(get, f"{base}/v1/registry/consistency?first={old_cp.tree_size}&second={cp.tree_size}",
                        "consistency proof")
            try:
                verify_consistency(old_cp.tree_size, cp.tree_size, [b64d(h) for h in data["proof"]],
                                   old_cp.root_hash, cp.root_hash)
            except (ProofError, KeyError, TypeError, ValueError) as exc:
                raise MirrorError(f"fork: registry head {cp.tree_size} is not consistent with mirrored "
                                  f"{old_cp.tree_size}: {exc}") from exc

    previous = len(entries)
    while len(entries) < cp.tree_size:
        start = len(entries)
        data = _get(get, f"{base}/v1/registry/entries?start={start}&limit={page_limit}", f"entries from {start}")
        page = data.get("entries") or []
        if not page:
            raise MirrorError(f"registry returned no entries from {start} (head has {cp.tree_size})")
        for e in page:
            if int(e["index"]) != len(entries) or len(entries) >= cp.tree_size:
                break
            item = {"leaf_b64": e["leaf_b64"]}
            if e.get("seal_hashes"):
                item["seal_hashes"] = list(e["seal_hashes"])
            entries.append(item)
        if len(entries) == start:
            raise MirrorError(f"registry returned entries out of order at {start}")

    # Rebuild and re-check everything: the tree against the signed root, every record replayed.
    tree = MerkleTree()
    states: dict[str, CreatorState] = {}
    owners: dict[str, str] = {}
    for i, e in enumerate(entries):
        leaf = b64d(e["leaf_b64"])
        try:
            cid = json.loads(leaf)["record"]["creator_id"]
            states[cid] = apply_entry(states.get(cid), leaf, i, key_owner=owners.get)
        except (RegistryError, KeyError, ValueError, TypeError) as exc:
            raise MirrorError(f"entry {i} is invalid: {exc}") from exc
        for kid in states[cid].keys:
            owners[kid] = cid
        tree.append(leaf_hash(leaf))
    if tree.root() != cp.root_hash:
        raise MirrorError("entries do not hash to the signed root")

    # The newest witnessed head, with as many cosignatures as the registry has collected.
    witnessed = None
    listing = _get(get, base + "/v1/registry/witnesses", "witnesses", missing_ok=True)
    for k in range(len((listing or {}).get("witnesses", [])), 0, -1):
        data = _get(get, f"{base}/v1/registry/checkpoint/witnessed?min={k}", "witnessed head", missing_ok=True)
        if data is not None:
            w = Checkpoint.from_dict(data)
            _log_signed(w, log_public_key_b64, cp.origin)
            if w.tree_size > cp.tree_size or tree.root(w.tree_size) != w.root_hash:
                raise MirrorError("witnessed head is not consistent with the log")
            witnessed = w
            break

    for n in range(previous // PAGE_SIZE, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE):
        _write(out / _page_name(n), {"start": n * PAGE_SIZE, "entries": entries[n * PAGE_SIZE:(n + 1) * PAGE_SIZE]})
    if witnessed is not None:
        _write(out / "witnessed.json", witnessed.to_dict())
    if manifests:
        from .buckets import anchored_seals, lookup_chars
        chars = lookup_chars(anchored_seals(b64d(e["leaf_b64"]) for e in entries))
        tags_synced = _sync_manifests(get, base, out, chars)
    else:
        tags_synced = 0
    _write(out / "checkpoint.json", cp.to_dict())           # last: readers see a complete mirror
    _write(out / "mirror.json", {"format": MIRROR_FORMAT, "origin": cp.origin,
                                 "log_public_key_b64": log_public_key_b64, "page_size": PAGE_SIZE,
                                 "tree_size": cp.tree_size, "source": base, "synced_at": int(clock())})
    return {"tree_size": cp.tree_size, "previous_size": previous, "new_entries": len(entries) - previous,
            "witnessed_size": witnessed.tree_size if witnessed else None,
            "manifest_tags_synced": tags_synced}


MANIFEST_TAGS_FORMAT = "framemark-manifest-tags/1"
MANIFEST_PAGES = 4096        # per tag: 8 manifests a page on the registry


def _sync_manifests(get: HttpGet, base: str, out: Path, chars: int = 0) -> int:
    """Copy the tags whose manifest count changed since the last sync, and the buckets of
    ``chars`` digits that hold them (see ``_write_buckets``).  A registry without a manifest
    store (404) is skipped.  Returns how many tags were rewritten."""
    from .manifest_lookup import LIST_FORMAT, parse_candidates, parse_tag, tag_hex, tag_path

    listing = _get(get, base + "/v1/manifests", "manifest tags", missing_ok=True)
    if listing is None or listing.get("format") != MANIFEST_TAGS_FORMAT:
        return 0
    index_path = out / "manifests.json"
    try:
        index = json.loads(index_path.read_text())
        have, had_chars = index.get("tags", {}), index.get("bucket_chars")
    except (OSError, ValueError, AttributeError):
        have, had_chars = {}, None
    tags = listing.get("tags")
    synced = 0
    changed: set[str] = set()
    for text, count in (tags.items() if isinstance(tags, dict) else []):
        tag = parse_tag(text) if isinstance(text, str) else None
        if tag is None or not isinstance(count, int) or have.get(text) == count:
            continue
        kept: dict[str, dict] = {}
        path = tag_path(tag)
        for _ in range(MANIFEST_PAGES):
            page = _get(get, base + path, f"manifests for tag {text}")
            for m in parse_candidates(page.get("manifests"), tag):
                if m.verify().valid:              # a bad one is dropped, never copied
                    from .registry import seal_hash
                    kept[seal_hash(m).hex()] = m.to_dict()
            nxt = page.get("next")
            if not isinstance(nxt, str) or len(nxt) != 64:
                break
            path = f"{tag_path(tag)}?after={nxt}"
        _write(out / path_for(tag), {"format": LIST_FORMAT, "video_tag": tag_hex(tag),
                                    "manifests": [kept[k] for k in sorted(kept)], "next": None})
        have[text] = count
        synced += 1
        changed.add(text)
    if had_chars != chars:                    # a new level (or a first sync): every bucket of it
        _write_buckets(out, have, set(have), chars, prune=True)
    elif changed:
        _write_buckets(out, have, changed, chars)
    _write(index_path, {"format": MANIFEST_TAGS_FORMAT, "tags": have, "bucket_chars": chars})
    return synced


def bucket_path_for(prefix: str) -> str:
    """Where the manifest bucket for a hex ``prefix`` (0-3 digits) sits in a mirror."""
    from .manifest_lookup import bucket_path
    return bucket_path(prefix).lstrip("/")


def _write_buckets(out: Path, tags: dict[str, int], changed: set[str], chars: int = 0, *,
                   prune: bool = False) -> None:
    """Rewrite the buckets of ``chars`` hex digits that contain a changed tag, from the per-tag
    files.  Only that level is kept: it is the one clients ask for, since they size their
    prefix from the same signed anchor count (``buckets.lookup_chars``).  Writing every level
    would store each manifest four more times, and the everything-bucket grows without limit.
    A client whose copy of the log is behind may ask for a coarser level it no longer finds;
    the fallback then reports the registry's own failure, never "no manifest".  With 4 digits
    (the whole tag) the per-tag files are the buckets.  ``prune`` drops the other levels."""
    from .manifest_lookup import LIST_FORMAT, parse_tag

    def manifests_of(text: str) -> list[dict]:
        try:
            return json.loads((out / path_for(parse_tag(text))).read_text()).get("manifests", [])
        except (OSError, ValueError, AttributeError, TypeError):
            return []

    from .buckets import FULL_CHARS

    if prune:
        folder = out / bucket_path_for("0").rsplit("/", 1)[0]
        keep = {Path(bucket_path_for(t[:chars])).name for t in tags} if chars < FULL_CHARS else set()
        for f in (folder.iterdir() if folder.is_dir() else []):
            if f.is_file() and f.name not in keep:
                f.unlink()
    if chars >= FULL_CHARS:
        return
    prefixes = {t[:chars] for t in changed}
    for p in sorted(prefixes):
        members = sorted(t for t in tags if t.startswith(p))
        _write(out / bucket_path_for(p), {"format": LIST_FORMAT, "bucket": p,
                                          "manifests": [m for t in members for m in manifests_of(t)],
                                          "next": None})


def path_for(tag: int) -> str:
    """Where a tag's manifest list sits in a mirror directory (the registry's path)."""
    from .manifest_lookup import tag_path
    return tag_path(tag).lstrip("/")


class MirrorTransport:
    """An ``http_get`` for ``RegistryClient`` that answers the registry API from a static mirror.

    Builds proofs locally from the mirrored entries; it verifies nothing itself, because the
    client verifies everything it serves against the signed head.  Re-reads the mirror at most
    every ``max_age`` seconds."""

    def __init__(self, mirror_url: str, *, http_get: HttpGet | None = None, max_age: float = 300.0,
                 clock: Callable[[], float] = time.time) -> None:
        if "://" not in mirror_url:
            mirror_url = Path(mirror_url).expanduser().resolve().as_uri()
        self.base_url = mirror_url.rstrip("/")
        self._get = http_get
        self._max_age = max_age
        self._clock = clock
        self._loaded_at: float | None = None

    @staticmethod
    def _default_get(url: str) -> tuple[int, bytes]:
        if url.startswith("file://"):
            path = Path(urllib.request.url2pathname(urllib.parse.urlsplit(url).path))
            return (200, path.read_bytes()) if path.is_file() else (404, b"")
        from .registry_client import _urllib_get
        return _urllib_get(url)

    def _fetch(self, name: str, *, optional: bool = False) -> object:
        try:
            status, body = (self._get or self._default_get)(f"{self.base_url}/{name}")
        except OSError:
            if optional:
                return None
            raise
        if status == 404 and optional:
            return None
        if status != 200:
            raise OSError(f"mirror {name}: HTTP {status}")
        return json.loads(body)

    def reload(self) -> None:
        meta = self._fetch("mirror.json")
        cp = Checkpoint.from_dict(self._fetch("checkpoint.json"))
        witnessed = self._fetch("witnessed.json", optional=True)
        page_size = int(meta.get("page_size", PAGE_SIZE))
        entries: list[dict] = []
        for n in range((cp.tree_size + page_size - 1) // page_size):
            entries += self._fetch(_page_name(n))["entries"]
        self._meta, self._cp = meta, cp
        self._witnessed = Checkpoint.from_dict(witnessed) if witnessed else None
        self._leaves = [b64d(e["leaf_b64"]) for e in entries[:cp.tree_size]]
        self._tree = MerkleTree([leaf_hash(x) for x in self._leaves])
        self._by_creator: dict[str, list[int]] = {}
        self._seals: dict[str, list[tuple[int, int]]] = {}
        self._batches: dict[int, list[str]] = {}
        self._anchors_of: dict[str, set[int]] = {}
        for i, (e, leaf) in enumerate(zip(entries, self._leaves)):
            try:
                record = json.loads(leaf)["record"]
                cid = record["creator_id"]
            except (KeyError, ValueError, TypeError):
                continue            # served as is; the client's replay rejects it
            if record.get("type") not in UNCHAINED_TYPES:      # anchors aren't part of the chain
                self._by_creator.setdefault(cid, []).append(i)
            else:
                self._anchors_of.setdefault(cid, set()).add(i)
            if e.get("seal_hashes"):
                self._batches[i] = [h.lower() for h in e["seal_hashes"]]
                for j, h in enumerate(self._batches[i]):
                    self._seals.setdefault(h, []).append((i, j))
        self._loaded_at = self._clock()

    def _similar(self, cid: str) -> list[str]:
        # What the registry computes (registry_log.similar_creators), from the mirrored log.
        from .registry import skeleton
        sk = skeleton(cid)
        return sorted(c for c in self._by_creator if c != cid and skeleton(c) == sk)

    def _parents(self, cid: str) -> list[str]:
        from .registry import creator_id_type
        if creator_id_type(cid) != "domain":
            return []
        labels = cid.split(".")
        return [c for c in (".".join(labels[i:]) for i in range(1, len(labels) - 1)) if c in self._by_creator]

    # -- the registry API, from the mirror ----------------------------------

    def ensure_loaded(self) -> None:
        if self._loaded_at is None or self._clock() - self._loaded_at > self._max_age:
            self.reload()

    @property
    def leaves(self) -> list[bytes]:
        self.ensure_loaded()
        return list(self._leaves)

    def __call__(self, url: str) -> tuple[int, bytes]:
        self.ensure_loaded()
        if not url.startswith(self.base_url):
            return 404, b""
        parts = urllib.parse.urlsplit(url[len(self.base_url):])
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(parts.query).items()}
        path = urllib.parse.unquote(parts.path)
        try:
            status, data = self._route(path, q)
        except (ValueError, KeyError) as exc:
            status, data = 400, {"detail": str(exc)}
        return status, json.dumps(data).encode()

    def _head(self, tree_size: str | None) -> Checkpoint | None:
        if tree_size is None:
            return self._cp
        heads = [h for h in (self._witnessed, self._cp) if h is not None and h.tree_size == int(tree_size)]
        return max(heads, key=lambda h: len(h.signatures)) if heads else None

    def _proved(self, i: int, size: int) -> dict:
        return {"index": i, "leaf_b64": b64e(self._leaves[i]),
                "inclusion_proof": [b64e(h) for h in self._tree.inclusion_proof(i, size)]}

    def _route(self, path: str, q: dict) -> tuple[int, object]:
        size = len(self._leaves)
        if path == "/v1/registry/log-key":
            pub = self._meta["log_public_key_b64"]
            return 200, {"origin": self._meta.get("origin"), "public_key_b64": pub,
                         "key_id": key_id_for(pub), "attesters": []}
        if path == "/v1/registry/checkpoint":
            return 200, self._cp.to_dict()
        if path == "/v1/registry/checkpoint/witnessed":
            want, ids = int(q.get("min", 1)), {k for k in q.get("key_ids", "").split(",") if k}
            for h in sorted((h for h in (self._cp, self._witnessed) if h is not None),
                            key=lambda h: (h.tree_size, h.timestamp), reverse=True):
                if sum(1 for s in h.signatures[1:] if not ids or s.get("key_id") in ids) >= want:
                    return 200, h.to_dict()
            return 404, {"detail": {"error": "not_witnessed"}}
        if path == "/v1/registry/consistency":
            first, second = int(q["first"]), int(q["second"])
            if second > size:
                # Not an attack: this mirror is behind a head the client saw elsewhere.
                return 503, {"detail": f"mirror is at tree size {size}, behind {second}"}
            if first > second:
                return 400, {"detail": "invalid range"}
            return 200, {"first": first, "second": second,
                         "proof": [b64e(h) for h in self._tree.consistency_proof(first, second)]}
        if path == "/v1/registry/entries":
            start, limit = int(q.get("start", 0)), min(int(q.get("limit", 100)), 1000)
            return 200, {"tree_size": size, "entries": [
                {"index": i, "leaf_b64": b64e(self._leaves[i]),
                 **({"seal_hashes": self._batches[i]} if i in self._batches else {})}
                for i in range(start, min(size, start + limit))]}
        if path.startswith("/v1/registry/creators/"):
            cid = path[len("/v1/registry/creators/"):]
            cp = self._head(q.get("tree_size"))
            if cp is None:
                return 404, {"detail": "no such tree head on this mirror"}
            idxs = [i for i in self._by_creator.get(cid, []) if i < cp.tree_size]
            if not idxs:
                return 404, {"detail": {"error": "not_registered", "creator_id": cid,
                                        "similar_creators": self._similar(cid)}}
            return 200, {"creator_id": cid, "checkpoint": cp.to_dict(), "state": None, "identity": None,
                         "similar_creators": self._similar(cid), "parent_identities": self._parents(cid),
                         "entries": [self._proved(i, cp.tree_size) for i in idxs]}
        if path.startswith("/v1/registry/anchors/"):
            seal = path[len("/v1/registry/anchors/"):].lower()
            cid = q["creator_id"]
            cp = self._head(q.get("tree_size"))
            if cp is None:
                return 404, {"detail": "no such tree head on this mirror"}
            mine = self._anchors_of.get(cid, set())
            hits = [(i, j) for i, j in self._seals.get(seal, []) if i in mine and i < cp.tree_size]
            if not hits:
                return 404, {"detail": {"error": "not_anchored", "seal_hash": seal, "creator_id": cid}}
            anchors = []
            for i, j in hits:
                batch = anchor_tree([bytes.fromhex(h) for h in self._batches[i]])
                anchors.append({**self._proved(i, cp.tree_size), "batch_index": j,
                                "batch_proof": [b64e(h) for h in batch.inclusion_proof(j)]})
            return 200, {"seal_hash": seal, "creator_id": cid, "checkpoint": cp.to_dict(), "anchors": anchors,
                         "entries": [self._proved(i, cp.tree_size) for i in self._by_creator.get(cid, [])
                                     if i < cp.tree_size]}
        if path.startswith("/v1/manifest-buckets/"):
            from .manifest_lookup import parse_bucket
            prefix = parse_bucket(path[len("/v1/manifest-buckets/"):])
            if prefix is None:
                return 422, {"detail": "bucket is 'all' or 1-3 lowercase hex digits."}
            if "after" in q:
                return 404, {"detail": "no further pages"}
            data = self._fetch(bucket_path_for(prefix), optional=True)
            return (200, data) if data is not None else (404, {"detail": "no manifests in this bucket"})
        if path.startswith("/v1/manifests/"):
            from .manifest_lookup import parse_tag
            tag = parse_tag(path[len("/v1/manifests/"):])
            if tag is None:
                return 422, {"detail": "video_tag is 4 lowercase hex digits."}
            if "after" in q:              # a mirror serves each tag as one page
                return 404, {"detail": "no further pages"}
            data = self._fetch(path_for(tag), optional=True)
            return (200, data) if data is not None else (404, {"detail": "no manifests for this tag"})
        return 404, {"detail": "not served by a mirror"}


class FallbackGet:
    """An ``http_get`` that reads from the registry, and from its static mirror when the registry
    doesn't answer: a connection error, a timeout or a 5xx (roadmap #26, D6).

    Only the mirror's 200 answers are used. Anything else (a 404, a path the mirror doesn't
    serve, a mirror that is itself down) gives back the registry's own failure, so a mirror that
    lags never turns into a negative answer ("not registered", "no manifest"): the caller sees
    "unavailable", as it would without a mirror. A mirror's 200 is verified by the client exactly
    like the registry's (signed head, proofs, manifest signatures). After a failure the registry
    is skipped for ``retry_after`` seconds, so an outage costs one timeout, not one per read.

    ``used_mirror`` is set once an answer came from the mirror."""

    def __init__(self, primary: HttpGet, registry_url: str, mirror: "str | HttpGet", *,
                 retry_after: float = 60.0, clock: Callable[[], float] = time.time) -> None:
        self.primary = primary
        self.registry = registry_url.rstrip("/")
        if isinstance(mirror, str):
            transport = MirrorTransport(mirror, clock=clock)
            self.mirror_url, self._mirror = transport.base_url, transport
        else:                            # an http_get answering mirror URLs (tests)
            self.mirror_url, self._mirror = getattr(mirror, "base_url", "mirror:"), mirror
        self._retry_after = retry_after
        self._clock = clock
        self._down_until = 0.0
        self.used_mirror = False

    def __call__(self, url: str) -> tuple[int, bytes]:
        failure: Exception | tuple[int, bytes]
        if self._clock() >= self._down_until:
            try:
                status, body = self.primary(url)
            except Exception as exc:     # connection refused, DNS, TLS, timeout
                failure = exc
            else:
                if status < 500:
                    return status, body
                failure = (status, body)
            self._down_until = self._clock() + self._retry_after
        else:
            failure = OSError(f"{self.registry} failed in the last {self._retry_after:.0f} s")
        if url == self.registry or url.startswith(self.registry + "/") or url.startswith(self.registry + "?"):
            try:
                status, body = self._mirror(self.mirror_url + url[len(self.registry):])
            except Exception:            # the mirror is down too, or its files don't parse
                status, body = 0, b""
            if status == 200:
                self.used_mirror = True
                return status, body
        if isinstance(failure, tuple):
            return failure
        raise failure


def with_fallback(registry_url: str, get: HttpGet) -> HttpGet:
    """``get`` behind ``FallbackGet`` when ``registry_url`` has a fallback mirror
    (``defaults.fallback_mirror``: the production mirror for the production registry, or
    FRAMEMARK_FALLBACK_MIRROR), else ``get`` itself."""
    from .defaults import fallback_mirror

    mirror = fallback_mirror(registry_url)
    return FallbackGet(get, registry_url, mirror) if mirror else get
