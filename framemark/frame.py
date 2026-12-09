import base64
import hashlib
import struct
from dataclasses import dataclass

import imagehash
from PIL import Image

from .exceptions import InvalidSignatureError
from .keys import CreatorKey, CreatorPublicKey

# Sentinel prev_hash value used for the first frame of every video.
GENESIS_PREV_HASH = bytes(16)

# Maximum Hamming distance between two pHashes considered "same content".
PHASH_MATCH_THRESHOLD = 10


def _canonical_payload(
    creator_id: str,
    video_id: str,
    frame_number: int,
    timestamp: float,
    phash: int,
    prev_hash: bytes,
) -> bytes:
    """Deterministic byte encoding of frame metadata — this is what gets signed."""
    return (
        creator_id.encode("utf-8") + b"\x00"
        + video_id.encode("utf-8") + b"\x00"
        + struct.pack(">I", frame_number)
        + struct.pack(">d", timestamp)
        + struct.pack(">Q", phash)
        + prev_hash
    )


def _framing_error(creator_id: str, video_id: str, prev_hash: bytes) -> str | None:
    """Why these fields can't be signed or trusted, or None.  The signed payload separates
    ``creator_id`` and ``video_id`` with NUL and ends with a fixed 16-byte ``prev_hash``, so a
    NUL inside an id, or a ``prev_hash`` of another length, would let the same bytes be re-split
    into different fields that the same signature covers.  Checked instead of changing the
    signed format, which existing videos rely on."""
    if "\x00" in creator_id or "\x00" in video_id:
        return "creator_id and video_id must not contain NUL"
    if len(prev_hash) != len(GENESIS_PREV_HASH):
        return f"prev_hash must be {len(GENESIS_PREV_HASH)} bytes, got {len(prev_hash)}"
    return None


def _compute_phash(image: Image.Image) -> int:
    return int(str(imagehash.phash(image)), 16)


def _chain_hash(signature: bytes) -> bytes:
    """16-byte chain link: first 16 bytes of SHA-256 of a signature."""
    return hashlib.sha256(signature).digest()[:16]


