"""
framemark.registry — creator registration records, the shared state machine,
and domain proofs.

The registry is an append-only transparency log (see ``translog``) of
creator-signed records.  Server and clients run the *same* ``apply_entry``
state machine, so any client can replay a creator's records and reach the
same key states the server reports.  See ``docs/trust-registry.md``.

Record types::

    register  signed by the new key; requires a domain proof checked by the log
    add_key   signed by an active key and the new key
    rotate    signed by the old (active) key and the new key; old key -> retired
    revoke    signed by the key itself or any active key;
              reason "compromised" -> revoked, otherwise -> retired
    veto      signed by an active key: cancels a pending (time-locked) re-registration
    attest         signed by an attester: an assurance claim (verified organization/person)
    revoke_attest  signed by the same attester: withdraws an attestation
    resolve_dispute  signed by an attester: human-reviewed outcome of a contested identity
              (force a vetoed/pending re-registration through, or revoke named keys and
              activate a freshly proven one).  Clients honor it only if they trust the
              attester; see ``CreatorState.under_policy``.
    reverify  owner refresh signed by the named key, or an unsigned registry re-check
    anchor    signed by an active, unexpired key: logs the ``seal_hash`` of a VideoSeal or a
              SegmentManifest (or a batch Merkle root of many) so the log's ``logged_at`` becomes the seal's trusted
              signing time.  Anchors sit *outside* the creator's ``prev`` chain (no ``prev``)
              and never change key state; see ``check_anchor`` and docs §4.6.
    delegate  signed by an active (owner) key and the delegate key: authorizes an
              operator-held signing key (hosted signing) with a required, capped
              ``expires_at``, a scope and an operator label.  Status ``delegated``: it
              signs videos ("signed via <operator> for <creator>") but can never
              authorize registry records.  Ends with ``revoke`` or at expiry.

Creator IDs are typed: a bare domain (``cnn.com``) is proven by DNS TXT or
``.well-known``; a platform account (``twitch:12345``) is proven by signing in
with the platform (OAuth) and is keyed by the platform's *stable* account id,
not the handle, because handles can be renamed and re-used.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable

from . import confusables
from .exceptions import InvalidSignatureError
from .keys import CreatorKey, CreatorPublicKey
from .translog import MerkleTree, ProofError, b64d, b64e, key_id_for, leaf_hash, verify_inclusion

ENTRY_VERSION = 1
SIG_CONTEXT = b"framemark-registry-record-v1\x00"
DNS_PREFIX = "_framemark"
DNS_TOKEN = "framemark-v1"
WELL_KNOWN_PATH = "/.well-known/framemark.json"

RECORD_TYPES = ("register", "add_key", "rotate", "revoke", "veto", "attest", "revoke_attest",
                "resolve_dispute", "reverify", "anchor")
# ``anchor`` is the only record type outside the creator's ``prev`` chain (see ``apply_entry``).
UNCHAINED_TYPES = ("anchor",)
# Most seals one ``anchor`` entry may cover (batch Merkle tree size).
MAX_ANCHOR_BATCH = 1 << 16

# Protocol constant.  A ``register`` for an identity that already has active keys,
# and that none of those keys co-signs, only takes effect this long after it is
# logged.  During the window the current owner can ``veto`` it.  This stops a
# stolen platform login (or a hijacked domain) from instantly replacing a
# creator's keys, while still letting real owners recover lost keys or hand a
# domain over.  Clients derive the effective time from the log's ``logged_at``.
RECOVERY_DELAY = timedelta(hours=72)
REVOKE_REASONS = ("compromised", "retired", "lost", "transferred", "superseded")
# Reasons that end a key *untrusted* (REVOKED): someone other than the owner may hold
# it.  "retired"/"superseded" (normal rotation) leave it RETIRED, so old videos verify.
# A verifier cannot tell when a video was signed, so a key that may now be in the wrong
# hands fails for everything it signed, except seals anchored before the cut-off (``anchor``).
UNTRUSTED_END_REASONS = ("compromised", "lost", "transferred")
REVERIFY_RESULTS = ("ok", "failed")


# When anchoring became the default (roadmap #1, merge eb00af1): the default
# ``TrustPolicy.retired_cutover``.
RETIRED_CUTOVER = datetime(2026, 11, 28, tzinfo=timezone.utc)


@dataclass(frozen=True)
class TrustPolicy:
    """How fresh registry data must be before a verifier trusts a key (see docs §4.11).

    Like TLS certificate lifetimes and OCSP: a binding that hasn't been re-proven
    recently, or log data that hasn't been refreshed recently, is not trusted.
    """
    # The identity proof (DNS / .well-known / platform sign-in) must have been
    # re-verified within this window.  Domains are re-checked automatically by the
    # registry; platform accounts need the owner to sign in again.
    domain_max_age: timedelta = timedelta(days=30)
    platform_max_age: timedelta = timedelta(days=90)
    # A signed tree head (and anything resolved against it) older than this is stale.
    max_log_age: timedelta = timedelta(hours=24)
    # Retired keys (docs §4.6, §4.11): a key retired at or after this time is fully trusted
    # only for seals anchored before its retirement; its other videos get the warning
    # ``retired_unanchored``.  Keys retired before it keep passing as ``retired``, so videos
    # signed before anchoring became the default (2026-11-28) don't change verdict.
    retired_cutover: datetime = RETIRED_CUTOVER

    def identity_max_age(self, creator_id: str) -> timedelta:
        return self.domain_max_age if creator_id_type(creator_id) == "domain" else self.platform_max_age


DEFAULT_POLICY = TrustPolicy()
# Key statuses a verifier may accept.  Everything else is untrusted, with that status as reason.
# "anchored": the key is now revoked or expired, but this seal was anchored in the log before
# the cut-off (``evaluate_key`` with an ``AnchorInfo``), so the video predates the event.
# "anchored_identity_stale": trusted with a note.  The seal was anchored while the creator's
# identity was fresh (and, for a revoked, expired or retired key, before the key's cut-off),
# but the identity is not currently verified (stale, or the latest re-check failed).  UIs show
# it amber, "identity verified at signing, not currently verified" -- never green, never red.
# "anchored_offline": trusted with a note.  Checked offline from a proof bundle (a
# ``registry_client.RegistryResolver`` holding the bundle, registry unreachable): the bundle's
# signed tree head, inclusion proofs and the creator's chain show the anchor counted as of that
# tree head, but nothing logged after it (a later revocation for compromise) could be checked.
# Shown amber: "checked offline: revocations after <tree head time> not checked".
TRUSTED_STATUSES = ("active", "retired", "anchored", "anchored_identity_stale", "anchored_offline")
# Trusted statuses that must not be shown as a plain green pass.
NOTED_STATUSES = ("anchored_identity_stale", "anchored_offline")
# Warning statuses: the signature may be checked with the key (it was genuinely the creator's),
# but the result is a warning, not a pass and not a failure.  "retired_unanchored": a key
# retired at or after ``TrustPolicy.retired_cutover``, and this seal wasn't anchored before
# the retirement, so it can't be shown to predate it.
WARNING_STATUSES = ("retired_unanchored",)
PLATFORMS = ("twitch", "tiktok", "youtube")
ATTEST_LEVELS = ("organization", "person")
# resolve_dispute: what the reviewer found.  The detail stays in the server's private case file.
DISPUTE_ACTIONS = ("force_pending", "replace_keys")
DISPUTE_REASONS = ("account_takeover", "key_compromise", "veto_abuse", "other")
DISPUTE_SUMMARY_MAX = 500

# -- delegate records (operator-held, short-lived signing keys) ---------------
RECORD_TYPES = (*RECORD_TYPES, "delegate")
# Protocol constant: a delegation may last at most this long from when it is logged.
DELEGATE_MAX_LIFETIME = timedelta(days=30)
DELEGATE_PURPOSES = ("hosted-signing",)
DELEGATE_OPERATOR_MAX = 64
# A delegate key ends with its authorizing key when that key ends untrusted.
DELEGATE_AUTHORISER_REVOKED = "authoriser_revoked"
TRUSTED_STATUSES = (*TRUSTED_STATUSES, "delegated")


class RegistryError(ValueError):
    """A record is malformed or not allowed by the registry rules."""


class AnchorIdentityNotFresh(RegistryError):
    """``check_anchor``: the anchor is genuine, but the creator's identity was stale or failed
    when it was logged, so it doesn't count.  Not an attack signal: skip it."""


class KeyStatus(str, Enum):
    ACTIVE = "active"
    PENDING = "pending"     # time-locked re-registration; not trusted until it takes effect
    RETIRED = "retired"     # no longer used to sign; old content still verifies
    REVOKED = "revoked"     # compromised, lost, transferred or taken away by dispute: never trusted
    EXPIRED = "expired"     # short-lived or delegate key past its expires_at: no longer trusted
    # Operator-held key authorized by a ``delegate`` record: trusted to sign videos (shown as
    # "signed via <operator>"), never to authorize registry records.  Being a separate status
    # (not ACTIVE) makes every "must be an active key" check fail closed for delegates.
    DELEGATED = "delegated"
    # Never stored in the log state: reported by ``CreatorState.under_policy`` for keys a
    # dispute resolution touched when the client does not trust the resolving attester.
    DISPUTED = "disputed"


# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------

_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_PLATFORM_SUBJECT = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")


