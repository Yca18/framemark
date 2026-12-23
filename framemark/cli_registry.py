"""CLI commands for the trust registry: register, rotate, revoke, lookup.

    framemark register example.com          # create a key (if needed) and register it
    framemark rotate example.com            # replace the key, keeping old videos valid
    framemark revoke example.com --reason compromised --key-id <id>
    framemark lookup example.com            # verified lookup with log proofs
    framemark veto example.com --pending-index N   # block someone else's re-registration
    framemark anchor a.manifest.json b.segments.json --key KEY.pem   # trusted signing time
    framemark bundle clip.mp4                      # proof bundle for offline verification
    framemark delegate example.com --days 7        # authorize hosted signing (no key upload)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Collection

import click

from .cli_keys import ask_new_passphrase, load_key, new_password_option, open_password_option, unused_path
from .keys import CreatorKey
from .registry import (
    RegistryError,
    DELEGATE_MAX_LIFETIME,
    challenge,
    make_delegate,
    make_register,
    make_revoke,
    make_rotate,
    make_reverify,
    make_veto,
    normalize_creator_id,
)
from .registry import TRUSTED_STATUSES, creator_id_type, delegation_label
from .registry_client import RegistryClient, RegistryResolver, RegistryUnavailable, RegistryVerificationError
from .identity import ASSURANCE_LABELS, lookalike_text
from .translog import key_id_for

# The production registry (framemark.defaults); FRAMEMARK_REGISTRY_URL or --registry overrides it.
from .defaults import SHIPPED_REGISTRY as DEFAULT_REGISTRY  # noqa: E402  (kept for importers)


def _home() -> Path:
    return Path(os.environ.get("FRAMEMARK_HOME", "~/.framemark")).expanduser()


def default_key_path(creator_id: str) -> Path:
    return _home() / "keys" / f"{creator_id}.pem"


# Transport and clock hooks (tests replace these).
def _now_ts() -> float:
    return time.time()


def _http_get(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _http_post(url: str, payload: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post(registry: str, path: str, payload: dict) -> dict:
    try:
        status, body = _http_post(registry.rstrip("/") + path, payload)
    except OSError as exc:
        raise click.ClickException(f"Could not reach registry {registry}: {exc}")
    data = json.loads(body) if body else {}
    if status >= 400:
        detail = data.get("detail", data)
        msg = detail.get("message", detail) if isinstance(detail, dict) else detail
        raise click.ClickException(f"Registry rejected the request (HTTP {status}): {msg}")
    return data


def _offline_get(url: str) -> tuple[int, bytes]:
    raise OSError("offline: not contacting the registry")


def _client(registry: str, log_key: str | None, mirror: bool = False, *, offline: bool = False,
            local_log: bool = False) -> RegistryClient:
    """``local_log``: answer key checks from a verified local copy of the log (#26), for
    *verifying* videos.  Writes (rotate, revoke, ...) and ``lookup`` read the registry itself:
    they need the latest entry, and they name a creator the user typed anyway."""
    if offline or mirror:
        if not log_key:
            raise click.UsageError("--offline and --registry-mirror need the registry's pinned log key "
                                   "(--log-key or FRAMEMARK_LOG_PUBLIC_KEY).")
        attesters = [a for a in os.environ.get("FRAMEMARK_TRUSTED_ATTESTERS", "").split(",") if a]
        if offline:
            return RegistryClient(registry, log_key, http_get=_offline_get, trusted_attesters=attesters,
                                  cache_path=_home() / "registry-cache.json", clock=_now_ts)
        # A static mirror (framemark mirror sync): the pinned key is required (see verify).
        return RegistryClient.from_mirror(registry, log_key, trusted_attesters=attesters,
                                          cache_path=_home() / "registry-cache.json", clock=_now_ts)
    if not log_key:
        from .defaults import pinned_log_key
        log_key = pinned_log_key(registry)        # the production key is pinned in the code
    if not log_key:
        status, body = _http_get(registry.rstrip("/") + "/v1/registry/log-key")
        if status != 200:
            raise click.ClickException(f"Could not fetch the registry's log key (HTTP {status})")
        info = json.loads(body)
        log_key = info["public_key_b64"]
        attesters = [a["key_id"] for a in info.get("attesters", [])]
        click.echo(click.style(
            "! Trusting the registry's log key on first use. Pin it with --log-key / "
            f"FRAMEMARK_LOG_PUBLIC_KEY={log_key}", fg="yellow"), err=True)
    else:
        attesters = [a for a in os.environ.get("FRAMEMARK_TRUSTED_ATTESTERS", "").split(",") if a]
    from . import local_log as _local
    from .mirror import with_fallback
    get = with_fallback(registry, _http_get)      # the registry's mirror when it is down (#26)
    if local_log and _local.enabled():
        # Key checks from a verified local copy of the log: verifying names no creator (#26).
        return RegistryClient.with_local_log(registry, log_key, _local.default_cache_dir(registry),
                                             http_get=get, trusted_attesters=attesters,
                                             cache_path=_home() / "registry-cache.json", clock=_now_ts)
    return RegistryClient(registry, log_key, http_get=get, trusted_attesters=attesters,
                          cache_path=_home() / "registry-cache.json", clock=_now_ts)


def lookup_chars(registry: str | None, log_key: str | None, mirror: bool = False, *,
                 offline: bool = False) -> int:
    """How many hex digits of a bucket content lookups send (``framemark.buckets``), from the
    local log copy of ``registry``; the full bucket if there is none."""
    from .buckets import FULL_CHARS
    if not registry or offline:
        return FULL_CHARS
    try:
        return _client(registry, log_key, mirror, offline=offline, local_log=True).lookup_chars()
    except Exception:          # no key, no copy, unreachable: the full bucket, as before
        return FULL_CHARS


def registry_trust(registry: str, log_key: str | None, creator_id: str | None,
                   public_key_b64: str | None, seal: object | None = None, *,
                   bundles: list[dict] = (), offline: bool = False) -> tuple[bool, str]:  # type: ignore[assignment]
    """(trusted?, one-line verdict) for ``framemark verify --registry``; see ``registry_verdict``.
    Trusted includes "noted" (identity verified at signing); a warning is not trusted."""
    level, line = registry_verdict(registry, log_key, creator_id, public_key_b64, seal,
                                   bundles=bundles, offline=offline)
    return level in ("trusted", "noted"), line


def registry_verdict(registry: str, log_key: str | None, creator_id: str | None,
                     public_key_b64: str | None, seal: object | None = None, *,
                     mirror: bool = False, bundles: list[dict] = (),  # type: ignore[assignment]
                     offline: bool = False, unreachable_ok: bool = False,
                     declared: Collection[str] = ()) -> tuple[str, str]:
    """(level, one-line verdict) for ``framemark verify --registry``.  Level: "trusted",
    "noted" (trusted, but the identity was verified at signing and isn't now, or the anchor was
    checked offline from a proof bundle), "warning" (partly unverified, e.g. a retired key and no
    anchor from before the retirement) or "untrusted".  With ``seal``, its registry anchor counts
    (``registry.evaluate_key``); with ``bundles``, a proof bundle of the seal is used instead of
    asking the registry about it, and alone when the registry is unreachable (or ``offline``).
    ``declared``: creators whose footage the video checkably declares in a "derived from" record;
    no "first signed by" notice names them (the derived note says it instead)."""
    from .registry import NOTED_STATUSES
    from .sdk import UNTRUSTED_STATUSES, WARNING_STATUS_REASONS

    if not creator_id or not public_key_b64:
        return "untrusted", "UNTRUSTED — no creator or key to check against the registry"
    try:
        normalize_creator_id(creator_id)
    except RegistryError:
        return "untrusted", f"UNTRUSTED — '{creator_id}' is not a registry identity (unregistered_creator)"
    try:
        client = _client(registry, log_key, mirror, offline=offline, local_log=True)
    except OSError as exc:
        if unreachable_ok:
            return "unreachable", f"couldn't reach the registry {registry}: {exc}"
        hint = " (pin --log-key to verify from a proof bundle offline)" if bundles else ""
        return "untrusted", f"UNTRUSTED — couldn't reach the registry {registry}: {exc}{hint}"
    resolver = RegistryResolver(client, bundles=bundles)
    status, anchor = resolver.anchor_status(creator_id, public_key_b64, seal)
    if status in WARNING_STATUS_REASONS:
        reason, template = WARNING_STATUS_REASONS[status]
        return "warning", f"PARTLY UNVERIFIED ({reason}) — {template.format(cid=creator_id)}"
    if status in TRUSTED_STATUSES:
        ident = resolver.identity(creator_id) or {}
        who = ident.get("verified_name") or ident.get("display") or creator_id
        note = " (key since retired by the creator)" if status == "retired" else ""
        if anchor is not None:
            event = f"before the key was {anchor.key_event}" if anchor.key_event else "while the identity was verified"
            note = f" — signed {event}, anchored at {anchor.logged_at} (log index {anchor.index})"
        if ident.get("level") in ASSURANCE_LABELS:
            who = f"{who} ({ASSURANCE_LABELS[ident['level']]})"
        verified = f"identity verified {ident.get('verified_at', '?')}"
        head, level = "TRUSTED", "trusted"
        if status == "anchored_offline":
            through = anchor.checked_through if anchor is not None else "?"
            head, level = f"TRUSTED (checked offline: revocations after {through} not checked)", "noted"
            verified = f"identity verified {ident.get('verified_at', '?')} as of the proof bundle"
        elif status in NOTED_STATUSES:
            head, level = "TRUSTED (identity verified at signing, not currently verified)", "noted"
            verified = f"identity last verified {ident.get('verified_at', '?')} ({ident.get('identity_status', '?')})"
        similar = resolver.similar_creators(creator_id)
        if similar:
            # Trusted, but never a plain pass: the name could be mistaken for another creator's.
            verified += f"\n! LOOKALIKE: '{creator_id}' {lookalike_text(similar)} (a different registered creator)"
            level = "noted"
        notes = identity_notes(creator_id, ident, getattr(resolver, "parent_identities", lambda _c: [])(creator_id))
        if notes:
            verified += "".join(f"\n! {n}" for n in notes)
            level = "noted"
        from .fingerprint import lookup as first_signed
        found = first_signed(resolver, seal)
        if found is not None and found.creator_id not in declared:
            # Amber, exit 0: the signatures are genuine, but matching footage was anchored earlier
            # by someone else (docs §4.15).  Evidence, not a verdict on who made it.
            verified += f"\n! {found.notice()} (log index {found.index})"
            level = "noted"
        delegation = resolver.key_delegation(creator_id, public_key_b64)
        if delegation:
            return level, (f"{head} — {delegation_label(delegation, who)}{note} (delegated key, expires "
                           f"{delegation['expires_at']}); {verified}")
        return level, f"{head} — signed by {who}{note}; {verified}"
    if status is None:
        from .registry_client import RegistryUnavailable
        if unreachable_ok and isinstance(resolver.last_error, RegistryUnavailable):
            # The built-in default registry is down or offline: say so, and let the caller treat
            # it like no registry (UNVERIFIED), not like a verdict against the creator.
            return "unreachable", f"couldn't reach the registry {registry}: {resolver.last_error}"
        err = f": {resolver.last_error}" if resolver.last_error else ""
        return "untrusted", f"UNTRUSTED — {creator_id} is not registered or the registry couldn't be checked{err}"
    reason, _, template = UNTRUSTED_STATUSES[status]
    delegation = resolver.key_delegation(creator_id, public_key_b64)
    via = f" (key delegated to {delegation['operator']})" if delegation else ""
    return "untrusted", f"UNTRUSTED ({reason}) — {template.format(cid=creator_id)}{via}"


def _load_or_create_key(path: Path, password: bool, create: bool) -> tuple[CreatorKey, bool]:
    """``password``: with ``create``, whether a key made here gets a passphrase."""
    if path.exists():
        return load_key(path, password and not create), False
    if not create:
        raise click.ClickException(f"No key at {path}")
    passphrase = ask_new_passphrase(password)
    key = CreatorKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    key.save(path, password=passphrase)
    key.public_key.save(path.with_suffix(".pub.pem"))
    return key, True


def _head(client: RegistryClient, creator_id: str):
    try:
        result = client.lookup(creator_id, force=True)
    except (RegistryUnavailable, RegistryVerificationError) as exc:
        raise click.ClickException(f"Registry lookup failed: {exc}")
    return result.current()


def _cid(domain: str) -> str:
    try:
        return normalize_creator_id(domain)
    except RegistryError as exc:
        raise click.BadParameter(str(exc), param_hint="DOMAIN")


def _default_registry_or_fail() -> str:
    from .defaults import default_registry
    url = default_registry()
    if not url:
        raise click.UsageError("No registry: give --registry URL (FRAMEMARK_REGISTRY_URL is set to off).")
    return url


_registry_opt = click.option("--registry", default=_default_registry_or_fail, show_default="production, or FRAMEMARK_REGISTRY_URL",
                             help="Registry base URL.")
_log_key_opt = click.option("--log-key", envvar="FRAMEMARK_LOG_PUBLIC_KEY", default=None,
                            help="Pinned base64 public key of the registry log.")



def identity_notes(creator_id: str, ident: dict | None, parents: list[str]) -> list[str]:
    """Cautions to print next to a creator's name: a domain proved only once so far, and a
    subdomain of another registered identity."""
    notes = []
    if ident and ident.get("unconfirmed_since"):
        notes.append(f"NEW: {creator_id} proved its domain at {ident['unconfirmed_since']} and has not "
                     "been re-checked by the registry yet (that happens about a day after registering)")
    if parents:
        notes.append(f"SUBDOMAIN: {creator_id} is a separate identity from {parents[0]}; "
                     f"{parents[0]} did not vouch for it")
    return notes

@click.command()
@click.argument("domain")
@click.option("--key", "-k", "key_path", type=click.Path(), default=None,
              help="Private key PEM (default: ~/.framemark/keys/DOMAIN.pem, created if missing).")
@click.option("--method", type=click.Choice(["dns", "well-known"]), default=None,
              help="Domain proof method (default: try DNS, then well-known).")
@click.option("--yes", "-y", is_flag=True, default=False,
              help="Don't wait for confirmation; the proof is already published.")
@new_password_option("a key created here")
@click.option("--replace-keys", type=click.Choice(["lost", "compromised", "transferred"]), default=None,
              help="DOMAIN is already registered: use a fresh domain proof to supersede all its "
                   "existing keys (recovery when keys are lost or stolen, or the domain changed hands).")
@_registry_opt
@_log_key_opt
def register(domain: str, key_path: str | None, method: str | None, yes: bool, password: bool,
             replace_keys: str | None, registry: str, log_key: str | None) -> None:
    """Create a key (if needed) and register DOMAIN in the trust registry."""
    cid = _cid(domain)
    path = Path(key_path) if key_path else default_key_path(cid)
    key, created = _load_or_create_key(path, password, create=True)
    pub = key.public_key.to_base64()
    click.echo(f"{'Created' if created else 'Using'} key {path}  (key id {key_id_for(pub)[:16]}…)")

    ch = challenge(cid, pub)
    wk_path = path.with_name(f"{cid}.framemark.json")
    wk_path.write_text(json.dumps(ch["well_known"]["body"], indent=2))
    click.echo("\nProve you control the domain with EITHER:")
    click.echo(f"  DNS   TXT  {ch['dns']['name']}  \"{ch['dns']['value']}\"")
    click.echo(f"  HTTPS publish {wk_path} at {ch['well_known']['url']}")
    if not yes:
        click.confirm("\nPublished? Submit registration now", default=True, abort=True)

    prev, supersedes = None, []
    if replace_keys:
        state = _head(_client(registry, log_key), cid)
        if state is None:
            raise click.ClickException(f"{cid} is not registered yet; drop --replace-keys")
        prev = state.head
        supersedes = [{"key_id": k.key_id, "reason": replace_keys}
                      for k in state.keys.values()
                      if k.status.value == "active" or (replace_keys == "compromised" and k.status.value == "retired")]
    submission = make_register(cid, key, prev=prev, supersedes=supersedes)
    submission["proof_method"] = method
    result = _post(registry, "/v1/registry/entries", submission)
    if result.get("pending_until"):
        click.echo(click.style(
            f"\n⏳ Re-registration of {cid} logged at index {result['index']}. It takes effect at "
            f"{result['pending_until']} unless a current key of {cid} vetoes it.", fg="yellow"))
        return
    click.echo(click.style(f"\n✓ Registered {cid} at log index {result['index']} "
                           f"(tree size {result['checkpoint']['tree_size']}).", fg="green"))
    click.echo(f"Sign videos with: framemark sign VIDEO --key {path} --creator-id {cid}")


@click.command()
@click.argument("domain")
@click.option("--key", "-k", "key_path", type=click.Path(), default=None,
              help="Current private key (default: ~/.framemark/keys/DOMAIN.pem).")
@click.option("--new-key", type=click.Path(), default=None,
              help="Where to write the new key (default: replaces --key; old key kept as .old.pem).")
@new_password_option("the new key")
@_registry_opt
@_log_key_opt
def rotate(domain: str, key_path: str | None, new_key: str | None, password: bool,
           registry: str, log_key: str | None) -> None:
    """Replace DOMAIN's signing key. Videos signed with the old key stay valid."""
    cid = _cid(domain)
    old_path = Path(key_path) if key_path else default_key_path(cid)
    if new_key and Path(new_key).exists():
        raise click.ClickException(f"{new_key} already exists. Choose another --new-key, or move that file first.")
    old, _ = _load_or_create_key(old_path, False, create=False)
    state = _head(_client(registry, log_key), cid)
    if state is None:
        raise click.ClickException(f"{cid} is not registered")
    passphrase = ask_new_passphrase(password, "Passphrase for the new key")
    new = CreatorKey.generate()
    # Persist the new key *before* submitting so a crash can never strand the creator. One left by
    # an earlier run is kept: it may be the key the registry has.
    pending = unused_path(old_path.with_suffix(".pending.pem"))
    new.save(pending, password=passphrase)
    try:
        result = _post(registry, "/v1/registry/entries", make_rotate(cid, old, new, prev=state.head))
    except click.ClickException as exc:
        raise click.ClickException(
            f"{exc.message}\n  Your key file {old_path} is unchanged. The new key is kept at {pending}: "
            f"use it if `framemark lookup {cid}` lists key {key_id_for(new.public_key.to_base64())[:16]}…, "
            "otherwise delete it.")
    if new_key:
        target = Path(new_key)
    else:
        target = old_path
        kept = unused_path(old_path.with_suffix(".old.pem"))
        old_path.replace(kept)
    target.parent.mkdir(parents=True, exist_ok=True)
    pending.replace(target)
    new.public_key.save(target.with_suffix(".pub.pem"))
    click.echo(click.style(f"✓ Rotated {cid} at log index {result['index']}. New key: {target}", fg="green"))
    if not new_key:
        click.echo(f"The old key is kept as {kept}")
    if creator_id_type(cid) == "domain":
        from .translog import key_id_for as _kid
        click.echo(f"Update your domain proof to the new key so re-verification keeps passing:\n"
                   f"  DNS TXT _framemark.{cid}  \"framemark-v1 key={_kid(new.public_key.to_base64())}\"")


@click.command()
@click.argument("domain")
@click.option("--key", "-k", "key_path", type=click.Path(), default=None,
              help="A key that may sign the revocation (the revoked key itself or another active key).")
@click.option("--key-id", default=None, help="Key id to revoke (default: the --key itself).")
@click.option("--reason", type=click.Choice(["compromised", "retired", "lost"]), required=True,
              help="'compromised' invalidates content signed by the key; others keep it valid.")
@click.option("--compromised-since", default=None, help="ISO-8601 time the key was first exposed.")
@open_password_option
@_registry_opt
@_log_key_opt
def revoke(domain: str, key_path: str | None, key_id: str | None, reason: str,
           compromised_since: str | None, password: bool, registry: str, log_key: str | None) -> None:
    """Revoke or retire one of DOMAIN's keys.

    If every key is lost, run `framemark register DOMAIN --key NEW.pem` again
    instead: a fresh domain proof lets you supersede the old keys.
    """
    cid = _cid(domain)
    signer, _ = _load_or_create_key(Path(key_path) if key_path else default_key_path(cid), password,
                                    create=False)
    target = key_id or key_id_for(signer.public_key.to_base64())
    state = _head(_client(registry, log_key), cid)
    if state is None:
        raise click.ClickException(f"{cid} is not registered")
    record = make_revoke(cid, signer, target, reason=reason, prev=state.head,
                         compromised_since=compromised_since)
    result = _post(registry, "/v1/registry/entries", record)
    click.echo(click.style(f"✓ Key {target[:16]}… {reason} at log index {result['index']}.", fg="green"))


@click.command()
@click.argument("domain")
@_registry_opt
@_log_key_opt
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the verified state as JSON.")
def lookup(domain: str, registry: str, log_key: str | None, as_json: bool) -> None:
    """Look up DOMAIN's keys, verifying the log's signed checkpoint and proofs."""
    cid = _cid(domain)
    client = _client(registry, log_key)
    try:
        result = client.lookup(cid, force=True)
    except RegistryVerificationError as exc:
        raise click.ClickException(f"VERIFICATION FAILED — do not trust this registry response: {exc}")
    except RegistryUnavailable as exc:
        raise click.ClickException(f"Registry unavailable: {exc}")
    if as_json:
        click.echo(json.dumps({"creator_id": cid, "tree_size": result.tree_size,
                               "identity": result.identity(),
                               "state": result.state.to_dict() if result.state else None,
                               "similar_creators": result.similar_creators}, indent=2))
        return
    state = result.current()
    if state is None:
        click.echo(f"{cid} is not registered (log size {result.tree_size}).")
    else:
        ident = result.identity()
        label = ASSURANCE_LABELS[ident["level"]]
        name = ident["verified_name"] or ident["display"]
        click.echo(f"{name}  [{label}]  — {cid}, verified against log checkpoint of size {result.tree_size}")
        freshness = ident["identity_status"]
        verified = f"last verified {ident['verified_at']}"
        if freshness == "fresh":
            click.echo(f"  identity: fresh ({verified})")
        elif freshness == "stale":
            fix = (f"run: framemark reverify {cid}" if creator_id_type(cid) == "domain"
                   else "sign in again on the /claim page to refresh it")
            click.echo(click.style(f"! identity: STALE ({verified}) — verifiers won't trust it; {fix}", fg="red"))
        else:
            click.echo(click.style(
                f"! identity: FAILED — the registry's re-check failed at {ident['verify_failed_at']}; "
                f"restore the DNS record / framemark.json for an active key, then: framemark reverify {cid}",
                fg="red"))
        if result.log_age().total_seconds() > client.policy.max_log_age.total_seconds():
            click.echo(click.style("! registry data is older than the allowed maximum (log_stale)", fg="red"))
        for k in sorted(state.keys.values(), key=lambda k: k.added_index):
            extra = f"  ({k.reason} at index {k.ended_index})" if k.ended_index is not None else ""
            if k.delegate:
                extra += f"  delegate: {k.delegate['operator']}, expires {k.expires_at}"
            click.echo(f"  {k.status.value:9} {k.key_id[:16]}…  added at index {k.added_index}{extra}")
        for p in state.pending:
            click.echo(click.style(
                f"! Pending re-registration at index {p['index']} (key {p['key_id'][:16]}…) takes effect "
                f"{p['effective_at']}. If this wasn't you, run: framemark veto {cid} --pending-index {p['index']}",
                fg="red"))
    if result.similar_creators:
        click.echo(click.style(f"! Similar-looking creators: {', '.join(result.similar_creators)}", fg="yellow"))
    for note in identity_notes(cid, result.identity() if state is not None else None, result.parent_identities):
        click.echo(click.style(f"! {note}", fg="yellow"))


@click.command()
@click.argument("domain")
@click.option("--pending-index", type=int, required=True, help="Log index of the pending re-registration.")
@click.option("--key", "-k", "key_path", type=click.Path(), default=None,
              help="One of your active keys (default: ~/.framemark/keys/DOMAIN.pem).")
@open_password_option
@_registry_opt
@_log_key_opt
def veto(domain: str, pending_index: int, key_path: str | None, password: bool,
         registry: str, log_key: str | None) -> None:
    """Cancel a pending re-registration of DOMAIN that you did not make.

    Someone who proved control of your domain or platform account (for example
    with a stolen login) can re-register it, but it only takes effect after a
    waiting period. Any of your active keys can cancel it until then.
    """
    cid = _cid(domain)
    signer, _ = _load_or_create_key(Path(key_path) if key_path else default_key_path(cid), password,
                                    create=False)
    state = _head(_client(registry, log_key), cid)
    if state is None:
        raise click.ClickException(f"{cid} is not registered")
    result = _post(registry, "/v1/registry/entries", make_veto(cid, signer, pending_index, prev=state.head))
    click.echo(click.style(f"✓ Vetoed the re-registration at index {pending_index} "
                           f"(veto logged at index {result['index']}).", fg="green"))
    click.echo("Secure the account or domain that was used: change its password and enable 2FA.")


@click.command()
@click.argument("domain")
@click.option("--key", "-k", "key_path", type=click.Path(), default=None,
              help="An active key whose domain proof is published (default: ~/.framemark/keys/DOMAIN.pem).")
@click.option("--method", type=click.Choice(["dns", "well-known"]), default=None)
@open_password_option
@_registry_opt
@_log_key_opt
def reverify(domain: str, key_path: str | None, method: str | None, password: bool,
             registry: str, log_key: str | None) -> None:
    """Re-prove control of DOMAIN now, refreshing its identity.

    Verifiers stop trusting an identity whose proof hasn't been re-verified within
    the freshness window (30 days for domains by default). The registry re-checks
    domains automatically; run this after fixing a failed check or to refresh early.
    Platform accounts refresh by signing in again on the /claim page.
    """
    cid = _cid(domain)
    if creator_id_type(cid) != "domain":
        raise click.ClickException("Platform identities refresh by signing in again on the registry's /claim page.")
    signer, _ = _load_or_create_key(Path(key_path) if key_path else default_key_path(cid), password,
                                    create=False)
    state = _head(_client(registry, log_key), cid)
    if state is None:
        raise click.ClickException(f"{cid} is not registered")
    submission = make_reverify(cid, signer, prev=state.head)
    submission["proof_method"] = method
    result = _post(registry, "/v1/registry/entries", submission)
    click.echo(click.style(f"✓ {cid} re-verified (log index {result['index']}).", fg="green"))


@click.command()
@click.argument("manifests", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--key", "-k", "key_path", type=click.Path(exists=True), required=True,
              help="The private key that signed the videos (it must still be active).")
@open_password_option
@_registry_opt
def anchor(manifests: tuple[str, ...], key_path: str, password: bool, registry: str) -> None:
    """Anchor the seals of already-signed videos (MANIFEST files) in one registry entry.

    MANIFEST is a per-frame ``.manifest.json`` or a segment-style (dctmark / edgestrip / phash)
    ``.segments.json``; one entry may mix both.

    Each video gets a trusted signing time, so it keeps verifying if the key is later revoked
    (from a compromise after the anchor) or expires.  Anchor soon after signing: the registry
    refuses anchors from keys that are already revoked or expired.  `framemark sign` anchors
    by default when a registry is configured; use this to retry when that failed, or to anchor
    videos signed with --no-anchor.  Each receipt is written next to its manifest as
    <name>.anchor.json.
    """
    from .registry_client import AnchorRejected, anchor_seals

    key, _ = _load_or_create_key(Path(key_path), password, create=False)
    loaded = [_load_anchorable(Path(m)) for m in manifests]
    creators = {m.creator_id for m in loaded}
    if len(creators) != 1:
        raise click.ClickException(f"all manifests must be from one creator (got {', '.join(sorted(creators))})")
    pub = key.public_key.to_base64()
    for path, m in zip(manifests, loaded):
        if _anchorable_key(m) != pub:
            raise click.ClickException(f"{path} was not signed by this key")
    try:
        receipts = anchor_seals(registry, loaded[0].creator_id, key, [_anchorable_seal(m) for m in loaded],
                                http_post=_http_post)
    except (AnchorRejected, RegistryUnavailable) as exc:
        raise click.ClickException(f"Registry refused the anchor: {exc}")
    click.echo(click.style(f"✓ Anchored {len(receipts)} seal(s) at log index {receipts[0]['index']} "
                           f"({receipts[0]['logged_at']}).", fg="green"))
    _publish_fingerprints(registry, loaded)
    for path, r in zip(manifests, receipts):
        receipt_path = anchor_receipt_path(Path(path))
        from .bundle import bundle_videos
        bundled = write_anchor_bundle(receipt_path, registry, loaded[0].creator_id, r, key_id_for(pub),
                                      bundle_videos(path))
        click.echo(f"  {r['seal_hash'][:16]}…  {path}  ({'proof bundle' if bundled else 'receipt'}: "
                   f"{receipt_path})")


def _publish_fingerprints(registry: str, manifests: list) -> None:
    """Index anchored segment manifests for "first signed by" (docs §4.15).  Best effort: the
    anchor is what matters; a failure here only means later copies aren't flagged."""
    from .registry_client import publish_fingerprint
    from .segments import SegmentManifest

    for m in manifests:
        if not isinstance(m, SegmentManifest):
            continue
        try:
            ok = publish_fingerprint(registry, m, http_post=_http_post)
        except RegistryUnavailable:
            ok = False
        if not ok:
            click.secho("! Couldn't add the video to the registry's first-signed index; "
                        "run `framemark anchor` again to retry.", fg="yellow")


def anchor_receipt_path(manifest_path: Path) -> Path:
    """Where the anchor receipt / proof bundle for a manifest goes: ``clip.manifest.json`` /
    ``clip.segments.json`` → ``clip.anchor.json`` next to it (``bundle.bundle_path``)."""
    from .bundle import bundle_path
    return bundle_path(manifest_path)


def write_anchor_receipt(path: Path, registry: str, creator_id: str, receipt: dict) -> None:
    """Save the registry's bare anchor receipt (log index, ``logged_at``, batch proof).  Used when
    the proof bundle can't be fetched; ``framemark bundle`` upgrades it later."""
    path.write_text(json.dumps({"registry": registry, "creator_id": creator_id, **receipt}, indent=2) + "\n")


def write_anchor_bundle(path: Path, registry: str, creator_id: str, receipt: dict, key_id: str,
                        videos: list[Path] | tuple[Path, ...] = ()) -> bool:
    """Right after anchoring: fetch the anchor's proofs and save a proof bundle (``framemark.bundle``)
    at ``path``, so verifiers can check it offline.  If that fails, save the bare receipt, warn,
    and return False (``framemark bundle`` can make the bundle later)."""
    from .bundle import BundleError, fetch_bundle, write_bundle

    try:
        bundle = fetch_bundle(registry, creator_id, receipt["seal_hash"], http_get=_http_get,
                              receipt=receipt, key_id=key_id)
    except (BundleError, OSError, ValueError, KeyError) as exc:
        write_anchor_receipt(path, registry, creator_id, receipt)
        click.echo(click.style(f"! Wrote the anchor receipt but not a proof bundle ({exc}). "
                               f"Make one later with: framemark bundle {path}", fg="yellow"), err=True)
        return False
    write_bundle(path, bundle)
    embed_in_videos(videos, bundle)
    return True


def embed_in_videos(videos, bundle: dict) -> None:
    """Put the bundle into each signed video's metadata too (``bundle.embed_bundle_in_mp4``)."""
    from .bundle import embed_bundle_in_mp4
    warn = lambda m: click.echo(click.style(f"! {m}", fg="yellow"), err=True)   # noqa: E731
    for v in videos:
        if embed_bundle_in_mp4(v, bundle, on_warning=warn):
            click.echo(f"  (proof bundle also in {v}'s metadata)")


def _bundle_target(target: Path) -> tuple[str | None, str | None, str | None, Path, dict | None]:
    """(seal hash hex, creator id, signing key or None, bundle path, existing receipt or None) for a
    ``framemark bundle`` argument: a ``.anchor.json`` receipt, a manifest, or a signed video."""
    from .bundle import bundle_candidates
    from .registry import seal_hash
    from .segments import find_manifest

    def receipt_at(p: Path) -> dict | None:
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("seal_hash") else None

    if target.name.endswith(".anchor.json"):
        r = receipt_at(target)
        if r is None:
            raise click.ClickException(f"{target}: not an anchor receipt or proof bundle")
        return r["seal_hash"], r.get("creator_id"), None, target, r
    if target.suffix == ".json":
        m = _load_anchorable(target)
        out = anchor_receipt_path(target)
    else:
        m = find_manifest(target)
        if m is None:   # per-frame styles: the manifest sits next to the input video
            for cand in (target.with_suffix(".manifest.json"),
                         target.with_name(target.stem.removesuffix("_signed") + ".manifest.json")):
                if cand.exists():
                    m = _load_anchorable(cand)
                    break
        if m is None:
            raise click.ClickException(f"{target}: no manifest found (pass the .manifest.json or .segments.json)")
        out = next((c for c in bundle_candidates(target) if c.exists()), target.with_suffix(".anchor.json"))
    digest = seal_hash(_anchorable_seal(m)).hex()
    r = receipt_at(out)
    return digest, m.creator_id, _anchorable_key(m), out, r if r and r["seal_hash"] == digest else None


@click.command("bundle")
@click.argument("targets", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--registry", envvar="FRAMEMARK_REGISTRY_URL", default=None,
              help="Registry base URL (default: the one in an existing receipt).")
@_log_key_opt
def bundle_cmd(targets: tuple[str, ...], registry: str | None, log_key: str | None) -> None:
    """Create or refresh the proof bundle of already-anchored videos.

    TARGET is a signed video, its manifest (.manifest.json / .segments.json), or an existing
    <name>.anchor.json receipt or bundle.  The bundle -- the anchor receipt, a signed tree head,
    the anchor's inclusion proof and the creator's chain with inclusion proofs -- is written to
    <name>.anchor.json, where verifiers look for it.  With it, `framemark verify` checks the
    anchor without asking the registry about this video, and offline too ("anchored, checked
    offline"). Refreshing moves the bundle's tree head forward, so offline checks also cover
    revocations logged since. `framemark sign` and `framemark anchor` already write one.
    """
    from .bundle import BundleError, fetch_bundle, write_bundle
    from .registry import CreatorState, apply_entry
    from .translog import b64d

    failed = 0
    for t in targets:
        digest, cid, pub, out, receipt = _bundle_target(Path(t))
        url = registry or (receipt or {}).get("registry")
        if not url or not cid:
            raise click.ClickException(f"{t}: pass --registry (no registry recorded in a receipt)")
        try:
            b = fetch_bundle(url, cid, digest, http_get=_http_get, receipt=receipt,
                             key_id=key_id_for(pub) if pub else None)
        except BundleError as exc:
            click.echo(click.style(f"✗ {t}: {exc}. Anchor it first: framemark anchor MANIFEST --key KEY.pem",
                                   fg="red"), err=True)
            failed += 1
            continue
        except OSError as exc:
            raise click.ClickException(f"Could not reach registry {url}: {exc}")
        if pub is None:      # receipt only: the anchoring key, from the bundled chain
            state: CreatorState | None = None
            try:
                for e in b["entries"]:
                    state = apply_entry(state, b64d(e["leaf_b64"]), int(e["index"]))
                kid = json.loads(b64d(b["anchor_entry"]["leaf_b64"]))["record"]["key_id"]
                pub = state.keys[kid].public_key_b64 if state else None
            except (RegistryError, KeyError, ValueError, TypeError) as exc:
                raise click.ClickException(f"{t}: the registry returned an unusable bundle: {exc}")
        try:
            check = _client(url, log_key).verify_bundle(b, bytes.fromhex(digest), pub)  # type: ignore[arg-type]
        except (RegistryUnavailable, RegistryVerificationError) as exc:
            raise click.ClickException(f"{t}: the registry's proofs don't verify, bundle not written: {exc}")
        write_bundle(out, b)
        from .bundle import bundle_videos
        embed_in_videos([Path(t)] if not t.endswith(".json") else bundle_videos(t), b)
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(check.checkpoint.timestamp))
        if check.anchor is None:
            click.echo(click.style(f"! {t}: bundle written to {out}, but its anchor doesn't count (made by "
                                   "another key, or while the identity wasn't fresh)", fg="yellow"))
        else:
            click.echo(click.style(f"✓ {t}: proof bundle {out} (anchored {check.anchor.logged_at}, "
                                   f"log index {check.anchor.index}; tree head {when}, size "
                                   f"{check.checkpoint.tree_size})", fg="green"))
    if failed:
        raise SystemExit(1)


