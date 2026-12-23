"""Key files on the command line: protected by default, never overwritten, asked for when needed."""

import stat
import subprocess
import sys
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, Encoding, PrivateFormat

from framemark import cli_registry
from framemark.cli import cli
from framemark.cli_keys import load_key, unused_path
from framemark.keys import KDF_ITERATIONS, CreatorKey

PW = "correct horse battery"
TWICE = f"{PW}\n{PW}\n"
posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


def run(*args, input=None):
    return CliRunner().invoke(cli, [str(a) for a in args], input=input)


def b64(key):
    return key.public_key.to_base64()


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


# --- the file format -------------------------------------------------------

def test_protected_key_uses_the_claim_pages_settings():
    key = CreatorKey.generate()
    pem = key.to_pem(PW.encode())
    assert pem.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----\n") and pem.endswith(b"KEY-----\n")
    assert KDF_ITERATIONS == 600_000
    import base64
    der = base64.b64decode(b"".join(pem.splitlines()[1:-1]))
    assert b"\x02\x03" + (600_000).to_bytes(3, "big") in der
    assert b64(CreatorKey.from_pem(pem, password=PW.encode())) == b64(key)
    assert pem != key.to_pem(PW.encode())  # fresh salt and IV


@pytest.mark.parametrize("password", ["x", "é" * 40, "p" * 200])
def test_protected_key_round_trips(password):
    key = CreatorKey.generate()
    assert b64(CreatorKey.from_pem(key.to_pem(password.encode()), password=password.encode())) == b64(key)


def test_wrong_password_is_refused():
    pem = CreatorKey.generate().to_pem(b"right")
    with pytest.raises(ValueError):
        CreatorKey.from_pem(pem, password=b"wrong")


def test_keys_protected_by_0_3_0_still_open(tmp_path):
    key = CreatorKey.generate()
    (tmp_path / "k.pem").write_bytes(
        key._key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(PW.encode())))
    assert b64(CreatorKey.load(tmp_path / "k.pem", password=PW.encode())) == b64(key)


@posix
def test_save_is_private_even_over_an_open_file(tmp_path):
    path = tmp_path / "k.pem"
    path.write_text("old")
    path.chmod(0o644)
    CreatorKey.generate().save(path)
    assert mode(path) == 0o600


# --- keygen ----------------------------------------------------------------

def test_keygen_asks_for_a_passphrase_by_default(tmp_path):
    path = tmp_path / "k.pem"
    r = run("keygen", "-o", path, input=TWICE)
    assert r.exit_code == 0, r.output
    assert b"ENCRYPTED" in path.read_bytes()
    assert b64(CreatorKey.load(path, password=PW.encode())) in r.output
    if sys.platform != "win32":
        assert mode(path) == 0o600


def test_keygen_without_a_terminal_says_what_to_do(tmp_path):
    r = run("keygen", "-o", tmp_path / "k.pem")
    assert r.exit_code == 1 and "--no-password" in r.output
    assert not list(tmp_path.iterdir())


def test_keygen_without_a_terminal_does_not_hang(tmp_path):
    r = subprocess.run([sys.executable, "-c", "from framemark.cli import cli; cli()",
                        "keygen", "-o", str(tmp_path / "k.pem")],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                       start_new_session=True)
    assert r.returncode == 1 and "--no-password" in r.stderr


def test_keygen_no_password(tmp_path):
    path = tmp_path / "k.pem"
    assert run("keygen", "--no-password", "-o", path).exit_code == 0
    CreatorKey.load(path)


@pytest.mark.parametrize("existing", ["k.pem", "k.pub.pem"])
def test_keygen_never_replaces_a_file(tmp_path, existing):
    (tmp_path / existing).write_text("keep me")
    r = run("keygen", "--no-password", "-o", tmp_path / "k.pem")
    assert r.exit_code == 1 and "already exists" in r.output
    assert [(p.name, p.read_text()) for p in tmp_path.iterdir()] == [(existing, "keep me")]


# --- opening a key ---------------------------------------------------------

@pytest.fixture
def opened(tmp_path):
    """Run load_key as a command, so prompts and errors go through click."""
    @click.command()
    @click.argument("path")
    @click.option("--password", is_flag=True)
    def cmd(path, password):
        click.echo(b64(load_key(path, password)))

    return lambda *args, input=None: CliRunner().invoke(cmd, [str(a) for a in args], input=input)


@pytest.mark.parametrize("flag", [[], ["--password"]])
def test_a_protected_key_is_asked_for_with_or_without_the_flag(tmp_path, opened, flag):
    key = CreatorKey.generate()
    key.save(tmp_path / "k.pem", password=PW.encode())
    r = opened(tmp_path / "k.pem", *flag, input=PW + "\n")
    assert r.exit_code == 0 and b64(key) in r.output
    r = opened(tmp_path / "k.pem", *flag, input="wrong\n")
    assert r.exit_code == 1 and "doesn't open" in r.output
    r = opened(tmp_path / "k.pem", *flag)
    assert r.exit_code == 1 and "no terminal" in r.output