def creator_id_type(creator_id: str) -> str:
    """'domain' for bare domains, else the platform name (e.g. 'twitch')."""
    return creator_id.split(":", 1)[0] if ":" in creator_id else "domain"


def normalize_creator_id(creator_id: str) -> str:
    """Return the canonical form of ``creator_id`` or raise RegistryError.

    ``example.com`` (domain) or ``<platform>:<stable account id>``.
    """
    if ":" in creator_id:
        platform, _, subject = creator_id.strip().partition(":")
        platform = platform.lower()
        if platform not in PLATFORMS:
            raise RegistryError(f"unknown platform {platform!r}; supported: {', '.join(PLATFORMS)}")
        if not _PLATFORM_SUBJECT.match(subject):
            raise RegistryError("platform account id must be 1-128 of A-Z a-z 0-9 _ . -")
        return f"{platform}:{subject}"  # ids are case-sensitive on some platforms
    s = creator_id.strip().rstrip(".").lower()
    if not s.isascii():
        raise RegistryError("creator_id must be an ASCII domain name (IDNs are not supported yet)")
    if len(s) > 253:
        raise RegistryError("creator_id too long")
    labels = s.split(".")
    if len(labels) < 2:
        raise RegistryError("creator_id must be a domain name such as example.com")
    for label in labels:
        if not _LABEL.match(label):
            raise RegistryError(f"invalid domain label {label!r}")
        if label.startswith("xn--"):
            reasons = confusables.lookalike_reasons(label)
            why = {"mixed_script": "it uses mixed scripts", "whole_script_confusable":
                   "it spells a Latin-looking name in another script"}
            detail = "; ".join(why[r] for r in reasons) or "possible lookalike domain"
            raise RegistryError(f"punycode (xn--) labels are not accepted — {detail}")
    if labels[-1].isdigit():
        raise RegistryError("creator_id must be a domain name, not an IP address")
    return s


# Applied after the UTS #39 skeleton: pairs it doesn't fold together but that the registry
# has always treated as lookalikes (``i``/``l``, ``5``/``s``, hyphens dropped).
_SKELETON_SUBS = [("rn", "m"), ("vv", "w"), ("cl", "d"), ("0", "o"), ("1", "l"),
                  ("i", "l"), ("3", "e"), ("5", "s"), ("-", "")]


def skeleton(creator_id: str) -> str:
    """Collapse visually confusable characters so lookalike names compare equal: UTS #39
    confusables (Cyrillic/Greek homoglyphs, full-width forms, punycode decoded) and then the
    legacy table (docs §6)."""
    if ":" in creator_id:
        return creator_id  # stable platform ids; lookalikes apply to display handles, not ids
    s = confusables.name_skeleton(creator_id)
    for a, b in _SKELETON_SUBS:
        s = s.replace(a, b)
    return s


def dns_record_value(key_id: str) -> str:
    return f"{DNS_TOKEN} key={key_id}"


def challenge(creator_id: str, public_key_b64: str) -> dict:
    """Instructions for proving control of ``creator_id`` for this key."""
    cid = normalize_creator_id(creator_id)
    CreatorPublicKey.from_base64(public_key_b64)
    kid = key_id_for(public_key_b64)
    if creator_id_type(cid) != "domain":
        return {"creator_id": cid, "key_id": kid, "oauth": {"provider": creator_id_type(cid)}}
    return {
        "creator_id": cid,
        "key_id": kid,
        "dns": {"name": f"{DNS_PREFIX}.{cid}", "type": "TXT", "value": dns_record_value(kid)},
        "well_known": {
            "url": f"https://{cid}{WELL_KNOWN_PATH}",
            "body": {"creator_id": cid, "public_key_b64": public_key_b64,
                     "keys": [{"public_key_b64": public_key_b64}]},
        },
    }


# ---------------------------------------------------------------------------
# Canonical encoding and signing
# ---------------------------------------------------------------------------

def canonical_json(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sign_record(record: dict, key: CreatorKey) -> dict:
    return {
        "key_id": key_id_for(key.public_key.to_base64()),
        "sig": b64e(key.sign(SIG_CONTEXT + canonical_json(record))),
    }


def _sig_valid(record: dict, signatures: list[dict], public_key_b64: str) -> bool:
    kid = key_id_for(public_key_b64)
    pub = CreatorPublicKey.from_base64(public_key_b64)
    payload = SIG_CONTEXT + canonical_json(record)
    for s in signatures:
        if s.get("key_id") == kid:
            try:
                pub.verify(b64d(s["sig"]), payload)
                return True
            except (InvalidSignatureError, ValueError, KeyError):
                return False
    return False


def record_signed_by(record: dict, signatures: list[dict], public_key_b64: str) -> bool:
    """True if ``signatures`` contains a valid signature over ``record`` by this key."""
    return _sig_valid(record, signatures, public_key_b64)


# -- record builders (client side) -------------------------------------------

def make_register(creator_id: str, key: CreatorKey, *, prev: str | None = None,
                  supersedes: list[dict] | None = None, co_signers: "list[CreatorKey] | tuple" = ()) -> dict:
    """``co_signers``: existing active keys of the creator; if any signs, a
    re-registration takes effect immediately instead of after RECOVERY_DELAY."""
    record = {
        "type": "register",
        "creator_id": normalize_creator_id(creator_id),
        "public_key_b64": key.public_key.to_base64(),
        "prev": prev,
        "supersedes": supersedes or [],
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, k) for k in (key, *co_signers)]}


def make_veto(creator_id: str, signer: CreatorKey, pending_index: int, *, prev: str | None,
              reason: str = "not authorized by the owner") -> dict:
    record = {
        "type": "veto",
        "creator_id": normalize_creator_id(creator_id),
        "signer_key_id": key_id_for(signer.public_key.to_base64()),
        "pending_index": pending_index,
        "reason": reason,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, signer)]}


def make_add_key(creator_id: str, signer: CreatorKey, new_key: CreatorKey, *, prev: str | None,
                 expires_at: str | None = None) -> dict:
    """``expires_at`` makes the new key a short-lived *owner* key: until it expires it has full
    authority (it can add, rotate and revoke keys).  Never give one to a third party: hosted or
    pipeline signing uses ``make_delegate``, whose key can sign videos but not records."""
    record = {
        "type": "add_key",
        "creator_id": normalize_creator_id(creator_id),
        "signer_key_id": key_id_for(signer.public_key.to_base64()),
        "public_key_b64": new_key.public_key.to_base64(),
        "prev": prev,
        "issued_at": now_iso(),
    }
    if expires_at is not None:
        record["expires_at"] = expires_at
    return {"record": record, "signatures": [sign_record(record, signer), sign_record(record, new_key)]}


def make_delegate(creator_id: str, signer: CreatorKey, delegate_public_key_b64: str, *, operator: str,
                  expires_at: str, prev: str | None, max_videos: int | None = None,
                  purpose: str = "hosted-signing") -> dict:
    """Authorize an operator-held key.  Signed here by the creator's ``signer`` only: the
    operator adds the delegate key's own signature (``sign_record``) before submitting."""
    scope: dict = {"purpose": purpose}
    if max_videos is not None:
        scope["max_videos"] = max_videos
    record = {
        "type": "delegate",
        "creator_id": normalize_creator_id(creator_id),
        "signer_key_id": key_id_for(signer.public_key.to_base64()),
        "delegate_public_key_b64": delegate_public_key_b64,
        "operator": operator,
        "scope": scope,
        "expires_at": expires_at,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, signer)]}


def make_rotate(creator_id: str, old_key: CreatorKey, new_key: CreatorKey, *, prev: str | None) -> dict:
    record = {
        "type": "rotate",
        "creator_id": normalize_creator_id(creator_id),
        "old_key_id": key_id_for(old_key.public_key.to_base64()),
        "public_key_b64": new_key.public_key.to_base64(),
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, old_key), sign_record(record, new_key)]}


def make_revoke(creator_id: str, signer: CreatorKey, key_id: str, *, reason: str, prev: str | None,
                compromised_since: str | None = None) -> dict:
    record = {
        "type": "revoke",
        "creator_id": normalize_creator_id(creator_id),
        "key_id": key_id,
        "reason": reason,
        "compromised_since": compromised_since,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, signer)]}


def make_attest(creator_id: str, attester: CreatorKey, claim: dict, *, prev: str | None,
                expires_at: str | None = None) -> dict:
    record = {
        "type": "attest",
        "creator_id": normalize_creator_id(creator_id),
        "attester_public_key_b64": attester.public_key.to_base64(),
        "claim": claim,
        "expires_at": expires_at,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, attester)]}


def make_revoke_attest(creator_id: str, attester: CreatorKey, attest_index: int, *, prev: str | None,
                       reason: str = "withdrawn") -> dict:
    record = {
        "type": "revoke_attest",
        "creator_id": normalize_creator_id(creator_id),
        "attester_public_key_b64": attester.public_key.to_base64(),
        "attest_index": attest_index,
        "reason": reason,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, attester)]}


def make_resolve_dispute(creator_id: str, attester: CreatorKey, *, action: str, public_key_b64: str,
                         dispute_id: str, reason: str, summary: str, prev: str | None,
                         register_index: int | None = None, revoke: list[dict] | None = None) -> dict:
    """An attester's ruling on a contested identity.  ``summary`` is public: never put
    claimant contact details or private evidence in it."""
    record = {
        "type": "resolve_dispute",
        "creator_id": normalize_creator_id(creator_id),
        "attester_public_key_b64": attester.public_key.to_base64(),
        "dispute_id": dispute_id,
        "action": action,
        "register_index": register_index,
        "public_key_b64": public_key_b64,
        "revoke": revoke or [],
        "reason": reason,
        "summary": summary,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, attester)]}


