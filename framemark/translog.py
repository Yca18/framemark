"""
framemark.translog — append-only Merkle transparency log primitives.

Implements the tree hashing, inclusion proofs and consistency proofs from
RFC 6962 / RFC 9162 (the scheme used by Certificate Transparency and Sigstore
Rekor), plus signed checkpoints in the spirit of the C2SP tlog-checkpoint
format.  Pure stdlib + ``cryptography``; no I/O.

    leaf hash  = SHA-256(0x00 || entry)
    node hash  = SHA-256(0x01 || left || right)
"""

from __future__ import annotations

import base64
import hashlib
import time
from dataclasses import dataclass, field
from typing import Sequence

from .keys import CreatorKey, CreatorPublicKey
from .exceptions import InvalidSignatureError


class ProofError(Exception):
    """A Merkle proof or checkpoint failed verification."""


# ---------------------------------------------------------------------------
# Hashing
# ---------------------------------------------------------------------------

def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


EMPTY_ROOT = hashlib.sha256(b"").digest()


def _split(n: int) -> int:
    """Largest power of two strictly smaller than n (n >= 2)."""
    k = 1
    while k << 1 < n:
        k <<= 1
    return k


class MerkleTree:
    """In-memory Merkle tree over a list of leaf hashes.

    Subtree hashes over ``[start, end)`` never change once ``end`` is within the
    tree (the log is append-only), so they are memoised.
    """

    def __init__(self, leaf_hashes: Sequence[bytes] = ()) -> None:
        self._leaves: list[bytes] = list(leaf_hashes)
        self._cache: dict[tuple[int, int], bytes] = {}

    def __len__(self) -> int:
        return len(self._leaves)

    def append(self, lh: bytes) -> int:
        self._leaves.append(lh)
        return len(self._leaves) - 1

    def leaf(self, index: int) -> bytes:
        return self._leaves[index]

    def _mth(self, start: int, end: int) -> bytes:
        n = end - start
        if n == 0:
            return EMPTY_ROOT
        if n == 1:
            return self._leaves[start]
        key = (start, end)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        k = _split(n)
        h = node_hash(self._mth(start, start + k), self._mth(start + k, end))
        self._cache[key] = h
        return h

    def root(self, size: int | None = None) -> bytes:
        size = len(self._leaves) if size is None else size
        self._check_size(size)
        return self._mth(0, size)

    def _check_size(self, size: int) -> None:
        if not 0 <= size <= len(self._leaves):
            raise ValueError(f"tree size {size} out of range (have {len(self._leaves)})")

    def inclusion_proof(self, index: int, size: int | None = None) -> list[bytes]:
        size = len(self._leaves) if size is None else size
        self._check_size(size)
        if not 0 <= index < size:
            raise ValueError(f"leaf index {index} not in tree of size {size}")
        return self._path(index, 0, size)

    def _path(self, m: int, start: int, end: int) -> list[bytes]:
        n = end - start
        if n == 1:
            return []
        k = _split(n)
        if m < k:
            return self._path(m, start, start + k) + [self._mth(start + k, end)]
        return self._path(m - k, start + k, end) + [self._mth(start, start + k)]

    def consistency_proof(self, first: int, second: int | None = None) -> list[bytes]:
        second = len(self._leaves) if second is None else second
        self._check_size(second)
        if not 0 <= first <= second:
            raise ValueError(f"invalid consistency range {first}..{second}")
        if first == 0 or first == second:
            return []
        return self._subproof(first, 0, second, True)

    def _subproof(self, m: int, start: int, end: int, complete: bool) -> list[bytes]:
        n = end - start
        if m == n:
            return [] if complete else [self._mth(start, end)]
        k = _split(n)
        if m <= k:
            return self._subproof(m, start, start + k, complete) + [self._mth(start + k, end)]
        return self._subproof(m - k, start + k, end, False) + [self._mth(start, start + k)]


# ---------------------------------------------------------------------------
# Proof verification (RFC 9162 §2.1.3.2 and §2.1.4.2)
# ---------------------------------------------------------------------------

def verify_inclusion(
    leaf: bytes, index: int, tree_size: int, proof: Sequence[bytes], root: bytes
) -> None:
    """Raise ProofError unless ``leaf`` (a leaf hash) is at ``index`` in the tree with ``root``."""
    if not 0 <= index < tree_size:
        raise ProofError("leaf index out of range")
    fn, sn, r = index, tree_size - 1, leaf
    for p in proof:
        if sn == 0:
            raise ProofError("inclusion proof too long")
        if fn & 1 or fn == sn:
            r = node_hash(p, r)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = node_hash(r, p)
        fn >>= 1
        sn >>= 1
    if sn != 0 or r != root:
        raise ProofError("inclusion proof does not match root")


