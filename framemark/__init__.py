"""
framemark — frame-by-frame Ed25519 signing and verification for video.

Publishers sign each frame of a video with their private key. The signature
is embedded in the frame as a QR code, a chromawave ring, or a
whole-frame pixelcode watermark, and each frame is chained to the previous
one. A signed seal frame commits to the total length. Viewers and platforms holding the
publisher's public key can then check, from the video file alone, that it
was signed by that key and hasn't been trimmed, reordered or spliced.

A valid signature proves which key signed the video, not who owns that key.
Bind keys to real identities yourself (for example with ``verify_domain_key``
and ``/.well-known/framemark.json``). See "Trust model" in the README.

Entry points:
    FrameSigner, VideoSeal, VideoManifest  signing (or use the ``framemark sign`` CLI)
    framemark.sdk.VideoVerifier            whole-file verification for platforms
    framemark.sdk.StreamVerifier           frame-by-frame verification during playback
"""

from .exceptions import BrokenChainError, FramemarkError, InvalidSignatureError, QRDecodeError
from .identity import DomainVerifyResult, DomainVerifyStatus, domain_suspicion, verify_domain_key
from .frame import FrameSignature, FrameSigner, FrameVerifier, VerificationResult, VideoSeal
from .keys import CreatorKey, CreatorPublicKey
from .manifest import VideoManifest
from .qr import decode_from_qr, decode_qr_payload, encode_to_qr, extract_qr_region, make_seal_frame, overlay_qr_on_frame
from .chromawave import (
    decode as decode_chromawave,
    decode_from_frame as decode_chromawave_from_frame,
    encode as encode_chromawave,
    extract_strip as extract_chromawave_strip,
    overlay_on_frame as overlay_chromawave_on_frame,
)
from .pixelcode import (
    decode_from_bgr as decode_pixelcode_from_bgr,
    decode_from_frame as decode_pixelcode_from_frame,
    overlay_on_frame as overlay_pixelcode_on_frame,
)
from .sdk import (
    FrameFailure,
    FrameVerifyResult,
    KeyResolver,
    KeyStore,
    StreamVerifier,
    VerifyResult,
    VerifyStatus,
    VideoVerifier,
)

__all__ = [
    # Core signing / verification
    "CreatorKey",
    "CreatorPublicKey",
    "FrameSignature",
    "FrameSigner",
    "FrameVerifier",
    "VerificationResult",
    "VideoSeal",
    "VideoManifest",
    # QR helpers
    "encode_to_qr",
    "decode_from_qr",
    "decode_qr_payload",
    "overlay_qr_on_frame",
    "extract_qr_region",
    "make_seal_frame",
    # Chromawave helpers
    "encode_chromawave",
    "decode_chromawave",
    "decode_chromawave_from_frame",
    "extract_chromawave_strip",
    "overlay_chromawave_on_frame",
    # Pixelcode helpers
    "decode_pixelcode_from_bgr",
    "decode_pixelcode_from_frame",
    "overlay_pixelcode_on_frame",
    # SDK
    "KeyResolver",
    "KeyStore",
    "VideoVerifier",
    "StreamVerifier",
    "VerifyResult",
    "VerifyStatus",
    "FrameVerifyResult",
    "FrameFailure",
    # Exceptions
    "FramemarkError",
    "InvalidSignatureError",
    "BrokenChainError",
    "QRDecodeError",
    # Identity
    "DomainVerifyResult",
    "DomainVerifyStatus",
    "domain_suspicion",
    "verify_domain_key",
]
