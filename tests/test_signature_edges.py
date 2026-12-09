"""Edge cases of the core's signature and proof checks that the feature tests don't reach:
trimmed or re-labelled videos (``frame.VideoSeal``, ``FrameVerifier``), short or padded Merkle
proofs, and witness counting on signed tree heads (``translog``).
"""

from __future__ import annotations

import struct

import pytest
from PIL import Image

from framemark.frame import GENESIS_PREV_HASH, FrameSignature, FrameSigner, FrameVerifier, VideoSeal
from framemark.keys import CreatorKey
from framemark.manifest import VideoManifest
from framemark.translog import (
    Checkpoint,
    MerkleTree,
    ProofError,
    key_id_for,
    leaf_hash,
    verify_consistency,
    verify_inclusion,
)


def _frames(key: CreatorKey, n: int = 4, creator: str = "example.com", video: str = "v1"):
    signer = FrameSigner(key, creator, video)
    return [signer.sign_frame(Image.new("RGB", (32, 32), (i * 40, 10, 200 - i * 30)), i, i / 30)
            for i in range(n)]


# ---------------------------------------------------------------------------
# Video seal: trimming, padding, wrong signer
# ---------------------------------------------------------------------------

def test_seal_refuses_a_trimmed_or_padded_frame_list():
    key = CreatorKey.generate()
    frames = _frames(key)
    seal = VideoSeal.create(key, frames)
    assert seal.verify(key.public_key, frames)
    assert not seal.verify(key.public_key, frames[:-1])                     # tail trimmed
    assert not seal.verify(key.public_key, frames + _frames(key, 1))        # frame appended
    resigned = FrameSigner(key, "example.com", "v1")
    resigned._prev_hash = frames[-2].chain_hash()
    swapped = resigned.sign_frame(Image.new("RGB", (32, 32), (0, 255, 0)), 3, 0.5)   # retimed
    assert swapped.signature != frames[-1].signature
    assert not seal.verify(key.public_key, frames[:-1] + [swapped])          # last frame replaced


def test_seal_refuses_a_last_frame_from_another_video_with_the_same_count():
    key = CreatorKey.generate()
    frames, other = _frames(key), _frames(key, video="v2")
    seal = VideoSeal.create(key, frames)
    assert not seal.verify(key.public_key, frames[:-1] + other[-1:])


def test_seal_refuses_the_wrong_signer_and_tampered_fields():
    key, other = CreatorKey.generate(), CreatorKey.generate()
    frames = _frames(key)
    seal = VideoSeal.create(key, frames)
    assert not seal.verify(other.public_key, frames)
    relabelled = VideoSeal(**{**seal.__dict__, "creator_id": "evil.example"})
    assert not relabelled.verify(key.public_key, frames)


def test_standalone_seal_check_refuses_mismatches_and_forgeries():
    key, other = CreatorKey.generate(), CreatorKey.generate()
    frames = _frames(key)
    seal = VideoSeal.create(key, frames)
    final = frames[-1].chain_hash()
    assert seal.verify_standalone(key.public_key, len(frames), final)
    assert not seal.verify_standalone(key.public_key, len(frames) - 1, final)
    assert not seal.verify_standalone(key.public_key, len(frames), None)     # chain never read
    assert not seal.verify_standalone(key.public_key, len(frames), b"\x00" * 16)
    assert not seal.verify_standalone(other.public_key, len(frames), final)
    flipped = VideoSeal(**{**seal.__dict__, "signature": bytes([seal.signature[0] ^ 1]) + seal.signature[1:]})
    assert not flipped.verify_standalone(key.public_key, len(frames), final)


def test_seal_of_no_frames_is_refused():
    with pytest.raises(ValueError, match="empty"):
        VideoSeal.create(CreatorKey.generate(), [])


def test_payloads_with_the_wrong_version_byte_are_refused():
    key = CreatorKey.generate()
    frames = _frames(key, 1)
    seal = VideoSeal.create(key, frames)
    with pytest.raises(ValueError, match="version"):
        FrameSignature.from_bytes(b"\x02" + frames[0].to_bytes()[1:])
    with pytest.raises(ValueError, match="version"):
        VideoSeal.from_bytes(b"\x01" + seal.to_bytes()[1:])


def test_old_seal_without_an_embedded_key_still_reads_and_verifies():
    """VideoSeal 0x02 written before the public key was embedded (64 bytes after the hash)."""
    key = CreatorKey.generate()
    frames = _frames(key)
    seal = VideoSeal.create(key, frames)
    new = seal.to_bytes()
    old = new[: len(new) - 96] + new[-64:]
    parsed = VideoSeal.from_bytes(old)
    assert parsed.public_key_b64 == "" and parsed.signature == seal.signature
    assert parsed.verify(key.public_key, frames)


