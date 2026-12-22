"""
framemark.sdk — high-level verification API for players and platforms.

Use this to check that a video really comes from the creator it names and
hasn't been trimmed, reordered or spliced since it was signed. Results are
only as trustworthy as the keys you put in the resolver: a ``KeyStore`` or
your own ``KeyResolver`` should hold keys you got from the publisher through
a channel you trust, never keys read from the video itself. See "Trust
model" in the README.

Typical usage::

    from framemark.sdk import KeyStore, VideoVerifier

    store = KeyStore.from_dict({"example.com": "<base64-public-key>"})
    verifier = VideoVerifier(store)

    # Reads the signatures and the seal embedded in the video file. Uses a
    # sibling "<name>.manifest.json" instead if one exists.
    result = verifier.verify_video("episode1.mp4")
    if not result.valid:
        raise ValueError(result.message)

For real-time playback::

    sv = verifier.stream_verifier()
    for pil_frame in player.frames():
        fr = sv.verify_frame(pil_frame)
        if not fr.valid:
            show_warning(fr.reason)
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, Sequence, runtime_checkable

import cv2
from PIL import Image

from . import chromawave, pixelcode
from .exceptions import QRDecodeError
from .frame import GENESIS_PREV_HASH, FrameSignature, FrameVerifier, VideoSeal
from .frameio import read_bgr
from .keys import CreatorKey, CreatorPublicKey
from .manifest import VideoManifest
from .qr import decode_qr_payload, extract_qr_region
from .registry import NOTED_STATUSES, TRUSTED_STATUSES, WARNING_STATUSES, delegation_label
from .segments import SegmentManifest, SegmentStreamVerifier

if TYPE_CHECKING:
    from .derived import DerivedCheck


def _decode_payload(
    image: Image.Image, qr_position: str = "bottom-right"
) -> FrameSignature | VideoSeal | None:
    """Try QR first, then chromawave, then pixelcode.  Returns None if nothing decoded."""
    region = extract_qr_region(image, position=qr_position)
    try:
        return decode_qr_payload(region)
    except QRDecodeError:
        pass
    result = chromawave.decode_from_frame(image)
    if result is not None:
        return result
    return pixelcode.decode_from_frame(image)


# ---------------------------------------------------------------------------
# Key resolution
# ---------------------------------------------------------------------------

@runtime_checkable
class KeyResolver(Protocol):
    """Protocol for resolving a creator's public key by ID.

    Implement this to plug in custom key storage (database, HTTP registry, etc.).
    KeyStore is the built-in in-memory implementation.
    """

    def resolve(self, creator_id: str) -> CreatorPublicKey | None:
        ...


# Registry statuses that make a key untrusted -> (reason code, verdict, message).
# Stale data can't be confirmed either way, so it is UNVERIFIED; everything else is INVALID.
# Nothing here is ever VALID.  (Trusted statuses: "active", "retired", "delegated", "anchored" —
# a revoked or expired key whose seal was anchored in the registry before the key lost trust —
# and "anchored_identity_stale", see NOTED_STATUS_NOTICES.  Warnings: WARNING_STATUS_REASONS.)
UNTRUSTED_STATUSES: dict[str, tuple[str, str, str]] = {
    "revoked": ("key_revoked", "invalid",
                "The signing key for '{cid}' has been revoked (compromised, lost, transferred or "
                "removed by a dispute ruling)."),
    "expired": ("key_expired", "invalid",
                "The signing key for '{cid}' was a short-lived or delegated key that has expired."),
    "pending": ("key_pending", "invalid",
                "The signing key for '{cid}' comes from a re-registration that has not taken effect "
                "yet; the current owner can still veto it."),
    "disputed": ("key_disputed", "invalid",
                 "Ownership of '{cid}' was settled by a dispute ruling from an attester this verifier "
                 "does not trust, so this key is not trusted either way."),
    "unregistered": ("key_unregistered", "invalid",
                     "The signing key is not registered to '{cid}' — possible impersonation."),
    "identity_failed": ("identity_failed", "invalid",
                        "The registry's latest re-check of '{cid}' failed: the domain no longer "
                        "endorses this creator's keys."),
    "identity_stale": ("identity_stale", "unverified",
                       "'{cid}' has not re-proven its identity recently enough to be trusted."),
    "log_stale": ("log_stale", "unverified",
                  "The registry data for '{cid}' is too old to rely on (no recent signed tree head)."),
}

# Registry statuses that are a warning, not a pass and not a failure -> (reason code, message).
# The signature is still checked with the key (it was genuinely the creator's): a bad signature
# is INVALID as usual, a good one UNVERIFIED with this reason.  Never VALID.
WARNING_STATUS_REASONS: dict[str, tuple[str, str]] = {
    "retired_unanchored": ("key_retired_unanchored",
                           "Signed with a key '{cid}' has since retired, and this video wasn't anchored "
                           "in the registry before the retirement, so it can't be shown to predate it."),
}
assert set(WARNING_STATUS_REASONS) == set(WARNING_STATUSES)
# Trusted statuses that carry a notice -> (notice code, message).  VALID, but UIs show them
# amber ("identity verified at signing"), never as a plain green pass.
NOTED_STATUS_NOTICES: dict[str, tuple[str, str]] = {
    "anchored_identity_stale": ("identity_not_current",
                                "Identity verified at signing, not currently verified: '{cid}' hasn't "
                                "re-proven its identity since (or its latest re-check failed)."),
    # A proof bundle checked with the registry unreachable: the anchor is proven as of the
    # bundle's tree head; anything logged after it (a revocation for compromise) is not.
    "anchored_offline": ("checked_offline",
                         "Checked offline from a proof bundle: revocations of '{cid}' keys after "
                         "{through} not checked."),
}
assert set(NOTED_STATUS_NOTICES) == set(NOTED_STATUSES)


def noted_message(key_status: str, creator_id: str | None, anchor: object | None = None) -> str:
    """The human-readable notice for a noted status (``NOTED_STATUS_NOTICES``), filled in."""
    through = getattr(anchor, "checked_through", None) or (
        anchor.get("checked_through") if isinstance(anchor, dict) else None) or "the bundle's tree head"
    return NOTED_STATUS_NOTICES[key_status][1].format(cid=creator_id or "?", through=through)


def status_verdict(key_status: str | None) -> str | None:
    """How a registry key status should be presented, once the signatures check out:
    "valid" (green), "valid_noted" (trusted, amber: identity verified at signing),
    "warning" (amber: partly unverified), "unverified" or "invalid" (red).  None if unknown."""
    if key_status in NOTED_STATUSES:
        return "valid_noted"
    if key_status in TRUSTED_STATUSES:
        return "valid"
    if key_status in WARNING_STATUSES:
        return "warning"
    if key_status in UNTRUSTED_STATUSES:
        return UNTRUSTED_STATUSES[key_status][1]
    return None


def _resolve_key(
    resolver: KeyResolver | None, creator_id: str, key_hint_b64: str | None,
    seal: VideoSeal | SegmentManifest | None = None,
) -> tuple[CreatorPublicKey | None, str | None, object | None]:
    """Resolve the key to verify with, plus its registry status if the resolver knows it.

    Resolvers that implement ``key_status(creator_id, public_key_b64)`` (such as
    ``framemark.registry_client.RegistryResolver``) let the verifier use the key
    embedded in the seal/manifest *only* when the registry says that key belongs
    to the claimed creator.  Resolvers that also implement
    ``anchor_status(creator_id, public_key_b64, seal)`` can rescue a revoked or expired key
    for this one ``seal`` if it was anchored before the key lost trust.  ``seal`` is the
    ``VideoSeal`` of a per-frame video or the ``SegmentManifest`` of a segment-style one.

    Returns (key, status, anchor) where status is "active", "retired", "delegated", "anchored",
    "anchored_identity_stale" (trusted), "retired_unanchored" (warning: the key is returned so the
    signature is still checked), a key of ``UNTRUSTED_STATUSES``, or None (no status available),
    and anchor is the ``registry.AnchorInfo`` the status relied on, if any.
    """
    if resolver is None:
        return None, None, None
    key_status = getattr(resolver, "key_status", None)
    if callable(key_status) and key_hint_b64:
        anchor = None
        anchor_status = getattr(resolver, "anchor_status", None)
        if seal is not None and callable(anchor_status):
            status, anchor = anchor_status(creator_id, key_hint_b64, seal)
        else:
            status = key_status(creator_id, key_hint_b64)
        status = getattr(status, "value", status)
        if status in TRUSTED_STATUSES or status in WARNING_STATUSES:
            return CreatorPublicKey.from_base64(key_hint_b64), status, anchor
        if status in UNTRUSTED_STATUSES:
            return None, status, None
    return resolver.resolve(creator_id), None, None


def _resolve_delegation(resolver: KeyResolver | None, creator_id: str | None,
                        key_hint_b64: str | None) -> dict | None:
    """Delegation details of the signing key, from resolvers that implement
    ``key_delegation(creator_id, public_key_b64)`` (registry-backed ones do)."""
    fn = getattr(resolver, "key_delegation", None)
    if not callable(fn) or not creator_id or not key_hint_b64:
        return None
    return fn(creator_id, key_hint_b64)


class KeyStore:
    """In-memory registry mapping creator IDs to their public keys."""

    def __init__(self) -> None:
        self._keys: dict[str, CreatorPublicKey] = {}

    # -- population ----------------------------------------------------------

    def add(self, creator_id: str, key: CreatorPublicKey) -> None:
        self._keys[creator_id] = key

    def add_from_base64(self, creator_id: str, b64: str) -> None:
        self._keys[creator_id] = CreatorPublicKey.from_base64(b64)

    def add_from_pem(self, creator_id: str, pem: bytes) -> None:
        self._keys[creator_id] = CreatorPublicKey.from_pem(pem)

    def add_from_pem_file(self, creator_id: str, path: str | Path) -> None:
        self._keys[creator_id] = CreatorPublicKey.load(path)

    # -- resolution ----------------------------------------------------------

    def resolve(self, creator_id: str) -> CreatorPublicKey | None:
        return self._keys.get(creator_id)

    # -- convenience constructors --------------------------------------------

    @classmethod
    def from_dict(cls, mapping: dict[str, str]) -> "KeyStore":
        """Build from ``{creator_id: base64_public_key}`` dict."""
        store = cls()
        for creator_id, b64 in mapping.items():
            store.add_from_base64(creator_id, b64)
        return store

    def __len__(self) -> int:
        return len(self._keys)

    def __contains__(self, creator_id: object) -> bool:
        return creator_id in self._keys


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

# Shown (amber) when a verified video also carries another framemark signature: tags or payloads
# from a different video or signer, as in a re-signed copy (docs/threat-model-adoption.md §1).
FOREIGN_MARKS_NOTICE = "also carries another framemark signature"

# Reason for an intact segment video with frames that match only except where something is drawn
# over them (format v3 tiles: captions, app UI).  The hidden parts weren't checked, so it is
# UNVERIFIED at the "warning" level (amber, "PARTLY UNVERIFIED", CLI exit 3), never VALID.
PARTIAL_FRAMES_REASON = "partial_frames"
# Reason for an intact segment video whose frames are a vertical or square crop of the signed
# ones (format v4 crop hashes, roadmap #24).  What was cut away wasn't checked: UNVERIFIED at the
# "warning" level (amber, "CROPPED", CLI exit 3), never VALID.  Takes precedence over
# partial_frames when both occur.
CROPPED_FRAMES_REASON = "cropped_frames"
# Format v5 (roadmap #30): the picture matches, the sound doesn't.  Changed, out of sync, or
# added to a video signed silent: INVALID, the message saying the picture matched.  Muted
# (silent where the signed sound wasn't, as a copyright mute leaves it): UNVERIFIED, amber.
SOUND_CHANGED_REASON = "sound_changed"
SOUND_OUT_OF_SYNC_REASON = "sound_out_of_sync"
SOUND_ADDED_REASON = "sound_added"
SOUND_MUTED_REASON = "sound_muted"


class VerifyStatus(enum.Enum):
    VALID = "valid"
    INVALID = "invalid"
    UNVERIFIED = "unverified"   # creator key not registered; check could not run


@dataclass
class FrameFailure:
    frame_number: int           # -1 means a video-level failure (e.g. seal)
    reason: str                 # "invalid_signature" | "broken_chain" |
                                # "content_mismatch" | "qr_unreadable" | "invalid_seal"


@dataclass
class VerifyResult:
    """Video-level verification result."""
    status: VerifyStatus
    creator_id: str | None = None
    video_id: str | None = None
    frame_count: int = 0
    failures: list[FrameFailure] = field(default_factory=list)
    seal_valid: bool | None = None      # None = not checked (visual path has no seal)
    message: str = ""
    reason: str | None = None           # machine-readable reason the key isn't trusted, e.g.
                                        # "key_revoked", "identity_stale", "log_stale", or the
                                        # warning "key_retired_unanchored" (status UNVERIFIED)
    notice: str | None = None           # VALID but not a plain pass: "identity_not_current"
                                        # (key_status "anchored_identity_stale").  Show amber.
    key_status: str | None = None       # registry status of the signing key, if known:
                                        # "active" | "retired" | "delegated" | "anchored" | "revoked" | ...
    anchor: dict | None = None          # with key_status "anchored": the registry anchor that
                                        # proves the seal predates the key's revocation/expiry
                                        # ({"index", "logged_at", "key_event", "root", "size", ...})
    # Set when the signing key is an operator-held delegate key (hosted signing):
    # {"operator", "creator_id", "delegated_by", "expires_at", "scope"}.  Present whether or not
    # the key is still trusted, so "expired"/"revoked" results can say whose delegation it was.
    delegation: dict | None = None
    # Registered creators whose names look like ``creator_id`` (from resolvers that implement
    # ``similar_creators``, e.g. ``RegistryResolver``).  Show a lookalike warning next to
    # "Signed by <creator>" whenever this is non-empty, even for a VALID result.
    similar_creators: list[str] = field(default_factory=list)
    # Registered domains ``creator_id`` is a subdomain of (resolvers with ``parent_identities``).
    # Show "a separate identity from <parent>" next to "Signed by <creator>": the parent never
    # vouched for it.
    parent_identities: list[str] = field(default_factory=list)
    # Segment manifests checked against a registry: an earlier anchored manifest by another
    # creator that matches this footage (``fingerprint.FirstSigned.to_dict``: creator_id,
    # logged_at, index, seal_hash, label, notice).  Show amber with its notice: evidence of an
    # earlier signature, not of authorship.  Never changes ``status``.
    first_signed: dict | None = None
    # Frames that carry a framemark mark from another video or signer (a re-signed copy).
    # Show FOREIGN_MARKS_NOTICE (amber) when ``foreign_marks``; it doesn't change ``status``.
    foreign_frames: int = 0
    # Segment videos checked frame by frame (``verify_segment_video``): frames that match only
    # except where something is drawn over them, and the median share of tiles matched on those
    # frames (None when there are none).  Any partial frame makes the result UNVERIFIED with
    # reason PARTIAL_FRAMES_REASON (unless something worse already decided it).
    partial_frames: int = 0
    tile_share: float | None = None
    # Frames found as a crop of the signed picture (format v4).  Any makes the result UNVERIFIED
    # with reason CROPPED_FRAMES_REASON (unless something worse already decided it).
    cropped_frames: int = 0
    # Segment manifests with a signed "derived from" record (``framemark.derived``, roadmap #24):
    # ``DerivedCheck.to_dict()`` (status "match" | "edited" | "mismatch" | "unchecked" | "invalid",
    # kind, level "neutral" or "noted", label such as "Clip of X's video", sources).  Show the
    # label next to "Signed by": neutral for "neutral" (D9), amber for "noted" (D10).  Never
    # changes ``status``.
    derived: dict | None = None
    # Segment videos checked frame by frame: the sound (format v5), ``AudioCheck.to_dict()``
    # (status "match" | "changed" | "out_of_sync" | "muted" | "added" | "missing", worst,
    # offset_ms, and the changed / shifted / muted time ranges), {"status": "unsigned"} for a
    # manifest from before the sound was signed, or None when the picture already failed.
    sound: dict | None = None

    @property
    def partial(self) -> bool:
        """Amber "PARTLY UNVERIFIED": intact, but parts of some frames are hidden by an overlay."""
        return self.reason == PARTIAL_FRAMES_REASON

    @property
    def cropped(self) -> bool:
        """Amber "CROPPED": intact, but a vertical or square cut of the signed picture."""
        return self.reason == CROPPED_FRAMES_REASON

    @property
    def foreign_marks(self) -> bool:
        return self.foreign_frames > 0

    @property
    def anchored_at(self) -> str | None:
        """Trusted signing time (the anchor's log time), when the seal was anchored."""
        return self.anchor["logged_at"] if self.anchor else None

    @property
    def signed_via(self) -> str | None:
        """Viewer text for delegated signatures: "signed via <operator> for <creator>"."""
        return delegation_label(self.delegation, self.creator_id or "?") if self.delegation else None

    @property
    def valid(self) -> bool:
        return self.status == VerifyStatus.VALID

    @property
    def unverified(self) -> bool:
        return self.status == VerifyStatus.UNVERIFIED


@dataclass
class FrameVerifyResult:
    """Single-frame verification result."""
    valid: bool
    creator_id: str | None = None
    video_id: str | None = None
    frame_number: int | None = None
    chain_valid: bool | None = None     # None = chain context not available
    content_verified: bool | None = None  # None = content check not run
    reason: str | None = None
    foreign: bool = False               # payload is from another video or signer than the seal's
                                        # (or the first frame's); reported, never a pass/fail input


# ---------------------------------------------------------------------------
# StreamVerifier — stateful frame-by-frame verifier
# ---------------------------------------------------------------------------

class StreamVerifier:
    """Stateful verifier for real-time playback integration.

    Maintains chain state across calls so that ``verify_frame()`` can detect
    reordered or missing frames without a manifest.

    Note: ``check_content=False`` by default because the QR overlay is baked
    into the frame pixels, which shifts the perceptual hash away from the value
    stored in the signature.  Pass ``check_content=True`` only when the frame
    pixels you supply are the originals *before* QR compositing.
    """

    def __init__(self, resolver: KeyResolver | None = None, position: str = "bottom-right") -> None:
        self._resolver = resolver
        self._position = position
        # None means "chain context lost" — skip chain check for the next readable frame.
        self._prev_hash: bytes | None = GENESIS_PREV_HASH
        self._frame_count: int = 0
        # Set from VideoSeal; if set, any frame with a different creator_id is flagged.
        self._expected_creator_id: str | None = None
        # (creator_id, video_id) of this video, from the seal or the first frame; frames from any
        # other video or signer are counted in ``foreign_frames`` (a re-signed copy).
        self._video_ident: tuple[str, str] | None = None
        self.foreign_frames = 0
        # Registry status of the seal's key (only when the resolver supports key_status).
        self.key_status: str | None = None
        self.anchor = None      # registry.AnchorInfo when key_status == "anchored"

    @property
    def last_chain_hash(self) -> bytes | None:
        """Chain hash produced by the last successfully verified frame."""
        return self._prev_hash

    def apply_seal(self, seal: "VideoSeal") -> "CreatorPublicKey | None":
        """Configure key resolver and lock in the expected creator from an embedded VideoSeal.

        Returns the extracted ``CreatorPublicKey`` if the seal carries one and it may be used:
        a registry-backed resolver must trust it for this creator, and a plain resolver that
        knows a key for this creator must know this one.  Else ``None``, and frames keep being
        checked against the resolver's own key.  A key the resolver doesn't know at all is
        still used, so the video can be checked for integrity, but it is *unchecked*: callers
        must not report the video as trusted on its strength alone.
        Any frame subsequently verified whose ``creator_id`` differs from the seal is
        flagged with ``reason="creator_mismatch"``.
        """
        self._expected_creator_id = seal.creator_id
        self._video_ident = (seal.creator_id, seal.video_id)
        if not seal.public_key_b64:
            return None
        if callable(getattr(self._resolver, "key_status", None)):
            # Registry-backed resolver: only trust the embedded key if the registry
            # says it belongs to this creator and is not revoked.
            pub_key, self.key_status, self.anchor = _resolve_key(
                self._resolver, seal.creator_id, seal.public_key_b64, seal)
            if self.key_status not in TRUSTED_STATUSES and self.key_status not in WARNING_STATUSES:
                return None
        elif self._resolver is not None:
            # Plain resolver (e.g. a KeyStore): if it knows a key for this creator, that key
            # decides.  Never swap it for the one the video brought along -- anyone can sign
            # under any creator id with their own key.
            known = self._resolver.resolve(seal.creator_id)
            if known is not None and known.to_base64() != seal.public_key_b64:
                return None
        pub_key = CreatorPublicKey.from_base64(seal.public_key_b64)
        store = KeyStore()
        store.add(seal.creator_id, pub_key)
        self._resolver = store
        return pub_key

    def verify_frame(
        self,
        image: Image.Image,
        *,
        check_content: bool = False,
    ) -> FrameVerifyResult:
        """Verify a frame; tries QR, then chromawave, then pixelcode, advances chain state."""
        payload = _decode_payload(image, qr_position=self._position)

        if payload is None or isinstance(payload, VideoSeal):
            self._prev_hash = None
            self._frame_count += 1
            return FrameVerifyResult(
                valid=False,
                frame_number=self._frame_count - 1,
                reason="unreadable",
            )

        return self.verify_decoded_frame(payload, image, check_content=check_content)

    def verify_decoded_frame(
        self,
        frame_sig: FrameSignature,
        image: Image.Image | None = None,
        *,
        check_content: bool = False,
    ) -> FrameVerifyResult:
        """Verify a pre-decoded FrameSignature, including creator identity check."""
        result = self._verify_decoded(frame_sig, image, check_content=check_content)
        ident = (frame_sig.creator_id, frame_sig.video_id)
        if self._video_ident is None:
            self._video_ident = (self._expected_creator_id or ident[0], ident[1])
        if ident != self._video_ident:
            result.foreign = True
            self.foreign_frames += 1
        return result

    def _verify_decoded(
        self,
        frame_sig: FrameSignature,
        image: Image.Image | None = None,
        *,
        check_content: bool = False,
    ) -> FrameVerifyResult:
        # Flag any mid-video publisher switch.
        if (
            self._expected_creator_id is not None
            and frame_sig.creator_id != self._expected_creator_id
        ):
            self._prev_hash = None
            self._frame_count += 1
            return FrameVerifyResult(
                valid=False,
                creator_id=frame_sig.creator_id,
                frame_number=frame_sig.frame_number,
                reason="creator_mismatch",
            )

        if self._resolver is None:
            self._frame_count += 1
            return FrameVerifyResult(
                valid=False,
                frame_number=self._frame_count - 1,
                reason="no_key",
            )

        if self.key_status in UNTRUSTED_STATUSES:
            self._frame_count += 1
            return FrameVerifyResult(
                valid=False,
                creator_id=frame_sig.creator_id,
                frame_number=frame_sig.frame_number,
                reason=UNTRUSTED_STATUSES[self.key_status][0],
            )

        public_key = self._resolver.resolve(frame_sig.creator_id)
        if public_key is None:
            self._frame_count += 1
            return FrameVerifyResult(
                valid=False,
                creator_id=frame_sig.creator_id,
                frame_number=frame_sig.frame_number,
                reason=f"unknown_creator:{frame_sig.creator_id}",
            )

        verifier = FrameVerifier(public_key)
        result = verifier.verify_signature(
            frame_sig,
            image=image if check_content else None,
            expected_prev_hash=self._prev_hash,
        )

        if result.valid:
            self._prev_hash = frame_sig.chain_hash()
        self._frame_count += 1

        reason: str | None = None
        overall_valid = result.valid
        if not result.valid:
            reason = result.error or "invalid_signature"
            overall_valid = False
        elif result.chain_valid is False:
            reason = "broken_chain"
            overall_valid = False
        elif result.phash_match is False:
            reason = "content_mismatch"
            overall_valid = False

        return FrameVerifyResult(
            valid=overall_valid,
            creator_id=result.creator_id,
            video_id=result.video_id,
            frame_number=result.frame_number,
            chain_valid=result.chain_valid,
            content_verified=result.phash_match,
            reason=reason,
        )

    def reset(self) -> None:
        """Reset chain state to start verifying a new video."""
        self._prev_hash: bytes | None = GENESIS_PREV_HASH
        self._frame_count = 0
        self._expected_creator_id = None
        self._video_ident: tuple[str, str] | None = None   # (creator_id, video_id) of this video
        self.foreign_frames = 0
        self.key_status = None
        self.anchor = None


def _status_note(key_status: str | None, anchor: object | None = None,
                 delegation: dict | None = None, creator_id: str | None = None) -> str:
    note = ""
    if delegation:
        note += (f" {delegation_label(delegation, creator_id or '?').capitalize()} "
                 f"(delegated key, expires {delegation.get('expires_at')}).")
    if key_status == "retired":
        note += " Signed with a key the creator has since retired."
    event = getattr(anchor, "key_event", None)
    if key_status in ("anchored", "retired", "anchored_identity_stale", "anchored_offline") and anchor is not None:
        if key_status == "anchored":
            event = event or "revoked"
        what = {"revoked": "revoked", "expired": "expired", "retired": "retired"}.get(event or "")
        note += (f" Signed before the key was {what}:" if what else " Signed while the identity was verified:")
        note += (f" seal anchored in the registry at {anchor.logged_at}"  # type: ignore[attr-defined]
                 f" (log index {anchor.index}).")  # type: ignore[attr-defined]
    if key_status in NOTED_STATUS_NOTICES:
        note += " " + noted_message(key_status, creator_id, anchor)
    if key_status in WARNING_STATUS_REASONS:
        note += " Warning: " + WARNING_STATUS_REASONS[key_status][1].format(cid=creator_id or "?")
    return note


def _passed(key_status: str | None, **kwargs) -> "VerifyResult":
    """The result for a video whose signatures, chain and seal all check out: VALID, with a
    ``notice`` for a noted status, or UNVERIFIED with the warning reason for a warning status."""
    if key_status in WARNING_STATUS_REASONS:
        return VerifyResult(status=VerifyStatus.UNVERIFIED, reason=WARNING_STATUS_REASONS[key_status][0],
                            key_status=key_status, **kwargs)
    notice = NOTED_STATUS_NOTICES[key_status][0] if key_status in NOTED_STATUS_NOTICES else None
    return VerifyResult(status=VerifyStatus.VALID, notice=notice, key_status=key_status, **kwargs)


def _with_similar(method):
    """Decorator for ``VideoVerifier`` entry points: fill ``VerifyResult.similar_creators`` from
    resolvers that implement ``similar_creators(creator_id)``."""
    import functools

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        get_similar = getattr(self._resolver, "similar_creators", None)
        if result.creator_id and callable(get_similar) and not result.similar_creators:
            try:
                result.similar_creators = list(get_similar(result.creator_id) or [])
            except Exception:  # a display hint must never break verification
                pass
        get_parents = getattr(self._resolver, "parent_identities", None)
        if result.creator_id and callable(get_parents) and not result.parent_identities:
            try:
                result.parent_identities = list(get_parents(result.creator_id) or [])
            except Exception:
                pass
        return result
    return wrapper


def _first_signed(resolver: object, manifest: SegmentManifest) -> dict | None:
    from .fingerprint import lookup
    found = lookup(resolver, manifest)
    return found.to_dict() if found is not None else None


def derived_check(resolver: object, manifest: SegmentManifest,
                  source_manifests: Sequence[SegmentManifest] = ()) -> DerivedCheck | None:
    """Check ``manifest``'s "derived from" record (``framemark.derived.check``), or None if it has
    none.  The source manifest comes from ``source_manifests`` or the resolver's registry
    (``client.manifest_candidates``); its key must pass the same check as any signer's: a
    trusted or noted registry status, or the key the resolver holds for that creator."""
    from . import derived as dv

    if manifest.derived is None:
        return None
    client = getattr(resolver, "client", None)
    candidates = getattr(client, "manifest_candidates", None)

    def key_ok(m: SegmentManifest) -> bool:
        try:
            key, status, _ = _resolve_key(resolver, m.creator_id, m.public_key_b64, m)  # type: ignore[arg-type]
        except Exception:
            return False
        if status is not None:
            return status in TRUSTED_STATUSES
        return key is not None and key.to_base64() == m.public_key_b64

    fetch = dv.fetcher(local=list(source_manifests), lookups=[candidates] if callable(candidates) else [])
    return dv.check(manifest, fetch=fetch, key_ok=key_ok)


def _first_and_derived(resolver: object, manifest: SegmentManifest,
                       source_manifests: Sequence[SegmentManifest] = ()) -> tuple[dict | None, dict | None]:
    """(``first_signed``, ``derived``) for a VerifyResult.  A source the video checkably
    declares replaces its "first signed by" notice (design #24, piece 4)."""
    derived = derived_check(resolver, manifest, source_manifests)
    first = _first_signed(resolver, manifest)
    if first is not None and derived is not None and derived.declares(first["creator_id"]):
        first = None
    return first, (derived.to_dict() if derived is not None else None)


def _anchor_dict(anchor: object | None) -> dict | None:
    return anchor.to_dict() if anchor is not None else None  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# VideoVerifier — high-level entry point
# ---------------------------------------------------------------------------

class VideoVerifier:
    """High-level verifier for content distribution platforms.

    Two verification paths:

    * **Manifest path** (fast) — ``verify_manifest(path)`` loads the companion
      ``.manifest.json`` and verifies all frame signatures + chain + seal
      without touching the video file.

    * **Visual path** (slower, no manifest needed) — ``verify_video(path)``
      decodes the per-frame marker (QR, chromawave or pixelcode) from every
      frame, plus the QR seal frame that ``framemark sign`` writes as the
      first frame.  Auto-discovers a companion manifest if one exists
      alongside the video, and then verifies that instead of the pixels.

    For real-time playback, use ``stream_verifier()`` to obtain a stateful
    ``StreamVerifier`` and call ``verify_frame()`` per frame.
    """

    def __init__(self, resolver: KeyResolver, qr_position: str = "bottom-right", *,
                 source_manifests: Sequence[SegmentManifest] = ()) -> None:
        """``source_manifests``: manifests of source videos a "derived from" record may name
        (``VerifyResult.derived``), used before asking the resolver's registry."""
        self._resolver = resolver
        self._position = qr_position
        self._source_manifests = list(source_manifests)

    # -- manifest path -------------------------------------------------------

    @_with_similar
    def verify_manifest(self, path: str | Path) -> VerifyResult:
        """Verify a companion manifest file. Does not require the video file."""
        manifest = VideoManifest.load(path)

        public_key, key_status, anchor = _resolve_key(
            self._resolver, manifest.creator_id, manifest.creator_public_key_b64, manifest.seal
        )
        delegation = _resolve_delegation(self._resolver, manifest.creator_id, manifest.creator_public_key_b64)
        if key_status in UNTRUSTED_STATUSES:
            return self._key_rejected(manifest.creator_id, manifest.video_id,
                                      len(manifest.frames), key_status, delegation)
        if public_key is None:
            return VerifyResult(
                status=VerifyStatus.UNVERIFIED,
                creator_id=manifest.creator_id,
                video_id=manifest.video_id,
                frame_count=len(manifest.frames),
                message=f"No public key registered for creator '{manifest.creator_id}'.",
            )

        frame_results = manifest.verify_all(public_key)
        seal_valid = manifest.verify_seal(public_key)

        failures: list[FrameFailure] = []
        for r in frame_results:
            if not r.valid:
                failures.append(FrameFailure(r.frame_number, r.error or "invalid_signature"))
            elif r.chain_valid is False:
                failures.append(FrameFailure(r.frame_number, "broken_chain"))

        if not seal_valid:
            failures.append(FrameFailure(frame_number=-1, reason="invalid_seal"))

        if not failures:
            return _passed(
                key_status,
                creator_id=manifest.creator_id,
                video_id=manifest.video_id,
                frame_count=len(manifest.frames),
                seal_valid=True,
                message=f"{len(manifest.frames)} frames verified, chain intact, seal valid."
                        + _status_note(key_status, anchor, delegation, manifest.creator_id),
                anchor=_anchor_dict(anchor),
                delegation=delegation,
            )

        return VerifyResult(
            status=VerifyStatus.INVALID,
            creator_id=manifest.creator_id,
            video_id=manifest.video_id,
            frame_count=len(manifest.frames),
            failures=failures,
            seal_valid=seal_valid,
            message=f"{len(failures)} verification failure(s).",
            key_status=key_status,
            delegation=delegation,
        )

    @staticmethod
    def _key_rejected(creator_id: str | None, video_id: str | None, frame_count: int,
                      key_status: str, delegation: dict | None = None) -> VerifyResult:
        reason, verdict, template = UNTRUSTED_STATUSES[key_status]
        return VerifyResult(
            status=VerifyStatus.INVALID if verdict == "invalid" else VerifyStatus.UNVERIFIED,
            creator_id=creator_id,
            video_id=video_id,
            frame_count=frame_count,
            failures=[FrameFailure(frame_number=-1, reason=reason)],
            message=template.format(cid=creator_id)
                    + (f" It was a key delegated to {delegation['operator']}." if delegation else ""),
            reason=reason,
            key_status=key_status,
            delegation=delegation,
        )

    # -- segment manifests (dctmark / edgestrip / phash) -----------------------

    @_with_similar
    def verify_segments(self, manifest: "SegmentManifest | str | Path") -> VerifyResult:
        """Verify a ``SegmentManifest`` (or its JSON file): every segment signature, the segment
        chain and the final seal, with the signing key checked like ``verify_manifest`` — a
        revoked or expired key passes as "anchored" if this manifest was anchored in time.

        Doesn't read the video.  To check its frames against the manifest, feed them to
        ``segment_stream_verifier(manifest)``.
        """
        if not isinstance(manifest, SegmentManifest):
            manifest = SegmentManifest.load(manifest)
        cid, key_hint, n = manifest.creator_id, manifest.public_key_b64, manifest.total_frames
        public_key, key_status, anchor = _resolve_key(self._resolver, cid, key_hint, manifest)
        delegation = _resolve_delegation(self._resolver, cid, key_hint)
        if key_status in UNTRUSTED_STATUSES:
            return self._key_rejected(cid, manifest.video_id, n, key_status, delegation)
        if public_key is None:
            return VerifyResult(status=VerifyStatus.UNVERIFIED, creator_id=cid, video_id=manifest.video_id,
                                frame_count=n, message=f"No public key registered for creator '{cid}'.")
        check = manifest.verify(public_key)
        if check.valid:
            first, derived = _first_and_derived(self._resolver, manifest, self._source_manifests)
            return _passed(
                key_status, creator_id=cid, video_id=manifest.video_id, frame_count=n,
                seal_valid=True,
                message=f"{n} frames in {len(manifest.segments)} segments verified, chain intact, seal valid."
                        + _status_note(key_status, anchor, delegation, cid),
                anchor=_anchor_dict(anchor), delegation=delegation,
                first_signed=first, derived=derived)
        seal_ok = not any(e.startswith("seal:") for e in check.errors)
        return VerifyResult(
            status=VerifyStatus.INVALID, creator_id=cid, video_id=manifest.video_id, frame_count=n,
            failures=[FrameFailure(-1, "invalid_seal" if e.startswith("seal:") else "invalid_segment")
                      for e in check.errors],
            seal_valid=seal_ok, message="; ".join(check.errors), key_status=key_status, delegation=delegation)

    @_with_similar
    def verify_segment_video(self, path: str | Path,
                             manifest: "SegmentManifest | str | Path | None" = None, *,
                             max_frames: int | None = None) -> VerifyResult:
        """Verify a segment-signed video: the manifest as ``verify_segments`` does, then every
        frame against it with the same loop as ``framemark verify``.

        *manifest* defaults to the ``.segments.json`` sidecar, then the copy in the MP4.  A key
        the registry doesn't trust decides the result before any frame is read.  Frames that
        don't match, or a trimmed end, are INVALID.  Frames that match except under an overlay
        (format v3) give UNVERIFIED with reason ``partial_frames``, ``partial_frames`` and the
        median ``tile_share``: never a plain pass.  Frames that are a vertical or square crop of
        the signed ones (format v4) give UNVERIFIED with reason ``cropped_frames`` and
        ``cropped_frames`` set.  *max_frames* bounds the decode (servers)."""
        from .segment_playback import check_segment_video
        from .segments import extract_from_mp4, find_manifest

        video = Path(path)
        if manifest is None:
            manifest = find_manifest(video) or extract_from_mp4(video)
            if manifest is None:
                return VerifyResult(status=VerifyStatus.UNVERIFIED,
                                    message=f"No segment manifest found for {video.name}.")
        if not isinstance(manifest, SegmentManifest):
            manifest = SegmentManifest.load(manifest)
        result = self.verify_segments(manifest)
        if not result.valid and result.reason not in {r for r, _ in WARNING_STATUS_REASONS.values()}:
            return result            # bad manifest or untrusted key: the frames can't help
        res = check_segment_video(video, manifest, max_frames=max_frames)
        result.foreign_frames = res.foreign
        if not res.intact:
            failures = [FrameFailure(n, fc.status) for n, fc in res.failures]
            if not res.complete:
                failures.append(FrameFailure(-1, "trimmed"))
            if res.over_limit:
                failures.append(FrameFailure(-1, "too_many_frames"))
            return VerifyResult(
                status=VerifyStatus.INVALID, creator_id=result.creator_id, video_id=result.video_id,
                frame_count=res.checked, failures=failures, seal_valid=result.seal_valid,
                message=f"{res.bad} of {res.checked} frame(s) don't match the signed manifest"
                        + ("" if res.complete else "; the last signed frame was not seen (trimmed?)") + ".",
                key_status=result.key_status, delegation=result.delegation, foreign_frames=res.foreign)
        result.frame_count = res.checked
        self._check_sound(video, manifest, result)
        result.partial_frames, result.tile_share = res.partial_frames, res.tile_share
        result.cropped_frames = res.cropped_frames
        if res.cropped_frames and result.valid:
            result.status, result.reason, result.notice = (VerifyStatus.UNVERIFIED,
                                                           CROPPED_FRAMES_REASON, None)
            result.message = (f"CROPPED: {res.cropped_frames} of {res.checked} frame(s) are a crop of "
                              f"the signed picture (a vertical or square cut); what was cut away "
                              f"wasn't checked. " + result.message)
        elif res.partial_frames and result.valid:
            result.status, result.reason, result.notice = (VerifyStatus.UNVERIFIED,
                                                           PARTIAL_FRAMES_REASON, None)
            result.message = (f"PARTLY UNVERIFIED: {res.partial_frames} of {res.checked} frame(s) match "
                              f"except where something is drawn over them (median {res.tile_share:.0%} "
                              f"of tiles matched); the rest match the signed manifest. " + result.message)
        return result

    @staticmethod
    def _check_sound(video: Path, manifest: SegmentManifest, result: VerifyResult) -> None:
        """Format v5: compare the copy's sound with the signed hashes (framemark.audio)."""
        if not manifest.signs_audio:
            result.sound = {"status": "unsigned"}
            return
        from . import audio as fm_audio

        sound = fm_audio.decode(video)
        res = (fm_audio.compare(manifest.all_audio(), sound, manifest.fps) if manifest.audio_present
               else fm_audio.check_added(sound))
        result.sound = res.to_dict()
        reason = {"changed": SOUND_CHANGED_REASON, "out_of_sync": SOUND_OUT_OF_SYNC_REASON,
                  "added": SOUND_ADDED_REASON}.get(res.status)
        if reason is not None:
            what = {"changed": "the sound was changed", "out_of_sync": "the sound is out of sync",
                    "added": "sound was added to a video signed without any"}[res.status]
            result.status, result.reason, result.notice = VerifyStatus.INVALID, reason, None
            result.message = f"The picture matches, but {what} since signing. " + result.message
        elif res.status == "muted" and result.valid:
            result.status, result.reason, result.notice = VerifyStatus.UNVERIFIED, SOUND_MUTED_REASON, None
            result.message = ("PARTLY UNVERIFIED: the picture matches; the sound is muted in places, so "
                              "what was said there wasn't checked. " + result.message)

    def segment_stream_verifier(self, manifest: SegmentManifest, **kwargs) -> SegmentStreamVerifier:
        """A ``SegmentStreamVerifier`` for this manifest whose ``key_status`` / ``anchor`` /
        ``public_key`` come from this verifier's resolver (``public_key`` is None unless the
        key is trusted).  Check the manifest itself with ``verify_segments`` first."""
        return SegmentStreamVerifier(manifest, resolver=self._resolver, **kwargs)

    # -- video path ----------------------------------------------------------

    @_with_similar
    def verify_video(
        self,
        path: str | Path,
        *,
        manifest_path: str | Path | None = None,
    ) -> VerifyResult:
        """Verify a video file.

        Auto-discovers a companion ``.manifest.json`` alongside the video if
        ``manifest_path`` is not given.  Falls back to the visual QR scan path
        when no manifest is found.
        """
        video_path = Path(path)

        resolved_manifest = manifest_path
        if resolved_manifest is None:
            candidate = video_path.with_suffix(".manifest.json")
            if candidate.exists():
                resolved_manifest = candidate

        if resolved_manifest is not None:
            return self.verify_manifest(resolved_manifest)

        return self._verify_visual(video_path)

    def _verify_visual(self, path: Path) -> VerifyResult:
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return VerifyResult(
                status=VerifyStatus.UNVERIFIED,
                message=f"Could not open video: {path}",
            )

        sv = StreamVerifier(self._resolver, position=self._position)
        failures: list[FrameFailure] = []
        detected_creator: str | None = None
        detected_video: str | None = None
        content_frame_count = 0
        qr_failures = 0
        detected_seal: VideoSeal | None = None

        while True:
            bgr = read_bgr(cap)
            if bgr is None:
                break

            pil     = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            payload = _decode_payload(pil, qr_position=self._position)

            if payload is None:
                qr_failures += 1
                sv._prev_hash = None
                continue

            if isinstance(payload, VideoSeal):
                detected_seal = payload
                detected_creator = detected_creator or payload.creator_id
                detected_video = detected_video or payload.video_id
                if callable(getattr(self._resolver, "key_status", None)):
                    sv.apply_seal(payload)
                continue

            # Content frame — verify through StreamVerifier.
            fr = sv.verify_decoded_frame(payload)

            if fr.creator_id and detected_creator is None:
                detected_creator = fr.creator_id
            if fr.video_id and detected_video is None:
                detected_video = fr.video_id

            if not fr.valid:
                failures.append(FrameFailure(
                    frame_number=fr.frame_number if fr.frame_number is not None else content_frame_count,
                    reason=fr.reason or "unknown",
                ))

            content_frame_count += 1

        cap.release()

        key_hint = detected_seal.public_key_b64 if detected_seal is not None else None
        public_key, key_status, anchor = (
            _resolve_key(self._resolver, detected_creator, key_hint, detected_seal)
            if detected_creator is not None else (None, None, None)
        )
        delegation = _resolve_delegation(self._resolver, detected_creator, key_hint)
        if key_status in UNTRUSTED_STATUSES:
            return self._key_rejected(detected_creator, detected_video, content_frame_count, key_status,
                                      delegation)

        if public_key is None:
            return VerifyResult(
                status=VerifyStatus.UNVERIFIED,
                creator_id=detected_creator,
                video_id=detected_video,
                frame_count=content_frame_count,
                message="No public key found for creator — video may not be framemark-signed.",
            )

        if detected_seal is not None:
            seal_valid: bool | None = detected_seal.verify_standalone(
                public_key, content_frame_count, sv.last_chain_hash  # type: ignore[arg-type]
            )
        else:
            seal_valid = False
            failures.append(FrameFailure(frame_number=-1, reason="missing_seal_frame"))

        if not failures:
            return _passed(
                key_status,
                creator_id=detected_creator,
                video_id=detected_video,
                frame_count=content_frame_count,
                seal_valid=seal_valid,
                message=f"{content_frame_count} frames verified, chain intact, seal valid."
                        + _status_note(key_status, anchor, delegation, detected_creator),
                anchor=_anchor_dict(anchor),
                delegation=delegation,
                foreign_frames=sv.foreign_frames,
            )

        return VerifyResult(
            status=VerifyStatus.INVALID,
            creator_id=detected_creator,
            video_id=detected_video,
            frame_count=content_frame_count,
            failures=failures,
            seal_valid=seal_valid,
            message=f"{len(failures)} failure(s), {qr_failures} unreadable QR(s).",
            key_status=key_status,
            delegation=delegation,
            foreign_frames=sv.foreign_frames,
        )

    # -- real-time playback --------------------------------------------------

    def stream_verifier(self) -> StreamVerifier:
        """Return a fresh stateful StreamVerifier for real-time frame checking."""
        return StreamVerifier(self._resolver, position=self._position)


# ---------------------------------------------------------------------------
# Signing side: seal anchoring
# ---------------------------------------------------------------------------

def anchor_seal(registry_url: str, creator_id: str, key: "CreatorKey", *seals: "VideoSeal | SegmentManifest",
                http_post=None) -> list[dict]:
    """Anchor freshly signed seals in the trust registry (one ``anchor`` entry for all of them).

    ``seals``: the ``VideoSeal`` of a per-frame video or the ``SegmentManifest`` of a segment-style
    (dctmark / edgestrip / phash) one.

    Gives each video a trusted signing time, so it keeps verifying if ``key`` is later revoked
    (with ``compromised_since`` after the anchor) or expires.  Call it right after signing:
    the registry refuses anchors from keys that are already revoked or expired.  Returns one
    receipt per seal; see ``framemark.registry_client.anchor_seals``.
    """
    from .registry_client import anchor_seals
    return anchor_seals(registry_url, creator_id, key, list(seals), http_post=http_post)
