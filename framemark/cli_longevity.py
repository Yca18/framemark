"""CLI commands for registry longevity: ``framemark witness`` and ``framemark mirror``
(docs/trust-registry.md §4.13)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import click

from . import cli_registry as _cr
from .cli_keys import load_key
from .keys import CreatorKey
from .translog import key_id_for

_registry_arg = click.argument("registry", envvar="FRAMEMARK_REGISTRY_URL")
_pinned_log_key = click.option("--log-key", envvar="FRAMEMARK_LOG_PUBLIC_KEY", required=True,
                               help="Pinned base64 public key of the registry log (required: a witness or "
                                    "mirror that took the key from the registry would check nothing).")


@click.group()
def witness() -> None:
    """Run an independent witness that cosigns the registry's tree heads."""


@witness.command("run")
@_registry_arg
@click.option("--key", "-k", "key_path", required=True, type=click.Path(),
              help="Witness private key PEM (created if missing). Give the operator its public key.")
@click.option("--state", "state_path", type=click.Path(), default=None,
              help="Where the witness keeps the last head it verified (default: ~/.framemark/witness-<log key id>.json).")
@_pinned_log_key
@click.option("--origin", default=None, help="Expected log origin (default: the one in the state file).")
@click.option("--every", type=float, default=None,
              help="Keep running, once every SECONDS (default: run once, e.g. from cron).")
def witness_run(registry: str, key_path: str, state_path: str | None, log_key: str, origin: str | None,
                every: float | None) -> None:
    """Verify the latest tree head of REGISTRY against this witness's own record and cosign it.

    Exit 0: cosigned.  Exit 1: the run failed (registry unreachable, cosignature rejected);
    safe to retry.  Exit 2: REFUSED, the head is inconsistent with what this witness verified
    before (a fork or rollback) or isn't signed by the pinned log key.  The refused head is
    kept as evidence next to the state file; investigate before doing anything else."""
    from .witness import WitnessFailed, WitnessRefused, witness_once

    path = Path(key_path).expanduser()
    if path.exists():
        key = load_key(path)
    else:
        key = CreatorKey.generate()
        path.parent.mkdir(parents=True, exist_ok=True)
        key.save(path)
        click.echo(f"Created witness key {path}")
    pub = key.public_key.to_base64()
    state = Path(state_path).expanduser() if state_path else _cr._home() / f"witness-{key_id_for(log_key)[:16]}.json"
    click.echo(f"Witness key id {key_id_for(pub)} (public key {pub})")
    while True:
        try:
            r = witness_once(registry, key, log_key, state, origin=origin, http_get=_cr._http_get,
                             http_post=_cr._http_post, clock=_cr._now_ts)
            prev = "first head" if r["previous_size"] is None else f"consistent with {r['previous_size']}"
            click.secho(f"Cosigned tree size {r['tree_size']} ({prev}).", fg="green")
        except WitnessRefused as exc:
            click.secho(f"REFUSED — {exc}", fg="red", bold=True, err=True)
            sys.exit(2)
        except WitnessFailed as exc:
            click.secho(f"Failed — {exc}", fg="yellow", err=True)
            if every is None:
                sys.exit(1)
        if every is None:
            return
        time.sleep(every)


@witness.command("add")
@_registry_arg
@click.option("--public-key", required=True, help="The witness's base64 Ed25519 public key.")
@click.option("--name", required=True, help="Who runs it (shown to clients choosing which witnesses to pin).")
@click.option("--admin-token", envvar="FRAMEMARK_ADMIN_TOKEN", required=True,
              help="The registry's FRAMEMARK_ADMIN_TOKEN.")
def witness_add(registry: str, public_key: str, name: str, admin_token: str) -> None:
    """Operator: register a witness key with REGISTRY, so its cosignatures are accepted."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(registry.rstrip("/") + "/v1/admin/witnesses", method="POST",
                                 data=json.dumps({"public_key_b64": public_key, "name": name}).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {admin_token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise click.ClickException(f"Registry refused (HTTP {exc.code}): {exc.read()[:300]!r}")
    except OSError as exc:
        raise click.ClickException(f"Could not reach registry {registry}: {exc}")
    click.echo(f"Registered witness {data['name']} ({data['key_id']}).")


@click.group()
def mirror() -> None:
    """Copy the registry log to static files that clients can verify from."""


@mirror.command("sync")
@_registry_arg
@click.argument("directory", type=click.Path(file_okay=False))
@_pinned_log_key
@click.option("--origin", default=None, help="Expected log origin (default: the mirror's, once it exists).")
def mirror_sync(registry: str, directory: str, log_key: str, origin: str | None) -> None:
    """Bring the mirror in DIRECTORY up to REGISTRY's latest head (creates it on first run).

    Every sync checks the head against the pinned log key, rebuilds the tree from all entries,
    replays every record, and refuses a head that isn't consistent with the one already
    mirrored (exit 2).  Serve DIRECTORY from any static host; point clients at it with
    `framemark verify --registry-mirror URL` or `RegistryClient.from_mirror(URL, ...)`."""
    from .mirror import MirrorError, sync_mirror

    try:
        r = sync_mirror(registry, directory, log_key, origin=origin, http_get=_cr._http_get, clock=_cr._now_ts)
    except MirrorError as exc:
        click.secho(f"REFUSED — {exc}", fg="red", bold=True, err=True)
        sys.exit(2)
    w = f", witnessed head {r['witnessed_size']}" if r["witnessed_size"] is not None else ", no witnessed head"
    click.secho(f"Mirrored tree size {r['tree_size']} (+{r['new_entries']} entries{w}); "
                f"manifests: {r['manifest_tags_synced']} tag(s) updated.", fg="green")


COMMANDS = [witness, mirror]
