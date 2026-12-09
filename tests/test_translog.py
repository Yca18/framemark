"""Merkle tree, inclusion/consistency proofs and signed checkpoints."""

import hashlib

import pytest

from framemark.keys import CreatorKey
from framemark.translog import (
    EMPTY_ROOT,
    Checkpoint,
    MerkleTree,
    ProofError,
    leaf_hash,
    node_hash,
    verify_consistency,
    verify_inclusion,
)


def _tree(n: int) -> MerkleTree:
    return MerkleTree([leaf_hash(f"entry-{i}".encode()) for i in range(n)])


def test_empty_and_small_roots():
    assert MerkleTree().root() == EMPTY_ROOT == hashlib.sha256(b"").digest()
    a, b, c = (leaf_hash(x) for x in (b"a", b"b", b"c"))
    assert MerkleTree([a]).root() == a
    assert MerkleTree([a, b]).root() == node_hash(a, b)
    # RFC 6962: split at the largest power of two < n → ((a,b),c)
    assert MerkleTree([a, b, c]).root() == node_hash(node_hash(a, b), c)


def test_rfc6962_leaf_and_node_domain_separation():
    assert leaf_hash(b"") == hashlib.sha256(b"\x00").digest()
    assert node_hash(b"x", b"y") == hashlib.sha256(b"\x01xy").digest()


def test_root_of_prefix_unchanged_by_appends():
    t = _tree(5)
    r5 = t.root()
    t.append(leaf_hash(b"more"))
    assert t.root(5) == r5
    assert t.root() != r5


@pytest.mark.parametrize("n", range(1, 34))
def test_all_inclusion_proofs_verify(n):
    t = _tree(n)
    root = t.root()
    for m in range(n):
        verify_inclusion(t.leaf(m), m, n, t.inclusion_proof(m), root)


@pytest.mark.parametrize("n", range(1, 34))
def test_all_consistency_proofs_verify(n):
    t = _tree(n)
    for m in range(0, n + 1):
        verify_consistency(m, n, t.consistency_proof(m, n), t.root(m), t.root(n))


def test_inclusion_rejects_wrong_leaf_index_or_root():
    t = _tree(11)
    proof = t.inclusion_proof(4)
    with pytest.raises(ProofError):
        verify_inclusion(t.leaf(5), 4, 11, proof, t.root())
    with pytest.raises(ProofError):
        verify_inclusion(t.leaf(4), 5, 11, proof, t.root())
    with pytest.raises(ProofError):
        verify_inclusion(t.leaf(4), 4, 11, proof, t.root(10))
    with pytest.raises(ProofError):
        verify_inclusion(t.leaf(4), 4, 11, proof[:-1], t.root())
    with pytest.raises(ProofError):
        verify_inclusion(t.leaf(4), 11, 11, proof, t.root())


def test_consistency_rejects_rewritten_history():
    t = _tree(9)
    forked = MerkleTree([t.leaf(i) for i in range(6)] + [leaf_hash(b"evil")] + [t.leaf(i) for i in range(7, 9)])
    proof = forked.consistency_proof(7, 9)
    with pytest.raises(ProofError):
        verify_consistency(7, 9, proof, t.root(7), forked.root(9))
    with pytest.raises(ProofError):
        verify_consistency(9, 7, [], t.root(9), t.root(7))
    with pytest.raises(ProofError):
        verify_consistency(5, 5, [], t.root(5), t.root(6))


def test_checkpoint_sign_verify_and_roundtrip():
    log = CreatorKey.generate()
    t = _tree(7)
    cp = Checkpoint.create("test-log", 7, t.root(), log, timestamp=1700000000)
    cp.verify(log.public_key, origin="test-log")
    again = Checkpoint.from_dict(cp.to_dict())
    again.verify(log.public_key)
    assert again.body() == b"test-log\n7\n" + __import__("base64").b64encode(t.root()) + b"\n1700000000\n"


def test_checkpoint_rejects_wrong_key_origin_or_tampering():
    log = CreatorKey.generate()
    cp = Checkpoint.create("test-log", 3, _tree(3).root(), log)
    with pytest.raises(ProofError):
        cp.verify(CreatorKey.generate().public_key)
    with pytest.raises(ProofError):
        cp.verify(log.public_key, origin="other-log")
    cp.tree_size = 4
    with pytest.raises(ProofError):
        cp.verify(log.public_key)


def test_checkpoint_witness_threshold():
    log, w1, w2 = (CreatorKey.generate() for _ in range(3))
    cp = Checkpoint.create("test-log", 3, _tree(3).root(), log)
    witnesses = [w1.public_key, w2.public_key]
    with pytest.raises(ProofError):
        cp.verify(log.public_key, witness_keys=witnesses, min_witnesses=1)
    cp.add_signature(w1)
    cp.verify(log.public_key, witness_keys=witnesses, min_witnesses=1)
    with pytest.raises(ProofError):
        cp.verify(log.public_key, witness_keys=witnesses, min_witnesses=2)
