"""The extension's shell: permissions, CSP, generated files, the service worker's wiring, and
no network access beyond the registry and a URL the user pastes (docs/extension.md).

The verdict logic itself is tested in test_extension_check.py (end to end in node), and the
per-frame core in test_extension_parity.py. What only a real browser can show (frames read
from a page, the popup) is listed as manual steps in docs/extension.md.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from framemark import defaults

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
NODE = shutil.which("node")
MANIFEST = json.loads((EXT / "manifest.json").read_text())


def _sources():
    for p in sorted(EXT.rglob("*")):
        if p.suffix in (".js", ".mjs", ".html") and "tests" not in p.relative_to(EXT).parts \
                and p.name != "watch.js":
            yield p


def test_permissions_are_the_minimum():
    assert MANIFEST["manifest_version"] == 3
    # No activeTab or tabCapture: the popup doesn't read pages itself (the badge script does, on
    # sites the user switched on), and there's no screen capture.
    assert sorted(MANIFEST["permissions"]) == ["offscreen", "scripting", "storage"]
    assert MANIFEST["host_permissions"] == [defaults.SHIPPED_REGISTRY + "/*"]
    assert MANIFEST["optional_host_permissions"] == ["https://*/*"]       # asked for at run time only
    text = json.dumps(MANIFEST)
    assert "<all_urls>" not in text and "content_scripts" not in MANIFEST
    assert "web_accessible_resources" not in MANIFEST           # nothing a page can probe for
    # Ed25519 in WebCrypto arrived in Chrome 137.
    assert int(MANIFEST["minimum_chrome_version"]) >= 137


def test_csp_allows_wasm_and_nothing_looser():
    csp = MANIFEST["content_security_policy"]["extension_pages"]
    script = next(d for d in csp.split(";") if d.strip().startswith("script-src")).split()
    assert script[1:] == ["'self'", "'wasm-unsafe-eval'"]
    assert "'unsafe-eval'" not in csp and "'unsafe-inline'" not in csp


def test_files_the_manifest_names_exist():
    for rel in [MANIFEST["action"]["default_popup"], MANIFEST["background"]["service_worker"],
                "offscreen.html", "offscreen.js", "popup.js", "popup.css"]:
        assert (EXT / rel).is_file(), rel
    assert (EXT / "watch.js").is_file()                         # registered per site, not in the manifest


def test_content_script_bundle_is_current():
    spec = importlib.util.spec_from_file_location("bundle", EXT / "tools" / "bundle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert set(mod.BUNDLES) == {"watch.js"}
    for out in mod.BUNDLES:
        assert (EXT / out).read_text() == mod.render(out), "run python extension/tools/bundle.py"


def test_no_telemetry_and_no_other_hosts():
    """Only the registry (its old alias, and its static mirror, read only while the registry is
    down: #26) is named; the only other fetches are the extension's own files and the URL the
    user pasted."""
    allowed = {defaults.SHIPPED_REGISTRY, *defaults.SHIPPED_ALIASES, defaults.SHIPPED_MIRROR}
    for path in _sources():
        text = path.read_text()
        if path.name == "popup.html":
            # The popup's footer links to the project's site: an <a href> the user clicks, never
            # fetched. Only as a link, and only there.
            text = text.replace('<a href="https://www.framemark.io"', "<a")
        for host in re.findall(r"https://[a-z0-9.-]+\.[a-z]{2,}", text):
            assert host in allowed, (path, host)
        for word in ("sendBeacon", "XMLHttpRequest", "WebSocket", "analytics", "telemetry"):
            assert word not in text or path.name == "background.js" and word == "telemetry", (path, word)


def test_pages_never_render_data_as_html():
    for path in _sources():
        assert "innerHTML" not in path.read_text() and "insertAdjacentHTML" not in path.read_text(), path


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_verifier_loads_from_a_pending_fetch():
    """background.js and offscreen.js pass fetch(...) itself, a promise of a Response. Until
    0.2.3 loadVerifier sent that promise to WebAssembly.instantiate, which threw, so every check
    the service worker ran came back grey ("Couldn't check this video")."""
    script = (
        f"import {{ loadVerifier }} from {json.dumps((EXT / 'lib' / 'verifier.mjs').as_uri())};"
        # An empty module (magic + version): what's tested is how the bytes arrive, not the core.
        "const bytes = new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0]);"
        "const resp = () => new Response(bytes, { headers: { 'content-type': 'application/wasm' } });"
        "for (const src of [Promise.resolve(resp()), resp(), bytes]) await loadVerifier(src);"
        "console.log('ok');"
    )
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


@functools.cache
def _smoke() -> dict:
    out = subprocess.run([NODE, str(EXT / "tests" / "background_smoke.mjs")], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_service_worker_loads_and_answers():
    got = _smoke()
    assert got["listeners"] == 1
    assert got["status"] == {"size": 0, "age": None}            # nothing synced yet (JSON null = infinite)
    assert got["foreign"] == "ignored"                         # messages from other extensions
    assert got["removedCheckTab"] == "ignored" and got["removedScreen"] == "ignored"


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_pages_can_only_ask_for_their_own_frames_to_be_checked():
    """The badge script runs in pages the user opted into. A compromised renderer can send the
    service worker anything the content script can, so a page's messages get the WASM and a
    check of frames it read, and nothing else: not another tab, not the site settings."""
    got = _smoke()
    assert got["pageHostSet"] == "ignored" and got["pageEveryOn"] == "ignored"
    assert got["noFrameTab"] == "ignored"                       # a web URL but no tab: not ours
    assert got["pageWasm"] == "string"
    assert got["pageFrames"]["title"] == "Nothing to check"
    assert got["pageTooMany"]["level"] == "grey"                 # refused, not checked


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_badge_script_runs_only_where_the_user_switched_it_on():
    got = _smoke()
    assert got["hostUngranted"] == {"ok": False, "error": "permission not granted"}
    assert got["hostBad"] == {"ok": False, "error": "not a host"}
    assert got["callsBefore"] == 0                               # nothing registered or removed yet
    # One site: registered once its origin is granted, idempotent, gone when the permission is
    # revoked, and switching it off removes script and permission.
    assert got["hostOn"] == {"ok": True, "on": True}
    assert got["hostState"] == {"every": False, "enabled": True}
    assert got["registered"] == [{"id": "watch-h-www.youtube.com", "js": ["watch.js"], "allFrames": False,
                                  "matches": ["https://www.youtube.com/*"]}]
    assert got["hostOnAgain"] == {"ok": True, "on": True} and got["hostScripts"] == 1
    assert got["afterRevoke"] == []
    assert got["hostOff"] == {"ok": True, "on": False}
    assert got["afterHostOff"] == {"registered": [], "granted": []}
    # Every site (design-20 D6): only with the all-sites permission; a site switched off goes
    # to excludeMatches; switching every site off removes script and permission.
    assert got["everyUngranted"]["ok"] is False
    assert got["everyOn"] == {"ok": True}
    assert got["everyReg"] == [{"matches": ["https://*/*"], "exclude": None}]
    assert got["off"] == {"ok": True, "on": False}
    assert got["stateOff"] == {"every": True, "enabled": False}
    assert got["stateOther"] == {"every": True, "enabled": True}
    assert got["everyRegAfterOff"] == [["https://www.example.com/*"]]
    assert got["on"] == {"ok": True, "on": True} and got["everyRegAfterOn"] == [None]
    assert got["everyOff"] == {"ok": True}
    assert "watch-all" not in got["afterEveryOff"]["registered"] and "https://*/*" not in got["afterEveryOff"]["granted"]
    # Chrome closes the popup for its permission prompt: the service worker finishes the request
    # the popup recorded once the permission arrives, and only that request.
    assert got["wantEvery"] == {"ok": True} and got["wantFromPage"] == "ignored"
    assert got["afterGrantEvery"] == 1                                  # on, without reopening the popup
    assert got["injectedAfterGrant"] == [[42, ["watch.js"]]]             # and checking that tab: no reload
    assert got["startTab"] == {"ok": True} and got["startRefused"] == {"ok": False}
    assert got["startFromPage"] == "ignored"
    assert got["afterUnaskedGrant"] == []                               # a link's site: nothing turned on
    assert got["wantHost"] == {"ok": True} and got["wantBad"]["ok"] is False
    assert got["afterOtherGrant"] == []
    assert got["afterGrantHost"] == ["watch-h-www.example.com"]
    assert got["raceReply"] == {"ok": True, "on": True} and got["raceScripts"] == 1   # popup and worker together
    # Continuous checking (design-20): no session -> restart; a popup can't send stretches; too
    # many frames refused; the prewarm answers; the latest verdict is for extension pages only.
    assert got["moreNoSession"] == {"restart": True}
    assert got["moreFromPopup"] == "ignored"
    assert got["moreTooMany"] == "Couldn't check this video"
    assert got["warm"] == {"ok": True}
    assert got["tabVerdict"] is None and got["tabVerdictFromPage"] == "ignored"
    # The popup's "This video isn't signed" / "Checking this video…": from the page's own reports.
    assert got["stateUnsigned"] == {"ok": True}
    none = {"verdict": None, "details": None, "seen": None, "video": None, "clicked": False, "several": False}
    assert got["statusUnsigned"] == {**none, "seen": "unsigned"}
    assert got["statusChecking"] == {**none, "seen": "checking"}      # checking outranks unsigned
    assert got["stateBad"] == {"ok": False}
    assert got["stateFromPopup"] == "ignored" and got["statusFromPage"] == "ignored"
    assert got["statusAfterClear"] == none
    # The toolbar mark (lib/toolbar.mjs): a page clears only its own tab's mark; an extension page
    # has no tab to clear; navigation clears the tab's mark; other tab updates leave it.
    default = "Check this video's framemark signature"
    assert got["clearMarkCalls"] == [["text", 3, ""], ["title", 3, default]]
    assert got["popupClearMark"] == "ignored"
    assert got["tabListeners"] == 1
    assert got["navigateCalls"] == [["text", 5, ""], ["title", 5, default]]
    # An unreadable page check ("Nothing to check") is grey: it clears the mark, never sets one.
    assert got["pageFrames"]["level"] not in ("green", "amber", "red")


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_badge_click_opens_the_popup_on_that_video():
    """chrome.action.openPopup from the service worker, for the clicked badge's own video. The page
    learns only whether the popup opened."""
    got = _smoke()
    refused = {"reply": {"ok": False}, "calls": []}
    for k in ("showUnknown", "showBad", "showOtherTab", "showBackground", "showFrame"):
        assert got[k] == refused, k
    assert got["showFromPopup"] == "ignored" and got["showForeign"] == "ignored"
    assert got["show"] == {"reply": {"ok": True}, "calls": [["open", {"windowId": 21}]]}
    assert got["showStatus"]["video"] == "0123abcd-1111" and got["showStatus"]["clicked"] is True
    # Chrome refuses for a window that isn't active yet: focus the one that was clicked, once.
    assert got["showInactive"] == {"reply": {"ok": True}, "calls": [
        ["open", {"windowId": 21}], ["focus", 21, {"focused": True}], ["open", {"windowId": 21}]]}
    assert got["showFails"]["reply"] == {"ok": False}


def test_the_popup_has_a_place_for_the_details():
    """The rows and the technical level are framemark's own popup, filled with textContent."""
    html, js = (EXT / "popup.html").read_text(), (EXT / "popup.js").read_text()
    assert 'id="rows"' in html and "<summary>Technical details</summary>" in html
    # The badge's panel gets its short rows from the service worker; the technical level stays here.
    assert "technical" not in (EXT / "watch-entry.js").read_text() + (EXT / "lib" / "badge.mjs").read_text()
    assert "textContent" in js and "innerHTML" not in js