def make_reverify(creator_id: str, key: CreatorKey, *, prev: str | None) -> dict:
    """Owner-initiated re-verification: the registry re-runs the identity proof for this key
    (domain check, or the platform sign-in ticket sent alongside as ``proof_ticket``)."""
    record = {
        "type": "reverify",
        "creator_id": normalize_creator_id(creator_id),
        "key_id": key_id_for(key.public_key.to_base64()),
        "result": "ok",
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, key)]}


def make_log_reverify(creator_id: str, key_id: str, result: str, *, prev: str | None) -> dict:
    """Registry-initiated re-verification (scheduled domain re-checks).  Unsigned: like the
    proof evidence on ``register``, its authority is the log that includes it."""
    record = {
        "type": "reverify",
        "creator_id": normalize_creator_id(creator_id),
        "key_id": key_id,
        "result": result,
        "prev": prev,
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": []}


# -- seal anchoring ------------------------------------------------------------

def seal_hash(seal: object) -> bytes:
    """The hash an ``anchor`` logs for one signed video.

    * ``VideoSeal`` (per-frame styles): SHA-256 of its binary encoding (``to_bytes``), which
      covers the creator, video id, frame count, final chain hash, embedded public key and the
      seal signature.  Raw bytes are taken as that encoding.
    * ``SegmentManifest`` (segment styles): SHA-256 of ``anchor_bytes()`` — every segment
      signature and the final seal, behind the domain tag ``segments.ANCHOR_DOMAIN``.  A
      VideoSeal encoding starts with its version byte 0x02, so the two pre-images never collide.
    """
    if isinstance(seal, (bytes, bytearray)):
        data = bytes(seal)
    elif callable(getattr(seal, "anchor_bytes", None)):
        data = seal.anchor_bytes()  # type: ignore[union-attr]
    else:
        data = seal.to_bytes()  # type: ignore[union-attr]
    return hashlib.sha256(data).digest()


def anchor_tree(seal_hashes: "list[bytes]") -> MerkleTree:
    """The batch Merkle tree an ``anchor`` commits to: RFC 6962 leaves ``SHA-256(0x00 ‖ seal_hash)``
    in submission order.  A single seal is a batch of one (root = its leaf hash)."""
    if not seal_hashes:
        raise RegistryError("an anchor needs at least one seal hash")
    if len(seal_hashes) > MAX_ANCHOR_BATCH:
        raise RegistryError(f"at most {MAX_ANCHOR_BATCH} seals per anchor")
    for h in seal_hashes:
        if not isinstance(h, (bytes, bytearray)) or len(h) != 32:
            raise RegistryError("seal hashes must be 32-byte SHA-256 digests")
    return MerkleTree([leaf_hash(bytes(h)) for h in seal_hashes])


def make_anchor(creator_id: str, key: CreatorKey, seal_hashes: "list[bytes]") -> dict:
    """Anchor one or more seals signed by ``key``.  The submission carries ``seal_hashes``
    (hex) beside the signed record so the registry can serve per-seal lookups; the log entry
    itself stores only the batch root and size.  No ``prev``: anchors are outside the
    creator's chain, so concurrent signers never race on it."""
    tree = anchor_tree(seal_hashes)
    record = {
        "type": "anchor",
        "creator_id": normalize_creator_id(creator_id),
        "key_id": key_id_for(key.public_key.to_base64()),
        "root": tree.root().hex(),
        "size": len(tree),
        "issued_at": now_iso(),
    }
    return {"record": record, "signatures": [sign_record(record, key)],
            "seal_hashes": [bytes(h).hex() for h in seal_hashes]}


def anchor_proof(seal_hashes: "list[bytes]", index: int) -> list[bytes]:
    """Inclusion proof of ``seal_hashes[index]`` in its batch (empty for a batch of one)."""
    return anchor_tree(seal_hashes).inclusion_proof(index)


def make_entry(submission: dict, *, proof: dict | None, logged_at: str | None = None) -> bytes:
    """Wrap a signed submission into the exact leaf bytes stored in the log."""
    return canonical_json({
        "v": ENTRY_VERSION,
        "record": submission["record"],
        "signatures": submission["signatures"],
        "proof": proof,
        "logged_at": logged_at or now_iso(),
    })


def parse_entry(leaf: bytes) -> dict:
    try:
        entry = json.loads(leaf.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryError(f"entry is not valid JSON: {exc}") from exc
    if not isinstance(entry, dict) or entry.get("v") != ENTRY_VERSION:
        raise RegistryError("unsupported entry version")
    if not isinstance(entry.get("record"), dict) or not isinstance(entry.get("signatures"), list):
        raise RegistryError("entry missing record or signatures")
    return entry


# ---------------------------------------------------------------------------
# State machine (shared by server and clients)
# ---------------------------------------------------------------------------

@dataclass
class KeyInfo:
    key_id: str
    public_key_b64: str
    status: KeyStatus
    added_index: int
    added_at: str
    ended_index: int | None = None
    ended_at: str | None = None
    reason: str | None = None
    compromised_since: str | None = None
    expires_at: str | None = None       # short-lived keys (add_key with expires_at, delegate)
    # Delegate keys only: {"operator", "scope", "delegated_by" (authorizing key id)}.
    delegate: dict | None = None

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["status"] = self.status.value
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "KeyInfo":
        return cls(**{**d, "status": KeyStatus(d["status"])})


@dataclass
class CreatorState:
    creator_id: str
    keys: dict[str, KeyInfo] = field(default_factory=dict)
    head: str | None = None              # hex leaf hash of the latest entry (for ``prev``)
    entry_indexes: list[int] = field(default_factory=list)
    proof_methods: list[str] = field(default_factory=list)
    profile: dict | None = None          # platform account: {"platform", "handle", "display_name", "profile_url"}
    attestations: list[dict] = field(default_factory=list)
    # Time-locked re-registrations: {"index", "key_id", "effective_at", "supersedes", "profile", "proof_method"}
    pending: list[dict] = field(default_factory=list)
    # Vetoed re-registrations (pending dict + "veto_index"), kept so a dispute can force one through.
    vetoed: list[dict] = field(default_factory=list)
    # Dispute resolutions: {"index", "dispute_id", "attester_key_id", "action", "activated_key_id",
    #  "ended_key_ids", "cancelled_key_ids", "reason", "summary", "logged_at"}
    disputes: list[dict] = field(default_factory=list)
    # When the identity proof was last confirmed (register, reverify ok, dispute ruling), and
    # when a registry re-check last *failed* (cleared by a later success).  Log time, ISO-8601.
    verified_at: str | None = None
    verify_failed_at: str | None = None
    # Domain identities: set when a registration proved the domain, cleared once the registry's
    # own scheduled re-check (an unsigned ``reverify`` ok) or a dispute ruling confirms it later.
    # Until then the proof rests on a single moment, so UIs label the identity "new". The owner's
    # own reverify does not clear it: whoever holds the domain at that moment could sign one.
    unconfirmed_since: str | None = None

    def settled(self, at: datetime | None = None) -> "CreatorState":
        """The state as of ``at`` (default now): pending re-registrations whose
        delay has passed take effect.  Returns a copy."""
        at = at or datetime.now(timezone.utc)
        s = CreatorState.from_dict(self.to_dict())
        for p in list(s.pending):
            if parse_timestamp(p["effective_at"]) > at:
                continue
            for sup in p.get("supersedes") or []:
                info = s.keys.get(sup.get("key_id"))
                if info is None or info.status in (KeyStatus.REVOKED, KeyStatus.PENDING):
                    continue
                reason = sup.get("reason") or "superseded"
                if reason in UNTRUSTED_END_REASONS:
                    info.status, info.compromised_since = KeyStatus.REVOKED, sup.get("compromised_since")
                    _revoke_delegates_of(s, info.key_id, p["index"], p["effective_at"])
                elif info.status == KeyStatus.RETIRED:
                    continue
                else:
                    info.status = KeyStatus.RETIRED
                info.ended_index, info.ended_at, info.reason = p["index"], p["effective_at"], reason
            key = s.keys.get(p["key_id"])
            if key is not None and key.status == KeyStatus.PENDING:
                key.status = KeyStatus.ACTIVE
            if p.get("profile"):
                s.profile = p["profile"]
            if p.get("proof_method"):
                s.proof_methods.append(p["proof_method"])
            if p.get("verified_at"):
                s.verified_at, s.verify_failed_at = p["verified_at"], None
                if creator_id_type(s.creator_id) == "domain":
                    s.unconfirmed_since = p["verified_at"]
            s.pending.remove(p)
        # Short-lived keys stop being trusted once they expire.
        for k in s.keys.values():
            if (k.expires_at and k.status in (KeyStatus.ACTIVE, KeyStatus.RETIRED, KeyStatus.DELEGATED)
                    and parse_timestamp(k.expires_at) <= at):
                k.status = KeyStatus.EXPIRED
                if k.ended_at is None:
                    k.ended_at, k.reason = k.expires_at, "expired"
        return s

    def active_keys(self) -> list[KeyInfo]:
        return sorted((k for k in self.keys.values() if k.status == KeyStatus.ACTIVE),
                      key=lambda k: k.added_index, reverse=True)

    def key_for(self, public_key_b64: str) -> KeyInfo | None:
        try:
            return self.keys.get(key_id_for(public_key_b64))
        except ValueError:
            return None

    def to_dict(self) -> dict:
        return {
            "creator_id": self.creator_id,
            "keys": [k.to_dict() for k in sorted(self.keys.values(), key=lambda k: k.added_index)],
            "head": self.head,
            "entry_indexes": list(self.entry_indexes),
            "proof_methods": list(self.proof_methods),
            "profile": dict(self.profile) if self.profile else None,
            "attestations": [dict(a) for a in self.attestations],
            "pending": [dict(p) for p in self.pending],
            "vetoed": [dict(p) for p in self.vetoed],
            "disputes": [dict(d) for d in self.disputes],
            "verified_at": self.verified_at,
            "verify_failed_at": self.verify_failed_at,
            "unconfirmed_since": self.unconfirmed_since,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "CreatorState":
        keys = {k["key_id"]: KeyInfo.from_dict(k) for k in d["keys"]}
        return cls(d["creator_id"], keys, d.get("head"), list(d.get("entry_indexes", [])),
                   list(d.get("proof_methods", [])), d.get("profile"),
                   [dict(a) for a in d.get("attestations", [])],
                   [dict(p) for p in d.get("pending", [])],
                   [dict(p) for p in d.get("vetoed", [])],
                   [dict(x) for x in d.get("disputes", [])],
                   d.get("verified_at"), d.get("verify_failed_at"), d.get("unconfirmed_since"))

    def under_policy(self, trusted_attesters: "set[str] | frozenset[str]") -> "CreatorState":
        """This state as seen by a client that trusts only ``trusted_attesters``.

        The log state always applies ``resolve_dispute`` records (so every replica
        agrees on it and later records chain), but a client should not let an
        attester it does not trust decide who owns an identity.  Such a client
        fails closed: every key the untrusted resolution activated, ended or
        canceled, and every key added after it, is reported as DISPUTED (keys
        already REVOKED stay revoked).  Neither side of the dispute verifies for
        that client; content signed by untouched, earlier keys still does.
        """
        untrusted = [d for d in self.disputes if d["attester_key_id"] not in trusted_attesters]
        s = CreatorState.from_dict(self.to_dict())
        if not untrusted:
            return s
        first = min(d["index"] for d in untrusted)
        touched: set[str] = set()
        for d in untrusted:
            touched.add(d["activated_key_id"])
            touched.update(d.get("ended_key_ids") or [])
            touched.update(d.get("cancelled_key_ids") or [])
        for k in s.keys.values():
            if (k.key_id in touched or k.added_index > first) and k.status != KeyStatus.REVOKED:
                k.status = KeyStatus.DISPUTED
        return s

    def identity(self, trusted_attesters: "set[str] | frozenset[str]" = frozenset(),
                 now: datetime | None = None, policy: "TrustPolicy | None" = None) -> dict:
        """What a viewer should be shown: display name and the strongest assurance level.

        ``trusted_attesters`` is the set of attester key ids this verifier accepts
        (its trust policy).  Base level is 'domain' or 'account' from the proof.
        """
        now = now or datetime.now(timezone.utc)
        kind = creator_id_type(self.creator_id)
        display = self.creator_id if kind == "domain" else (
            "@" + (self.profile or {}).get("handle", "") if (self.profile or {}).get("handle") else self.creator_id)
        active = []
        for a in self.attestations:
            if a.get("revoked_index") is not None or a["attester_key_id"] not in trusted_attesters:
                continue
            exp = a.get("expires_at")
            if exp and parse_timestamp(exp) <= now:
                continue
            active.append(a)
        rank = {"organization": 2, "person": 2}
        best = max(active, key=lambda a: (rank.get(a["claim"].get("level"), 0), a["index"]), default=None)
        return {
            "creator_id": self.creator_id,
            "type": kind,
            "platform": None if kind == "domain" else kind,
            "display": display,
            "display_name": (self.profile or {}).get("display_name"),
            "profile_url": (self.profile or {}).get("profile_url"),
            "level": best["claim"]["level"] if best else ("domain" if kind == "domain" else "account"),
            "verified_name": best["claim"].get("name") if best else None,
            "verified_by": best["attester_key_id"] if best else None,
            # Re-registrations waiting out RECOVERY_DELAY: UIs should warn about these.
            "pending": [{"index": p["index"], "key_id": p["key_id"], "effective_at": p["effective_at"]}
                        for p in self.pending],
            # Public dispute rulings.  ``contested``: a ruling by an attester this verifier does
            # not trust exists, so the keys it touched are reported as 'disputed'.
            "disputes": [{"index": d["index"], "dispute_id": d["dispute_id"], "reason": d["reason"],
                          "summary": d["summary"], "attester_key_id": d["attester_key_id"],
                          "trusted": d["attester_key_id"] in trusted_attesters, "logged_at": d["logged_at"]}
                         for d in self.disputes],
            "contested": any(d["attester_key_id"] not in trusted_attesters for d in self.disputes),
            # Freshness of the identity proof (TrustPolicy): "fresh", "stale" or "failed".
            "verified_at": self.verified_at,
            "verify_failed_at": self.verify_failed_at,
            "identity_status": self.identity_status(policy or DEFAULT_POLICY, now),
            # A domain proved only at registration, not yet re-checked by the registry: show "new".
            "unconfirmed_since": self.unconfirmed_since,
        }

    def identity_status(self, policy: "TrustPolicy", now: datetime | None = None) -> str:
        """'fresh', 'stale' (not re-verified within the policy window) or 'failed'
        (the registry's latest re-check failed)."""
        now = now or datetime.now(timezone.utc)
        if self.verify_failed_at and (not self.verified_at or self.verify_failed_at >= self.verified_at):
            return "failed"
        if not self.verified_at or now - parse_timestamp(self.verified_at) > policy.identity_max_age(self.creator_id):
            return "stale"
        return "fresh"


@dataclass(frozen=True)
class AnchorInfo:
    """A verified ``anchor`` covering one seal: the log vouches that the seal existed at ``logged_at``.

    Produced by ``check_anchor`` (clients, from proofs) or the server's own log.  ``key_event``
    is filled in by resolvers once the anchor has rescued a key: "revoked" or "expired".
    """
    creator_id: str
    key_id: str
    index: int              # log index of the anchor entry
    logged_at: str          # the trusted signing time
    root: str               # batch root (hex)
    size: int               # seals in the batch
    seal_hash: str          # hex SHA-256 of the seal
    batch_index: int
    key_event: str | None = None
    # Set for an anchor checked offline from a proof bundle: the bundle's signed tree head time
    # (ISO-8601).  Nothing logged after it, such as a later revocation, was checked.
    checked_through: str | None = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


# Registry times (logged_at, expires_at, compromised_since, ...) are protocol: every replay of
# the log must read them the same way. datetime.fromisoformat can't promise that: its C parser
# changed in a CPython 3.13 patch release (an empty fraction, "00:00:00.+00:00", and a zero
# offset with microseconds), and the server runs 3.12. So one format is accepted, the one every
# producer writes (datetime.isoformat() of an aware time; nowIso() in api/web/*.html), and the
# datetime is built from its parts. tests/test_registry_timestamps.py.
_TIMESTAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?"
                        r"(?:(Z)|([+-])(\d{2}):(\d{2}))", re.ASCII)
TIMESTAMP_FORMAT = "YYYY-MM-DDTHH:MM:SS[.ffffff] with Z or +HH:MM"


def parse_timestamp(value: object) -> datetime:
    """A registry timestamp → aware datetime, the same on every Python; RegistryError otherwise."""
    m = _TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    if m is None:
        raise RegistryError(f"timestamp must be {TIMESTAMP_FORMAT}, not {value!r:.60}")
    y, mo, d, h, mi, sec, frac, z, sign, oh, om = m.groups()
    if z or (oh == "00" and om == "00"):
        tz = timezone.utc                       # as fromisoformat: a zero offset is UTC
    elif int(oh) > 23 or int(om) > 59:
        raise RegistryError(f"timestamp offset out of range: {value!r:.60}")
    else:
        off = timedelta(hours=int(oh), minutes=int(om))
        tz = timezone(off if sign == "+" else -off)
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec),
                        int((frac or "0").ljust(6, "0")), tzinfo=tz)
    except ValueError as exc:
        raise RegistryError(f"timestamp is not a real time: {value!r:.60}") from exc


