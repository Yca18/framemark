"""What the popup says when a badge is clicked (docs/extension.md "Details"): one row per claim,
each naming who checked it, over a real signed log synced by the extension's own LogMirror.

The claims used to be one phrase, "Picture signed by X · domain verified". These tests hold each
row to what the code really knows: the identity row names framemark, the method and the date from
the log's own proof; witnesses are "Not available yet" because none cosign the log; and a check
that didn't happen says so instead of being left out.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from framemark import registry
from framemark.keys import CreatorKey
from framemark.translog import Checkpoint, MerkleTree, key_id_for, leaf_hash

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
LOG_KEY, OWNER, SECOND, WEB, TUBE, STRANGER, WITNESS = (CreatorKey.generate() for _ in range(7))
SEAL = bytes(range(32))
DAY = timedelta(days=1)


def _b64(key: CreatorKey) -> str:
    return key.public_key.to_base64()


def _kid(key: CreatorKey) -> str:
    return key_id_for(_b64(key))


class _Log:
    """A registry log with its responses, as the extension reads them."""

    def __init__(self):
        self.entries, self.heads = [], {}

    def add(self, sub: dict, at: datetime, proof: dict | None = None, seals: list[bytes] | None = None) -> int:
        if proof is not None:
            proof = {**proof, "checked_at": at.isoformat()}
        leaf = registry.make_entry(sub, proof=proof, logged_at=at.isoformat())
        cid = sub["record"]["creator_id"]
        entry = {"index": len(self.entries), "leaf_b64": base64.b64encode(leaf).decode()}
        if seals:
            entry["seal_hashes"] = [s.hex() for s in seals]
        else:
            self.heads[cid] = leaf_hash(leaf).hex()
        self.entries.append(entry)
        return entry["index"]

    def responses(self, at: datetime = NOW, cosigners: tuple = ()) -> dict:
        tree = MerkleTree()
        for e in self.entries:
            tree.append(leaf_hash(base64.b64decode(e["leaf_b64"])))
        cp = Checkpoint.create("framemark-registry", len(self.entries), tree.root(), LOG_KEY, int(at.timestamp()))
        for k in cosigners:
            cp.add_signature(k)
        head = {"origin": cp.origin, "tree_size": cp.tree_size, "root_hash": base64.b64encode(cp.root_hash).decode(),
                "timestamp": cp.timestamp, "signatures": cp.signatures}
        return {"/v1/registry/checkpoint": head,
                "/v1/registry/entries?start=0&limit=500": {"entries": self.entries}}


def _dns(cid: str, key: CreatorKey) -> dict:
    return {"method": "dns", "key_id": _kid(key), "name": f"_framemark.{cid}", "value": f"framemark-v1 key={_kid(key)}"}


def _log() -> _Log:
    log = _Log()
    log.add(registry.make_register("example.org", OWNER), NOW - 20 * DAY, _dns("example.org", OWNER))
    log.add(registry.make_add_key("example.org", OWNER, SECOND, prev=log.heads["example.org"]), NOW - 19 * DAY)
    log.add(registry.make_anchor("example.org", OWNER, [SEAL]), NOW - 18 * DAY, seals=[SEAL])
    log.add(registry.make_log_reverify("example.org", _kid(OWNER), "ok", prev=log.heads["example.org"]), NOW - 6 * DAY,
            _dns("example.org", OWNER))
    log.add(registry.make_register("site.example", WEB), NOW - 5 * DAY,
            {"method": "well-known", "key_id": _kid(WEB), "url": "https://site.example/.well-known/framemark.json"})
    log.add(registry.make_register("youtube:UC123", TUBE), NOW - 4 * DAY,
            {"method": "oauth", "provider": "youtube", "subject": "UC123", "key_id": _kid(TUBE), "handle": "maker",
             "display_name": "Maker", "profile_url": "https://www.youtube.com/@maker"})
    return log


@pytest.fixture(scope="module")
def got(tmp_path_factory) -> dict:
    log = _log()
    main = log.responses()
    failed = _log()
    failed.add(registry.make_log_reverify("example.org", _kid(OWNER), "failed", prev=failed.heads["example.org"]),
               NOW - 2 * DAY, {"method": "dns", "error": "no record"})
    revoked = _log()
    revoked.add(registry.make_revoke("example.org", OWNER, _kid(OWNER), reason="compromised",
                                     prev=revoked.heads["example.org"], compromised_since=(NOW - 19 * DAY).isoformat()),
                NOW - 1 * DAY)
    own = {"creator": "example.org", "key": _b64(OWNER), "seal": SEAL.hex()}
    match = {"status": "match", "present": True, "seconds": 10}
    ranges = {"status": "changed", "present": True, "seconds": 10, "changed": [[9, 14]]}
    late = int((NOW + 3 * DAY).timestamp() * 1000)
    cases = {
        "log_key": _b64(LOG_KEY), "now_ms": int(NOW.timestamp() * 1000),
        "logs": {"main": main, "cosigned": log.responses(cosigners=(WITNESS,)), "failed": failed.responses(),
                 "revoked": revoked.responses()},
        "cases": {
            "full": {**own, "audio": match},
            "picture_only": own,
            "sound_pending": {**own, "audio": {"status": None, "present": True}},
            "sound_changed": {**own, "audio": ranges},
            "muted": {**own, "audio": {**match, "status": "muted", "muted": [[3, 5]]}},
            "changed": {**own, "check": {"bad": 3, "counts": {"ok": 77, "content_mismatch": 3}}},
            "excerpt": {**own, "check": {"trimStart": 50}},
            "not_anchored": {**own, "seal": "11" * 32},
            "second_key": {**own, "key": _b64(SECOND)},
            "well_known": {"creator": "site.example", "key": _b64(WEB)},
            "platform": {"creator": "youtube:UC123", "key": _b64(TUBE)},
            "reviewed": {**own, "identity": {"level": "organization", "verified_name": "Example News Ltd", "verified_by": "ab" * 32}},
            "wrong_key": {**own, "key": _b64(STRANGER), "audio": {"status": None, "present": True}, "sound_wanted": False},
            "unregistered": {"creator": "nobody.example", "key": _b64(STRANGER)},
            "recheck_failed": {**own, "log": "failed", "seal": "11" * 32},
            "revoked": {**own, "log": "revoked"},
            "log_stale": {**own, "now_ms": late, "warning": "Couldn't reach the registry; using the last copy."},
            "offline": {**own, "warning": "Couldn't reach the registry; using the last copy."},
            "cosigned": {**own, "log": "cosigned"},
            "hostile_name": {**own, "video_id": "<img src=x onerror=alert(1)>"},
            "no_match": {"kind": "no_match", "tag": 0x1A2B},
            "no_signature": {"kind": "no_signature"},
            "error": {"kind": "error"},
        },
    }
    path = tmp_path_factory.mktemp("details") / "cases.json"
    path.write_text(json.dumps(cases))
    p = subprocess.run([NODE, str(ROOT / "extension" / "tests" / "details.mjs"), str(path)], capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def _rows(got: dict, name: str) -> dict:
    return {r["id"]: r for r in got["cases"][name]["details"]["rows"]}


def _text(row: dict) -> str:
    return " ".join([row["label"], row["state"], *row["lines"]])


ORDER = ["picture", "sound", "identity", "record", "witnesses"]


def test_every_claim_has_its_own_row_and_none_is_left_out(got):
    for name, c in got["cases"].items():
        if c["details"] is None:
            assert name in ("no_signature", "error"), name        # nothing was signed or checked: no breakdown
            continue
        assert [r["id"] for r in c["details"]["rows"]] == ORDER, name
        for r in c["details"]["rows"]:
            assert r["state"] and r["lines"] and r["mark"] in ("ok", "note", "bad", "none"), (name, r)


def test_the_picture_and_the_sound_say_how_much_was_checked(got):
    full = _rows(got, "full")
    assert (full["picture"]["state"], full["picture"]["mark"]) == ("Matches", "ok")
    assert "Checked 80 frames (about 10 s of video)." in full["picture"]["lines"]
    assert "on this computer" in _text(full["picture"])
    assert (full["sound"]["state"], full["sound"]["mark"]) == ("Matches", "ok")
    assert "10 s checked" in _text(full["sound"])
    # A video signed before format 5: the sound is a check that didn't happen, and says so.
    assert _rows(got, "picture_only")["sound"]["state"] == "Not checked"
    assert _rows(got, "sound_pending")["sound"]["state"] == "Not checked yet"
    assert _rows(got, "wrong_key")["sound"]["state"] == "Not checked"       # never will be: not "yet"
    bad = _rows(got, "sound_changed")
    assert (bad["picture"]["mark"], bad["sound"]["mark"]) == ("ok", "bad") and "0:09–0:14" in _text(bad["sound"])
    assert _rows(got, "muted")["sound"]["mark"] == "note"
    assert _rows(got, "changed")["picture"]["state"] == "Doesn't match"
    assert _rows(got, "excerpt")["picture"]["state"] == "Matches in part"


def test_identity_names_who_checked_it_how_and_when(got):
    """The method and the date come from the log entry the current identity rests on, here the
    re-check 6 days ago, not the registration."""
    assert got["evidence"]["full"]["proof"] == {
        "method": "dns", "checked_at": (NOW - 6 * DAY).isoformat(), "index": 3, "at": "_framemark.example.org",
        "same_key": True}
    row = _rows(got, "full")["identity"]
    assert row["state"] == "Checked by framemark"
    assert row["lines"][0] == ("framemark checked that the signer controls example.org, through a DNS record, "
                               "on Dec 22, 2026.")
    assert "rely on framemark" in _text(row)
    assert "through a file on its website, on Dec 23, 2026" in _text(_rows(got, "well_known")["identity"])
    assert ("controls the YouTube account @maker, through a YouTube sign-in, on Dec 24, 2026"
            in _text(_rows(got, "platform")["identity"]))
    # The domain check named another of the creator's keys: say this video used a different one.
    assert got["evidence"]["second_key"]["proof"]["same_key"] is False
    assert "another key registered to example.org" in _text(_rows(got, "second_key")["identity"])
    assert "another key" not in _text(row)


def test_identity_that_is_not_current_says_so(got):
    failed = _rows(got, "recheck_failed")["identity"]
    assert got["cases"]["recheck_failed"]["status"] == "identity_failed"
    assert (failed["state"], failed["mark"]) == ("Latest check failed", "bad") and "Dec 26, 2026" in _text(failed)
    assert (_rows(got, "revoked")["identity"]["state"], _rows(got, "revoked")["identity"]["mark"]) == ("Key not trusted", "bad")
    assert _rows(got, "wrong_key")["identity"]["state"] == "Key not registered"
    assert _rows(got, "unregistered")["identity"]["state"] == "Not registered"
    assert _rows(got, "log_stale")["identity"]["state"] == "Couldn't check"


def test_the_public_record_row_says_what_the_extension_checked(got):
    row = _rows(got, "full")["record"]
    assert (row["state"], row["mark"]) == ("Checked", "ok")
    assert "This video was added to it on Dec 10, 2026." in row["lines"]
    assert got["evidence"]["full"]["video"] == {"index": 2, "logged_at": (NOW - 18 * DAY).isoformat()}
    assert got["evidence"]["not_anchored"]["video"] is None
    assert "has no entry" in _text(_rows(got, "not_anchored")["record"])
    assert _rows(got, "unregistered")["record"]["state"] == "No entry"
    stale = _rows(got, "log_stale")["record"]
    assert stale["state"] == "Out of date" and "Dec 28, 2026" in _text(stale)
    assert "Couldn't reach the registry" in _text(_rows(got, "offline")["record"])


def test_witnesses_are_neutral_and_never_oversold(got):
    """No outside witness runs, so the row says so without a warning. A basic witness shows only
    that the log wasn't rewritten, not that the domain check was honest (ROADMAP #29)."""
    for name, c in got["cases"].items():
        if c["details"] is None or name == "cosigned":
            continue
        row = _rows(got, name)["witnesses"]
        assert (row["state"], row["mark"]) == ("Not available yet", "none"), name
        assert "not that the identity check was right" in _text(row)
    # The day a head carries other signatures, this version still hasn't checked them.
    assert got["evidence"]["cosigned"]["log"]["cosigned"] == 1
    assert (_rows(got, "cosigned")["witnesses"]["state"], _rows(got, "cosigned")["witnesses"]["mark"]) == ("Not checked", "none")


