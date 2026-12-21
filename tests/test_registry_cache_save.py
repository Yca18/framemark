"""The registry client's lookup cache: saving it must never fail a verify."""

import json
import threading

from framemark.keys import CreatorKey
from framemark.registry_client import RegistryClient


def _client(cache_path):
    log_key = CreatorKey.generate().public_key.to_base64()
    return RegistryClient("http://registry.invalid", log_key, cache_path=cache_path,
                          http_get=lambda url: (404, b""))


def test_concurrent_saves_to_one_cache_file_do_not_raise(tmp_path):
    # Several verifies at once (a batch script) share ~/.framemark/registry-cache.json.
    # With one fixed temp name, one save moved the file away and the next one crashed.
    path = tmp_path / "registry-cache.json"
    clients = [_client(path) for _ in range(8)]
    errors = []

    def save(c):
        try:
            for _ in range(50):
                c._save_cache()
        except Exception as exc:  # pragma: no cover - the failure being guarded against
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert "log_key" in json.loads(path.read_text())
    assert [p.name for p in tmp_path.iterdir()] == ["registry-cache.json"]  # no temp files left


def test_an_unwritable_cache_is_skipped(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("a file where the cache folder should be")
    _client(blocker / "registry-cache.json")._save_cache()   # no exception
