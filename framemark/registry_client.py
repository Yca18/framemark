"""
framemark.registry_client — verifying client for the framemark trust registry.

The client never trusts the registry server's word: it checks the signed
checkpoint against a pinned log key, checks that every new checkpoint is
consistent with the last one it saw (no rollback, no rewritten history),
checks an inclusion proof for every record, and replays the records through
the same state machine the server uses.

    client = RegistryClient("https://registry.example", log_public_key_b64=PINNED)
    verifier = VideoVerifier(RegistryResolver(client))

Only stdlib networking (``urllib``) is used; pass ``http_get`` to plug in
another transport (tests use FastAPI's TestClient).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

from .bundle import BUNDLE_FORMAT
from .fingerprint import FirstSigned
from .keys import CreatorKey, CreatorPublicKey
from .registry import (
    ANCHOR_LOOKUP_STATUSES,
    DEFAULT_POLICY,
    TRUSTED_STATUSES,
    AnchorIdentityNotFresh,
    AnchorInfo,
    CreatorState,
    KeyStatus,
    RegistryError,
    TrustPolicy,
    anchor_proof,
    apply_entry,
    check_anchor,
    delegation_for,
    evaluate_key,
    make_anchor,
    normalize_creator_id,
    seal_hash,
    with_key_event,
)
from .translog import b64e, key_id_for
from .translog import (
    Checkpoint,
    MerkleTree,
    ProofError,
    b64d,
    leaf_hash,
    verify_consistency,
    verify_inclusion,
)

HttpGet = Callable[[str], "tuple[int, bytes]"]


class RegistryUnavailable(Exception):
    """The registry could not be reached and nothing usable is cached."""


class RegistryVerificationError(Exception):
    """The registry returned data that failed cryptographic verification.

    This is an attack signal (or a badly broken server) — never fall back silently.
    """


@dataclass
class LookupResult:
    creator_id: str
    state: CreatorState | None          # None: not registered (as of tree_size)
    tree_size: int
    fetched_at: float
    stale: bool = False                 # served from cache past its TTL (registry unreachable)
    similar_creators: list[str] = field(default_factory=list)
    # Registered domains this identity is a subdomain of (server hint, like similar_creators).
    parent_identities: list[str] = field(default_factory=list)
    trusted_attesters: frozenset[str] = frozenset()
    checkpoint_time: int = 0            # timestamp of the signed tree head this answer was verified against
    policy: TrustPolicy = DEFAULT_POLICY
    clock: Callable[[], float] = time.time   # the client's clock (not persisted)
    from_cache: bool = False            # this answer was served from the cache, not fetched now

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), tz=timezone.utc)

    def log_age(self, now: datetime | None = None) -> timedelta:
        now = now or self._now()
        return now - datetime.fromtimestamp(self.checkpoint_time, tz=timezone.utc)

    def trust_status(self, public_key_b64: str, now: datetime | None = None,
                     anchor: AnchorInfo | None = None) -> str | None:
        """Whether a verifier should trust this key *now*: 'active' / 'retired' (trusted),
        'anchored' (revoked or expired, but ``anchor`` predates that), or an untrusted status —
        'log_stale' if the signed tree head behind this answer is older than
        ``policy.max_log_age``, else see ``registry.evaluate_key``.  None: creator not registered."""
        now = now or self._now()
        if self.state is None:
            return None
        if self.log_age(now) > self.policy.max_log_age:
            return "log_stale"
        return evaluate_key(self.state.settled(now).under_policy(self.trusted_attesters), public_key_b64,
                            policy=self.policy, now=now, anchor=anchor)

    def current(self) -> CreatorState | None:
        """``state`` as of now, under this client's trust policy: time-locked
        re-registrations take effect once due, and keys touched by a dispute ruling
        from an attester we don't trust are reported as 'disputed'."""
        return self.state.settled(self._now()).under_policy(self.trusted_attesters) if self.state else None

    def identity(self) -> dict | None:
        """Display name and assurance level, honoring the client's trusted attesters."""
        state = self.current()
        return state.identity(set(self.trusted_attesters), now=self._now(), policy=self.policy) if state else None

    def delegation(self, public_key_b64: str) -> dict | None:
        """Delegation details if this is an operator-held delegate key (see ``registry.delegation_for``)."""
        return delegation_for(self.state, public_key_b64)

    def key_status(self, public_key_b64: str) -> KeyStatus | None:
        state = self.current()
        if state is None:
            return None
        info = state.key_for(public_key_b64)
        return info.status if info else None


@dataclass
class BundleCheck:
    """A verified proof bundle: the anchor that counts (or None), and the creator's state as of
    the bundle's tree head ``checkpoint``."""
    anchor: AnchorInfo | None
    state: CreatorState
    checkpoint: Checkpoint