def test_manifest_with_one_tampered_frame_breaks_the_chain_after_it():
    key = CreatorKey.generate()
    frames = _frames(key, 5)
    bad = FrameSignature(**{**frames[2].__dict__, "timestamp": 99.0})
    manifest = VideoManifest("example.com", "v1", key.public_key.to_base64(),
                             frames[:2] + [bad] + frames[3:], VideoSeal.create(key, frames))
    results = manifest.verify_all(key.public_key)
    assert [r.valid for r in results] == [True, True, False, True, True]
    assert results[3].chain_valid is False
    assert not manifest.is_chain_intact(key.public_key)


def test_frame_signature_cannot_be_reattributed_by_resplitting_its_fields():
    key = CreatorKey.generate()
    fs = _frames(key, 6, creator="victim.example", video="v1")[5]
    tail = (struct.pack(">I", fs.frame_number) + struct.pack(">d", fs.timestamp)
            + struct.pack(">Q", fs.perceptual_hash) + fs.prev_hash)
    assert tail[0] == 0          # frame_number < 2**24: its first byte doubles as a separator
    rest = tail[1:]
    forged = FrameSignature(
        creator_id="victim.example\x00v1", video_id="",
        frame_number=struct.unpack(">I", rest[:4])[0], timestamp=struct.unpack(">d", rest[4:12])[0],
        perceptual_hash=struct.unpack(">Q", rest[12:20])[0], prev_hash=rest[20:], signature=fs.signature)
    assert (forged.creator_id, forged.frame_number) != (fs.creator_id, fs.frame_number)
    assert not FrameVerifier(key.public_key).verify_signature(forged).valid


@pytest.mark.parametrize("creator,video", [("victim.example\x00v1", "x"), ("victim.example", "v\x00")])
def test_signer_refuses_ids_containing_nul(creator, video):
    with pytest.raises(ValueError, match="NUL"):
        FrameSigner(CreatorKey.generate(), creator, video)


def test_wrong_length_prev_hash_is_invalid_not_trusted():
    key = CreatorKey.generate()
    fs = _frames(key, 1)[0]
    for prev in (fs.prev_hash[:15], fs.prev_hash + b"\x00"):
        r = FrameVerifier(key.public_key).verify_signature(
            FrameSignature(fs.creator_id, fs.video_id, fs.frame_number, fs.timestamp,
                           fs.perceptual_hash, prev, fs.signature))
        assert not r.valid and "prev_hash" in r.error


def test_frame_verifier_reports_a_broken_chain_and_a_wrong_image():
    key = CreatorKey.generate()
    frames = _frames(key, 2)
    v = FrameVerifier(key.public_key)
    assert v.verify_signature(frames[0], expected_prev_hash=GENESIS_PREV_HASH).chain_valid is True
    assert v.verify_signature(frames[1], expected_prev_hash=GENESIS_PREV_HASH).chain_valid is False
    noise = Image.effect_noise((32, 32), 120).convert("RGB")
    assert v.verify_signature(frames[0], image=noise).phash_match is False


# ---------------------------------------------------------------------------
# Merkle proofs: sizes, short and padded proofs
# ---------------------------------------------------------------------------

def _tree(n: int) -> MerkleTree:
    return MerkleTree([leaf_hash(bytes([i])) for i in range(n)])


def test_tree_refuses_out_of_range_sizes_and_indexes():
    t = _tree(5)
    for call in (lambda: t.root(6), lambda: t.root(-1), lambda: t.inclusion_proof(5),
                 lambda: t.inclusion_proof(0, 6), lambda: t.consistency_proof(4, 3),
                 lambda: t.consistency_proof(1, 9)):
        with pytest.raises(ValueError):
            call()


def test_inclusion_proof_with_a_padding_hash_is_refused():
    t = _tree(4)
    proof = t.inclusion_proof(1)
    with pytest.raises(ProofError, match="too long"):
        verify_inclusion(t.leaf(1), 1, 4, proof + [b"\x00" * 32], t.root())
    with pytest.raises(ProofError):
        verify_inclusion(t.leaf(1), 1, 4, proof[:-1], t.root())
    with pytest.raises(ProofError, match="out of range"):
        verify_inclusion(t.leaf(1), -1, 4, proof, t.root())