def test_a_changed_copy_is_not_pinned_on_the_signer(got):
    """example.org signed the original and has a good key: neither says it published this copy
    (ROADMAP #35), so no check marks there, and the rows say what they are about."""
    for name in ("changed", "sound_changed"):
        rows = _rows(got, name)
        assert rows["identity"]["mark"] == rows["record"]["mark"] == "none", name
        assert "who signed the original, not who changed this copy" in _text(rows["identity"])
        assert "The original was added to it on Dec 10, 2026." in rows["record"]["lines"]
        assert "This video" not in _text(rows["record"])


def test_a_tag_without_a_match_names_no_signer(got):
    rows = _rows(got, "no_match")
    assert rows["picture"]["mark"] == "bad"
    for k in ("sound", "identity", "record"):
        assert rows[k]["state"] == "Not checked", k


def test_technical_details(got):
    tech = dict(got["cases"]["full"]["details"]["technical"])
    assert tech["Signing key ID"] == _kid(OWNER)
    assert tech["Video tag"] == "1a2b"
    assert tech["Key added"] == "entry 0, 2026-12-08 12:00 UTC"
    assert tech["Identity check"] == "entry 3, 2026-12-22 12:00 UTC, DNS record _framemark.example.org"
    assert tech["Video entry"] == "entry 2, 2026-12-10 12:00 UTC"
    assert tech["Public record"] == "6 entries, signed 2026-12-28 12:00 UTC"
    assert dict(got["cases"]["hostile_name"]["details"]["technical"])["Video name"] == "<img src=x onerror=alert(1)>"
    assert dict(got["cases"]["no_match"]["details"]["technical"])["Video tag"] == "1a2b"