def verify_consistency(
    first: int, second: int, proof: Sequence[bytes], first_root: bytes, second_root: bytes
) -> None:
    """Raise ProofError unless the tree of size ``first`` is a prefix of the tree of size ``second``."""
    if first > second:
        raise ProofError("tree shrank (first > second)")
    if first == second:
        if proof or first_root != second_root:
            raise ProofError("same-size trees with different roots")
        return
    if first == 0:
        if proof:
            raise ProofError("non-empty proof from empty tree")
        return
    if not proof:
        raise ProofError("empty consistency proof")
    path = list(proof)
    if first & (first - 1) == 0:  # exact power of two
        path = [first_root] + path
    fn, sn = first - 1, second - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = path[0]
    for c in path[1:]:
        if sn == 0:
            raise ProofError("consistency proof too long")
        if fn & 1 or fn == sn:
            fr = node_hash(c, fr)
            sr = node_hash(c, sr)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            sr = node_hash(sr, c)
        fn >>= 1
        sn >>= 1
    if sn != 0 or fr != first_root or sr != second_root:
        raise ProofError("consistency proof does not match roots")


# ---------------------------------------------------------------------------
# Signed checkpoints
# ---------------------------------------------------------------------------

def b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


def b64d(s: str) -> bytes:
    return base64.b64decode(s, validate=True)


def key_id_for(public_key_b64: str) -> str:
    """Hex SHA-256 of the raw Ed25519 public key bytes."""
    return hashlib.sha256(b64d(public_key_b64)).hexdigest()


@dataclass
class Checkpoint:
    """A signed tree head: ``origin``, ``tree_size``, ``root_hash``, ``timestamp``.

    ``signatures[0]`` is the log's own signature; any further entries are
    witness cosignatures over the same body.
    """
    origin: str
    tree_size: int
    root_hash: bytes
    timestamp: int
    signatures: list[dict] = field(default_factory=list)  # [{"key_id", "sig"}]

    def body(self) -> bytes:
        return (
            f"{self.origin}\n{self.tree_size}\n{b64e(self.root_hash)}\n{self.timestamp}\n"
        ).encode()

    @classmethod
    def create(cls, origin: str, tree_size: int, root_hash: bytes, log_key: CreatorKey,
               timestamp: int | None = None) -> "Checkpoint":
        cp = cls(origin, tree_size, root_hash, int(timestamp if timestamp is not None else time.time()))
        cp.add_signature(log_key)
        return cp

    def add_signature(self, key: CreatorKey) -> None:
        self.signatures.append({
            "key_id": key_id_for(key.public_key.to_base64()),
            "sig": b64e(key.sign(self.body())),
        })

    def _has_valid_sig(self, pub: CreatorPublicKey) -> bool:
        """True if any entry under ``pub``'s key id is a valid signature.  Every matching entry is
        tried: whoever relays a head can add entries, and a junk one placed first must not hide
        the real signature."""
        kid = key_id_for(pub.to_base64())
        body = self.body()
        for s in self.signatures:
            if not isinstance(s, dict) or s.get("key_id") != kid:
                continue
            sig = s.get("sig")
            if not isinstance(sig, str):
                continue
            try:
                pub.verify(b64d(sig), body)
                return True
            except (InvalidSignatureError, ValueError):
                continue
        return False

    def verify(
        self,
        log_key: CreatorPublicKey,
        *,
        origin: str | None = None,
        witness_keys: Sequence[CreatorPublicKey] = (),
        min_witnesses: int = 0,
    ) -> None:
        """Raise ProofError unless signed by ``log_key`` (and ≥ ``min_witnesses`` witnesses)."""
        if origin is not None and self.origin != origin:
            raise ProofError(f"checkpoint origin {self.origin!r} != expected {origin!r}")
        if not self._has_valid_sig(log_key):
            raise ProofError("checkpoint not signed by the pinned log key")
        if min_witnesses:
            # Count distinct witnesses, never the log itself: a key listed twice, or the log key
            # listed as a witness, must not stand in for an independent cosignature.
            log_kid = key_id_for(log_key.to_base64())
            distinct = {key_id_for(w.to_base64()): w for w in witness_keys}
            distinct.pop(log_kid, None)
            n = sum(1 for w in distinct.values() if self._has_valid_sig(w))
            if n < min_witnesses:
                raise ProofError(f"checkpoint has {n} witness cosignatures, need {min_witnesses}")

    def to_dict(self) -> dict:
        return {
            "origin": self.origin,
            "tree_size": self.tree_size,
            "root_hash": b64e(self.root_hash),
            "timestamp": self.timestamp,
            "signatures": list(self.signatures),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Checkpoint":
        return cls(
            origin=d["origin"],
            tree_size=int(d["tree_size"]),
            root_hash=b64d(d["root_hash"]),
            timestamp=int(d["timestamp"]),
            signatures=[dict(s) for s in d.get("signatures", [])],
        )
