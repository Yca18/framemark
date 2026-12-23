"""
framemark.frametag — the 64-bit per-frame *tag* used by the low-payload markers.

The original markers (QR, chromawave, pixelcode) carry the full
``FrameSignature`` in every frame: ~120 bytes, ~1000 bits including the
64-byte Ed25519 signature.  That payload size is what forces a large
visible block (chromawave: 176x176 px) or a fragile, resolution-locked
whole-frame mark (pixelcode).

The low-payload schemes (``dctmark``, ``edgestrip``) only carry *which
frame this is*; the signatures themselves travel in a
:class:`framemark.segments.SegmentManifest` (sidecar / container metadata /
creator's well-known URL).  The tag is deliberately not a secret and not
authenticated by itself — authenticity comes from matching the frame's
content (pHash) against the signed manifest entry for that index.

Layout (64 bits, big-endian)::

    uint8   version        (currently 1)
    uint16  video_tag      first 2 bytes of SHA-256(creator_id \\0 video_id)
    uint24  frame_number   (16.7M frames ≈ 155 h at 30 fps)
    uint16  CRC-16/CCITT-FALSE over the preceding 6 bytes
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

import numpy as np

TAG_BITS = 64
TAG_VERSION = 1


def crc16_ccitt(data: bytes, crc: int = 0xFFFF) -> int:
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def video_tag(creator_id: str, video_id: str) -> int:
    digest = hashlib.sha256(creator_id.encode() + b"\x00" + video_id.encode()).digest()
    return int.from_bytes(digest[:2], "big")


@dataclass(frozen=True)
class FrameTag:
    video_tag: int
    frame_number: int

    def to_bytes(self) -> bytes:
        if not 0 <= self.frame_number < (1 << 24):
            raise ValueError(f"frame_number {self.frame_number} out of 24-bit range")
        body = (
            bytes([TAG_VERSION])
            + struct.pack(">H", self.video_tag & 0xFFFF)
            + self.frame_number.to_bytes(3, "big")
        )
        return body + struct.pack(">H", crc16_ccitt(body))

    def to_bits(self) -> np.ndarray:
        return np.unpackbits(np.frombuffer(self.to_bytes(), dtype=np.uint8))

    @classmethod
    def from_bytes(cls, data: bytes) -> "FrameTag | None":
        if len(data) != 8 or data[0] != TAG_VERSION:
            return None
        if struct.unpack(">H", data[6:8])[0] != crc16_ccitt(data[:6]):
            return None
        return cls(
            video_tag=struct.unpack(">H", data[1:3])[0],
            frame_number=int.from_bytes(data[3:6], "big"),
        )

    @classmethod
    def from_bits(cls, bits: np.ndarray) -> "FrameTag | None":
        bits = np.asarray(bits, dtype=np.uint8)
        if bits.shape != (TAG_BITS,):
            return None
        return cls.from_bytes(np.packbits(bits).tobytes())