@dataclass
class FrameSignature:
    creator_id: str
    video_id: str
    frame_number: int
    timestamp: float
    perceptual_hash: int   # 64-bit pHash of the frame content
    prev_hash: bytes       # 16-byte link to the previous frame's signature
    signature: bytes       # 64-byte Ed25519 signature

    def chain_hash(self) -> bytes:
        """Hash of this signature, used as prev_hash in the next frame."""
        return _chain_hash(self.signature)

    def to_bytes(self) -> bytes:
        """Compact binary encoding for QR embedding."""
        creator_b = self.creator_id.encode("utf-8")
        video_b = self.video_id.encode("utf-8")
        return (
            b"\x01"                            # version byte
            + bytes([len(creator_b)]) + creator_b
            + bytes([len(video_b)]) + video_b
            + struct.pack(">I", self.frame_number)
            + struct.pack(">d", self.timestamp)
            + struct.pack(">Q", self.perceptual_hash)
            + self.prev_hash
            + self.signature
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "FrameSignature":
        if data[0] != 1:
            raise ValueError(f"Unknown framemark version: {data[0]}")
        offset = 1

        creator_len = data[offset]; offset += 1
        creator_id = data[offset:offset + creator_len].decode("utf-8"); offset += creator_len

        video_len = data[offset]; offset += 1
        video_id = data[offset:offset + video_len].decode("utf-8"); offset += video_len

        frame_number = struct.unpack(">I", data[offset:offset + 4])[0]; offset += 4
        timestamp = struct.unpack(">d", data[offset:offset + 8])[0]; offset += 8
        phash = struct.unpack(">Q", data[offset:offset + 8])[0]; offset += 8
        prev_hash = data[offset:offset + 16]; offset += 16
        signature = data[offset:offset + 64]

        return cls(creator_id, video_id, frame_number, timestamp, phash, prev_hash, signature)

    def to_dict(self) -> dict:
        return {
            "creator_id": self.creator_id,
            "video_id": self.video_id,
            "frame_number": self.frame_number,
            "timestamp": self.timestamp,
            "perceptual_hash": self.perceptual_hash,
            "prev_hash": self.prev_hash.hex(),
            "signature": self.signature.hex(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "FrameSignature":
        return cls(
            creator_id=d["creator_id"],
            video_id=d["video_id"],
            frame_number=d["frame_number"],
            timestamp=d["timestamp"],
            perceptual_hash=d["perceptual_hash"],
            prev_hash=bytes.fromhex(d["prev_hash"]),
            signature=bytes.fromhex(d["signature"]),
        )


@dataclass
class VideoSeal:
    """Video-level signature that commits to the total frame count and terminal chain hash.

    Without this, an attacker could silently trim frames from the end of the video
    while leaving all remaining frame signatures valid.

    ``public_key_b64`` embeds the creator's Ed25519 public key so that viewers
    can self-authenticate without receiving the key out-of-band.
    """
    creator_id: str
    video_id: str
    total_frames: int
    final_chain_hash: bytes  # chain_hash() of the last FrameSignature
    public_key_b64: str      # base64-encoded Ed25519 public key (32 bytes)
    signature: bytes         # 64-byte Ed25519 signature over the fields above

    @staticmethod
    def _canonical_payload(
        creator_id: str,
        video_id: str,
        total_frames: int,
        final_chain_hash: bytes,
    ) -> bytes:
        return (
            creator_id.encode("utf-8") + b"\x00"
            + video_id.encode("utf-8") + b"\x00"
            + struct.pack(">I", total_frames)
            + final_chain_hash
        )

    @classmethod
    def create(cls, private_key: "CreatorKey", frames: "list[FrameSignature]") -> "VideoSeal":
        if not frames:
            raise ValueError("Cannot seal an empty frame list")
        last = frames[-1]
        final_hash = last.chain_hash()
        payload = cls._canonical_payload(
            last.creator_id, last.video_id, len(frames), final_hash
        )
        return cls(
            creator_id=last.creator_id,
            video_id=last.video_id,
            total_frames=len(frames),
            final_chain_hash=final_hash,
            public_key_b64=private_key.public_key.to_base64(),
            signature=private_key.sign(payload),
        )

    def verify(self, public_key: "CreatorPublicKey", frames: "list[FrameSignature]") -> bool:
        """Returns True only if the signature is valid, frame count matches,
        and the terminal chain hash links to the last frame."""
        if len(frames) != self.total_frames:
            return False
        if frames[-1].chain_hash() != self.final_chain_hash:
            return False
        payload = self._canonical_payload(
            self.creator_id, self.video_id, self.total_frames, self.final_chain_hash
        )
        try:
            public_key.verify(self.signature, payload)
            return True
        except InvalidSignatureError:
            return False

    def verify_standalone(
        self,
        public_key: "CreatorPublicKey",
        total_frames: int,
        final_chain_hash: bytes | None,
    ) -> bool:
        """Verify the seal given externally-derived frame count and chain hash.

        Used by the visual verification path where the frame list is not retained.
        """
        if total_frames != self.total_frames:
            return False
        if final_chain_hash is None or final_chain_hash != self.final_chain_hash:
            return False
        payload = self._canonical_payload(
            self.creator_id, self.video_id, self.total_frames, self.final_chain_hash
        )
        try:
            public_key.verify(self.signature, payload)
            return True
        except InvalidSignatureError:
            return False

    def to_bytes(self) -> bytes:
        """Compact binary encoding for QR embedding in the seal frame."""
        creator_b = self.creator_id.encode("utf-8")
        video_b = self.video_id.encode("utf-8")
        key_raw = base64.b64decode(self.public_key_b64) if self.public_key_b64 else bytes(32)
        return (
            b"\x02"                                      # version byte
            + struct.pack(">H", len(creator_b)) + creator_b
            + struct.pack(">H", len(video_b)) + video_b
            + struct.pack(">I", self.total_frames)
            + self.final_chain_hash                      # 16 bytes
            + key_raw                                    # 32 bytes — Ed25519 public key
            + self.signature                             # 64 bytes
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "VideoSeal":
        if data[0] != 2:
            raise ValueError(f"Not a VideoSeal payload (version byte {data[0]})")
        offset = 1

        creator_len = struct.unpack(">H", data[offset:offset + 2])[0]; offset += 2
        creator_id = data[offset:offset + creator_len].decode("utf-8"); offset += creator_len

        video_len = struct.unpack(">H", data[offset:offset + 2])[0]; offset += 2
        video_id = data[offset:offset + video_len].decode("utf-8"); offset += video_len

        total_frames = struct.unpack(">I", data[offset:offset + 4])[0]; offset += 4
        final_chain_hash = data[offset:offset + 16]; offset += 16

        # Public key: 32 bytes present in new format; absent in old (96 vs 64 remaining bytes).
        remaining = len(data) - offset
        if remaining >= 96:
            key_raw = data[offset:offset + 32]; offset += 32
            public_key_b64 = base64.b64encode(key_raw).decode("ascii")
        else:
            public_key_b64 = ""

        signature = data[offset:offset + 64]

        return cls(
            creator_id=creator_id,
            video_id=video_id,
            total_frames=total_frames,
            final_chain_hash=final_chain_hash,
            public_key_b64=public_key_b64,
            signature=signature,
        )

    def to_dict(self) -> dict:
        return {
            "creator_id": self.creator_id,
            "video_id": self.video_id,
            "total_frames": self.total_frames,
            "final_chain_hash": self.final_chain_hash.hex(),
            "public_key_b64": self.public_key_b64,
            "signature": self.signature.hex(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "VideoSeal":
        return cls(
            creator_id=d["creator_id"],
            video_id=d["video_id"],
            total_frames=d["total_frames"],
            final_chain_hash=bytes.fromhex(d["final_chain_hash"]),
            public_key_b64=d.get("public_key_b64", ""),
            signature=bytes.fromhex(d["signature"]),
        )


@dataclass
class VerificationResult:
    valid: bool
    creator_id: str | None = None
    video_id: str | None = None
    frame_number: int | None = None
    # None means "not checked" (no previous sig or image provided)
    chain_valid: bool | None = None
    phash_match: bool | None = None
    error: str | None = None


class FrameSigner:
    """Signs frames sequentially, maintaining chain state between calls."""

    def __init__(self, private_key: CreatorKey, creator_id: str, video_id: str):
        error = _framing_error(creator_id, video_id, GENESIS_PREV_HASH)
        if error:
            raise ValueError(error)
        self._key = private_key
        self.creator_id = creator_id
        self.video_id = video_id
        self._prev_hash: bytes = GENESIS_PREV_HASH

    def sign_frame(self, image: Image.Image, frame_number: int, timestamp: float) -> FrameSignature:
        phash = _compute_phash(image)
        payload = _canonical_payload(
            self.creator_id, self.video_id, frame_number, timestamp, phash, self._prev_hash
        )
        signature = self._key.sign(payload)

        frame_sig = FrameSignature(
            creator_id=self.creator_id,
            video_id=self.video_id,
            frame_number=frame_number,
            timestamp=timestamp,
            perceptual_hash=phash,
            prev_hash=self._prev_hash,
            signature=signature,
        )
        self._prev_hash = frame_sig.chain_hash()
        return frame_sig

    def reset(self) -> None:
        """Reset chain state to start a new video."""
        self._prev_hash = GENESIS_PREV_HASH


class FrameVerifier:
    """Verifies individual frame signatures against a creator's public key."""

    def __init__(self, public_key: CreatorPublicKey):
        self._key = public_key

    def verify_signature(
        self,
        frame_sig: FrameSignature,
        image: Image.Image | None = None,
        expected_prev_hash: bytes | None = None,
    ) -> VerificationResult:
        error = _framing_error(frame_sig.creator_id, frame_sig.video_id, frame_sig.prev_hash)
        if error:
            return VerificationResult(valid=False, frame_number=frame_sig.frame_number,
                                      error=f"Malformed frame signature: {error}")
        payload = _canonical_payload(
            frame_sig.creator_id,
            frame_sig.video_id,
            frame_sig.frame_number,
            frame_sig.timestamp,
            frame_sig.perceptual_hash,
            frame_sig.prev_hash,
        )

        try:
            self._key.verify(frame_sig.signature, payload)
        except InvalidSignatureError:
            return VerificationResult(
                valid=False,
                frame_number=frame_sig.frame_number,
                error="Signature verification failed",
            )

        chain_valid = None
        if expected_prev_hash is not None:
            chain_valid = frame_sig.prev_hash == expected_prev_hash

        phash_match = None
        if image is not None:
            actual_phash = _compute_phash(image)
            hamming = bin(actual_phash ^ frame_sig.perceptual_hash).count("1")
            phash_match = hamming <= PHASH_MATCH_THRESHOLD

        return VerificationResult(
            valid=True,
            creator_id=frame_sig.creator_id,
            video_id=frame_sig.video_id,
            frame_number=frame_sig.frame_number,
            chain_valid=chain_valid,
            phash_match=phash_match,
        )