def _load_anchorable(path: Path):
    """A per-frame ``VideoManifest`` or a segment ``SegmentManifest``, by the file's format field."""
    from .manifest import VideoManifest
    from .segments import SEGMENT_FORMATS, SegmentManifest

    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict) and data.get("format") in SEGMENT_FORMATS:
            return SegmentManifest.from_dict(data)
        return VideoManifest.load(path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise click.ClickException(f"{path}: not a framemark manifest ({exc})")


def _anchorable_seal(m):
    """What ``registry.seal_hash`` hashes: the VideoSeal, or the SegmentManifest itself."""
    from .segments import SegmentManifest
    return m if isinstance(m, SegmentManifest) else m.seal


def _anchorable_key(m) -> str | None:
    from .segments import SegmentManifest
    return m.public_key_b64 if isinstance(m, SegmentManifest) else m.seal.public_key_b64


@click.command()
@click.argument("domain")
@click.option("--operator", default=None,
              help="Operator label viewers will see (\"signed via OPERATOR\"). Must match the server's; "
                   "default: the label the server reports.")
@click.option("--days", type=click.IntRange(1, DELEGATE_MAX_LIFETIME.days), default=7, show_default=True,
              help="How long the delegation lasts.")
@click.option("--max-videos", type=click.IntRange(min=1), default=None,
              help="Cap on videos the operator may sign with this delegation.")
@click.option("--key", "-k", "key_path", type=click.Path(), default=None,
              help="One of your active keys (default: ~/.framemark/keys/DOMAIN.pem). It never leaves this machine.")
@open_password_option
@_registry_opt
@_log_key_opt
def delegate(domain: str, operator: str | None, days: int, max_videos: int | None, key_path: str | None,
             password: bool, registry: str, log_key: str | None) -> None:
    """Authorize the registry's hosted signing service to sign videos for DOMAIN.

    The service holds its own short-lived key; you sign a public `delegate` record
    for it here, so your private key is never uploaded. Viewers see
    "signed via OPERATOR for DOMAIN". Revoke it early with
    `framemark revoke DOMAIN --key-id KEY_ID --reason compromised`.
    """
    from datetime import datetime, timedelta, timezone

    cid = _cid(domain)
    signer, _ = _load_or_create_key(Path(key_path) if key_path else default_key_path(cid), password,
                                    create=False)
    offer = _post(registry, "/v1/delegations/keys", {"creator_id": cid})
    if operator is not None and operator != offer["operator"]:
        raise click.ClickException(f"This server signs as {offer['operator']!r}, not {operator!r}.")
    state = _head(_client(registry, log_key), cid)
    if state is None:
        raise click.ClickException(f"{cid} is not registered")
    expires = (datetime.fromtimestamp(_now_ts(), tz=timezone.utc).replace(microsecond=0)
               + timedelta(days=days)).isoformat()
    submission = make_delegate(cid, signer, offer["public_key_b64"], operator=offer["operator"],
                               expires_at=expires, prev=state.head, max_videos=max_videos)
    result = _post(registry, "/v1/delegations", submission)
    token_path = _home() / "delegations" / f"{cid}.token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(result["api_token"] + "\n")
    os.chmod(token_path, 0o600)
    click.echo(click.style(
        f"✓ {offer['operator']} may sign videos for {cid} until {result['expires_at']} "
        f"(delegate key {result['key_id'][:16]}…, log index {result['index']}).", fg="green"))
    click.echo(f"Job token saved to {token_path} (keep it secret; it lets the holder submit signing jobs).")
    click.echo(f"Submit videos with:\n  curl -H \"Authorization: Bearer $(cat {token_path})\" "
               f"-F video=@video.mp4 -F creator_id={cid} {registry.rstrip('/')}/v1/jobs")
    click.echo(f"End it early with: framemark revoke {cid} --key-id {result['key_id']} --reason retired")


# ---------------------------------------------------------------------------
# Manifest lookup by video_tag (docs/trust-registry.md §4.14)
# ---------------------------------------------------------------------------

def publish_segment_manifest(registry: str, manifest) -> dict:
    """POST a SegmentManifest to ``registry``'s manifest mirror; ClickException on refusal."""
    try:
        status, body = _http_post(registry.rstrip("/") + "/v1/manifests", manifest.to_dict())
    except OSError as exc:
        raise click.ClickException(f"Could not reach registry {registry}: {exc}")
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        data = {}
    if status not in (200, 201):
        detail = data.get("detail") if isinstance(data, dict) else None
        msg = detail.get("message") if isinstance(detail, dict) else detail
        raise click.ClickException(f"{registry} refused the manifest ({status}): {msg or 'no reason given'}")
    return data


def manifest_cache_dir() -> Path:
    return _home() / "cache" / "manifests"


@click.command("publish")
@click.argument("manifest_path", type=click.Path(exists=True, dir_okay=False))
@_registry_opt
def publish_cmd(manifest_path: str, registry: str) -> None:
    """Publish a segment manifest (<video>.segments.json) to the registry's manifest mirror.

    Verifiers then find it by the tag in the picture when a platform has stripped the video's
    metadata. The registry stores it only if it is signed by a key it trusts for the creator;
    verifiers re-check it anyway. `framemark sign` does this by default when a registry is set.
    """
    from .segments import SegmentManifest

    m = _load_anchorable(Path(manifest_path))
    if not isinstance(m, SegmentManifest):
        raise click.ClickException(f"{manifest_path}: only segment manifests (dctmark, edgestrip) are "
                                   "looked up by tag; per-frame styles carry their signatures in the picture.")
    data = publish_segment_manifest(registry, m)
    click.secho(f"Published    : manifest {data.get('seal_hash', '')[:16]}… under video tag "
                f"{data.get('video_tag')} at {registry.rstrip('/')}{data.get('url', '')}", fg="green")


COMMANDS = [register, rotate, revoke, lookup, veto, reverify, anchor, bundle_cmd, delegate, publish_cmd]