def test_an_unprotected_key_opens_without_asking(tmp_path, opened):
    key = CreatorKey.generate()
    key.save(tmp_path / "k.pem")
    assert opened(tmp_path / "k.pem").output.strip() == b64(key)
    r = opened(tmp_path / "k.pem", "--password")
    assert r.exit_code == 0 and b64(key) in r.output and "has no passphrase" in r.output


def test_unreadable_key_files_are_explained(tmp_path, opened):
    (tmp_path / "k.pem").write_text("not a key")
    assert "isn't a private key" in opened(tmp_path / "k.pem").output
    assert "Can't read the key file" in opened(tmp_path / "missing.pem").output


def test_unused_path(tmp_path):
    p = tmp_path / "k.old.pem"
    assert unused_path(p) == p
    p.touch()
    assert unused_path(p).name == "k.old-2.pem"
    (tmp_path / "k.old-2.pem").touch()
    assert unused_path(p).name == "k.old-3.pem"


# --- register and rotate (the registry is faked) ---------------------------

@pytest.fixture
def registry(monkeypatch):
    posted = []
    monkeypatch.setenv("FRAMEMARK_REGISTRY_URL", "https://registry.invalid")  # never contacted

    def post(registry, path, payload):
        posted.append(payload)
        return {"index": len(posted), "checkpoint": {"tree_size": len(posted)}}

    monkeypatch.setattr(cli_registry, "_post", post)
    monkeypatch.setattr(cli_registry, "_client", lambda *a, **k: None)
    monkeypatch.setattr(cli_registry, "_head", lambda *a, **k: SimpleNamespace(head="00" * 32))
    return posted


def test_register_protects_the_key_it_creates(tmp_path, registry):
    path = tmp_path / "k.pem"
    r = run("register", "example.com", "--key", path, "-y")
    assert r.exit_code == 1 and "--no-password" in r.output and not registry and not path.exists()
    r = run("register", "example.com", "--key", path, "-y", input=TWICE)
    assert r.exit_code == 0, r.output
    CreatorKey.load(path, password=PW.encode())
    # An existing key: its own passphrase is asked for, once.
    r = run("register", "example.com", "--key", path, "-y", input=PW + "\n")
    assert r.exit_code == 0 and "Using key" in r.output


def test_register_uses_an_existing_unprotected_key_without_asking(tmp_path, registry):
    CreatorKey.generate().save(tmp_path / "k.pem")
    assert run("register", "example.com", "--key", tmp_path / "k.pem", "-y").exit_code == 0


def test_rotate_protects_the_new_key_and_keeps_every_old_one(tmp_path, registry):
    path = tmp_path / "k.pem"
    first = CreatorKey.generate()
    first.save(path, password=PW.encode())
    r = run("rotate", "example.com", "--key", path, input=f"{PW}\nsecond pass\nsecond pass\n")
    assert r.exit_code == 0, r.output
    second = CreatorKey.load(path, password=b"second pass")
    assert b64(second) != b64(first)
    r = run("rotate", "example.com", "--key", path, "--no-password", input="second pass\n")
    assert r.exit_code == 0 and "k.old-2.pem" in r.output
    CreatorKey.load(path)
    assert b64(CreatorKey.load(tmp_path / "k.old.pem", password=PW.encode())) == b64(first)
    assert b64(CreatorKey.load(tmp_path / "k.old-2.pem", password=b"second pass")) == b64(second)
    assert not list(tmp_path.glob("*pending*"))


def test_rotate_without_a_terminal_changes_nothing(tmp_path, registry):
    path = tmp_path / "k.pem"
    CreatorKey.generate().save(path)
    before = path.read_bytes()
    r = run("rotate", "example.com", "--key", path)
    assert r.exit_code == 1 and "--no-password" in r.output and not registry
    assert [p.read_bytes() for p in tmp_path.iterdir()] == [before]


def test_rotate_refuses_to_write_over_a_key(tmp_path, registry):
    CreatorKey.generate().save(tmp_path / "k.pem")
    (tmp_path / "new.pem").write_text("keep me")
    r = run("rotate", "example.com", "--key", tmp_path / "k.pem", "--new-key", tmp_path / "new.pem", "--no-password")
    assert r.exit_code == 1 and "already exists" in r.output and not registry
    assert (tmp_path / "new.pem").read_text() == "keep me"


def test_a_failed_rotation_keeps_every_new_key(tmp_path, registry, monkeypatch):
    path = tmp_path / "k.pem"
    CreatorKey.generate().save(path)
    before = path.read_bytes()

    def fail(*a):
        raise click.ClickException("Could not reach registry")

    monkeypatch.setattr(cli_registry, "_post", fail)
    for name in ("k.pending.pem", "k.pending-2.pem"):
        r = run("rotate", "example.com", "--key", path, "--no-password")
        assert r.exit_code == 1 and "Could not reach registry" in r.output and name in r.output
        CreatorKey.load(tmp_path / name)
    assert path.read_bytes() == before
    assert b64(CreatorKey.load(tmp_path / "k.pending.pem")) != b64(CreatorKey.load(tmp_path / "k.pending-2.pem"))
