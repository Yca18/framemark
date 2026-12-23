"""Key files on the command line: ask for a passphrase when one is needed, never overwrite a key."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from cryptography.exceptions import UnsupportedAlgorithm

from .keys import CreatorKey

#: Shared by the commands that open a key. The passphrase is asked for either way.
open_password_option = click.option(
    "--password", is_flag=True, default=False,
    help="Not needed since 0.3.1: a passphrase is asked for whenever the key file has one.")


def new_password_option(what: str):
    """``--password/--no-password`` for the commands that make a key (protected by default)."""
    return click.option(
        "--password/--no-password", default=True, show_default=True,
        help=f"Protect {what} with a passphrase. --no-password is for automated signing, where "
             "nobody can type one: anyone who gets the file can sign as you.")


def _ask(text: str, no_terminal: str, *, confirm: bool = False) -> bytes:
    try:
        return click.prompt(text, hide_input=True, confirmation_prompt=confirm).encode()
    except click.Abort:
        if sys.stdin is not None and sys.stdin.isatty():
            raise  # Ctrl-C
        raise click.ClickException(no_terminal) from None


def ask_new_passphrase(password: bool, text: str = "New key passphrase") -> bytes | None:
    """The passphrase for a key about to be made, or None with ``--no-password``."""
    if not password:
        return None
    return _ask(text, "A new key needs a passphrase, and there is no terminal to type one in. For "
                      "automated signing, add --no-password to make a key without one.", confirm=True)


def load_key(path: str | Path, password: bool = False) -> CreatorKey:
    """Open a private key file, asking for its passphrase if it has one."""
    try:
        pem = Path(path).read_bytes()
    except OSError as exc:
        raise click.ClickException(f"Can't read the key file {path}: {exc.strerror or exc}")
    try:
        key = CreatorKey.from_pem(pem)
    except TypeError:  # encrypted
        passphrase = _ask("Key passphrase", f"{path} has a passphrase, and there is no terminal to type "
                                            "it in. Automated signing needs a key without one.")
        try:
            return CreatorKey.from_pem(pem, password=passphrase)
        except ValueError:
            raise click.ClickException(f"That passphrase doesn't open {path}.") from None
    except (ValueError, UnsupportedAlgorithm):
        raise click.ClickException(f"{path} isn't a private key framemark can read.") from None
    if password:
        click.echo(f"Note: {path} has no passphrase, so anyone who gets the file can sign as you.", err=True)
    return key


def unused_path(path: Path) -> Path:
    """``path``, or the first of ``name-2``, ``name-3``, ... that doesn't exist yet."""
    candidate, n = path, 2
    while candidate.exists():
        candidate, n = path.with_name(f"{path.stem}-{n}{path.suffix}"), n + 1
    return candidate
