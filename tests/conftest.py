import pytest


def pytest_configure(config):
    """Switch the CLI's production-registry default off for the whole session, outside
    monkeypatch, so a test's ``monkeypatch.undo()`` can't turn it back on and reach production.
    Tests of the default set it with monkeypatch."""
    from framemark import cli_registry, defaults
    defaults.PRODUCTION_REGISTRY = None
    defaults.PRODUCTION_LOG_KEY = None
    defaults.PRODUCTION_ALIASES = ()
    defaults.PRODUCTION_MIRROR = None

    # Second line of defense: the CLI's HTTP helpers refuse the production URLs outright.
    production = (defaults.SHIPPED_REGISTRY, *defaults.SHIPPED_ALIASES, defaults.SHIPPED_MIRROR)

    def guard(fn):
        def wrapped(url, *args, **kwargs):
            if str(url).startswith(production):
                raise AssertionError(f"a test tried to reach the production registry: {url}")
            return fn(url, *args, **kwargs)
        return wrapped
    cli_registry._http_get = guard(cli_registry._http_get)
    cli_registry._http_post = guard(cli_registry._http_post)


@pytest.fixture(autouse=True)
def _no_registry_from_the_environment(monkeypatch):
    """`framemark sign` anchors whenever FRAMEMARK_REGISTRY_URL is set, so a developer's shell
    setting would otherwise send test seals to a real registry. Tests that want a registry set it."""
    monkeypatch.delenv("FRAMEMARK_REGISTRY_URL", raising=False)
    monkeypatch.delenv("FRAMEMARK_FALLBACK_MIRROR", raising=False)
    monkeypatch.delenv("FRAMEMARK_LOG_PUBLIC_KEY", raising=False)
    # The CLI defaults to the production registry (framemark.defaults). No test may reach it:
    # switch the default off.
    from framemark import defaults
    monkeypatch.setattr(defaults, "PRODUCTION_REGISTRY", None)
    monkeypatch.setattr(defaults, "PRODUCTION_LOG_KEY", None)
    monkeypatch.setattr(defaults, "PRODUCTION_ALIASES", ())
