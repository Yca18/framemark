"""
SDK tests.

Signed video fixtures are built in-process using the core library rather than
shelling out to the CLI, so tests stay fast and self-contained.
"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from framemark import (
    CreatorKey,
    FrameSigner,
    VideoManifest,
    VideoSeal,
)
from framemark.sdk import (
    FrameFailure,
    FrameVerifyResult,
    KeyStore,
    StreamVerifier,
    VerifyResult,
    VerifyStatus,
    VideoVerifier,
)
from framemark.qr import make_seal_frame, overlay_qr_on_frame


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _solid_frame(color: tuple[int, int, int] = (30, 80, 120), w: int = 640, h: int = 360) -> Image.Image:
    return Image.new("RGB", (w, h), color=color)


def _write_signed_video(
    path: Path,
    manifest_path: Path,
    creator_key: CreatorKey,
    creator_id: str = "alice",
    video_id: str = "test-video",
    n_frames: int = 10,
    fps: float = 10.0,
    w: int = 640,
    h: int = 360,
    position: str = "bottom-right",
) -> None:
    """Write a synthetic signed MP4 and companion manifest."""
    signer = FrameSigner(creator_key, creator_id, video_id)
    colors = [(30, 80, 120), (80, 30, 120), (30, 120, 80)]

    # Pass 1: collect signatures and compute seal.
    sigs = []
    for i in range(n_frames):
        pil = Image.new("RGB", (w, h), color=colors[i % len(colors)])
        sigs.append(signer.sign_frame(pil, i, i / fps))

    seal = VideoSeal.create(creator_key, sigs)

    # Pass 2: write seal frame first, then overlaid content frames.
    signer.reset()
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (w, h))

    seal_pil = make_seal_frame(seal, w, h, position=position)
    writer.write(cv2.cvtColor(np.array(seal_pil), cv2.COLOR_RGB2BGR))

    for i in range(n_frames):
        pil = Image.new("RGB", (w, h), color=colors[i % len(colors)])
        sig = signer.sign_frame(pil, i, i / fps)
        overlaid = overlay_qr_on_frame(pil, sig, position=position, box_size=4)
        writer.write(cv2.cvtColor(np.array(overlaid), cv2.COLOR_RGB2BGR))

    writer.release()

    VideoManifest(
        creator_id=creator_id,
        video_id=video_id,
        creator_public_key_b64=creator_key.public_key.to_base64(),
        frames=sigs,
        seal=seal,
    ).save(manifest_path)


@pytest.fixture
def creator_key():
    return CreatorKey.generate()


@pytest.fixture
def signed_video(tmp_path, creator_key):
    video = tmp_path / "test.mp4"
    manifest = tmp_path / "test.manifest.json"
    _write_signed_video(video, manifest, creator_key)
    return video, manifest, creator_key


@pytest.fixture
def store(creator_key):
    s = KeyStore()
    s.add("alice", creator_key.public_key)
    return s


@pytest.fixture
def verifier(store):
    return VideoVerifier(store)


# ---------------------------------------------------------------------------
# KeyStore
# ---------------------------------------------------------------------------

class TestKeyStore:
    def test_add_and_resolve(self, creator_key):
        store = KeyStore()
        store.add("alice", creator_key.public_key)
        assert store.resolve("alice") is not None
        assert store.resolve("bob") is None

    def test_add_from_base64(self, creator_key):
        store = KeyStore()
        store.add_from_base64("alice", creator_key.public_key.to_base64())
        assert store.resolve("alice") is not None

    def test_add_from_pem(self, creator_key):
        store = KeyStore()
        store.add_from_pem("alice", creator_key.public_key.to_pem())
        assert store.resolve("alice") is not None

    def test_add_from_pem_file(self, creator_key, tmp_path):
        pub_path = tmp_path / "alice.pub.pem"
        creator_key.public_key.save(pub_path)
        store = KeyStore()
        store.add_from_pem_file("alice", pub_path)
        assert store.resolve("alice") is not None

    def test_from_dict(self, creator_key):
        store = KeyStore.from_dict({"alice": creator_key.public_key.to_base64()})
        assert "alice" in store
        assert len(store) == 1

    def test_contains_and_len(self, creator_key):
        store = KeyStore()
        assert len(store) == 0
        assert "alice" not in store
        store.add("alice", creator_key.public_key)
        assert len(store) == 1
        assert "alice" in store

    def test_implements_key_resolver_protocol(self, store):
        from framemark.sdk import KeyResolver
        assert isinstance(store, KeyResolver)


# ---------------------------------------------------------------------------
# VerifyResult / VerifyStatus
# ---------------------------------------------------------------------------

class TestVerifyResult:
    def test_valid_property(self):
        r = VerifyResult(status=VerifyStatus.VALID)
        assert r.valid is True
        assert r.unverified is False

    def test_invalid_property(self):
        r = VerifyResult(status=VerifyStatus.INVALID)
        assert r.valid is False
        assert r.unverified is False

    def test_unverified_property(self):
        r = VerifyResult(status=VerifyStatus.UNVERIFIED)
        assert r.valid is False
        assert r.unverified is True


# ---------------------------------------------------------------------------
# VideoVerifier — manifest path
# ---------------------------------------------------------------------------

class TestVerifyManifest:
    def test_valid_manifest_passes(self, verifier, signed_video):
        _, manifest, _ = signed_video
        result = verifier.verify_manifest(manifest)
        assert result.valid
        assert result.status == VerifyStatus.VALID
        assert result.creator_id == "alice"
        assert result.video_id == "test-video"
        assert result.frame_count == 10
        assert result.seal_valid is True
        assert result.failures == []

    def test_unknown_creator_returns_unverified(self, signed_video):
        _, manifest, _ = signed_video
        empty_store = KeyStore()
        result = VideoVerifier(empty_store).verify_manifest(manifest)
        assert result.status == VerifyStatus.UNVERIFIED
        assert result.creator_id == "alice"

    def test_wrong_key_returns_invalid(self, signed_video):
        _, manifest, _ = signed_video
        wrong_key = CreatorKey.generate()
        wrong_store = KeyStore()
        wrong_store.add("alice", wrong_key.public_key)
        result = VideoVerifier(wrong_store).verify_manifest(manifest)
        assert result.status == VerifyStatus.INVALID
        assert len(result.failures) > 0

    def test_end_trimming_returns_invalid(self, verifier, signed_video, tmp_path):
        _, manifest, _ = signed_video
        data = json.loads(manifest.read_text())
        data["frames"] = data["frames"][:-3]
        tampered = tmp_path / "tampered.manifest.json"
        tampered.write_text(json.dumps(data))

        result = verifier.verify_manifest(tampered)
        assert result.status == VerifyStatus.INVALID
        assert result.seal_valid is False
        assert any(f.reason == "invalid_seal" for f in result.failures)

    def test_mid_removal_returns_invalid(self, verifier, signed_video, tmp_path):
        _, manifest, _ = signed_video
        data = json.loads(manifest.read_text())
        data["frames"].pop(4)
        tampered = tmp_path / "tampered.manifest.json"
        tampered.write_text(json.dumps(data))

        result = verifier.verify_manifest(tampered)
        assert result.status == VerifyStatus.INVALID
        assert any(f.reason == "broken_chain" for f in result.failures)

    def test_failures_list_identifies_bad_frame(self, verifier, signed_video, tmp_path):
        _, manifest, _ = signed_video
        data = json.loads(manifest.read_text())
        # Corrupt the signature of frame 6.
        data["frames"][6]["signature"] = "00" * 64
        tampered = tmp_path / "tampered.manifest.json"
        tampered.write_text(json.dumps(data))

        result = verifier.verify_manifest(tampered)
        assert result.status == VerifyStatus.INVALID
        bad_frames = {f.frame_number for f in result.failures}
        assert 6 in bad_frames


# ---------------------------------------------------------------------------
# VideoVerifier — video path (auto-discovery)
# ---------------------------------------------------------------------------

class TestVerifyVideo:
    def test_auto_discovers_manifest(self, verifier, signed_video):
        video, manifest, _ = signed_video
        # manifest is alongside the video, so verify_video should find it.
        result = verifier.verify_video(video)
        assert result.valid

    def test_explicit_manifest_path(self, verifier, signed_video):
        video, manifest, _ = signed_video
        result = verifier.verify_video(video, manifest_path=manifest)
        assert result.valid

    def test_no_manifest_falls_back_to_visual(self, verifier, signed_video, tmp_path):
        video, _, _ = signed_video
        # Copy video to a location where there is no companion manifest.
        import shutil
        orphan = tmp_path / "sub" / "orphan.mp4"
        orphan.parent.mkdir()
        shutil.copy(video, orphan)

        result = verifier.verify_video(orphan)
        # Visual path: valid frames + embedded seal frame is now checked.
        assert result.valid
        assert result.seal_valid is True

    def test_unknown_creator_in_visual_path_returns_unverified(self, signed_video, tmp_path):
        video, _, _ = signed_video
        import shutil
        orphan = tmp_path / "orphan.mp4"
        shutil.copy(video, orphan)

        empty_store = KeyStore()
        result = VideoVerifier(empty_store).verify_video(orphan)
        assert result.status == VerifyStatus.UNVERIFIED


# ---------------------------------------------------------------------------
# StreamVerifier — real-time frame checking
# ---------------------------------------------------------------------------

class TestStreamVerifier:
    def _signed_frames(self, creator_key, n=5, position="bottom-right"):
        """Return list of (PIL_frame_with_qr, FrameSignature) tuples."""
        signer = FrameSigner(creator_key, "alice", "stream-test")
        out = []
        for i in range(n):
            pil = Image.new("RGB", (640, 360), color=(30 + i * 20, 80, 120))
            sig = signer.sign_frame(pil, i, i / 10.0)
            overlaid = overlay_qr_on_frame(pil, sig, position=position, box_size=4)
            out.append(overlaid)
        return out

    def test_valid_sequence_passes(self, creator_key):
        store = KeyStore()
        store.add("alice", creator_key.public_key)
        sv = StreamVerifier(store)

        frames = self._signed_frames(creator_key)
        for frame in frames:
            result = sv.verify_frame(frame)
            assert result.valid, f"frame failed: {result.reason}"

    def test_chain_break_detected(self, creator_key):
        store = KeyStore()
        store.add("alice", creator_key.public_key)
        sv = StreamVerifier(store)

        frames = self._signed_frames(creator_key, n=6)
        # Verify frames 0-2 normally.
        for f in frames[:3]:
            sv.verify_frame(f)

        # Skip frame 3 and present frame 4 — chain should break.
        result = sv.verify_frame(frames[4])
        assert not result.valid
        assert result.reason == "broken_chain"

    def test_unknown_creator_fails_gracefully(self, creator_key):
        empty_store = KeyStore()
        sv = StreamVerifier(empty_store)
        frames = self._signed_frames(creator_key)
        result = sv.verify_frame(frames[0])
        assert not result.valid
        assert "unknown_creator" in result.reason

    def test_reset_restarts_chain(self, creator_key):
        store = KeyStore()
        store.add("alice", creator_key.public_key)
        sv = StreamVerifier(store)

        frames = self._signed_frames(creator_key)
        for f in frames:
            sv.verify_frame(f)

        # After reset, a fresh sequence should pass from genesis again.
        sv.reset()
        new_frames = self._signed_frames(creator_key)
        for f in new_frames:
            result = sv.verify_frame(f)
            assert result.valid, f"frame failed after reset: {result.reason}"

    def test_stream_verifier_via_video_verifier(self, creator_key):
        store = KeyStore()
        store.add("alice", creator_key.public_key)
        vv = VideoVerifier(store)
        sv = vv.stream_verifier()
        assert isinstance(sv, StreamVerifier)

    def test_frame_result_fields(self, creator_key):
        store = KeyStore()
        store.add("alice", creator_key.public_key)
        sv = StreamVerifier(store)
        frames = self._signed_frames(creator_key)

        result = sv.verify_frame(frames[0])
        assert result.valid
        assert result.creator_id == "alice"
        assert result.video_id == "stream-test"
        assert result.frame_number == 0
        assert result.chain_valid is True
        assert result.reason is None
