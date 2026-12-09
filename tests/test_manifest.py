import pytest
import numpy as np
from PIL import Image

from framemark import CreatorKey, FrameSigner, VideoManifest, VideoSeal


def _random_frame(seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 255, (240, 320, 3), dtype=np.uint8))


def _build_manifest(key: CreatorKey, n_frames: int = 20) -> VideoManifest:
    signer = FrameSigner(key, "alice", "vid-manifest-test")
    sigs = [signer.sign_frame(_random_frame(i), i, i / 30) for i in range(n_frames)]
    seal = VideoSeal.create(key, sigs)
    return VideoManifest(
        creator_id="alice",
        video_id="vid-manifest-test",
        creator_public_key_b64=key.public_key.to_base64(),
        frames=sigs,
        seal=seal,
    )


@pytest.fixture
def manifest_and_key():
    key = CreatorKey.generate()
    return _build_manifest(key), key


# ---------------------------------------------------------------------------
# Frame-level verification (unchanged behaviour)
# ---------------------------------------------------------------------------

def test_verify_all_valid(manifest_and_key):
    manifest, key = manifest_and_key
    results = manifest.verify_all(key.public_key)
    assert all(r.valid for r in results)
    assert all(r.chain_valid for r in results)


def test_wrong_key_fails_all(manifest_and_key):
    manifest, _ = manifest_and_key
    wrong_key = CreatorKey.generate()
    results = manifest.verify_all(wrong_key.public_key)
    assert not any(r.valid for r in results)


def test_removed_frame_breaks_chain(manifest_and_key):
    manifest, key = manifest_and_key
    manifest.frames.pop(5)
    results = manifest.verify_all(key.public_key)
    assert all(r.valid and r.chain_valid for r in results[:5])
    assert not all(r.chain_valid for r in results[5:])


def test_reordered_frames_breaks_chain(manifest_and_key):
    manifest, key = manifest_and_key
    manifest.frames[3], manifest.frames[4] = manifest.frames[4], manifest.frames[3]
    assert not manifest.is_chain_intact(key.public_key)


# ---------------------------------------------------------------------------
# VideoSeal unit tests
# ---------------------------------------------------------------------------

def test_seal_valid_for_intact_video(manifest_and_key):
    manifest, key = manifest_and_key
    assert manifest.verify_seal(key.public_key)


def test_seal_wrong_key_fails(manifest_and_key):
    manifest, _ = manifest_and_key
    wrong_key = CreatorKey.generate()
    assert not manifest.verify_seal(wrong_key.public_key)


def test_seal_detects_end_trimming(manifest_and_key):
    manifest, key = manifest_and_key
    # Remove last 5 frames — chain is still intact for the remaining frames,
    # but the seal must catch this.
    manifest.frames = manifest.frames[:-5]
    assert not manifest.verify_seal(key.public_key)


def test_seal_detects_beginning_trim_via_chain(manifest_and_key):
    manifest, key = manifest_and_key
    # Remove first 3 frames — chain breaks at the new first frame.
    manifest.frames = manifest.frames[3:]
    assert not manifest.is_chain_intact(key.public_key)


def test_seal_detects_middle_removal(manifest_and_key):
    manifest, key = manifest_and_key
    manifest.frames.pop(10)
    # Chain breaks and seal's total_frames no longer matches.
    assert not manifest.verify_seal(key.public_key)
    assert not manifest.is_chain_intact(key.public_key)


def test_is_chain_intact_requires_valid_seal(manifest_and_key):
    manifest, key = manifest_and_key
    # Trim end — frames verify fine individually, but is_chain_intact must fail.
    manifest.frames = manifest.frames[:-1]
    assert not manifest.is_chain_intact(key.public_key)


def test_seal_roundtrip_via_dict(manifest_and_key):
    manifest, key = manifest_and_key
    seal = manifest.seal
    recovered = VideoSeal.from_dict(seal.to_dict())
    assert recovered.total_frames == seal.total_frames
    assert recovered.final_chain_hash == seal.final_chain_hash
    assert recovered.signature == seal.signature


# ---------------------------------------------------------------------------
# Save / load
# ---------------------------------------------------------------------------

def test_save_and_load_roundtrip(manifest_and_key, tmp_path):
    manifest, key = manifest_and_key
    path = tmp_path / "video.manifest.json"

    manifest.save(path)
    loaded = VideoManifest.load(path)

    assert loaded.creator_id == manifest.creator_id
    assert loaded.video_id == manifest.video_id
    assert loaded.creator_public_key_b64 == manifest.creator_public_key_b64
    assert len(loaded.frames) == len(manifest.frames)
    assert loaded.seal.signature == manifest.seal.signature
    assert loaded.seal.total_frames == manifest.seal.total_frames
    assert loaded.seal.final_chain_hash == manifest.seal.final_chain_hash

    for orig, restored in zip(manifest.frames, loaded.frames):
        assert orig.signature == restored.signature
        assert orig.prev_hash == restored.prev_hash


def test_loaded_manifest_is_valid(manifest_and_key, tmp_path):
    manifest, key = manifest_and_key
    path = tmp_path / "video.manifest.json"
    manifest.save(path)

    loaded = VideoManifest.load(path)
    assert loaded.is_chain_intact(key.public_key)