def _urllib_get(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "framemark-sdk/1"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if hasattr(exc, "read") else b""


class RegistryClient:
    def __init__(
        self,
        base_url: str,
        log_public_key_b64: str,
        *,
        origin: str | None = None,
        http_get: HttpGet | None = None,
        cache_ttl: float = 3600.0,
        cache_path: str | Path | None = None,
        witness_keys: Sequence[CreatorPublicKey] = (),
        min_witnesses: int = 0,
        trusted_attesters: Sequence[str] = (),
        policy: TrustPolicy = DEFAULT_POLICY,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._log_key = CreatorPublicKey.from_base64(log_public_key_b64)
        self._origin = origin
        if http_get is None:            # the production registry reads from its mirror when down (#26)
            from .mirror import with_fallback
            http_get = with_fallback(self.base_url, _urllib_get)
        self._http_get = http_get
        self._ttl = cache_ttl
        self._cache_path = Path(os.path.expanduser(str(cache_path))) if cache_path else None
        self._witness_keys = list(witness_keys)
        self._min_witnesses = min_witnesses
        # key ids of attesters whose verified-organization/person claims we accept (trust policy)
        self.trusted_attesters = frozenset(trusted_attesters)
        # Freshness rules: identity re-verification window and maximum log age (docs §4.11).
        self.policy = policy
        self._clock = clock
        self._lock = threading.Lock()
        self._trusted: Checkpoint | None = None
        self._cache: dict[str, LookupResult] = {}
        self._load_cache()

    # -- transport -----------------------------------------------------------

    def _get_json(self, path: str) -> tuple[int, object]:
        try:
            status, body = self._http_get(self.base_url + path)
        except Exception as exc:
            raise RegistryUnavailable(str(exc)) from exc
        if status >= 500:
            raise RegistryUnavailable(f"registry returned HTTP {status}")
        try:
            return status, json.loads(body) if body else None
        except json.JSONDecodeError as exc:
            raise RegistryVerificationError(f"registry returned invalid JSON for {path}") from exc

    # -- checkpoints ---------------------------------------------------------

    @property
    def trusted_checkpoint(self) -> Checkpoint | None:
        return self._trusted

    def _accept_checkpoint(self, cp: Checkpoint) -> None:
        """Verify ``cp``'s signature and its consistency with the last trusted checkpoint."""
        try:
            cp.verify(self._log_key, origin=self._origin,
                      witness_keys=self._witness_keys, min_witnesses=self._min_witnesses)
        except ProofError as exc:
            raise RegistryVerificationError(str(exc)) from exc
        old = self._trusted
        if old is None:
            self._trusted = cp
            return
        if old.origin != cp.origin:
            raise RegistryVerificationError("checkpoint origin changed")
        if cp.tree_size == old.tree_size:
            if cp.root_hash != old.root_hash:
                raise RegistryVerificationError("two different roots for the same tree size (split view)")
            return
        first, second = sorted((old, cp), key=lambda c: c.tree_size)
        status, data = self._get_json(f"/v1/registry/consistency?first={first.tree_size}&second={second.tree_size}")
        if status != 200 or not isinstance(data, dict):
            raise RegistryVerificationError(f"no consistency proof available (HTTP {status})")
        try:
            verify_consistency(first.tree_size, second.tree_size, [b64d(h) for h in data["proof"]],
                               first.root_hash, second.root_hash)
        except (ProofError, KeyError, ValueError) as exc:
            raise RegistryVerificationError(f"log is not append-only: {exc}") from exc
        if cp.tree_size > old.tree_size:
            self._trusted = cp

    def checkpoint(self) -> Checkpoint:
        """The newest tree head this client accepts: the latest one, or, when it requires witness
        cosignatures (``min_witnesses``), the newest one with enough of them."""
        status, data = self._get_json(self._head_path())
        if status == 404 and self._min_witnesses:
            raise RegistryVerificationError(
                f"the registry has no tree head with {self._min_witnesses} witness cosignature(s)")
        if status != 200 or not isinstance(data, dict):
            raise RegistryUnavailable(f"checkpoint: HTTP {status}")
        cp = Checkpoint.from_dict(data)
        with self._lock:
            self._accept_checkpoint(cp)
            self._save_cache()
        return cp

    # -- lookups -------------------------------------------------------------

    def lookup(self, creator_id: str, *, force: bool = False) -> LookupResult:
        cid = normalize_creator_id(creator_id)
        now = self._clock()
        refresh = getattr(self._http_get, "sync", None)
        if force and callable(refresh):
            refresh(force=True)     # a local log copy (#26): bring it up to date, naming no one
        cached = self._cache.get(cid)
        if cached is not None:
            cached.trusted_attesters, cached.policy, cached.clock = self.trusted_attesters, self.policy, self._clock
        if cached and not force and now - cached.fetched_at < self._ttl:
            cached.from_cache = True
            return cached
        try:
            result = self._fetch(cid, now)
        except RegistryUnavailable:
            if cached:
                cached.stale = True
                return cached
            raise
        with self._lock:
            self._cache[cid] = result
            self._save_cache()
        return result

    def _head_path(self) -> str:
        if not self._min_witnesses:
            return "/v1/registry/checkpoint"
        ids = ",".join(key_id_for(k.to_base64()) for k in self._witness_keys)
        return f"/v1/registry/checkpoint/witnessed?min={self._min_witnesses}&key_ids={ids}"

    def _view(self, sep: str) -> tuple[str, Checkpoint | None]:
        """(query suffix, head) asking for proofs as of the newest witnessed head when this client
        requires witness cosignatures: the latest head usually has none yet, since witnesses run
        on a schedule.  ("", None) when it doesn't, so nothing changes for those clients."""
        if not self._min_witnesses:
            return "", None
        head = self.checkpoint()
        return f"{sep}tree_size={head.tree_size}", head

    @staticmethod
    def _served_head(data: dict, witnessed: Checkpoint | None) -> Checkpoint:
        """The head a response was served against; the witnessed head we already verified if it
        is the same tree (a server may attach a differently cosigned head of that size)."""
        cp = Checkpoint.from_dict(data)
        if witnessed is not None and (cp.tree_size, cp.root_hash) == (witnessed.tree_size, witnessed.root_hash):
            return witnessed
        return cp

    def _fetch(self, cid: str, now: float) -> LookupResult:
        view, witnessed = self._view("?")
        status, data = self._get_json(f"/v1/registry/creators/{urllib.parse.quote(cid)}{view}")
        if status == 404:
            similar = []
            if isinstance(data, dict) and isinstance(data.get("detail"), dict):
                similar = list(data["detail"].get("similar_creators", []))
            cp = self.checkpoint()
            return LookupResult(cid, None, cp.tree_size, now, similar_creators=similar,
                                trusted_attesters=self.trusted_attesters,
                                checkpoint_time=cp.timestamp, policy=self.policy, clock=self._clock)
        if status != 200 or not isinstance(data, dict):
            raise RegistryUnavailable(f"lookup {cid}: HTTP {status}")
        try:
            cp = self._served_head(data["checkpoint"], witnessed)
            entries = data["entries"]
        except (KeyError, TypeError, ValueError) as exc:
            raise RegistryVerificationError(f"malformed lookup response: {exc}") from exc
        with self._lock:
            self._accept_checkpoint(cp)
        state = self._replay(cid, entries, cp)
        parents = data.get("parent_identities")
        return LookupResult(cid, state, cp.tree_size, now,
                            similar_creators=list(data.get("similar_creators", [])),
                            parent_identities=[str(p) for p in parents] if isinstance(parents, list) else [],
                            trusted_attesters=self.trusted_attesters,
                            checkpoint_time=cp.timestamp, policy=self.policy, clock=self._clock)

    @staticmethod
    def _included(e: dict, cp: Checkpoint) -> tuple[int, bytes]:
        """(index, leaf) of a served entry after checking its inclusion proof against ``cp``."""
        index, leaf = int(e["index"]), b64d(e["leaf_b64"])
        verify_inclusion(leaf_hash(leaf), index, cp.tree_size,
                         [b64d(h) for h in e["inclusion_proof"]], cp.root_hash)
        return index, leaf

    @classmethod
    def _replay(cls, cid: str, entries: list, cp: Checkpoint,
                leaves: list[tuple[int, bytes]] | None = None) -> CreatorState:
        state: CreatorState | None = None
        last_index = -1
        try:
            for e in entries:
                index, leaf = cls._included(e, cp)
                if index <= last_index:
                    raise RegistryVerificationError("entries out of order")
                last_index = index
                state = apply_entry(state, leaf, index)
                if leaves is not None:
                    leaves.append((index, leaf))
        except (ProofError, RegistryError, KeyError, ValueError, TypeError) as exc:
            raise RegistryVerificationError(f"record verification failed for {cid}: {exc}") from exc
        if state is None or state.creator_id != cid:
            raise RegistryVerificationError("registry returned records for a different creator")
        return state

    # -- seal anchors ----------------------------------------------------------

    def find_anchor(self, creator_id: str, seal_digest: bytes, public_key_b64: str) -> AnchorInfo | None:
        """The earliest verified anchor of this seal (``registry.seal_hash``) by this key, or None
        if the registry has none.  Checks the tree head, every inclusion proof, the batch proof,
        and replays the creator's chain to confirm the key was active, and the identity fresh under
        this client's policy, when the anchor was logged (anchors made under a lapsed identity are
        skipped).  Raises RegistryVerificationError if the registry serves a proof that doesn't
        check out."""
        cid = normalize_creator_id(creator_id)
        view, witnessed = self._view("&")
        status, data = self._get_json(
            f"/v1/registry/anchors/{seal_digest.hex()}?creator_id={urllib.parse.quote(cid)}{view}")
        if status == 404:
            return None
        if status != 200 or not isinstance(data, dict):
            raise RegistryUnavailable(f"anchor lookup: HTTP {status}")
        try:
            cp = self._served_head(data["checkpoint"], witnessed)
            served_anchors, served_entries = data["anchors"], data["entries"]
        except (KeyError, TypeError, ValueError) as exc:
            raise RegistryVerificationError(f"malformed anchor response: {exc}") from exc
        with self._lock:
            self._accept_checkpoint(cp)
        return self._check_anchor_proofs(cid, cp, served_anchors, served_entries, seal_digest,
                                         public_key_b64)[0]

    def _check_anchor_proofs(self, cid: str, cp: Checkpoint, served_anchors: list, served_entries: list,
                             seal_digest: bytes, public_key_b64: str) -> tuple[AnchorInfo | None, CreatorState]:
        """(earliest anchor that counts, creator state as of ``cp``) from anchor and chain entries
        served against the already-accepted tree head ``cp``: every inclusion proof, the chain
        replay, and ``check_anchor`` for each anchor by this key.  Shared by ``find_anchor``
        (live lookups) and ``verify_bundle`` (proof bundles).  Raises RegistryVerificationError."""
        chain: list[tuple[int, bytes]] = []
        state = self._replay(cid, served_entries, cp, chain)
        kid = key_id_for(public_key_b64)
        for a in served_anchors:
            try:
                index, leaf = self._included(a, cp)
                if json.loads(leaf)["record"].get("key_id") != kid:
                    continue            # anchored by another key of this creator: doesn't count
                return check_anchor(chain, index, leaf, seal_digest, int(a["batch_index"]),
                                    [b64d(h) for h in a["batch_proof"]], public_key_b64,
                                    checkpoint_time=cp.timestamp, policy=self.policy), state
            except AnchorIdentityNotFresh:
                continue                # genuine, but logged under a lapsed identity: doesn't count
            except (ProofError, RegistryError, KeyError, ValueError, TypeError) as exc:
                raise RegistryVerificationError(f"anchor proof failed for {cid}: {exc}") from exc
        return None, state

    # -- "first signed by" (docs §4.15) -----------------------------------------

    def first_signed(self, manifest: object) -> "FirstSigned | None":
        """The earliest anchored manifest by *another* creator whose fingerprint matches this
        segment manifest, or None.  Sends only k-anonymous pHash prefixes
        (``fingerprint.query_prefixes``) and compares full hashes here.  Before reporting a
        match, its anchor is checked against the log (``find_anchor``), which tells the registry
        which candidate matched; and if this manifest's own anchor is among the candidates and
        came first, nothing is reported.  Evidence only: never changes a trust status."""
        from . import fingerprint as fp
        from .segments import SegmentManifest

        if not isinstance(manifest, SegmentManifest):
            return None
        from .buckets import fetch_paged, shorten

        prefixes = fp.query_prefixes(manifest)
        if not prefixes:
            return None
        chars = self.lookup_chars()
        status, data = fetch_paged(self._get_json, "/v1/fingerprints",
                                   [("prefix", p) for p in shorten(prefixes, chars)], "candidates")
        if status != 200:
            raise RegistryUnavailable(f"fingerprint lookup: HTTP {status}")
        own = normalize_creator_id(manifest.creator_id)
        own_seal = seal_hash(manifest).hex()
        candidates = sorted(fp.parse_candidates(data), key=lambda c: c["index"])
        own_index = None
        for c in candidates:
            if c["seal_hash"] != own_seal or c["creator_id"] != own:
                continue
            anchor = self.find_anchor(own, bytes.fromhex(own_seal), manifest.public_key_b64)
            own_index = anchor.index if anchor is not None else None
            break
        for c in candidates:
            if c["creator_id"] == own or c["seal_hash"] == own_seal:
                continue
            if not fp.matches(manifest, c["hashes"], c["hash_bits"]):
                continue
            anchor = self.find_anchor(c["creator_id"], bytes.fromhex(c["seal_hash"]), c["public_key_b64"])
            if anchor is None or (own_index is not None and anchor.index >= own_index):
                continue
            return fp.FirstSigned(anchor.creator_id, anchor.logged_at, anchor.index, anchor.seal_hash)
        return self._first_signed_by_frames(manifest, own, own_seal, own_index)

    def _first_signed_by_frames(self, manifest, own: str, own_seal: str,
                                own_index: int | None) -> "FirstSigned | None":
        """Phase 2 (roadmap #24, D6): the fingerprint sample sits at fixed shares of a video's
        length, so a trimmed re-sign samples other frames and phase 1 misses it.  The frame
        index has every 6th frame of published manifests, by position-free buckets: candidates
        by another creator are fetched by tag, must verify, must contain this manifest's sampled
        frames (``fingerprint.matches``), and their anchor must check out and come first.  A
        registry without the index (404) just gives no notice."""
        from . import fingerprint as fp
        from . import frame_index as fi
        from .manifest_lookup import fetch_candidates
        from .segments import SegmentManifest

        query = fi.full_query(manifest.all_phashes())
        if not query.buckets:
            return None
        from .buckets import fetch_paged

        chars = self.lookup_chars()
        status, data = fetch_paged(self._get_json, "/v1/fingerprints/frames", fi.lookup_params(query, chars), "rows")
        if status == 404:
            return None
        if status != 200:
            raise RegistryUnavailable(f"frame index lookup: HTTP {status}")
        mine = fp.sample(manifest)
        for cand in fi.rank(query, fi.parse_rows(data, buckets=set(query.buckets))):
            if cand.seal_hash == own_seal:
                continue
            for other in fetch_candidates(self.base_url, cand.video_tag, http_get=self._http_get, chars=chars):
                if not isinstance(other, SegmentManifest) or seal_hash(other).hex() != cand.seal_hash:
                    continue
                if normalize_creator_id(other.creator_id) == own or not other.verify().valid \
                        or not fp.matches(other, mine, manifest.hash_bits):
                    continue
                anchor = self.find_anchor(other.creator_id, bytes.fromhex(cand.seal_hash), other.public_key_b64)
                if anchor is None or (own_index is not None and anchor.index >= own_index):
                    continue
                return fp.FirstSigned(anchor.creator_id, anchor.logged_at, anchor.index, anchor.seal_hash)
        return None

    # -- proof bundles (offline anchored verification) -------------------------

    def verify_bundle(self, bundle: dict, seal_digest: bytes, public_key_b64: str, *,
                      offline: bool = False) -> "BundleCheck":
        """Check a proof bundle (``framemark.bundle``) for this seal and key, the way
        ``find_anchor`` checks a live answer: the tree head's signature against the pinned log key
        (and witness cosignatures, if this client requires them), every inclusion proof, the
        batch proof, and ``check_anchor`` over the bundled chain.

        Online (``offline=False``) the tree head must also be consistent with the newest one this
        client trusts (a consistency proof by tree size; the seal is never sent).  Offline only
        the signature is checked, plus "no second root for a tree size we have already seen".
        ``BundleCheck.anchor`` is None if the bundle's anchor doesn't count (signed by another
        key, or logged while the identity was not fresh).  Raises RegistryVerificationError for
        a bundle that fails a check (tampered, wrong log, another seal or creator), and
        RegistryUnavailable if the online consistency check can't reach the registry."""
        try:
            cid = normalize_creator_id(bundle["creator_id"])
            if bundle.get("format") != BUNDLE_FORMAT:
                raise ValueError(f"not a proof bundle (format {bundle.get('format')!r})")
            if str(bundle["seal_hash"]).lower() != seal_digest.hex():
                raise ValueError("bundle is for another seal")
            cp = Checkpoint.from_dict(bundle["checkpoint"])
            served_anchor = {**bundle["anchor_entry"], "batch_index": bundle["batch_index"],
                             "batch_proof": bundle["batch_proof"]}
            entries = bundle["entries"]
            if int(served_anchor["index"]) != int(bundle["index"]):
                raise ValueError("bundle receipt and anchor entry disagree")
        except (KeyError, TypeError, ValueError, RegistryError) as exc:
            raise RegistryVerificationError(f"malformed proof bundle: {exc}") from exc
        with self._lock:
            if offline:
                try:
                    cp.verify(self._log_key, origin=self._origin,
                              witness_keys=self._witness_keys, min_witnesses=self._min_witnesses)
                except ProofError as exc:
                    raise RegistryVerificationError(f"proof bundle: {exc}") from exc
                old = self._trusted
                if old is not None and old.tree_size == cp.tree_size and old.root_hash != cp.root_hash:
                    raise RegistryVerificationError("two different roots for the same tree size (split view)")
            else:
                self._accept_checkpoint(cp)
        anchor, state = self._check_anchor_proofs(cid, cp, [served_anchor], entries, seal_digest, public_key_b64)
        return BundleCheck(anchor, state, cp)

    # -- mirrors (registry longevity) ------------------------------------------

    @classmethod
    def from_mirror(cls, mirror_url: str, log_public_key_b64: str, **kwargs) -> "RegistryClient":
        """A client that reads a static mirror (``framemark mirror sync``) instead of the registry:
        a URL or a local directory.  Everything is verified exactly as for the registry itself
        (the head against the pinned log key and cached heads, every proof), so a mirror can't
        forge or roll back anything; see ``framemark.mirror``."""
        from .mirror import MirrorTransport

        transport = MirrorTransport(mirror_url, http_get=kwargs.pop("http_get", None))
        return cls(transport.base_url, log_public_key_b64, http_get=transport, **kwargs)

    def manifest_candidates(self, video_tag: int) -> list:
        """Segment manifests the registry (or the mirror this client reads) lists for
        ``video_tag`` (docs §4.14).  Untrusted: pass them to ``manifest_lookup.select_manifest``
        with a key check, which re-verifies each one.  [] if none or unreachable."""
        from .manifest_lookup import fetch_candidates
        return fetch_candidates(self.base_url, video_tag, http_get=self._http_get, chars=self.lookup_chars())

    def lookup_chars(self) -> int:
        """Hex digits of a 16-bit bucket that content lookups send (``framemark.buckets``):
        set by the anchor count of this client's verified local copy of the log
        (``framemark.local_log``), or the full bucket without one."""
        from .buckets import lookup_chars

        count = getattr(self._http_get, "anchored_seals", None)
        try:
            n = count() if callable(count) else None
        except Exception:          # no copy, or it can't be read: as before, the full bucket
            n = None
        return lookup_chars(n)

    @classmethod
    def with_local_log(cls, registry_url: str, log_public_key_b64: str, cache_dir: str | Path, *,
                       http_get: HttpGet | None = None, max_age: float = 3600.0, **kwargs) -> "RegistryClient":
        """A client whose key checks come from a verified copy of the log in ``cache_dir``
        (``framemark.local_log``), synced at most every ``max_age`` seconds, so verifying a
        video doesn't tell the registry whose it is.  Content lookups go to the registry, in
        k-anonymous buckets sized from that copy."""
        from .local_log import LocalLogTransport

        transport = LocalLogTransport(registry_url, cache_dir, log_public_key_b64, http_get=http_get,
                                      max_age=max_age, clock=kwargs.get("clock", time.time))
        return cls(registry_url, log_public_key_b64, http_get=transport, **kwargs)

    # -- full audit (monitors, mirrors) ---------------------------------------

    def audit(self, page_size: int = 500) -> dict[str, CreatorState]:
        """Download the whole log, rebuild the tree, check it matches the signed
        checkpoint, and replay every record.  Returns every creator's state."""
        cp = self.checkpoint()
        tree = MerkleTree()
        states: dict[str, CreatorState] = {}
        owners: dict[str, str] = {}
        start = 0
        while start < cp.tree_size:
            status, data = self._get_json(f"/v1/registry/entries?start={start}&limit={page_size}")
            if status != 200 or not isinstance(data, dict) or not data.get("entries"):
                raise RegistryUnavailable(f"entries from {start}: HTTP {status}")
            for e in data["entries"]:
                index = int(e["index"])
                if index != start:
                    raise RegistryVerificationError(f"expected entry {start}, got {index}")
                if index >= cp.tree_size:
                    break
                leaf = b64d(e["leaf_b64"])
                try:
                    record = json.loads(leaf)["record"]
                    cid = record["creator_id"]
                    states[cid] = apply_entry(states.get(cid), leaf, index, key_owner=owners.get)
                except (RegistryError, KeyError, ValueError) as exc:
                    raise RegistryVerificationError(f"entry {index} is invalid: {exc}") from exc
                for kid in states[cid].keys:
                    owners[kid] = cid
                tree.append(leaf_hash(leaf))
                start += 1
        if tree.root() != cp.root_hash:
            raise RegistryVerificationError("entries do not hash to the signed root")
        return states

    # -- persistent cache ----------------------------------------------------

    def _load_cache(self) -> None:
        if not self._cache_path or not self._cache_path.exists():
            return
        try:
            data = json.loads(self._cache_path.read_text())
            if data.get("log_key") != self._log_key.to_base64():
                return  # cache belongs to another log
            if data.get("checkpoint"):
                cp = Checkpoint.from_dict(data["checkpoint"])
                cp.verify(self._log_key)
                self._trusted = cp
            for cid, r in data.get("creators", {}).items():
                self._cache[cid] = LookupResult(
                    cid, CreatorState.from_dict(r["state"]) if r["state"] else None,
                    r["tree_size"], r["fetched_at"], similar_creators=r.get("similar_creators", []),
                    parent_identities=r.get("parent_identities", []),
                    checkpoint_time=int(r.get("checkpoint_time", 0)))
        except Exception:
            self._trusted, self._cache = None, {}

    def _save_cache(self) -> None:
        if not self._cache_path:
            return
        data = {
            "log_key": self._log_key.to_base64(),
            "checkpoint": self._trusted.to_dict() if self._trusted else None,
            "creators": {
                cid: {"state": r.state.to_dict() if r.state else None, "tree_size": r.tree_size,
                      "fetched_at": r.fetched_at, "similar_creators": r.similar_creators,
                      "parent_identities": r.parent_identities,
                      "checkpoint_time": r.checkpoint_time}
                for cid, r in self._cache.items()
            },
        }
        # The cache only saves lookups: a failed save must never fail a verify. Each save
        # writes its own temp file, so verifies running at the same time can't move one
        # another's file away (the last save wins, which is fine for a cache).
        tmp = None
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=self._cache_path.parent,
                                        prefix=self._cache_path.name + ".", suffix=".tmp")
            tmp = Path(name)
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(data))
            tmp.replace(self._cache_path)
        except OSError:
            if tmp is not None:
                tmp.unlink(missing_ok=True)


