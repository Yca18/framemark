"""What `framemark sign` tells people to run when the registry step didn't happen. Anchoring alone
doesn't publish the manifest, so a tagged style needs both `framemark anchor` and `framemark
publish`. No network: the registry's answers are faked."""

import click.testing
import pytest

from framemark import cli_registry, defaults
from framemark.cli import cli
from framemark.keys import CreatorKey
from tests.test_cli import _make_test_video

REGISTRY = "https://registry.example"
CID = "studio.example"


@pytest.fixture
def sign(tmp_path, monkeypatch):
    """Sign a tiny video against a registry that doesn't know the creator; returns (result, posts)."""
    video, key = tmp_path / "in.mp4", tmp_path / "k.pem"
    _make_test_video(video)
    CreatorKey.generate().save(key)
    posts = []

    def post(url, payload):
        posts.append(url)
        return 422, '{"detail": "studio.example is not registered"}'
    monkeypatch.setattr(cli_registry, "_http_get", lambda *a, **k: (404, "{}"))
    monkeypatch.setattr(cli_registry, "_http_post", post)

    def run(*extra):
        result = click.testing.CliRunner().invoke(cli, [
            "sign", str(video), "--key", str(key), "--creator-id", CID, "--manifest", str(tmp_path / "m.json"),
            "--output", str(tmp_path / "out.mp4"), "--workers", "1", "--no-c2pa", *extra])
        return result, posts
    return run


@pytest.fixture
def by_default(monkeypatch):
    monkeypatch.setattr(defaults, "PRODUCTION_REGISTRY", REGISTRY)


def _commands(output):
    return [line.strip() for line in output.splitlines() if line.strip().startswith("framemark ")]


@pytest.mark.parametrize("style, publishes", [("edgestrip", True), ("dctmark", True), ("phash", False), ("qr", False)])
def test_unregistered_creator_is_told_everything_to_run_later(sign, by_default, tmp_path, style, publishes):
    result, posts = sign("--style", style)
    assert result.exit_code == 0 and posts == [], result.output
    assert f"{CID} is not registered at {REGISTRY}; signing without anchoring or publishing." in result.output
    manifest = tmp_path / "m.json"
    expected = [f"framemark anchor {manifest} --key {tmp_path / 'k.pem'}"]
    if publishes:
        expected.append(f"framemark publish {manifest}")
    assert _commands(result.output) == expected                 # the last thing it prints, no --registry
    assert result.output.rstrip().endswith(expected[-1]) and f"{REGISTRY}/claim" in result.output


@pytest.mark.parametrize("flag, left", [("--no-anchor", "publish"), ("--no-publish", "anchor")])
def test_a_step_turned_off_is_not_suggested(sign, by_default, flag, left):
    result, _ = sign(flag)
    assert result.exit_code == 0, result.output
    assert [c.split()[1] for c in _commands(result.output)] == [left]


@pytest.mark.parametrize("style, extra, steps", [
    ("edgestrip", (), ["anchor", "publish"]), ("edgestrip", ("--no-publish",), ["anchor"]),
    ("phash", (), ["anchor"]), ("qr", (), ["anchor"])])
def test_failed_anchoring_prints_every_retry_command(sign, tmp_path, style, extra, steps):
    result, posts = sign("--style", style, "--registry", REGISTRY, *extra)
    assert result.exit_code == 1 and "signed but NOT anchored" in result.output, result.output
    commands = _commands(result.output)
    assert [c.split()[1] for c in commands] == steps
    assert all(f"--registry {REGISTRY}" in c and str(tmp_path / "m.json") in c for c in commands)
    assert len(posts) == 1                                      # nothing is published once anchoring failed


@pytest.mark.parametrize("flag", ["--anchor", "--publish"])
def test_an_explicit_flag_fails_with_the_reason_instead_of_crashing(sign, by_default, flag):
    result, _ = sign(flag)
    assert isinstance(result.exception, SystemExit) and result.exit_code == 1, result.exception
    assert "signed but NOT anchored" in result.output
    assert [c.split()[1] for c in _commands(result.output)] == ["anchor", "publish"]


def test_paths_with_spaces_are_quoted(sign, by_default, tmp_path):
    result, _ = sign("--manifest", str(tmp_path / "my talk.json"))
    assert f"framemark publish '{tmp_path / 'my talk.json'}'" in _commands(result.output)
