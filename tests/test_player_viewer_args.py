"""framemark-player and framemark-viewer take arguments the way `framemark verify` does.

They used to require ``--video FILE`` and ignore FRAMEMARK_REGISTRY_URL / FRAMEMARK_LOG_PUBLIC_KEY,
so a user who had set those for `framemark verify` got a usage error, then an amber "signer not
checked" instead of the registry's verdict."""

from __future__ import annotations

from pathlib import Path

import pytest

from framemark import player, viewer

TOOLS = [player, viewer]
URL, LOG_KEY = "https://registry.example", "9L77LEIikScE2KUWh2wIoRrUuTyP4eIGy2kKEgrrRG4="


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("FRAMEMARK_REGISTRY_URL", "FRAMEMARK_LOG_PUBLIC_KEY", "FRAMEMARK_MANIFEST_MIRROR"):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize("tool", TOOLS)
def test_video_as_a_plain_argument(tool):
    assert tool.parse_args(["clip.mp4"]).video == Path("clip.mp4")


@pytest.mark.parametrize("tool", TOOLS)
def test_video_flag_still_works(tool):
    assert tool.parse_args(["--video", "clip.mp4"]).video == Path("clip.mp4")


@pytest.mark.parametrize("tool", TOOLS)
def test_two_different_videos_is_an_error(tool):
    with pytest.raises(SystemExit):
        tool.parse_args(["a.mp4", "--video", "b.mp4"])


def test_player_needs_a_video():
    with pytest.raises(SystemExit):
        player.parse_args([])


@pytest.mark.parametrize("tool", TOOLS)
def test_registry_and_log_key_come_from_the_environment(tool, monkeypatch):
    monkeypatch.setenv("FRAMEMARK_REGISTRY_URL", URL)
    monkeypatch.setenv("FRAMEMARK_LOG_PUBLIC_KEY", LOG_KEY)
    args = tool.parse_args(["clip.mp4"])
    assert (args.registry, args.log_key) == (URL, LOG_KEY)


@pytest.mark.parametrize("tool", TOOLS)
def test_flags_override_the_environment(tool, monkeypatch):
    monkeypatch.setenv("FRAMEMARK_REGISTRY_URL", URL)
    args = tool.parse_args(["clip.mp4", "--registry", "https://other.example"])
    assert args.registry == "https://other.example"


@pytest.mark.parametrize("tool", TOOLS)
def test_no_registry_without_flag_or_environment(tool):
    args = tool.parse_args(["clip.mp4"])
    assert args.registry is None and args.log_key is None


# The built-in default registry (framemark.defaults), like `framemark verify` (tests/test_default_registry.py).

@pytest.fixture
def production(monkeypatch):
    from framemark import defaults
    monkeypatch.setattr(defaults, "PRODUCTION_REGISTRY", "https://registry.example")
    monkeypatch.setattr(defaults, "PRODUCTION_LOG_KEY", LOG_KEY)
    monkeypatch.setattr(defaults, "PRODUCTION_ALIASES", ("https://old-registry.example",))


@pytest.mark.parametrize("tool", TOOLS)
def test_default_registry_with_its_pinned_log_key(tool, production):
    args = tool.parse_args(["clip.mp4"])
    assert (args.registry, args.log_key) == ("https://registry.example", LOG_KEY)


@pytest.mark.parametrize("tool", TOOLS)
def test_off_means_no_registry(tool, production, monkeypatch):
    monkeypatch.setenv("FRAMEMARK_REGISTRY_URL", "off")
    args = tool.parse_args(["clip.mp4"])
    assert args.registry is None and args.log_key is None


@pytest.mark.parametrize("tool", TOOLS)
def test_pinned_key_follows_the_registry_given(tool, production):
    """The production key is pinned for production and its old address; never for another URL."""
    assert tool.parse_args(["clip.mp4", "--registry", "https://old-registry.example"]).log_key == LOG_KEY
    assert tool.parse_args(["clip.mp4", "--registry", "https://other.example"]).log_key is None
