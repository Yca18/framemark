import json
from dataclasses import dataclass
from pathlib import Path

from .frame import GENESIS_PREV_HASH, FrameSignature, FrameVerifier, VerificationResult, VideoSeal
from .keys import CreatorPublicKey


@dataclass
class VideoManifest:
    """Complete record of all frame signatures and the video-level seal."""
    creator_id: str
    video_id: str
    creator_public_key_b64: str
    frames: list[FrameSignature]
    seal: VideoSeal

    def save(self, path: str | Path) -> None:
        data = {
            "creator_id": self.creator_id,
            "video_id": self.video_id,
            "creator_public_key": self.creator_public_key_b64,
            "frame_count": len(self.frames),
            "frames": [f.to_dict() for f in self.frames],
            "seal": self.seal.to_dict(),
        }
        Path(path).write_text(json.dumps(data, indent=2))

    @classmethod
    def load(cls, path: str | Path) -> "VideoManifest":
        data = json.loads(Path(path).read_text())
        return cls(
            creator_id=data["creator_id"],
            video_id=data["video_id"],
            creator_public_key_b64=data["creator_public_key"],
            frames=[FrameSignature.from_dict(f) for f in data["frames"]],
            seal=VideoSeal.from_dict(data["seal"]),
        )

    def verify_all(self, public_key: CreatorPublicKey) -> list[VerificationResult]:
        """Verify every frame's signature and chain integrity in order."""
        verifier = FrameVerifier(public_key)
        results = []
        prev_hash = GENESIS_PREV_HASH

        for frame_sig in self.frames:
            result = verifier.verify_signature(frame_sig, expected_prev_hash=prev_hash)
            results.append(result)
            # Keep threading the chain even on failure so subsequent frames
            # report chain_valid=False (broken) rather than None (unchecked).
            prev_hash = frame_sig.chain_hash() if result.valid else b"\xff" * 16

        return results

    def verify_seal(self, public_key: CreatorPublicKey) -> bool:
        """Check the video-level seal: signature, total frame count, and terminal chain hash."""
        return self.seal.verify(public_key, self.frames)

    def is_chain_intact(self, public_key: CreatorPublicKey) -> bool:
        """Returns True only if every frame signature is valid, the chain is unbroken,
        and the video seal is valid (proving no frames were trimmed from the end)."""
        frame_results = self.verify_all(public_key)
        frames_ok = all(r.valid and r.chain_valid for r in frame_results)
        return frames_ok and self.verify_seal(public_key)
