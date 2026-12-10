"""
framemark.identity — domain-based publisher identity verification.

Creators publish their public key at a well-known HTTPS URL on their domain::

    https://nytimes.com/.well-known/framemark.json

The verifier fetches that URL over TLS and compares the key to the one
embedded in the video's QR codes.  If they match, the publisher identity
is confirmed by the domain's own TLS certificate — no trust in the
framemark service is required.

A bad actor claiming creator_id="nytimes.com" would need to control that
domain and its TLS certificate to pass verification.

Well-known JSON format::

    {
      "creator_id": "nytimes.com",
      "public_key_b64": "<base64-encoded Ed25519 public key>"
    }
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import Enum

from .keys import CreatorPublicKey

_WELL_KNOWN_PATH = "/.well-known/framemark.json"
_TIMEOUT = 5  # seconds


class DomainVerifyStatus(str, Enum):
    VERIFIED    = "verified"     # key matches domain's published record
    MISMATCH    = "mismatch"     # domain found but key does not match — likely impersonation
    NOT_FOUND   = "not_found"    # domain reachable but no framemark.json published
    NOT_A_DOMAIN = "not_a_domain"  # creator_id is not a domain name
    ERROR       = "error"        # network or parse error during check
    UNTRUSTED   = "untrusted"    # registry check: key revoked/expired/stale/... (reason in ``message``)
    # Registry check, trusted with a note (amber): the video was anchored while the identity was
    # verified, but it isn't verified now (key status "anchored_identity_stale"), or it was
    # checked offline from a proof bundle ("anchored_offline"; see ``key_status``).
    VERIFIED_AT_SIGNING = "verified_at_signing"
    # Registry check, warning (amber, "partly unverified"): e.g. a retired key and no anchor from
    # before the retirement.  Reason code in ``message``.
    WARNING     = "warning"


@dataclass
class DomainVerifyResult:
    status: DomainVerifyStatus
    creator_id: str
    domain: str | None = None   # the domain that was queried (None if not_a_domain)
    message: str = ""
    source: str = "domain"      # "domain" (live .well-known fetch) or "registry" (trust registry)
    delegation: dict | None = None  # registry: set for hosted/delegated signing keys (operator, expiry)
    key_status: str | None = None   # registry: the key status behind a VERIFIED_AT_SIGNING verdict
    notice: str = ""                # registry: its human-readable notice (``sdk.noted_message``)
    checked_through: str | None = None  # registry, "anchored_offline": the proof bundle's tree head time
    level: str | None = None        # registry, trusted: assurance level ("domain", "account",
                                    # "organization", "person"); see ``ASSURANCE_LABELS``
    similar: tuple[str, ...] = ()   # registry, trusted: registered creators whose names look like
                                    # this one (``registry.skeleton``); shown as a lookalike warning
    first_signed: object | None = None  # registry, segment manifest: ``fingerprint.FirstSigned`` of an
                                        # earlier matching anchor by another creator; shown amber
    derived: object | None = None   # registry, segment manifest: ``derived.DerivedCheck`` of its
                                    # "derived from" record; see ``derived_note``


REGISTRY_UNAVAILABLE = "registry unavailable"

# How each assurance level reads to a viewer, after "Signed by <name>".  "domain"/"account" say
# only that the signer controls that name; reviewed levels name who checked more.
ASSURANCE_LABELS = {"organization": "verified organization", "person": "verified person",
                    "domain": "domain verified", "account": "account verified"}


def lookalike_text(similar) -> str:
    """"looks like alice.test" (or "looks like a.test, b.test") for a lookalike warning."""
    return "looks like " + ", ".join(similar)


def _signed_by(result: "DomainVerifyResult") -> str:
    """Identity text for a trusted registry result: name, assurance level, lookalike warning."""
    parts = [result.message]
    if result.level in ASSURANCE_LABELS:
        parts.append(ASSURANCE_LABELS[result.level])
    if result.similar:
        parts.append(f"! {lookalike_text(result.similar)}")
    return " · ".join(parts)
IDENTITY_AT_SIGNING = "identity verified at signing, not currently verified"
CHECKED_OFFLINE = "checked offline, revocations after {through} not checked"


def _noted_short(result: "DomainVerifyResult") -> str:
    """Compact amber label for a VERIFIED_AT_SIGNING registry result."""
    if result.key_status == "anchored_offline":
        return CHECKED_OFFLINE.format(through=result.checked_through or "?")
    return IDENTITY_AT_SIGNING


def _first_signed(resolver, seal):
    from .fingerprint import lookup
    return lookup(resolver, seal)


def _derived(resolver, seal):
    from .sdk import derived_check
    from .segments import SegmentManifest
    if not isinstance(seal, SegmentManifest):
        return None
    try:
        return derived_check(resolver, seal)
    except Exception:   # a note must never break the identity check
        return None


def derived_note(result: "DomainVerifyResult | None", manifest: object | None) -> tuple[str | None, bool]:
    """(label, amber) of a video's "derived from" record for the player and viewer HUD
    (``hud.Status.from_counts(derived=, derived_amber=)``), or (None, False).  From the registry
    check when it ran; otherwise the record is still shown, as not checked (or amber if it
    doesn't verify against this video)."""
    from . import derived as dv
    from .segments import SegmentManifest
    found = getattr(result, "derived", None) if result is not None else None
    if found is None and isinstance(manifest, SegmentManifest) and manifest.derived is not None:
        found = dv.check(manifest, fetch=None, key_ok=lambda _m: False)
    if found is None:
        return None, False
    return found.label(), found.amber


def registry_check(resolver, creator_id: str, public_key: CreatorPublicKey,
                   seal: object | None = None) -> DomainVerifyResult:
    """Identity check against the trust registry instead of a live domain fetch.

    ``resolver`` is a ``framemark.registry_client.RegistryResolver``.  ``seal``: the video's
    ``VideoSeal`` or ``SegmentManifest``, if known, so its registry anchor counts (a revoked,
    expired or retired key, or a lapsed identity; see ``registry.evaluate_key``).  VERIFIED only
    if the registry trusts this key for this creator *now* (identity freshly re-verified,
    registry data recent); VERIFIED_AT_SIGNING if it trusts this anchored video but the identity
    isn't currently verified; WARNING with the reason code as message for a warning status;
    UNTRUSTED with the reason code as message if the registry answered and does not trust it;
    ERROR ("registry unavailable") if the registry could not be reached or its answer could not
    be verified -- never UNTRUSTED for that.
    """
    from .sdk import UNTRUSTED_STATUSES, WARNING_STATUS_REASONS

    from .registry import NOTED_STATUSES, TRUSTED_STATUSES, delegation_label

    try:
        resolver.last_error = None
        anchor_status = getattr(resolver, "anchor_status", None)
        if seal is not None and callable(anchor_status):
            status, anchor = anchor_status(creator_id, public_key.to_base64(), seal)
        else:
            status, anchor = resolver.key_status(creator_id, public_key.to_base64()), None
        if status in WARNING_STATUS_REASONS:
            return DomainVerifyResult(DomainVerifyStatus.WARNING, creator_id,
                                      message=WARNING_STATUS_REASONS[status][0], source="registry")
        if status in TRUSTED_STATUSES:
            ident = resolver.identity(creator_id) or {}
            who = ident.get("verified_name") or ident.get("display") or creator_id
            get_delegation = getattr(resolver, "key_delegation", None)
            delegation = get_delegation(creator_id, public_key.to_base64()) if callable(get_delegation) else None
            text = delegation_label(delegation, who) if delegation else who
            verdict = (DomainVerifyStatus.VERIFIED_AT_SIGNING if status in NOTED_STATUSES
                       else DomainVerifyStatus.VERIFIED)
            notice = ""
            if status in NOTED_STATUSES:
                from .sdk import noted_message
                notice = noted_message(status, creator_id, anchor)
            get_similar = getattr(resolver, "similar_creators", None)
            similar = tuple(get_similar(creator_id) or ()) if callable(get_similar) else ()
            derived = _derived(resolver, seal)
            first = _first_signed(resolver, seal)
            if first is not None and derived is not None and derived.declares(first.creator_id):
                first = None        # the video declares that footage: the derived note says it
            return DomainVerifyResult(verdict, creator_id, message=f"{text} (registry)",
                                      source="registry", delegation=delegation, key_status=status,
                                      notice=notice, checked_through=getattr(anchor, "checked_through", None),
                                      level=ident.get("level"), similar=similar,
                                      first_signed=first, derived=derived)
    except Exception:  # a GUI's background check must always produce an answer
        status = None
        resolver.last_error = resolver.last_error or RuntimeError("registry check failed")
    if status is None and resolver.last_error is not None:
        return DomainVerifyResult(DomainVerifyStatus.ERROR, creator_id, message=REGISTRY_UNAVAILABLE,
                                  source="registry")
    reason = UNTRUSTED_STATUSES[status][0] if status in UNTRUSTED_STATUSES else "not_registered"
    return DomainVerifyResult(DomainVerifyStatus.UNTRUSTED, creator_id, message=reason, source="registry")


def registry_display(result: DomainVerifyResult) -> tuple[str, str | None]:
    """(identity text, severity) for a ``registry_check`` result, shared by player and viewer.

    Severity matches the SDK verdict for the reason code: "invalid" (revoked, expired,
    unregistered...), "warning" (identity_stale, log_stale, creator not registered, and warning
    statuses such as key_retired_unanchored), "noted" (trusted, but the identity was only verified
    at signing: never a plain pass), "lookalike" (trusted, but the name looks like another
    registered creator's: amber, never a plain pass), or None (trusted, or the registry could not
    be reached -- frames still verify, identity unknown).
    """
    from .sdk import UNTRUSTED_STATUSES

    if result.status == DomainVerifyStatus.VERIFIED:
        return _signed_by(result), ("lookalike" if result.similar else None)
    if result.status == DomainVerifyStatus.VERIFIED_AT_SIGNING:
        return f"{_signed_by(result)}: {_noted_short(result)}", "noted"
    if result.status == DomainVerifyStatus.WARNING:
        return f"PARTLY UNVERIFIED: {result.message}", "warning"
    if result.status != DomainVerifyStatus.UNTRUSTED:
        return result.message or REGISTRY_UNAVAILABLE, None
    verdicts = {code: verdict for code, verdict, _ in UNTRUSTED_STATUSES.values()}
    severity = "invalid" if verdicts.get(result.message) == "invalid" else "warning"
    return f"UNTRUSTED: {result.message}", severity


def headline_severity(result: DomainVerifyResult | None, *, key_pinned: bool) -> str | None:
    """Severity for the player/viewer headline (``hud.Status.from_counts(identity_severity=)``).

    A video's frames always check out against the key embedded in it, so the headline may only
    be green once that key was checked: pinned by the viewer (``--key``), trusted by the
    registry, or confirmed by a passing domain ``.well-known`` check.  Otherwise "unchecked"
    (amber), including while the check is still running and when it can't run (registry
    unreachable, not a domain).  Registry verdicts keep their own severity (``registry_display``):
    a revoked key is "invalid" even with ``--key``.  framemark/CLAUDE.md: fail closed.
    """
    if result is None:
        return None if key_pinned else "unchecked"
    if result.source == "registry":
        severity = registry_display(result)[1]
        if result.status == DomainVerifyStatus.ERROR and not key_pinned:
            return "unchecked"
        return severity
    if result.status == DomainVerifyStatus.VERIFIED or key_pinned:
        return None
    return "unchecked"


def make_registry_resolver(url: str, log_key_b64: str | None = None, bundles=()):
    """RegistryResolver for players/viewers.  Without a pinned log key, trusts the registry's
    key on first use (with a warning on stderr).  Raises if that first fetch fails.
    ``bundles``: proof bundles (``framemark.bundle``) for offline anchored verification; they
    only work offline with a pinned ``log_key_b64``."""
    import sys

    from .registry_client import RegistryClient, RegistryResolver

    if not log_key_b64:
        with urllib.request.urlopen(url.rstrip("/") + "/v1/registry/log-key", timeout=_TIMEOUT) as resp:
            info = json.loads(resp.read())
        log_key_b64 = info["public_key_b64"]
        attesters = [a["key_id"] for a in info.get("attesters", [])]
        print(f"! Trusting registry log key on first use; pin it with --log-key {log_key_b64}", file=sys.stderr)
    else:
        attesters = []
    from . import local_log
    if local_log.enabled():     # key checks from a verified local copy of the log (#26)
        client = RegistryClient.with_local_log(url, log_key_b64, local_log.default_cache_dir(url),
                                               trusted_attesters=attesters)
    else:
        client = RegistryClient(url, log_key_b64, trusted_attesters=attesters)
    return RegistryResolver(client, bundles=bundles)


def run_identity_check(check, creator_id: str, public_key: CreatorPublicKey, seal: object | None = None):
    """Call a player/viewer/monitor identity check.  Registry checks (marked ``takes_seal``) also
    get the video's ``VideoSeal`` / ``SegmentManifest`` so its anchor counts; a plain domain check
    (``verify_domain_key``) or a custom ``(creator_id, key)`` callable doesn't."""
    if seal is not None and getattr(check, "takes_seal", False):
        return check(creator_id, public_key, seal=seal)
    return check(creator_id, public_key)


def registry_check_for(resolver):
    """``registry_check`` bound to ``resolver``, marked so ``run_identity_check`` passes the seal."""
    def check(creator_id: str, public_key: CreatorPublicKey, seal: object | None = None) -> DomainVerifyResult:
        return registry_check(resolver, creator_id, public_key, seal)

    check.takes_seal = True  # type: ignore[attr-defined]
    return check


def make_registry_check(url: str, log_key_b64: str | None = None, bundles=()):
    """``(creator_id, public_key) -> DomainVerifyResult`` for ``--registry`` in the player/viewer.

    Builds the resolver lazily, inside the GUI's background check, so a registry that is down
    or hanging at startup can't crash or block the app: the check answers "registry
    unavailable" and the next check (e.g. on replay) tries again.
    """
    import sys
    import threading

    lock = threading.Lock()
    resolver = None

    def check(creator_id: str, public_key: CreatorPublicKey, seal: object | None = None) -> DomainVerifyResult:
        nonlocal resolver
        with lock:
            if resolver is None:
                try:
                    resolver = make_registry_resolver(url, log_key_b64, bundles)
                except Exception as exc:
                    print(f"! Trust registry {url} unavailable: {exc}", file=sys.stderr)
                    return DomainVerifyResult(DomainVerifyStatus.ERROR, creator_id,
                                              message=REGISTRY_UNAVAILABLE, source="registry")
        return registry_check(resolver, creator_id, public_key, seal)

    check.takes_seal = True  # type: ignore[attr-defined]
    return check


@dataclass(frozen=True)
class IdentityDisplay:
    """How a UI should present an identity check result.

    ``level`` picks the colour: ``verified`` (green), ``suspicious`` (amber, a lookalike domain or a
    registry name that looks like another registered creator's),
    ``verified_at_signing`` (amber: trusted anchored video, identity not currently verified),
    ``warning`` (amber: partly unverified, e.g. a retired key without an anchor),
    ``untrusted`` (red: the registry says INVALID, or a domain check failed) or ``unverified``
    (red: stale registry data, which can't be confirmed either way).  Only ``verified`` is green.
    """
    level: str
    name: str      # verified name for a trusted registry key, else the creator id
    short: str     # compact label for small pills/HUDs ("UNTRUSTED: key_revoked")
    detail: str    # human-readable sentence


def describe_identity(result: DomainVerifyResult) -> IdentityDisplay:
    """Shared reason code -> label/colour mapping for the player, viewer and monitor."""
    shown = _describe_identity(result)
    found = result.first_signed
    if found is None or shown.level in ("untrusted", "unverified"):
        return shown
    # Amber, never green: genuine signatures, but someone else anchored matching footage first.
    return IdentityDisplay("suspicious" if shown.level == "verified" else shown.level, shown.name,
                           f"{shown.short} · ! {found.label()}",  # type: ignore[attr-defined]
                           f"{shown.detail}; {found.notice()}")  # type: ignore[attr-defined]


def _describe_identity(result: DomainVerifyResult) -> IdentityDisplay:
    cid = result.creator_id
    if result.source == "registry":
        if result.status == DomainVerifyStatus.VERIFIED:
            if result.similar:
                return IdentityDisplay("suspicious", result.message, _signed_by(result),
                                       f"trusted by the registry, but '{cid}' {lookalike_text(result.similar)}")
            return IdentityDisplay("verified", result.message, _signed_by(result),
                                   "trusted by the registry")
        if result.status == DomainVerifyStatus.VERIFIED_AT_SIGNING:
            from .sdk import NOTED_STATUS_NOTICES
            short = _noted_short(result)
            if result.similar:
                short += f" · ! {lookalike_text(result.similar)}"
            return IdentityDisplay("verified_at_signing", result.message, short,
                                   result.notice or NOTED_STATUS_NOTICES["anchored_identity_stale"][1].format(cid=cid))
        if result.status == DomainVerifyStatus.WARNING:
            from .sdk import WARNING_STATUS_REASONS
            reason = result.message
            detail = next((t.format(cid=cid) for code, t in WARNING_STATUS_REASONS.values() if code == reason),
                          f"'{cid}': {reason}")
            return IdentityDisplay("warning", cid, f"partly unverified: {reason}", detail)
        if result.status != DomainVerifyStatus.UNTRUSTED:
            # Registry down or its answer unverifiable: identity unknown, not "not registered".
            return IdentityDisplay("unverified", cid, REGISTRY_UNAVAILABLE,
                                   f"couldn't reach the trust registry to check '{cid}'")
        from .sdk import UNTRUSTED_STATUSES

        reason = result.message
        for code, verdict, template in UNTRUSTED_STATUSES.values():
            if code == reason:
                level = "unverified" if verdict == "unverified" else "untrusted"
                return IdentityDisplay(level, cid, f"UNTRUSTED: {reason}", template.format(cid=cid))
        return IdentityDisplay("untrusted", cid, f"UNTRUSTED: {reason}",
                               f"'{cid}' is not registered with the trust registry.")
    if result.status == DomainVerifyStatus.VERIFIED:
        suspicion = domain_suspicion(cid)
        if suspicion:
            return IdentityDisplay("suspicious", cid, "lookalike domain!", f"verified but {suspicion}")
        return IdentityDisplay("verified", cid, "domain verified", "publisher verified")
    if result.status == DomainVerifyStatus.MISMATCH:
        return IdentityDisplay("untrusted", cid, "KEY MISMATCH", "KEY MISMATCH  (possible impersonation)")
    if result.status == DomainVerifyStatus.NOT_FOUND:
        return IdentityDisplay("untrusted", cid, "domain unverified", "publisher key not published")
    if result.status == DomainVerifyStatus.NOT_A_DOMAIN:
        return IdentityDisplay("untrusted", cid, "domain unverified", "publisher not verified")
    return IdentityDisplay("untrusted", cid, "domain unverified", "identity check failed")


def looks_like_domain(creator_id: str) -> bool:
    """Return True if creator_id resembles a domain name (e.g. 'nytimes.com')."""
    return bool(re.match(r'^[a-zA-Z0-9]([a-zA-Z0-9\-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9\-]+)+$', creator_id))


def domain_suspicion(creator_id: str) -> str | None:
    """Return a human-readable warning if the domain name looks deceptive, else None.

    Checks for techniques commonly used to impersonate trusted publishers:
      - Non-ASCII / Unicode characters that look like ASCII letters (homograph attack)
      - Punycode-encoded labels (xn--…) which encode the above at the DNS level
      - Digits mixed with letters within a label (0→o, 1→l, etc.)
    """
    # Non-ASCII characters anywhere in the name — homograph / confusable attack.
    for ch in creator_id:
        if ord(ch) > 127:
            name = unicodedata.name(ch, "")
            return f"contains non-ASCII character '{ch}' ({name or 'U+%04X' % ord(ch)}) — possible homograph attack"

    labels = creator_id.rstrip(".").split(".")
    # Punycode labels encode international characters at the DNS level.
    for label in labels:
        if label.lower().startswith("xn--"):
            return f"label '{label}' uses punycode encoding — may contain look-alike characters"

    # Digits mixed with letters in any non-TLD label.
    for label in labels[:-1]:
        has_digit = any(c.isdigit() for c in label)
        has_alpha = any(c.isalpha() for c in label)
        if has_digit and has_alpha:
            return f"label '{label}' mixes digits and letters — digits may be substituting look-alike letters (e.g. 0→o, 1→l)"

    return None


def verify_domain_key(creator_id: str, public_key: CreatorPublicKey) -> DomainVerifyResult:
    """Check whether creator_id is a domain that publishes a matching public key.

    Fetches ``https://{creator_id}/.well-known/framemark.json`` over TLS
    and compares the ``public_key_b64`` field against the provided key.
    """
    if not looks_like_domain(creator_id):
        return DomainVerifyResult(
            status=DomainVerifyStatus.NOT_A_DOMAIN,
            creator_id=creator_id,
            message=f"'{creator_id}' is not a domain name — no identity check performed.",
        )

    url = f"https://{creator_id}{_WELL_KNOWN_PATH}"
    try:
        with urllib.request.urlopen(url, timeout=_TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return DomainVerifyResult(
                status=DomainVerifyStatus.NOT_FOUND,
                creator_id=creator_id,
                domain=creator_id,
                message=f"{creator_id} has not published a framemark key.",
            )
        return DomainVerifyResult(
            status=DomainVerifyStatus.ERROR,
            creator_id=creator_id,
            domain=creator_id,
            message=f"HTTP {exc.code} fetching {url}",
        )
    except Exception as exc:
        return DomainVerifyResult(
            status=DomainVerifyStatus.ERROR,
            creator_id=creator_id,
            domain=creator_id,
            message=f"Could not reach {creator_id}: {exc}",
        )

    published_b64 = data.get("public_key_b64", "")
    if not published_b64:
        return DomainVerifyResult(
            status=DomainVerifyStatus.NOT_FOUND,
            creator_id=creator_id,
            domain=creator_id,
            message=f"{creator_id}/framemark.json missing 'public_key_b64' field.",
        )

    try:
        published_key = CreatorPublicKey.from_base64(published_b64)
    except Exception:
        return DomainVerifyResult(
            status=DomainVerifyStatus.ERROR,
            creator_id=creator_id,
            domain=creator_id,
            message=f"{creator_id} published an invalid key.",
        )

    if published_key.to_base64() == public_key.to_base64():
        return DomainVerifyResult(
            status=DomainVerifyStatus.VERIFIED,
            creator_id=creator_id,
            domain=creator_id,
            message=f"Key verified via https://{creator_id}/.well-known/framemark.json",
        )

    return DomainVerifyResult(
        status=DomainVerifyStatus.MISMATCH,
        creator_id=creator_id,
        domain=creator_id,
        message=f"Key does NOT match {creator_id}'s published record — possible impersonation.",
    )