@pytest.mark.parametrize("first,second", [(3, 7), (4, 8), (5, 6), (1, 2)])
def test_consistency_proof_with_a_padding_hash_or_truncated_is_refused(first, second):
    t = _tree(second)
    proof = t.consistency_proof(first, second)
    with pytest.raises(ProofError):
        verify_consistency(first, second, proof + [b"\x11" * 32], t.root(first), t.root(second))
    with pytest.raises(ProofError):
        verify_consistency(first, second, proof[:-1], t.root(first), t.root(second))
    with pytest.raises(ProofError):
        verify_consistency(first, second, [], t.root(first), t.root(second))


def test_consistency_from_the_empty_tree_takes_no_proof():
    t = _tree(3)
    verify_consistency(0, 3, [], t.root(0), t.root())
    with pytest.raises(ProofError, match="empty tree"):
        verify_consistency(0, 3, [t.root()], t.root(0), t.root())


def test_consistency_refuses_a_shrinking_tree_or_a_padded_same_size_proof():
    t = _tree(4)
    with pytest.raises(ProofError, match="shrank"):
        verify_consistency(4, 3, [], t.root(4), t.root(3))
    with pytest.raises(ProofError, match="same-size"):
        verify_consistency(4, 4, [t.root()], t.root(), t.root())


# ---------------------------------------------------------------------------
# Signed tree heads: wrong key, tampered fields, witness counting
# ---------------------------------------------------------------------------

def _head(log_key: CreatorKey, *witnesses: CreatorKey) -> Checkpoint:
    cp = Checkpoint.create("test-registry", 5, _tree(5).root(), log_key, timestamp=1_700_000_000)
    for w in witnesses:
        cp.add_signature(w)
    return cp


@pytest.mark.parametrize("field,value", [("tree_size", 6), ("timestamp", 1_700_000_001),
                                         ("root_hash", b"\x00" * 32), ("origin", "other")])
def test_tree_head_with_a_tampered_field_fails(field, value):
    log = CreatorKey.generate()
    cp = _head(log)
    setattr(cp, field, value)
    with pytest.raises(ProofError, match="not signed by the pinned log key"):
        cp.verify(log.public_key)


def test_tree_head_signature_listed_under_the_log_key_id_but_made_by_another_key_fails():
    log, impostor = CreatorKey.generate(), CreatorKey.generate()
    cp = _head(impostor)
    cp.signatures[0]["key_id"] = _head(log).signatures[0]["key_id"]
    with pytest.raises(ProofError):
        cp.verify(log.public_key)
    cp.signatures[0]["sig"] = "not base64!"
    with pytest.raises(ProofError):
        cp.verify(log.public_key)


def test_tree_head_needs_distinct_valid_witnesses():
    log, w1, w2, stranger = (CreatorKey.generate() for _ in range(4))
    cp = _head(log, w1, stranger)
    cp.verify(log.public_key, witness_keys=[w1.public_key, w2.public_key], min_witnesses=1)
    with pytest.raises(ProofError, match="1 witness cosignatures, need 2"):
        cp.verify(log.public_key, witness_keys=[w1.public_key, w2.public_key], min_witnesses=2)


def test_one_witness_listed_twice_or_the_log_key_does_not_count_as_two():
    log, w1 = CreatorKey.generate(), CreatorKey.generate()
    cp = _head(log, w1)
    with pytest.raises(ProofError):
        cp.verify(log.public_key, witness_keys=[w1.public_key, w1.public_key], min_witnesses=2)
    with pytest.raises(ProofError):
        _head(log).verify(log.public_key, witness_keys=[log.public_key], min_witnesses=1)


@pytest.mark.parametrize("junk", [
    {"sig": "AAAA"},                                    # not a signature
    {"sig": None},                                      # wrong type
    {},                                                 # no sig at all
])
def test_a_junk_entry_under_a_real_key_id_does_not_hide_the_real_signature(junk):
    """Whoever relays a head can add entries to ``signatures``.  A junk entry carrying the log's
    (or a witness's) key id, placed first, must not make a genuinely signed head fail."""
    log, w1 = CreatorKey.generate(), CreatorKey.generate()
    cp = _head(log, w1)
    for key in (log, w1):
        kid = key_id_for(key.public_key.to_base64())
        cp.signatures.insert(0, {"key_id": kid, **junk})
    cp.verify(log.public_key, witness_keys=[w1.public_key], min_witnesses=1)


def test_a_head_with_only_junk_under_the_log_key_id_still_fails():
    log = CreatorKey.generate()
    cp = _head(log)
    cp.signatures = [{"key_id": key_id_for(log.public_key.to_base64()), "sig": "AAAA"}]
    with pytest.raises(ProofError, match="not signed by the pinned log key"):
        cp.verify(log.public_key)