def _parse_time(value: str | None) -> datetime | None:
    """A registry timestamp, or None if missing or unreadable (callers fail closed on None)."""
    try:
        return parse_timestamp(value) if value else None
    except RegistryError:
        return None


def anchor_cutoff(info: KeyInfo) -> datetime | None:
    """The time before which an anchor proves a seal predates the key's loss of trust.

    Revoked: ``compromised_since`` if the revocation names one, else the revocation's log time.
    Expired: ``expires_at``.  Retired: the retirement's log time (``ended_at``).  None for other
    statuses, or if the time can't be read (fail closed).
    """
    if info.status == KeyStatus.REVOKED:
        if info.compromised_since:
            return _parse_time(info.compromised_since)   # unreadable claim: fail closed
        return _parse_time(info.ended_at)
    if info.status == KeyStatus.EXPIRED:
        return _parse_time(info.expires_at)
    if info.status == KeyStatus.RETIRED:
        return _parse_time(info.ended_at)
    return None


def anchor_covers(info: KeyInfo, anchor: "AnchorInfo | None") -> bool:
    """True if ``anchor`` (by this very key) counts for it: logged strictly before the key's
    cut-off for a revoked, expired or retired key; any anchor by the key while it is still
    active or delegated (``check_anchor`` already proved the key was usable then)."""
    if anchor is None or anchor.key_id != info.key_id:
        return False
    at = _parse_time(anchor.logged_at)
    if at is None:
        return False
    if info.status in (KeyStatus.ACTIVE, KeyStatus.DELEGATED):
        return True
    cutoff = anchor_cutoff(info)
    return cutoff is not None and at < cutoff