def test_the_breakdown_does_not_change_the_verdict(got):
    for name, level in {"full": "green", "picture_only": "green", "changed": "red", "excerpt": "amber", "cosigned": "green",
                        "log_stale": "red", "revoked": "red", "no_match": "red"}.items():
        assert got["cases"][name]["verdict"]["level"] == level, name


def test_the_title_leaves_who_checked_to_the_identity_row(got):
    """"domain verified" and "account verified" never said by whom, and were cut off on a badge: the
    Identity row says it properly. An account's title names its platform instead."""
    title = lambda name: got["cases"][name]["verdict"]["title"]                    # noqa: E731
    assert title("full") == "Picture and sound signed by example.org"
    assert title("excerpt") == "Excerpt · picture signed by example.org"
    assert title("platform") == "Picture signed by @maker on YouTube"
    for name, c in got["cases"].items():
        assert "domain verified" not in str(c) and "account verified" not in str(c), name
    # A reviewed name is a separate check, by a person: it stays in the title, and has its own line.
    assert title("reviewed") == "Picture signed by Example News Ltd · verified organization"
    line = "A reviewer framemark trusts also checked that this is the organization Example News Ltd."
    assert line in _rows(got, "reviewed")["identity"]["lines"]
    assert line in {r["label"]: r for r in got["cases"]["reviewed"]["panel"]["rows"]}["Identity"]["text"]
    assert "A reviewer" not in _text(_rows(got, "full")["identity"])