class RegistryResolver:
    """``KeyResolver`` backed by a verified registry lookup.

    ``resolve(creator_id)`` returns the newest active key.  ``key_status``
    tells ``VideoVerifier`` whether a specific key (e.g. the one embedded in a
    seal or manifest) belongs to the creator and whether it is active, retired
    or revoked.  Errors are recorded in ``last_error`` and treated as "unknown".
    """

    def __init__(self, client: RegistryClient, bundles: Sequence[dict] = ()) -> None:
        self.client = client
        self.last_error: Exception | None = None
        # Proof bundles (``framemark.bundle``) by seal hash: used instead of asking the registry
        # about a seal, and on their own when the registry can't be reached (``anchored_offline``).
        self._bundles: dict[str, dict] = {}
        # Creator states verified from bundles while offline, for ``identity()``.
        self._offline_states: dict[str, CreatorState] = {}
        for b in bundles:
            self.add_bundle(b)

    def add_bundle(self, bundle: dict) -> None:
        """Hold a proof bundle for its seal.  Nothing is trusted until ``anchor_status`` checks it."""
        if isinstance(bundle, dict) and bundle.get("format") == BUNDLE_FORMAT and isinstance(
                bundle.get("seal_hash"), str):
            self._bundles[bundle["seal_hash"].lower()] = bundle

    def _lookup(self, creator_id: str, force: bool = False) -> LookupResult | None:
        try:
            normalize_creator_id(creator_id)
        except RegistryError:
            return None
        try:
            return self.client.lookup(creator_id, force=force)
        except (RegistryUnavailable, RegistryVerificationError) as exc:
            # Keep an attack signal (e.g. a tampered proof bundle) over a later "unreachable".
            if not (isinstance(exc, RegistryUnavailable) and isinstance(self.last_error, RegistryVerificationError)):
                self.last_error = exc
            return None

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.client._clock(), tz=timezone.utc)

    def resolve(self, creator_id: str) -> CreatorPublicKey | None:
        """The newest active key that currently passes the freshness policy, else None."""
        result = self._lookup(creator_id)
        if result is None or result.state is None:
            return None
        now = self._now()
        for k in result.current().active_keys():
            if result.trust_status(k.public_key_b64, now) in TRUSTED_STATUSES:
                return CreatorPublicKey.from_base64(k.public_key_b64)
        return None

    def key_delegation(self, creator_id: str, public_key_b64: str) -> dict | None:
        """If this key is a delegate key: {"operator", "creator_id", "delegated_by", "expires_at",
        "scope"}.  Viewers should show "signed via <operator> for <creator>"."""
        result = self._lookup(creator_id)
        return result.delegation(public_key_b64) if result else None

    def similar_creators(self, creator_id: str) -> list[str]:
        """Registered creators whose names look like ``creator_id`` (``registry.skeleton``), from the
        same verified lookup the key check uses.  Verifiers show them as a lookalike warning next
        to "Signed by <creator>".  Empty if there are none or the lookup failed."""
        result = self._lookup(creator_id)
        return list(result.similar_creators) if result is not None else []

    def parent_identities(self, creator_id: str) -> list[str]:
        """Registered domains ``creator_id`` is a subdomain of. Verifiers say "a separate identity
        from <parent>; <parent> did not vouch for it" next to "Signed by <creator>"."""
        result = self._lookup(creator_id)
        return list(result.parent_identities) if result is not None else []

    def identity(self, creator_id: str) -> dict | None:
        """What to show viewers: display, level ('domain', 'account', 'organization', 'person'),
        verified_name.  None if unknown or the lookup failed (offline: from a verified proof
        bundle of this creator, if one was checked, as of its tree head)."""
        result = self._lookup(creator_id)
        if result is None:
            try:
                state = self._offline_states.get(normalize_creator_id(creator_id))
            except RegistryError:
                state = None
            if state is None:
                return None
            state = state.settled(self._now()).under_policy(self.client.trusted_attesters)
            return state.identity(set(self.client.trusted_attesters), now=self._now(), policy=self.client.policy)
        return result.identity()

    def anchor_status(self, creator_id: str, public_key_b64: str,
                      seal: object) -> tuple[str | None, AnchorInfo | None]:
        """Like ``key_status`` for one specific video (a ``VideoSeal``, a ``SegmentManifest``, or its
        ``seal_hash``), using its anchor (``registry.evaluate_key``): a revoked or expired key is
        still trusted ('anchored') and a retired one fully trusted ('retired') if the seal was
        anchored before the key's cut-off, and an anchored video whose identity has since lapsed
        is 'anchored_identity_stale' (trusted, with a note).  Only asks the registry about the
        seal when the key's status needs it (``ANCHOR_LOOKUP_STATUSES``), so verifying content
        from healthy keys never reveals what is being watched.

        With a proof bundle for this seal (``add_bundle``), the registry is never asked about the
        seal at all: the bundle's anchor is checked instead, against the live creator state, so a
        revocation logged after the bundle was made still counts.  If the registry can't be
        reached, the bundle alone decides: 'anchored_offline' (trusted, with a note; the anchor's
        ``checked_through`` is the bundle's tree head time) or the untrusted status the bundled
        chain shows (e.g. 'revoked' for a compromise known as of the bundle)."""
        digest = None
        if seal is not None:
            digest = seal if isinstance(seal, bytes) and len(seal) == 32 else seal_hash(seal)
        bundle = self._bundles.get(digest.hex()) if digest is not None else None
        self.last_error = None
        status = self.key_status(creator_id, public_key_b64)
        cached = self._cached(creator_id)
        unreachable = (isinstance(self.last_error, RegistryUnavailable) and status is None) or (
            cached is not None and cached.stale)
        if bundle is not None and unreachable and status in (None, "log_stale", *ANCHOR_LOOKUP_STATUSES):
            return self._offline_status(creator_id, public_key_b64, digest, bundle,  # type: ignore[arg-type]
                                        cached if cached is not None and cached.stale else None, status)
        if status not in ANCHOR_LOOKUP_STATUSES or digest is None:
            return status, None
        anchor = None
        try:
            if bundle is not None:
                try:
                    anchor = self.client.verify_bundle(bundle, digest, public_key_b64).anchor
                except RegistryUnavailable:
                    # Answer came from the cache and the registry just went away: the tree head's
                    # signature is enough, since the anchor is judged against that cached state.
                    anchor = self.client.verify_bundle(bundle, digest, public_key_b64, offline=True).anchor
            if anchor is None:
                anchor = self.client.find_anchor(creator_id, digest, public_key_b64)
        except (RegistryUnavailable, RegistryVerificationError) as exc:
            self.last_error = exc
            return status, None
        result = self._lookup(creator_id)
        if anchor is None or result is None:
            return status, None
        now = self._now()
        anchored = result.trust_status(public_key_b64, now, anchor=anchor)
        if anchored not in TRUSTED_STATUSES:
            # Anchored too late (status unchanged), or the log data isn't fresh (log_stale).
            return anchored, None
        return anchored, with_key_event(anchor, result.current(), public_key_b64)

    def _cached(self, creator_id: str) -> LookupResult | None:
        try:
            return self.client._cache.get(normalize_creator_id(creator_id))
        except RegistryError:
            return None

    def _offline_status(self, creator_id: str, public_key_b64: str, digest: bytes, bundle: dict,
                        cached: LookupResult | None, live_status: str | None) -> tuple[str | None, AnchorInfo | None]:
        """The registry is unreachable: decide from the proof bundle alone (plus a cached lookup,
        if it is newer than the bundle).  Same ``check_anchor`` / ``evaluate_key`` as online."""
        try:
            check = self.client.verify_bundle(bundle, digest, public_key_b64, offline=True)
        except (RegistryUnavailable, RegistryVerificationError) as exc:
            self.last_error = exc
            return None, None
        if check.anchor is None:
            return live_status, None
        state, through = check.state, check.checkpoint.timestamp
        if cached is not None and cached.state is not None and cached.tree_size > check.checkpoint.tree_size:
            state, through = cached.state, cached.checkpoint_time     # newer verified data we already hold
        now = self._now()
        current = state.settled(now).under_policy(self.client.trusted_attesters)
        status = evaluate_key(current, public_key_b64, policy=self.client.policy, now=now, anchor=check.anchor)
        if status not in TRUSTED_STATUSES:
            return status, None             # e.g. revoked for a compromise from before the anchor
        self._offline_states[state.creator_id] = state
        anchor = with_key_event(check.anchor, current, public_key_b64)
        through_iso = datetime.fromtimestamp(through, tz=timezone.utc).isoformat()
        return "anchored_offline", AnchorInfo(**{**anchor.to_dict(), "checked_through": through_iso})

    def key_status(self, creator_id: str, public_key_b64: str) -> str | None:
        """Trust status now: 'active' | 'retired' | 'delegated' (trusted) | 'revoked' | 'expired' | 'pending' |
        'disputed' | 'unregistered' | 'identity_stale' | 'identity_failed' | 'log_stale' |
        None (creator unknown or lookup failed).  See ``framemark.sdk.UNTRUSTED_STATUSES``."""
        result = self._lookup(creator_id)
        if result is None:
            return None
        status = result.trust_status(public_key_b64, self._now())
        local_copy = callable(getattr(self.client._http_get, "sync", None))
        if status in ("identity_stale", "identity_failed", "log_stale", "unregistered") \
                and (result.from_cache or local_copy):
            # Don't let a cached answer (or a local log copy up to an hour old, #26) condemn a
            # key: the owner may have re-verified, or added (rotated to, delegated) this key, since.
            fresh = self._lookup(creator_id, force=True)
            if fresh is not None:
                status = fresh.trust_status(public_key_b64, self._now())
        return status