# Statuses (without an anchor) that a valid anchor of the seal can change, so resolvers only
# look a seal up for these: revoked / expired ("anchored"), retired after the cut-over
# ("retired"), and a lapsed identity ("anchored_identity_stale").
ANCHOR_LOOKUP_STATUSES = ("revoked", "expired", "retired_unanchored", "identity_stale", "identity_failed")


def with_key_event(anchor: "AnchorInfo", state: "CreatorState | None", public_key_b64: str) -> "AnchorInfo":
    """``anchor`` with ``key_event`` set to what happened to the key since: "revoked", "expired",
    "retired", or None (still active or delegated)."""
    info = state.key_for(public_key_b64) if state else None
    event = info.status.value if info and info.status in (
        KeyStatus.REVOKED, KeyStatus.EXPIRED, KeyStatus.RETIRED) else None
    return AnchorInfo(**{**anchor.to_dict(), "key_event": event})


def retired_before_cutover(info: KeyInfo, policy: "TrustPolicy") -> bool:
    """A key retired before ``policy.retired_cutover`` keeps the unbounded ``retired`` pass."""
    ended = _parse_time(info.ended_at)
    return ended is not None and ended < policy.retired_cutover


def check_anchor(creator_entries: "list[tuple[int, bytes]]", anchor_index: int, anchor_leaf: bytes,
                 seal_digest: bytes, batch_index: int, batch_proof: "list[bytes]", public_key_b64: str,
                 *, checkpoint_time: int | None = None, policy: "TrustPolicy | None" = None) -> AnchorInfo:
    """Verify that ``anchor_leaf`` anchors the seal ``seal_digest`` for ``public_key_b64``.

    ``creator_entries`` is the creator's verified chain (index, leaf) — every non-anchor entry
    of that creator in the log.  The anchor's own validity is re-derived by replaying the
    entries logged before it and running ``apply_entry`` on the anchor, so the key must have
    been active and unexpired, *in the log's own order*, when the anchor was logged.  Also
    checks the batch inclusion proof, that the anchoring key is the seal's key, and that
    ``logged_at`` is consistent with its neighbors (no backdating past an earlier entry), and
    that the creator's identity was fresh under ``policy`` (default ``DEFAULT_POLICY``) when the
    anchor was logged: ``verified_at`` within the window and no failed re-check since, as of the
    anchor's index.  An anchor logged under a lapsed identity doesn't count (docs §4.6).
    The caller has already checked the log inclusion of every leaf.  Raises RegistryError.
    """
    state: CreatorState | None = None
    prev_time = next_time = None
    for idx, leaf in sorted(creator_entries):
        if idx < anchor_index:
            state = apply_entry(state, leaf, idx)
            prev_time = parse_entry(leaf).get("logged_at")
        elif idx > anchor_index:
            next_time = parse_entry(leaf).get("logged_at")
            break
        else:
            raise RegistryError("anchor index collides with a chain entry")
    if state is None:
        raise RegistryError("anchor precedes the creator's registration")
    entry = parse_entry(anchor_leaf)
    record = entry["record"]
    if record.get("type") != "anchor" or record.get("creator_id") != state.creator_id:
        raise RegistryError("not an anchor for this creator")
    apply_entry(state, anchor_leaf, anchor_index)        # key active + unexpired + signature
    if record.get("key_id") != key_id_for(public_key_b64):
        raise RegistryError("anchor was signed by a different key than the seal")
    at = _parse_time(entry["logged_at"])
    for bound, later in ((prev_time, False), (next_time, True)):
        b = _parse_time(bound)
        if b is not None and at is not None and (at < b if not later else at > b):
            raise RegistryError("anchor logged_at is out of order with the creator's entries")
    if checkpoint_time is not None and at is not None and at.timestamp() > checkpoint_time:
        raise RegistryError("anchor logged_at is after the tree head that includes it")
    if at is None or state.settled(at).identity_status(policy or DEFAULT_POLICY, at) != "fresh":
        raise AnchorIdentityNotFresh("the creator's identity was not fresh when the anchor was logged")
    try:
        verify_inclusion(leaf_hash(seal_digest), batch_index, int(record["size"]), batch_proof,
                         bytes.fromhex(record["root"]))
    except (ProofError, ValueError, KeyError) as exc:
        raise RegistryError(f"seal is not in the anchored batch: {exc}") from exc
    return AnchorInfo(state.creator_id, record["key_id"], anchor_index, entry["logged_at"], record["root"],
                      int(record["size"]), seal_digest.hex(), batch_index)


def evaluate_key(state: CreatorState | None, public_key_b64: str, *,
                 policy: TrustPolicy = DEFAULT_POLICY, now: datetime | None = None,
                 anchor: AnchorInfo | None = None) -> str | None:
    """Trust status of ``public_key_b64`` for this creator right now.

    ``state`` should already reflect the verifier's attester trust policy
    (``under_policy``).  ``anchor``: a verified anchor of the seal being checked
    (``check_anchor``, which also proves the identity was fresh when it was logged).  It
    matters for a revoked, expired or retired key, and once the identity is no longer fresh.
    Returns one of:

    * ``"active"`` / ``"delegated"`` — trusted (delegated: an operator-held delegate key)
    * ``"retired"`` — trusted: a normally rotated key, and ``anchor`` was logged before the
      retirement, or the key was retired before ``policy.retired_cutover``
    * ``"anchored"`` — trusted: the key is revoked or expired, but ``anchor`` was logged before
      ``compromised_since`` (else before the revocation) or before ``expires_at``
    * ``"anchored_identity_stale"`` — trusted with a note: ``anchor`` counts for the key (as
      above, or the key is still active / delegated), but the identity is not currently
      verified.  Shown amber: "identity verified at signing, not currently verified"
    * ``"retired_unanchored"`` — warning (``WARNING_STATUSES``): retired at or after the
      cut-over, and this seal has no anchor from before the retirement
    * ``"revoked"`` / ``"expired"`` / ``"pending"`` / ``"disputed"`` — key not trusted
    * ``"unregistered"`` — the creator exists but this key isn't theirs
    * ``"identity_failed"`` — no anchor, and the registry's latest re-check of the identity failed
    * ``"identity_stale"`` — no anchor, and the identity wasn't re-verified within the policy window
    * ``None`` — creator not registered
    """
    if state is None:
        return None
    now = now or datetime.now(timezone.utc)
    s = state.settled(now)
    info = s.key_for(public_key_b64)
    if info is None:
        return "unregistered"
    covered = anchor_covers(info, anchor)
    status = info.status.value
    if info.status == KeyStatus.RETIRED:
        if not covered and not retired_before_cutover(info, policy):
            status = "retired_unanchored"
    elif status not in TRUSTED_STATUSES:
        if not covered:
            return status
        status = "anchored"
    # The anchor proves the identity was fresh when the seal was made (``check_anchor``), so a
    # covered video stays trusted when the identity later lapses, with a note.  Without one,
    # freshness applies as before: it still gates new signing and un-anchored videos.
    freshness = s.identity_status(policy, now)
    if freshness != "fresh":
        return "anchored_identity_stale" if covered else f"identity_{freshness}"
    return status


def delegation_for(state: CreatorState | None, public_key_b64: str) -> dict | None:
    """If ``public_key_b64`` is a delegate key of this creator: who operates it and for how long.

    ``{"operator", "creator_id", "delegated_by", "expires_at", "scope"}``, else None.  This is
    descriptive only; whether the key is trusted *now* is ``evaluate_key``'s answer.
    """
    if state is None:
        return None
    info = state.key_for(public_key_b64)
    if info is None or not info.delegate:
        return None
    return {"operator": info.delegate["operator"], "creator_id": state.creator_id,
            "delegated_by": info.delegate["delegated_by"], "expires_at": info.expires_at,
            "scope": dict(info.delegate.get("scope") or {})}


def delegation_label(delegation: dict, creator: str) -> str:
    """Viewer-facing text for a delegated signature."""
    return f"signed via {delegation['operator']} for {creator}"


def _require_key(record: dict, field_name: str = "public_key_b64") -> str:
    b64 = record.get(field_name)
    if not isinstance(b64, str):
        raise RegistryError(f"record missing {field_name}")
    try:
        CreatorPublicKey.from_base64(b64)
    except Exception as exc:
        raise RegistryError(f"invalid public key in {field_name}") from exc
    return b64


