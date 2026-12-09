"""Reason code -> label/colour mapping shared by the player, viewer and monitor.

Pure functions only: no tkinter window is opened, so these run headless in CI.
"""
from __future__ import annotations

import pytest

from framemark.identity import DomainVerifyResult, DomainVerifyStatus, describe_identity
from framemark.monitor import _ID_BAR_COLOURS, identity_bar
from framemark.player import _identity_text
from framemark.sdk import UNTRUSTED_STATUSES

CID = "example.com"
GREEN = _ID_BAR_COLOURS["verified"]
RED = _ID_BAR_COLOURS["untrusted"]


def _reg(status, message):
    return DomainVerifyResult(status, CID, message=message, source="registry")


def test_registry_verified_shows_verified_name():
    r = _reg(DomainVerifyStatus.VERIFIED, "Example Corp (registry)")
    d = describe_identity(r)
    assert d.level == "verified" and d.name == "Example Corp (registry)"
    bg, fg, text, detail = identity_bar(r, False)
    assert (bg, fg) == GREEN
    assert "Example Corp (registry)" in text and "✓" in text and detail == ""
    assert _identity_text(r, False) == "Example Corp (registry)"


@pytest.mark.parametrize("status,entry", UNTRUSTED_STATUSES.items())
def test_every_untrusted_reason_is_red_with_human_message(status, entry):
    reason, verdict, template = entry
    r = _reg(DomainVerifyStatus.UNTRUSTED, reason)
    d = describe_identity(r)
    assert d.level == ("unverified" if verdict == "unverified" else "untrusted")
    assert d.detail == template.format(cid=CID)
    bg, fg, text, detail = identity_bar(r, False)
    assert (bg, fg) == RED and (bg, fg) != GREEN
    assert "✗" in text and f"UNTRUSTED: {reason}" in text
    assert detail.strip() == template.format(cid=CID)
    assert _identity_text(r, False) == f"UNTRUSTED: {reason}"


@pytest.mark.parametrize("reason", ["identity_stale", "log_stale"])
def test_stale_reasons_are_never_green(reason):
    r = _reg(DomainVerifyStatus.UNTRUSTED, reason)
    assert describe_identity(r).level == "unverified"
    bg, fg, *_ = identity_bar(r, False)
    assert (bg, fg) != GREEN


def test_unknown_registry_reason_is_untrusted():
    r = _reg(DomainVerifyStatus.UNTRUSTED, "not_registered")
    d = describe_identity(r)
    assert d.level == "untrusted" and "not registered" in d.detail
    assert identity_bar(r, False)[:2] == RED


def test_domain_check_behaviour_unchanged():
    ok = DomainVerifyResult(DomainVerifyStatus.VERIFIED, CID)
    assert identity_bar(ok, False) == (*GREEN, f"  ✓  {CID}  —  publisher verified", "")
    mm = DomainVerifyResult(DomainVerifyStatus.MISMATCH, CID)
    assert identity_bar(mm, False) == (*RED, f"  ✗  {CID}  —  KEY MISMATCH  (possible impersonation)", "")
    nf = DomainVerifyResult(DomainVerifyStatus.NOT_FOUND, CID)
    assert identity_bar(nf, False)[2] == f"  ✗  {CID}  —  publisher key not published"
    nd = DomainVerifyResult(DomainVerifyStatus.NOT_A_DOMAIN, "alice")
    assert identity_bar(nd, False)[2] == "  ✗  alice  —  publisher not verified"
    err = DomainVerifyResult(DomainVerifyStatus.ERROR, CID)
    assert identity_bar(err, False)[2] == f"  ✗  {CID}  —  identity check failed"
    look = DomainVerifyResult(DomainVerifyStatus.VERIFIED, "examp1e.com")
    bg, fg, text, _ = identity_bar(look, False)
    assert (bg, fg) == _ID_BAR_COLOURS["suspicious"] and text.startswith("  ⚠  examp1e.com  —  verified but")


def test_checking_and_idle_states():
    assert identity_bar(None, False) is None
    bg, fg, text, detail = identity_bar(None, True, CID)
    assert (bg, fg) == _ID_BAR_COLOURS["checking"] and CID in text and detail == ""


def test_monitor_cli_accepts_registry_options(monkeypatch):
    """--registry builds a registry_check identity check and injects it into Monitor."""
    import sys

    import framemark.identity as ident
    import framemark.monitor as mon

    seen = {}

    class FakeRoot:
        def after(self, *a): pass
        def mainloop(self): pass

    class FakeMonitor:
        def __init__(self, root, identity_check=None):
            seen["check"] = identity_check

    monkeypatch.setattr(ident, "make_registry_resolver", lambda url, key: ("resolver", url, key))
    monkeypatch.setattr(mon.tk, "Tk", FakeRoot)
    monkeypatch.setattr(mon, "Monitor", FakeMonitor)
    monkeypatch.setattr(sys, "argv", ["framemark-debugger", "--registry", "http://reg", "--log-key", "AAAA"])
    mon.main()
    check = seen["check"]
    calls = []
    monkeypatch.setattr(ident, "registry_check", lambda *a: calls.append(a) or "result")
    assert check.takes_seal and check("cid", "key", seal="seal") == "result"
    assert calls == [(("resolver", "http://reg", "AAAA"), "cid", "key", "seal")]

    monkeypatch.setattr(sys, "argv", ["framemark-debugger"])
    mon.main()
    assert seen["check"] is None


def test_registry_unavailable_is_not_reported_as_not_registered():
    from framemark.identity import REGISTRY_UNAVAILABLE, registry_display

    r = _reg(DomainVerifyStatus.ERROR, REGISTRY_UNAVAILABLE)
    d = describe_identity(r)
    assert d.level == "unverified" and d.short == REGISTRY_UNAVAILABLE
    assert "not registered" not in d.detail
    assert identity_bar(r, False)[:2] != GREEN
    assert _identity_text(r, False) == REGISTRY_UNAVAILABLE
    assert registry_display(r) == (REGISTRY_UNAVAILABLE, None)  # frame verdict not downgraded
