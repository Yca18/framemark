"""Reads fall back to the registry's static mirror when the registry doesn't answer (roadmap #26, D6).

The end-to-end check (a real registry down, a video still verifying from its mirror) is in the
platform repo, which has the registry server."""

import pytest

from framemark import defaults
from framemark.mirror import FallbackGet, with_fallback

REG = "https://registry.example"
MIRROR = "https://mirror.example"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Mirror:
    """A mirror transport stub: answers mirror URLs from a dict, records what it was asked."""
    base_url = MIRROR

    def __init__(self, answers=None, down=False):
        self.answers, self.down, self.asked = answers or {}, down, []

    def __call__(self, url):
        self.asked.append(url)
        if self.down:
            raise OSError("mirror down")
        return self.answers.get(url, (404, b'{"detail": "not served by a mirror"}'))


def _registry(answer):
    asked = []

    def get(url):
        asked.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer
    get.asked = asked
    return get


def test_a_working_registry_never_touches_the_mirror():
    mirror = Mirror()
    get = FallbackGet(_registry((200, b"reg")), REG, mirror)
    assert get(REG + "/v1/registry/checkpoint") == (200, b"reg")
    assert mirror.asked == [] and not get.used_mirror


def test_registry_answers_below_500_are_final_even_404():
    """A 404 from the registry is its answer ("not registered"): the mirror isn't asked."""
    mirror = Mirror({MIRROR + "/v1/registry/creators/x.example": (200, b"mirror")})
    get = FallbackGet(_registry((404, b"no")), REG, mirror)
    assert get(REG + "/v1/registry/creators/x.example") == (404, b"no")
    assert mirror.asked == []


@pytest.mark.parametrize("failure", [OSError("connection refused"), TimeoutError("timed out"), (503, b"down"),
                                     (502, b"bad gateway")])
def test_a_failing_registry_is_answered_from_the_mirror(failure):
    path = "/v1/registry/creators/x.example?tree_size=7"
    mirror = Mirror({MIRROR + path: (200, b"mirror")})
    get = FallbackGet(_registry(failure), REG, mirror)
    assert get(REG + path) == (200, b"mirror")
    assert get.used_mirror and mirror.asked == [MIRROR + path]


def test_the_mirror_never_gives_a_negative_answer():
    """A mirror's 404 might only mean it lags: the caller gets the registry's failure instead,
    so an outage shows as "unavailable", never as "not registered" or "no manifest"."""
    get = FallbackGet(_registry(OSError("refused")), REG, Mirror())
    with pytest.raises(OSError, match="refused"):
        get(REG + "/v1/manifests/abcd")
    get = FallbackGet(_registry((503, b"down")), REG, Mirror())
    assert get(REG + "/v1/manifests/abcd") == (503, b"down")
    assert not get.used_mirror


def test_both_down_gives_the_registry_failure():
    get = FallbackGet(_registry((502, b"bad gateway")), REG, Mirror(down=True))
    assert get(REG + "/v1/registry/checkpoint") == (502, b"bad gateway")


def test_after_a_failure_the_registry_is_skipped_for_a_while():
    """One timeout per outage, not one per read; tried again after retry_after."""
    clock = Clock()
    reg = _registry(OSError("timed out"))
    mirror = Mirror({MIRROR + "/a": (200, b"A"), MIRROR + "/b": (200, b"B")})
    get = FallbackGet(reg, REG, mirror, retry_after=60, clock=clock)
    assert get(REG + "/a") == (200, b"A") and len(reg.asked) == 1
    clock.t += 30
    assert get(REG + "/b") == (200, b"B") and len(reg.asked) == 1      # skipped
    with pytest.raises(OSError, match="failed in the last 60 s"):
        get(REG + "/c")                                                 # not on the mirror either
    clock.t += 31
    get(REG + "/a")
    assert len(reg.asked) == 2                                          # tried again


def test_other_hosts_are_never_sent_to_the_mirror():
    mirror = Mirror({MIRROR + "/x": (200, b"mirror")})
    get = FallbackGet(_registry(OSError("refused")), REG, mirror)
    with pytest.raises(OSError):
        get("https://registry.example.evil/x")
    assert mirror.asked == []


def test_the_production_registry_gets_the_production_mirror(monkeypatch):
    monkeypatch.setattr(defaults, "PRODUCTION_REGISTRY", defaults.SHIPPED_REGISTRY)
    monkeypatch.setattr(defaults, "PRODUCTION_ALIASES", defaults.SHIPPED_ALIASES)
    monkeypatch.setattr(defaults, "PRODUCTION_MIRROR", defaults.SHIPPED_MIRROR)
    assert defaults.fallback_mirror("https://registry.framemark.io/") == "https://mirror.framemark.io"
    assert defaults.fallback_mirror(defaults.SHIPPED_ALIASES[0]) == "https://mirror.framemark.io"
    assert defaults.fallback_mirror("https://registry.example") is None      # someone else's registry
    assert defaults.fallback_mirror(None) is None
    wrapped = with_fallback("https://registry.framemark.io", lambda u: (200, b""))
    assert isinstance(wrapped, FallbackGet) and wrapped.mirror_url == "https://mirror.framemark.io"
    plain = lambda u: (200, b"")                                                # noqa: E731
    assert with_fallback("https://registry.example", plain) is plain


def test_the_fallback_can_be_set_or_turned_off(monkeypatch):
    monkeypatch.setattr(defaults, "PRODUCTION_REGISTRY", defaults.SHIPPED_REGISTRY)
    monkeypatch.setattr(defaults, "PRODUCTION_MIRROR", defaults.SHIPPED_MIRROR)
    monkeypatch.setenv("FRAMEMARK_FALLBACK_MIRROR", "off")
    assert defaults.fallback_mirror(defaults.SHIPPED_REGISTRY) is None
    monkeypatch.setenv("FRAMEMARK_FALLBACK_MIRROR", "https://my-mirror.example/")
    assert defaults.fallback_mirror("https://registry.example") == "https://my-mirror.example"


def test_tests_never_get_the_production_mirror():
    assert defaults.PRODUCTION_MIRROR is None
    assert defaults.fallback_mirror(defaults.SHIPPED_REGISTRY) is None