def _check_identity_proof(cid: str, proof: object, b64: str, what: str) -> dict | None:
    """Validate the log-attached proof evidence that ``b64`` controls ``cid``.
    Returns the platform profile (None for domains)."""
    kind = creator_id_type(cid)
    if kind == "domain":
        if not isinstance(proof, dict) or proof.get("method") not in ("dns", "well-known"):
            raise RegistryError(f"{what} requires domain proof evidence")
        if proof.get("key_id") != key_id_for(b64):
            raise RegistryError("domain proof is for a different key")
        return None
    if (not isinstance(proof, dict) or proof.get("method") != "oauth"
            or proof.get("provider") != kind or proof.get("subject") != cid.split(":", 1)[1]):
        raise RegistryError(f"{what} requires a platform sign-in proof for this exact account")
    if proof.get("key_id") != key_id_for(b64):
        raise RegistryError("platform proof is for a different key")
    profile = {k: proof.get(k) for k in ("handle", "display_name", "profile_url")}
    profile["platform"] = kind
    return profile


def apply_entry(state: CreatorState | None, leaf: bytes, index: int,
                *, key_owner: Callable[[str], str | None] | None = None) -> CreatorState:
    """Validate ``leaf`` against the creator's current ``state`` and return the new state.

    ``key_owner(key_id)`` optionally reports which creator already owns a key
    (the server passes this for the global one-key-one-creator rule).
    Raises RegistryError if the entry is not allowed.  ``state`` is not mutated.
    """
    entry = parse_entry(leaf)
    record, sigs = entry["record"], entry["signatures"]
    rtype = record.get("type")
    if rtype not in RECORD_TYPES:
        raise RegistryError(f"unknown record type {rtype!r}")

    cid = record.get("creator_id")
    if not isinstance(cid, str) or normalize_creator_id(cid) != cid:
        raise RegistryError("creator_id is not in canonical form")
    if state is not None and state.creator_id != cid:
        raise RegistryError("entry belongs to a different creator")
    if rtype in UNCHAINED_TYPES:
        return _apply_anchor(state, entry)
    expected_prev = state.head if state else None
    if record.get("prev") != expected_prev:
        raise RegistryError("prev does not match the creator's latest entry (stale or replayed record)")

    logged_at = entry.get("logged_at") or ""
    try:
        logged_dt = parse_timestamp(logged_at)
    except (TypeError, ValueError) as exc:
        raise RegistryError("entry has no valid logged_at") from exc
    # Let time-locked re-registrations whose delay passed before this entry take effect.
    new = state.settled(logged_dt) if state else CreatorState(cid)

    def add_key(b64: str, status: KeyStatus = KeyStatus.ACTIVE) -> None:
        kid = key_id_for(b64)
        if kid in new.keys:
            raise RegistryError("key is already registered for this creator (revoked keys cannot return)")
        if key_owner is not None:
            owner = key_owner(kid)
            if owner is not None and owner != cid:
                raise RegistryError("key is already registered to another creator")
        new.keys[kid] = KeyInfo(kid, b64, status, index, logged_at)

    def end_key(kid: str, reason: str, compromised_since: str | None = None) -> None:
        info = new.keys.get(kid)
        if info is None:
            raise RegistryError(f"unknown key {kid}")
        if info.status == KeyStatus.REVOKED:
            raise RegistryError("key is already revoked")
        if reason not in REVOKE_REASONS:
            raise RegistryError(f"reason must be one of {REVOKE_REASONS}")
        if reason in UNTRUSTED_END_REASONS:
            info.status = KeyStatus.REVOKED
            info.compromised_since = compromised_since
            _revoke_delegates_of(new, kid, index, logged_at)
        elif info.status in (KeyStatus.RETIRED, KeyStatus.EXPIRED):
            raise RegistryError("key is already retired")
        else:
            info.status = KeyStatus.RETIRED
        info.ended_index, info.ended_at, info.reason = index, logged_at, reason

    def active_signer(kid: str | None) -> KeyInfo:
        info = new.keys.get(kid or "")
        if info is None or info.status != KeyStatus.ACTIVE:
            raise RegistryError("signer is not an active key of this creator")
        if not _sig_valid(record, sigs, info.public_key_b64):
            raise RegistryError("missing or invalid signature by the authorizing key")
        return info

    if rtype == "register":
        b64 = _require_key(record)
        if not _sig_valid(record, sigs, b64):
            raise RegistryError("register must be signed by the key being registered")
        proof = entry.get("proof")
        profile = _check_identity_proof(cid, proof, b64, "register")
        supersedes = record.get("supersedes") or []
        if supersedes and state is None:
            raise RegistryError("nothing to supersede for a new creator")
        current = new.active_keys()
        co_signed = any(_sig_valid(record, sigs, k.public_key_b64) for k in current)
        if current and not co_signed:
            # Proof-only re-registration of an identity someone already holds keys for:
            # time-locked so the current owner can veto it.
            if new.pending:
                raise RegistryError("a re-registration is already pending for this creator")
            for sup in supersedes:
                info = new.keys.get(sup.get("key_id") or "")
                if info is None or info.status == KeyStatus.REVOKED:
                    raise RegistryError("supersedes an unknown or already revoked key")
                if (sup.get("reason") or "superseded") not in REVOKE_REASONS:
                    raise RegistryError(f"reason must be one of {REVOKE_REASONS}")
            add_key(b64, KeyStatus.PENDING)
            new.pending.append({
                "index": index, "key_id": key_id_for(b64),
                "effective_at": (logged_dt + RECOVERY_DELAY).isoformat(),
                "supersedes": supersedes, "profile": profile, "proof_method": proof["method"],
                "verified_at": logged_at,
            })
        else:
            for sup in supersedes:
                end_key(sup.get("key_id"), sup.get("reason", "superseded"), sup.get("compromised_since"))
            add_key(b64)
            if profile:
                new.profile = profile
            new.proof_methods.append(proof["method"])
            new.verified_at, new.verify_failed_at = logged_at, None
            if creator_id_type(cid) == "domain":
                new.unconfirmed_since = logged_at

    elif rtype == "add_key":
        if state is None:
            raise RegistryError("creator must register before adding keys")
        active_signer(record.get("signer_key_id"))
        b64 = _require_key(record)
        if not _sig_valid(record, sigs, b64):
            raise RegistryError("add_key must also be signed by the new key")
        add_key(b64)
        exp = record.get("expires_at")
        if exp is not None:
            try:
                exp_dt = parse_timestamp(exp)
            except (TypeError, ValueError) as exc:
                raise RegistryError(f"expires_at must be a timezone-aware ISO-8601 time ({TIMESTAMP_FORMAT})") from exc
            if exp_dt.tzinfo is None or exp_dt <= logged_dt:
                raise RegistryError("expires_at must be a timezone-aware time after the entry is logged")
            new.keys[key_id_for(b64)].expires_at = exp_dt.isoformat()

    elif rtype == "delegate":
        _apply_delegate(new, record, sigs, logged_dt, active_signer=active_signer, add_key=add_key)

    elif rtype == "rotate":
        if state is None:
            raise RegistryError("creator must register before rotating")
        old = active_signer(record.get("old_key_id"))
        b64 = _require_key(record)
        if not _sig_valid(record, sigs, b64):
            raise RegistryError("rotate must also be signed by the new key")
        add_key(b64)
        end_key(old.key_id, "superseded")

    elif rtype == "revoke":
        if state is None:
            raise RegistryError("creator is not registered")
        target = new.keys.get(record.get("key_id") or "")
        if target is None:
            raise RegistryError("unknown key")
        authorized = _sig_valid(record, sigs, target.public_key_b64) or any(
            _sig_valid(record, sigs, k.public_key_b64) for k in new.active_keys()
        )
        if not authorized:
            raise RegistryError("revoke must be signed by the key itself or an active key")
        end_key(target.key_id, record.get("reason") or "", record.get("compromised_since"))

    elif rtype == "veto":
        if state is None:
            raise RegistryError("creator is not registered")
        active_signer(record.get("signer_key_id"))
        pending = next((p for p in new.pending if p["index"] == record.get("pending_index")), None)
        if pending is None:
            raise RegistryError("no such pending re-registration (it may already have taken effect)")
        new.pending.remove(pending)
        new.vetoed.append({**pending, "veto_index": index})
        info = new.keys[pending["key_id"]]
        info.status, info.reason = KeyStatus.REVOKED, "vetoed"
        info.ended_index, info.ended_at = index, logged_at

    elif rtype == "attest":
        if state is None:
            raise RegistryError("creator is not registered")
        att_b64 = _require_key(record, "attester_public_key_b64")
        if not _sig_valid(record, sigs, att_b64):
            raise RegistryError("attest must be signed by the attester")
        claim = record.get("claim")
        if (not isinstance(claim, dict) or claim.get("level") not in ATTEST_LEVELS
                or not isinstance(claim.get("name"), str) or not claim["name"].strip()):
            raise RegistryError(f"claim needs a name and a level in {ATTEST_LEVELS}")
        exp = record.get("expires_at")
        if exp is not None:
            try:
                parse_timestamp(exp)
            except (TypeError, ValueError) as exc:
                raise RegistryError(f"expires_at must be a timezone-aware ISO-8601 time ({TIMESTAMP_FORMAT})") from exc
        new.attestations.append({
            "index": index, "attester_key_id": key_id_for(att_b64), "attester_public_key_b64": att_b64,
            "claim": claim, "expires_at": exp, "logged_at": logged_at, "revoked_index": None,
        })

    elif rtype == "revoke_attest":
        if state is None:
            raise RegistryError("creator is not registered")
        target_att = next((a for a in new.attestations if a["index"] == record.get("attest_index")), None)
        if target_att is None or target_att.get("revoked_index") is not None:
            raise RegistryError("no such active attestation")
        if not _sig_valid(record, sigs, target_att["attester_public_key_b64"]):
            raise RegistryError("only the original attester can withdraw an attestation")
        target_att["revoked_index"] = index

    elif rtype == "resolve_dispute":
        _apply_resolution(new, record, sigs, entry.get("proof"), index, logged_at,
                          add_key=add_key, end_key=end_key)
        new.verified_at, new.verify_failed_at = logged_at, None
        new.unconfirmed_since = None          # a human reviewer checked the case

    elif rtype == "reverify":
        if state is None:
            raise RegistryError("creator is not registered")
        result = record.get("result")
        if result not in REVERIFY_RESULTS:
            raise RegistryError(f"result must be one of {REVERIFY_RESULTS}")
        info = new.keys.get(record.get("key_id") or "")
        if info is None or info.status != KeyStatus.ACTIVE:
            raise RegistryError("reverify must name an active key of this creator")
        if sigs:
            # Owner-initiated: signed by that key; only a passing proof can be logged.
            if not _sig_valid(record, sigs, info.public_key_b64) or result != "ok":
                raise RegistryError("owner reverify must be signed by the named key and report ok")
        proof = entry.get("proof")
        if result == "ok":
            profile = _check_identity_proof(cid, proof, info.public_key_b64, "reverify")
            if profile:
                new.profile = profile
            new.verified_at, new.verify_failed_at = logged_at, None
            if not sigs:
                new.unconfirmed_since = None  # the registry's own re-check, at a later time
        else:
            if not isinstance(proof, dict) or not proof.get("error"):
                raise RegistryError("a failed reverify must carry the failure evidence")
            new.verify_failed_at = logged_at

    new.head = leaf_hash(leaf).hex()
    new.entry_indexes.append(index)
    return new


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _apply_anchor(state: CreatorState | None, entry: dict) -> CreatorState:
    """``anchor``: validate only.  Anchors don't change key state and are not part of the
    creator's ``prev`` chain, so ``state`` is returned unchanged (same head, same entry list).

    The anchoring key must be ACTIVE (not pending, retired, revoked, disputed or expired) as of
    the entry's ``logged_at``: a key that may be in the wrong hands can't create new anchors.
    """
    record, sigs = entry["record"], entry["signatures"]
    if state is None or not state.entry_indexes:
        raise RegistryError("creator is not registered")
    if "prev" in record:
        raise RegistryError("anchor records are outside the creator's chain and carry no prev")
    logged_dt = _parse_time(entry.get("logged_at"))
    if logged_dt is None:
        raise RegistryError("entry has no valid logged_at")
    info = state.settled(logged_dt).keys.get(record.get("key_id") or "")
    # Delegate keys anchor too: hosted-signed videos need a trusted signing time as well.
    if info is None or info.status not in (KeyStatus.ACTIVE, KeyStatus.DELEGATED):
        raise RegistryError("anchor must be signed by an active or delegated, unexpired key of this "
                            "creator (revoked, expired, retired and pending keys can't anchor)")
    if not _sig_valid(record, sigs, info.public_key_b64):
        raise RegistryError("anchor must be signed by the named key")
    root, size = record.get("root"), record.get("size")
    if not isinstance(root, str) or not _HEX64.match(root):
        raise RegistryError("anchor root must be 64 lowercase hex characters")
    if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= MAX_ANCHOR_BATCH:
        raise RegistryError(f"anchor size must be 1..{MAX_ANCHOR_BATCH}")
    return state
