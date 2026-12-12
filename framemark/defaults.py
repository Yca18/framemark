"""The trust registry the CLI uses when none is given, and its pinned log key.

``framemark sign`` / ``verify`` and the registry commands use the production registry by
default, so a creator doesn't need any setup. FRAMEMARK_REGISTRY_URL (or ``--registry``) still
wins, and FRAMEMARK_REGISTRY_URL=off turns the default off. The production log key is pinned
here, so a server answering at the production URL with another key is refused (a client that
fetched the key from the server it is checking would trust any impostor).

The log key must never change (docs/deploy-railway.md). If the production URL ever moves, make
the new one SHIPPED_REGISTRY and keep the old one in SHIPPED_ALIASES (same key).
"""

from __future__ import annotations

import os

SHIPPED_REGISTRY = "https://registry.framemark.io"
SHIPPED_LOG_KEY = "9L77LEIikScE2KUWh2wIoRrUuTyP4eIGy2kKEgrrRG4="
# Earlier addresses of the same registry (same log, same key). Bundles, manifests and C2PA
# records signed before a move name them, so the key stays pinned for them too.
SHIPPED_ALIASES: tuple[str, ...] = ("https://framemark-production.up.railway.app",)

# The production registry's static mirror (roadmap #26, D6): `framemark mirror sync` published
# hourly to GitHub Pages. Reads fall back to it when the registry doesn't answer; everything
# read there is verified exactly like the registry's answers, so it needs no trust.
SHIPPED_MIRROR = "https://mirror.framemark.io"

# What the CLI actually uses. Tests set these to None (tests/conftest.py) so no test reaches
# production, or point them at the in-process test registry.
PRODUCTION_REGISTRY: str | None = SHIPPED_REGISTRY
PRODUCTION_LOG_KEY: str | None = SHIPPED_LOG_KEY
PRODUCTION_ALIASES: tuple[str, ...] = SHIPPED_ALIASES
PRODUCTION_MIRROR: str | None = SHIPPED_MIRROR

_OFF = {"off", "none", ""}


def default_registry() -> str | None:
    """FRAMEMARK_REGISTRY_URL if set (None if it is "off"/"none"/empty), else production."""
    env = os.environ.get("FRAMEMARK_REGISTRY_URL")
    if env is not None:
        return None if env.strip().lower() in _OFF else env.strip()
    return PRODUCTION_REGISTRY


def registry_is_implicit() -> bool:
    """True when the registry comes from the built-in default, not from the user's setting."""
    return os.environ.get("FRAMEMARK_REGISTRY_URL") is None and PRODUCTION_REGISTRY is not None


def fallback_mirror(registry: str | None) -> str | None:
    """The static mirror to read from when ``registry`` doesn't answer (roadmap #26, D6).

    FRAMEMARK_FALLBACK_MIRROR: a mirror URL or directory (used for whichever registry is set),
    or "off" for none. Unset: the production mirror, for the production registry only."""
    env = os.environ.get("FRAMEMARK_FALLBACK_MIRROR")
    if env is not None:
        return None if env.strip().lower() in _OFF else env.strip().rstrip("/")
    if not registry or not PRODUCTION_MIRROR:
        return None
    url = registry.rstrip("/")
    production = [u for u in (PRODUCTION_REGISTRY, *PRODUCTION_ALIASES) if u]
    return PRODUCTION_MIRROR if any(url == u.rstrip("/") for u in production) else None


def pinned_log_key(registry: str | None) -> str | None:
    """FRAMEMARK_LOG_PUBLIC_KEY if set, else the pinned production key for the production URL."""
    env = os.environ.get("FRAMEMARK_LOG_PUBLIC_KEY")
    if env:
        return env
    if not registry:
        return None
    url = registry.rstrip("/")
    if PRODUCTION_REGISTRY and url == PRODUCTION_REGISTRY.rstrip("/"):
        return PRODUCTION_LOG_KEY
    if any(url == alias.rstrip("/") for alias in PRODUCTION_ALIASES):
        return PRODUCTION_LOG_KEY
    return None
