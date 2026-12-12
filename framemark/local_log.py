"""A verifier's own verified copy of the registry log, for key checks (roadmap #26).

``RegistryClient`` asks ``/v1/registry/creators/<id>`` for every video it checks, which tells the
registry whose video is being watched.  :class:`LocalLogTransport` answers those requests (and
anchor, checkpoint, consistency and entry reads) from a copy of the whole log kept in the
user's cache instead, synced incrementally at most every ``max_age`` seconds with
:func:`framemark.mirror.sync_mirror`: the head is checked against the pinned log key, a rollback
or fork is refused, every entry is replayed.  The client then verifies every answer exactly as
it verifies the registry's, so the copy can lag but never forge.  The registry learns only that
someone synced.  Everything else (manifests, fingerprints, the frame index) goes to the
registry as before, cut to k-anonymous buckets (:mod:`framemark.buckets`) using this copy's
anchor count.

If a sync fails, the last verified copy is used, and its age shows up as the client's usual
``log_stale`` once the signed head is over a day old.  With no copy at all (first run, offline),
requests go to the registry as they always did.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Callable

from .mirror import MirrorError, MirrorTransport, sync_mirror

HttpGet = Callable[[str], "tuple[int, bytes]"]

LOG_PATHS = ("/v1/registry/log-key", "/v1/registry/checkpoint", "/v1/registry/consistency",
             "/v1/registry/entries", "/v1/registry/creators/", "/v1/registry/anchors/")


def enabled() -> bool:
    """On unless ``FRAMEMARK_LOCAL_LOG=0`` (then key checks ask the registry per creator)."""
    return os.environ.get("FRAMEMARK_LOCAL_LOG", "1") != "0"


def default_cache_dir(registry_url: str) -> Path:
    """Where the copy for ``registry_url`` lives: ``$FRAMEMARK_HOME/cache/log/<hash of the URL>``."""
    home = Path(os.environ.get("FRAMEMARK_HOME", "~/.framemark")).expanduser()
    return home / "cache" / "log" / hashlib.sha256(registry_url.rstrip("/").encode()).hexdigest()[:16]


class LocalLogTransport:
    """An ``http_get`` for ``RegistryClient`` that serves log reads from a synced local copy."""

    def __init__(self, registry_url: str, cache_dir: str | Path, log_public_key_b64: str, *,
                 http_get: HttpGet | None = None, max_age: float = 3600.0,
                 clock: Callable[[], float] = time.time) -> None:
        from .registry_client import _urllib_get

        self.registry = registry_url.rstrip("/")
        self.dir = Path(cache_dir).expanduser()
        self._key = log_public_key_b64
        if http_get is None:            # the production registry's mirror when it is down (#26)
            from .mirror import with_fallback
            http_get = with_fallback(self.registry, _urllib_get)
        self._net = http_get
        self._max_age = max_age
        self._clock = clock
        self._mirror = MirrorTransport(str(self.dir), max_age=max_age, clock=clock)
        self._checked_at: float | None = None
        self.last_sync_error: Exception | None = None

    def _synced_at(self) -> float | None:
        try:
            return float(json.loads((self.dir / "mirror.json").read_text())["synced_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def sync(self, *, force: bool = False) -> bool:
        """Bring the copy up to date if it is older than ``max_age`` (or ``force``).  True if a
        verified copy exists afterwards."""
        now = self._clock()
        synced = self._synced_at()
        recently_tried = self._checked_at is not None and now - self._checked_at < min(60.0, self._max_age)
        if force or synced is None or now - synced > self._max_age:
            if force or not recently_tried:
                self._checked_at = now
                try:
                    sync_mirror(self.registry, self.dir, self._key, http_get=self._net, clock=self._clock,
                                manifests=False)
                    self.last_sync_error = None
                    self._mirror.reload()
                except (MirrorError, OSError, ValueError, KeyError) as exc:
                    self.last_sync_error = exc
        return self._synced_at() is not None

    def anchored_seals(self) -> int | None:
        """Seals anchored in the verified copy (``framemark.buckets.anchored_seals``), or None
        with no copy."""
        from .buckets import anchored_seals

        if not self.sync():
            return None
        try:
            return anchored_seals(self._mirror.leaves)
        except (OSError, ValueError, KeyError):
            return None

    def __call__(self, url: str) -> tuple[int, bytes]:
        if not url.startswith(self.registry):
            return self._net(url)
        path = url[len(self.registry):]
        if not path.startswith(LOG_PATHS) or not self.sync():
            return self._net(url)
        try:
            status, body = self._mirror(self._mirror.base_url + path)
            if status == 404 and path.startswith(("/v1/registry/creators/", "/v1/registry/anchors/")) \
                    and self.sync(force=True):
                # Registered or anchored since the last sync?  One forced sync (it names no one).
                status, body = self._mirror(self._mirror.base_url + path)
            return status, body
        except (OSError, ValueError, KeyError):
            return self._net(url)