def _revoke_delegates_of(state: CreatorState, kid: str, index: int, at: str) -> None:
    """A key that ends untrusted (compromised, lost, transferred) takes the delegate keys it
    authorized with it: whoever held it may have minted them."""
    for k in state.keys.values():
        if k.delegate and k.delegate.get("delegated_by") == kid and k.status != KeyStatus.REVOKED:
            k.status, k.reason = KeyStatus.REVOKED, DELEGATE_AUTHORISER_REVOKED
            k.ended_index, k.ended_at = index, at


def _apply_delegate(new: CreatorState, record: dict, sigs: list[dict], logged_dt: datetime, *,
                    active_signer: Callable, add_key: Callable) -> None:
    """``delegate``: an owner key authorizes an operator-held signing key (mutates ``new``)."""
    if not new.entry_indexes:
        raise RegistryError("creator must register before delegating")
    # Only an ACTIVE owner key: a delegate (status DELEGATED) can never authorize another.
    signer = active_signer(record.get("signer_key_id"))
    b64 = _require_key(record, "delegate_public_key_b64")
    if not _sig_valid(record, sigs, b64):
        raise RegistryError("delegate must also be signed by the delegate key")
    operator = record.get("operator")
    if (not isinstance(operator, str) or not operator.strip() or len(operator) > DELEGATE_OPERATOR_MAX
            or operator != operator.strip() or not operator.isprintable()):
        raise RegistryError(f"operator must be a printable label of 1-{DELEGATE_OPERATOR_MAX} characters")
    scope = record.get("scope")
    if not isinstance(scope, dict) or scope.get("purpose") not in DELEGATE_PURPOSES:
        raise RegistryError(f"scope.purpose must be one of {DELEGATE_PURPOSES}")
    if set(scope) - {"purpose", "max_videos"}:
        raise RegistryError("scope may only contain purpose and max_videos")
    mv = scope.get("max_videos")
    if mv is not None and (not isinstance(mv, int) or isinstance(mv, bool) or mv < 1):
        raise RegistryError("scope.max_videos must be a positive integer")
    exp = record.get("expires_at")
    try:
        exp_dt = parse_timestamp(exp)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise RegistryError(f"delegate requires expires_at, a timezone-aware ISO-8601 time ({TIMESTAMP_FORMAT})") from exc
    if exp_dt.tzinfo is None or exp_dt <= logged_dt:
        raise RegistryError("expires_at must be a timezone-aware time after the entry is logged")
    if exp_dt - logged_dt > DELEGATE_MAX_LIFETIME:
        raise RegistryError(f"a delegation may last at most {DELEGATE_MAX_LIFETIME.days} days")
    if signer.expires_at and exp_dt > parse_timestamp(signer.expires_at):
        raise RegistryError("a delegation cannot outlive the short-lived key that authorizes it")
    add_key(b64, KeyStatus.DELEGATED)
    info = new.keys[key_id_for(b64)]
    info.expires_at = exp_dt.isoformat()
    info.delegate = {"operator": operator, "scope": dict(scope), "delegated_by": signer.key_id}


def _apply_resolution(new: CreatorState, record: dict, sigs: list[dict], proof: object, index: int,
                      logged_at: str, *, add_key: Callable, end_key: Callable) -> None:
    """``resolve_dispute``: an attester's ruling on a contested identity (mutates ``new``).

    Deterministic for every replica.  Whether a *client* honors it is a trust-policy
    question answered later by ``CreatorState.under_policy``.  Which attesters may
    submit one is the log's admission rule (``RegistryLog.attesters``).
    """
    cid = new.creator_id
    if not new.entry_indexes:
        raise RegistryError("creator is not registered")
    att_b64 = _require_key(record, "attester_public_key_b64")
    if not _sig_valid(record, sigs, att_b64):
        raise RegistryError("resolve_dispute must be signed by the attester")
    dispute_id = record.get("dispute_id")
    if not isinstance(dispute_id, str) or not 1 <= len(dispute_id) <= 64:
        raise RegistryError("resolve_dispute needs a dispute_id (1-64 characters)")
    if record.get("reason") not in DISPUTE_REASONS:
        raise RegistryError(f"reason must be one of {DISPUTE_REASONS}")
    summary = record.get("summary")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > DISPUTE_SUMMARY_MAX:
        raise RegistryError(f"summary is required (max {DISPUTE_SUMMARY_MAX} characters)")
    action = record.get("action")
    if action not in DISPUTE_ACTIONS:
        raise RegistryError(f"action must be one of {DISPUTE_ACTIONS}")
    b64 = _require_key(record)
    kid = key_id_for(b64)
    revoke = record.get("revoke")
    if not isinstance(revoke, list) or not all(isinstance(r, dict) for r in revoke):
        raise RegistryError("revoke must be a list of {key_id, reason}")
    if any(r.get("key_id") == kid for r in revoke):
        raise RegistryError("cannot revoke the key being activated")

    # The claimant proved control of the identity for exactly this key when the ruling was logged.
    profile = _check_identity_proof(cid, proof, b64, "resolve_dispute")

    def find(entries: list[dict]) -> dict | None:
        return next((p for p in entries if p["key_id"] == kid), None)

    target = find(new.pending) or find(new.vetoed)
    if action == "force_pending":
        if target is None or target["index"] != record.get("register_index"):
            raise RegistryError("register_index must name a pending or vetoed re-registration of this key")
    elif record.get("register_index") is not None:
        raise RegistryError("register_index is only used with force_pending")

    info = new.keys.get(kid)
    if info is None:
        add_key(b64, KeyStatus.PENDING)        # newly proven key; activated below
        info = new.keys[kid]
    elif target is None:
        raise RegistryError("key to activate must be pending, vetoed, or new to this creator")
    if target is not None:
        (new.pending if target in new.pending else new.vetoed).remove(target)

    ended: list[str] = []
    # force_pending carries out the original re-registration's own supersedes first.
    for sup in (target or {}).get("supersedes", []) if action == "force_pending" else []:
        k = new.keys.get(sup.get("key_id") or "")
        reason = sup.get("reason") or "superseded"
        if k is None or k.status == KeyStatus.REVOKED or (k.status == KeyStatus.RETIRED and reason != "compromised"):
            continue
        end_key(k.key_id, reason, sup.get("compromised_since"))
        ended.append(k.key_id)
    for r in revoke:
        k = new.keys.get(r.get("key_id") or "")
        if k is None:
            raise RegistryError(f"unknown key {r.get('key_id')}")
        if k.key_id in ended and k.status == KeyStatus.REVOKED:
            continue
        end_key(k.key_id, r.get("reason") or "", r.get("compromised_since"))
        if k.key_id not in ended:
            ended.append(k.key_id)

    # A ruling settles the identity: any other re-registration still waiting is canceled.
    canceled = []
    for p in list(new.pending):
        new.pending.remove(p)
        k = new.keys[p["key_id"]]
        k.status, k.reason, k.ended_index, k.ended_at = KeyStatus.REVOKED, "dispute", index, logged_at
        canceled.append(k.key_id)

    # The only way a vetoed (REVOKED) key comes back: an attester's public ruling.
    info.status = KeyStatus.ACTIVE
    info.ended_index = info.ended_at = info.reason = info.compromised_since = None
    if profile:
        new.profile = profile
    elif action == "force_pending" and target and target.get("profile"):
        new.profile = target["profile"]
    new.proof_methods.append(proof["method"])  # type: ignore[index]
    new.disputes.append({
        "index": index, "dispute_id": dispute_id, "attester_key_id": key_id_for(att_b64),
        "action": action, "activated_key_id": kid, "ended_key_ids": ended,
        "cancelled_key_ids": canceled, "reason": record["reason"], "summary": summary,
        "logged_at": logged_at,
    })