# ---------------------------------------------------------------------------
# Signing side: anchor seals right after signing
# ---------------------------------------------------------------------------

HttpPost = Callable[[str, dict], "tuple[int, bytes]"]


def _urllib_post(url: str, payload: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "framemark-sdk/1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if hasattr(exc, "read") else b""


class AnchorRejected(Exception):
    """The registry refused the anchor (e.g. the key is revoked, expired or not registered)."""


def anchor_seals(registry_url: str, creator_id: str, key: CreatorKey, seals: Sequence[object],
                 *, http_post: HttpPost | None = None) -> list[dict]:
    """Anchor one or more freshly signed seals in a single ``anchor`` entry.

    ``seals``: ``VideoSeal`` or ``SegmentManifest`` objects (or 32-byte ``seal_hash`` digests) signed
    by ``key``; one batch may mix both.
    Returns one receipt per seal — ``{"seal_hash", "index", "logged_at", "batch_index",
    "batch_root", "batch_size", "batch_proof"}`` — which is the start of a proof bundle; keep it
    next to the manifest if you like.  Verifiers don't need it: they look anchors up by seal hash.
    Raises AnchorRejected or RegistryUnavailable.
    """
    digests = [s if isinstance(s, bytes) and len(s) == 32 else seal_hash(s) for s in seals]
    submission = make_anchor(creator_id, key, digests)
    try:
        status, body = (http_post or _urllib_post)(registry_url.rstrip("/") + "/v1/registry/entries", submission)
    except OSError as exc:
        raise RegistryUnavailable(str(exc)) from exc
    try:
        data = json.loads(body) if body else {}
    except json.JSONDecodeError:
        data = {}
    if status >= 500:
        raise RegistryUnavailable(f"registry returned HTTP {status}")
    if status >= 400:
        detail = data.get("detail", data) if isinstance(data, dict) else data
        raise AnchorRejected(detail.get("message", detail) if isinstance(detail, dict) else detail)
    return [{"seal_hash": d.hex(), "index": data["index"], "logged_at": data.get("logged_at"),
             "batch_index": i, "batch_root": submission["record"]["root"],
             "batch_size": submission["record"]["size"],
             "batch_proof": [b64e(h) for h in anchor_proof(digests, i)]}
            for i, d in enumerate(digests)]


def publish_fingerprint(registry_url: str, manifest: object, *,
                        http_post: HttpPost | None = None) -> bool:
    """After anchoring a segment manifest: hand it to the registry's fingerprint index
    (``POST /v1/fingerprints``, docs §4.15), which keeps a sample of its pHashes so later
    re-signed copies by other creators can be spotted.  True if indexed.  Raises
    RegistryUnavailable if the registry can't be reached; anything else returns False."""
    from .segments import SegmentManifest

    if not isinstance(manifest, SegmentManifest):
        return False
    try:
        status, _ = (http_post or _urllib_post)(registry_url.rstrip("/") + "/v1/fingerprints",
                                                {"manifest": manifest.to_compact()})
    except OSError as exc:
        raise RegistryUnavailable(str(exc)) from exc
    if status >= 500:
        raise RegistryUnavailable(f"registry returned HTTP {status}")
    return status == 200