def test_the_expanded_badge_says_the_same_as_the_popup(got):
    """One source of words: every line on the badge's panel is a line of the popup's row, so the
    two can't disagree. It's shorter, but never by leaving out a row or a bad result."""
    for name, c in got["cases"].items():
        if c["details"] is None:
            assert c["panel"]["rows"] == [], name
            continue
        rows, panel = c["details"]["rows"], c["panel"]
        assert panel["title"] == c["verdict"]["title"]
        assert "technical" not in panel                                   # that level is the popup's
        assert [(r["label"], r["state"], r["mark"]) for r in panel["rows"]] == \
            [(r["label"], r["state"], r["mark"]) for r in rows], name
        for short, full in zip(panel["rows"], rows):
            left = short["text"]
            for line in full["lines"]:
                left = left.replace(line, "")
            assert left.strip() == "", (name, short)                       # nothing the popup doesn't say
            if full["mark"] in ("bad", "note"):
                assert short["text"], (name, short)
        for line in panel["lines"]:
            assert line in c["verdict"]["lines"], name
    full = {r["label"]: r for r in got["cases"]["full"]["panel"]["rows"]}
    assert full["Picture"]["text"] == full["Sound"]["text"] == full["Independent witnesses"]["text"] == ""
    assert full["Identity"]["text"] == ("framemark checked that the signer controls example.org, "
                                        "through a DNS record, on Dec 22, 2026.")
    changed = {r["label"]: r for r in got["cases"]["changed"]["panel"]["rows"]}
    assert "not who changed this copy" in changed["Identity"]["text"]
    offline = {r["label"]: r for r in got["cases"]["offline"]["panel"]["rows"]}
    assert "Couldn't reach the registry" in offline["Public record"]["text"]


BANNED = re.compile(r"authentic|genuine|verif|deepfake|witnessed|append-only|merkle|invisible", re.I)


def test_plain_words_only(got):
    """The rows are for laypeople: technical terms belong in the technical level."""
    for name, c in got["cases"].items():
        for r in (c["details"] or {"rows": []})["rows"]:
            assert not BANNED.search(_text(r)), (name, _text(r))


def test_the_popup_shows_the_video_whose_badge_was_clicked(got):
    t = got["tabs"]
    none = {"title": None, "seen": None, "clicked": False, "several": False}
    assert t["empty"] == none and t["checking"] == {**none, "seen": "checking"}
    assert t["toolbar"] == {"title": "B", "seen": "checking", "clicked": False, "several": True}
    assert t["pickA"] is True and t["clickedA"]["title"] == "A" and t["clickedA"]["clicked"] is True
    assert t["video"] == "aaaaaaaa-0000" and t["stillA"]["title"] == "A"
    assert t["nextOpen"]["title"] == "B2" and t["nextOpen"]["clicked"] is False      # a click counts once
    assert t["expired"]["title"] == "B2"
    assert t["pickUnknown"] is False and t["pickOtherTab"] is False


def test_a_clicked_video_survives_the_service_worker_and_not_a_navigation(got):
    t = got["tabs"]
    assert t["reloadedPick"] is True and t["reloaded"]["title"] == "A"
    assert t["clearedB"]["title"] is None and t["pickB"] is False and t["afterClearA"]["title"] == "A"
    assert t["dropped"]["title"] is None and t["droppedForGood"]["title"] is None
    assert t["oldest"] is False and t["newest"] is True            # a feed can't grow the record forever