# ---------------------------------------------------------------------------
# Domain proofs (server side)
# ---------------------------------------------------------------------------

HttpGet = Callable[[str], "tuple[int, bytes]"]
TxtLookup = Callable[[str], "list[str]"]


def _redirect_allowed(old_url: str, new_url: str) -> bool:
    """Whether the ``.well-known`` fetch may follow a redirect from *old_url* to *new_url*.

    Only to HTTPS, on the same port, with no credentials, and either to the same host or from
    the bare domain to its ``www.`` host (``example.com`` → ``www.example.com``). Hosts such as
    Squarespace and Wix redirect every request that way. Anything else could hand the proof to
    another party (an SSRF and proof-spoofing guard), so it is refused."""
    old, new = urllib.parse.urlsplit(old_url), urllib.parse.urlsplit(new_url)
    if new.scheme != "https" or new.username or new.password:
        return False
    try:
        if (new.port or 443) != (old.port or 443):
            return False
    except ValueError:                       # a malformed port
        return False
    old_host, new_host = (old.hostname or ""), (new.hostname or "")
    return bool(old_host) and (new_host == old_host or new_host == "www." + old_host)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        if not _redirect_allowed(req.full_url, newurl):
            return None  # refuse cross-host, downgrade and other unsafe redirects
        return super().redirect_request(req, fp, code, msg, headers, newurl)


WELL_KNOWN_MAX_BYTES = 64 * 1024
# For the whole fetch. ``timeout`` alone bounds each socket read, so a server sending a byte every
# few seconds (in its headers or its body) could hold a registry worker, and one of its few
# slow-request slots, for hours.
WELL_KNOWN_DEADLINE = 8.0


def default_http_get(url: str, timeout: float = 5.0,
                     deadline: float = WELL_KNOWN_DEADLINE) -> tuple[int, bytes]:
    """GET *url* for a domain proof: at most ``WELL_KNOWN_MAX_BYTES`` of body, and *deadline*
    seconds in all (connect, redirects, headers, body). Past it, ``TimeoutError``."""
    import http.client
    import socket

    socks: list = []
    expired = threading.Event()

    def close_now(sock) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def tracked(cls):
        # Keep each socket as it connects: urllib drops ``conn.sock`` once the headers are in,
        # and the response reads the body through its own handle on the same socket.
        class Tracked(cls):
            def connect(self):
                super().connect()
                socks.append(self.sock)
                if expired.is_set():
                    close_now(self.sock)
        return Tracked

    class _Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(tracked(http.client.HTTPConnection), req)

    class _Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(tracked(http.client.HTTPSConnection), req, context=self._context)

    def expire() -> None:
        # Closing the socket under a blocked read ends it at once, wherever it is waiting.
        expired.set()
        for sock in list(socks):
            close_now(sock)

    timer = threading.Timer(deadline, expire)
    timer.daemon = True
    timer.start()
    opener = urllib.request.build_opener(_NoRedirect, _Http, _Https)
    req = urllib.request.Request(url, headers={"User-Agent": "framemark-registry/1"})
    try:
        with opener.open(req, timeout=min(timeout, deadline)) as resp:
            body = resp.read(WELL_KNOWN_MAX_BYTES)
            if expired.is_set():
                raise TimeoutError(f"no complete answer within {deadline:g} s")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (OSError, http.client.HTTPException) as exc:
        if expired.is_set():
            raise TimeoutError(f"no complete answer within {deadline:g} s") from exc
        raise
    finally:
        timer.cancel()


def default_txt_lookup(name: str) -> list[str]:
    """TXT strings at *name* that at least two independent perspectives agree on: the domain's
    own nameservers and public DNS-over-HTTPS resolvers, asked at once, so one spoofed or
    hijacked path can't prove a domain. See ``framemark.dns_lookup.corroborated_txt``."""
    from . import dns_lookup
    return dns_lookup.corroborated_txt(name)


class DomainProofError(RegistryError):
    pass


class DomainProofChecker:
    """Checks that a domain authorizes a key, via DNS TXT or HTTPS well-known."""

    def __init__(self, *, http_get: HttpGet | None = None, txt_lookup: TxtLookup | None = None) -> None:
        self._http_get = http_get or default_http_get
        self._txt_lookup = txt_lookup or default_txt_lookup

    def check(self, creator_id: str, public_key_b64: str, method: str | None = None) -> dict:
        """Return evidence for the first method that succeeds, else raise DomainProofError."""
        methods = [method] if method else ["dns", "well-known"]
        errors = []
        for m in methods:
            try:
                if m == "dns":
                    return self.check_dns(creator_id, public_key_b64)
                if m == "well-known":
                    return self.check_well_known(creator_id, public_key_b64)
                raise DomainProofError(f"unknown proof method {m!r}")
            except DomainProofError as exc:
                errors.append(f"{m}: {exc}")
        raise DomainProofError("; ".join(errors))

    def check_dns(self, creator_id: str, public_key_b64: str) -> dict:
        kid = key_id_for(public_key_b64)
        name = f"{DNS_PREFIX}.{creator_id}"
        want = dns_record_value(kid)
        answers = self._txt_lookup(name)
        values = [" ".join(v.split()) for v in answers]
        if want in values:
            return {"method": "dns", "key_id": kid, "name": name, "value": want, "checked_at": now_iso()}
        others = [v.split("key=", 1)[1].split()[0] for v in values
                  if v.startswith(DNS_TOKEN + " ") and "key=" in v]
        if others:
            found = ", ".join(f"{k[:12]}…" for k in others)
            raise DomainProofError(
                f"{name} has a framemark record for a different key ({found}), but this key is "
                f"{kid[:12]}…. Set the record to {want!r}. If you changed it recently, DNS may still "
                "be updating: wait for the record's TTL (often up to a few hours) and check again")
        partial = getattr(answers, "partial", {}).get(want)
        if partial:
            # Seen, but not by enough independent perspectives: usually a public resolver still
            # caching the old answer; possibly someone spoofing one path. Either way, not yet.
            missing = [p for p in getattr(answers, "perspectives", []) if p not in partial]
            raise DomainProofError(
                f"{name} has the record at {', '.join(partial)} but not yet at {', '.join(missing) or 'the other resolvers'}. "
                "framemark needs two independent sources to agree. Public DNS may still be caching the old "
                "answer: wait a few minutes (up to the record's TTL) and check again")
        raise DomainProofError(f"no TXT record {want!r} at {name}")

    def check_well_known(self, creator_id: str, public_key_b64: str) -> dict:
        import hashlib
        kid = key_id_for(public_key_b64)
        url = f"https://{creator_id}{WELL_KNOWN_PATH}"
        try:
            status, body = self._http_get(url)
        except Exception as exc:
            raise DomainProofError(f"could not fetch {url}: {exc}") from exc
        if status != 200:
            raise DomainProofError(f"{url} returned HTTP {status}")
        try:
            data = json.loads(body)
        except ValueError as exc:  # JSONDecodeError, and UnicodeDecodeError for non-UTF bytes
            raise DomainProofError(f"{url} is not valid JSON") from exc
        if not isinstance(data, dict):
            raise DomainProofError(f"{url} must contain a JSON object")
        if data.get("creator_id") not in (None, creator_id):
            raise DomainProofError(f"{url} names a different creator_id")
        published = [data.get("public_key_b64")]
        for k in data.get("keys") or []:
            published.append(k.get("public_key_b64") if isinstance(k, dict) else k)
        if public_key_b64 not in published:
            raise DomainProofError(f"{url} does not list this key")
        return {"method": "well-known", "key_id": kid, "url": url,
                "sha256": hashlib.sha256(body).hexdigest(), "checked_at": now_iso()}
