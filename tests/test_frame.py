import pytest
import numpy as np
from PIL import Image

from framemark import (
    CreatorKey,
    FrameSignature,
    FrameSigner,
    FrameVerifier,
)
from framemark.frame import GENESIS_PREV_HASH


def _random_frame(w: int = 320, h: int = 240, seed: int | None = None) -> Image.Image:
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    return Image.fromarray(arr)


@pytest.fixture
def key():
    return CreatorKey.generate()


@pytest.fixture
def signer(key):
    return FrameSigner(key, creator_id="alice", video_id="vid-001")


def test_sign_returns_correct_metadata(signer):
    frame = _random_frame(seed=0)
    sig = signer.sign_frame(frame, frame_number=0, timestamp=0.0)

    assert sig.creator_id == "alice"
    assert sig.video_id == "vid-001"
    assert sig.frame_number == 0
    assert sig.timestamp == 0.0
    assert sig.prev_hash == GENESIS_PREV_HASH
    assert len(sig.signature) == 64


def test_first_frame_uses_genesis_hash(signer):
    frame = _random_frame(seed=1)
    sig = signer.sign_frame(frame, 0, 0.0)
    assert sig.prev_hash == GENESIS_PREV_HASH


def test_second_frame_chains_to_first(signer):
    f0 = _random_frame(seed=0)
    f1 = _random_frame(seed=1)
    sig0 = signer.sign_frame(f0, 0, 0.0)
    sig1 = signer.sign_frame(f1, 1, 1 / 30)
    assert sig1.prev_hash == sig0.chain_hash()


def test_verify_valid_frame(key, signer):
    frame = _random_frame(seed=2)
    sig = signer.sign_frame(frame, 0, 0.0)

    verifier = FrameVerifier(key.public_key)
    result = verifier.verify_signature(sig, image=frame, expected_prev_hash=GENESIS_PREV_HASH)

    assert result.valid
    assert result.chain_valid is True
    assert result.phash_match is True
    assert result.creator_id == "alice"


def test_verify_chain_across_multiple_frames(key):
    signer = FrameSigner(key, "alice", "vid-002")
    verifier = FrameVerifier(key.public_key)

    prev_hash = GENESIS_PREV_HASH
    for i in range(10):
        frame = _random_frame(seed=i)
        sig = signer.sign_frame(frame, i, i / 30)
        result = verifier.verify_signature(sig, expected_prev_hash=prev_hash)
        assert result.valid
        assert result.chain_valid is True
        prev_hash = sig.chain_hash()


def test_wrong_key_fails(signer):
    wrong_key = CreatorKey.generate()
    frame = _random_frame(seed=3)
    sig = signer.sign_frame(frame, 0, 0.0)

    verifier = FrameVerifier(wrong_key.public_key)
    result = verifier.verify_signature(sig)
    assert not result.valid
    assert result.error is not None


def test_tampered_frame_detected_via_phash(key, signer):
    original = _random_frame(seed=4)
    sig = signer.sign_frame(original, 0, 0.0)

    # A completely different image should exceed the Hamming distance threshold.
    different = _random_frame(seed=99)
    verifier = FrameVerifier(key.public_key)
    result = verifier.verify_signature(sig, image=different)
    assert result.valid          # cryptographic signature is still valid
    assert result.phash_match is False  # but content doesn't match


def test_broken_chain_detected(key):
    signer = FrameSigner(key, "alice", "vid-003")
    verifier = FrameVerifier(key.public_key)

    frames = [_random_frame(seed=i) for i in range(3)]
    sigs = [signer.sign_frame(f, i, float(i)) for i, f in enumerate(frames)]

    # Verify frame 2 against frame 0's chain hash (skipping frame 1).
    wrong_prev = sigs[0].chain_hash()
    result = verifier.verify_signature(sigs[2], expected_prev_hash=wrong_prev)
    assert result.valid          # signature is valid
    assert result.chain_valid is False  # but chain is broken


def test_reset_restarts_genesis_hash(key):
    signer = FrameSigner(key, "alice", "vid-004")
    frame = _random_frame(seed=5)
    signer.sign_frame(frame, 0, 0.0)  # advances chain

    signer.reset()
    sig = signer.sign_frame(frame, 0, 0.0)
    assert sig.prev_hash == GENESIS_PREV_HASH


def test_frame_signature_bytes_roundtrip(signer):
    frame = _random_frame(seed=6)
    sig = signer.sign_frame(frame, 42, 1.4)

    recovered = FrameSignature.from_bytes(sig.to_bytes())
    assert recovered.creator_id == sig.creator_id
    assert recovered.video_id == sig.video_id
    assert recovered.frame_number == sig.frame_number
    assert recovered.timestamp == sig.timestamp
    assert recovered.perceptual_hash == sig.perceptual_hash
    assert recovered.prev_hash == sig.prev_hash
    assert recovered.signature == sig.signature


def test_frame_signature_dict_roundtrip(signer):
    frame = _random_frame(seed=7)
    sig = signer.sign_frame(frame, 0, 0.0)

    recovered = FrameSignature.from_dict(sig.to_dict())
    assert recovered.signature == sig.signature
    assert recovered.prev_hash == sig.prev_hash
