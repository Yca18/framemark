"""The extension's trust checks reach the same answers as framemark.registry.

The extension replays the registry log in JS (extension/lib/registry.mjs, a port of
apply_entry / evaluate_key; docs/extension.md says why a port and not Pyodide). Server and
clients must agree on every log, so this test generates logs (valid chains of every record
type, plus records mutated into odd types and values and re-signed, bad signatures, stale
prevs, odd timestamps), replays each in Python and in node, and compares:

* accept or reject for every entry, and the whole state (canonical_json(state.to_dict()))
  after every accepted one;
* evaluate_key for every key, with and without anchors, at several times and under several
  attester trust policies; identity(), delegation_for, anchor_covers;
* check_anchor on every logged anchor;
* normalize_creator_id and skeleton on odd ids.

It also checks that extension/lib/constants.mjs is current, which pins the bundled log key
to framemark/defaults.py.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from framemark import defaults, registry
from framemark.keys import CreatorKey
from framemark.registry import (
    AnchorInfo, CreatorState, RegistryError, anchor_covers, anchor_proof, apply_entry, canonical_json,
    check_anchor, delegation_for, evaluate_key, make_entry, normalize_creator_id, parse_entry, sign_record,
    skeleton,
)
from framemark.translog import key_id_for

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="needs node")

T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)


def _gen_constants():
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_constants", EXT / "tools" / "gen_constants.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_constants_are_current():
    """constants.mjs is generated from registry.py and defaults.py; regenerate after changing them:
    python extension/tools/gen_constants.py"""
    assert (EXT / "lib" / "constants.mjs").read_text() == _gen_constants().render()


def test_bundled_log_key_is_the_pinned_production_key():
    text = (EXT / "lib" / "constants.mjs").read_text()
    assert f'export const SHIPPED_LOG_KEY = {json.dumps(defaults.SHIPPED_LOG_KEY)};' in text
    assert f'export const SHIPPED_REGISTRY = {json.dumps(defaults.SHIPPED_REGISTRY)};' in text
    manifest = json.loads((EXT / "manifest.json").read_text())
    # The registry is the only host the extension may reach without the user's opt-in.
    assert manifest["host_permissions"] == [defaults.SHIPPED_REGISTRY.rstrip("/") + "/*"]


# ---- log generator ----------------------------------------------------------------------------

ODD = [None, "", 0, 1, 1.0, 2.5, True, False, [], {}, [1], {"a": 1}, "x", " x ", "x\n", 10 ** 20, -1,
       "2026-01-01T00:00:00", "2026-07-01T00:00:00+00:00", "2027-01-01T00:00:00Z", "retired",
       "compromised", "organization", "hosted-signing", "force_pending"]


class Gen:
    def __init__(self, seed: int, cid: str):
        self.rng = random.Random(seed)
        self.cid = cid
        self.platform = registry.creator_id_type(cid)
        self.t = T0
        self.state: CreatorState | None = None
        self.index = 0
        self.leaves: list[bytes] = []
        self.owners = [CreatorKey.generate() for _ in range(4)]
        self.attesters = [CreatorKey.generate() for _ in range(2)]
        self.delegates = [CreatorKey.generate() for _ in range(2)]
        self.anchors: list[dict] = []
        self.anchor_checks: list[dict] = []

    # -- helpers
    def b64(self, k: CreatorKey) -> str:
        return k.public_key.to_base64()

    def kid(self, k: CreatorKey) -> str:
        return key_id_for(self.b64(k))

    def head(self):
        return self.state.head if self.state else None

    def pick(self, seq):
        return self.rng.choice(list(seq))

    def known(self) -> list[CreatorKey]:
        return self.owners + self.delegates

    def proof(self, key: CreatorKey) -> dict:
        if self.platform == "domain":
            return {"method": self.pick(["dns", "well-known"]), "key_id": self.kid(key), "name": "x", "value": "y"}
        return {"method": "oauth", "provider": self.platform, "subject": self.cid.split(":", 1)[1],
                "key_id": self.kid(key), "handle": self.pick(["alice", None, ""]), "display_name": "Alice",
                "profile_url": "https://example.invalid/alice"}

    def iso(self, dt: datetime) -> str:
        return dt.isoformat()

    def advance(self):
        step = self.rng.choice([timedelta(minutes=5), timedelta(hours=3), timedelta(days=1), timedelta(days=4),
                                timedelta(days=35), timedelta(days=100), timedelta(0), timedelta(0),
                                timedelta(days=3)])
        self.t += step

    # -- one submission: (submission, signer keys, proof)
    def action(self):
        r, cid, prev = self.rng, self.cid, self.head()
        ks = self.known()
        kind = r.choice(["register", "register", "add_key", "delegate", "rotate", "revoke", "veto", "attest",
                         "revoke_attest", "resolve", "reverify", "log_reverify", "anchor", "anchor"])
        if self.state is None and r.random() < 0.8:
            kind = "register"
        elif self.state is not None and self.state.pending and r.random() < 0.3:
            kind = r.choice(["veto", "resolve"])
        if kind == "register":
            key = self.pick(self.owners)
            sup = [{"key_id": self.kid(k), "reason": r.choice(["superseded", "compromised", "lost", "bad"]),
                    "compromised_since": r.choice([None, self.iso(self.t - timedelta(days=2))])}
                   for k in r.sample(self.owners, r.randint(0, 2))]
            co = r.sample(self.owners, r.randint(0, 1))
            sub = registry.make_register(cid, key, prev=prev, supersedes=sup, co_signers=co)
            return sub, [key, *co], self.proof(key)
        if kind == "add_key":
            signer, new = self.pick(self.owners), self.pick(self.owners)
            exp = r.choice([None, None, self.iso(self.t + timedelta(days=r.choice([-1, 0, 2, 60])))])
            return registry.make_add_key(cid, signer, new, prev=prev, expires_at=exp), [signer, new], None
        if kind == "delegate":
            signer, d = self.pick(self.owners), self.pick(self.delegates)
            exp = self.iso(self.t + timedelta(days=r.choice([-1, 0, 1, 20, 30, 200])))
            sub = registry.make_delegate(cid, signer, self.b64(d), operator=r.choice(["framemark.io", " x", "Op"]),
                                         expires_at=exp, prev=prev, max_videos=r.choice([None, 5, 0]))
            sub["signatures"].append(sign_record(sub["record"], d))
            return sub, [signer, d], None
        if kind == "rotate":
            old, new = self.pick(self.owners), self.pick(self.owners)
            return registry.make_rotate(cid, old, new, prev=prev), [old, new], None
        if kind == "revoke":
            signer, target = self.pick(ks), self.pick(ks)
            reason = r.choice(["compromised", "retired", "lost", "superseded", "bogus", ""])
            cs = r.choice([None, self.iso(self.t - timedelta(days=r.randint(0, 20)))])
            return registry.make_revoke(cid, signer, self.kid(target), reason=reason, prev=prev,
                                        compromised_since=cs), [signer], None
        if kind == "veto":
            active = [k for k in self.owners if self.state and self.kid(k) in self.state.keys
                      and self.state.keys[self.kid(k)].status.value == "active"]
            signer = self.pick(active or self.owners)
            pending = [p["index"] for p in (self.state.pending if self.state else [])] or [0, 1]
            return registry.make_veto(cid, signer, self.pick(pending), prev=prev), [signer], None
        if kind == "attest":
            a = self.pick(self.attesters)
            claim = {"level": r.choice(["organization", "person", "nobody"]), "name": r.choice(["ACME", " ", "Al"])}
            exp = r.choice([None, self.iso(self.t + timedelta(days=r.choice([1, 50])))])
            return registry.make_attest(cid, a, claim, prev=prev, expires_at=exp), [a], None
        if kind == "revoke_attest":
            a = self.pick(self.attesters)
            idxs = [x["index"] for x in (self.state.attestations if self.state else [])] or [0]
            return registry.make_revoke_attest(cid, a, self.pick(idxs), prev=prev), [a], None
        if kind == "resolve":
            a = self.pick(self.attesters)
            pend = (self.state.pending + self.state.vetoed) if self.state else []
            if pend and r.random() < 0.6:
                p = self.pick(pend)
                key_b64 = next((k.public_key_b64 for k in self.state.keys.values() if k.key_id == p["key_id"]), None)
                action, reg = "force_pending", p["index"]
                key = next(k for k in self.owners if self.kid(k) == p["key_id"])
            else:
                key = self.pick(self.owners)
                key_b64, action, reg = self.b64(key), r.choice(["replace_keys", "force_pending"]), None
            revoke = [{"key_id": self.kid(k), "reason": r.choice(["compromised", "superseded"])}
                      for k in r.sample(self.owners, r.randint(0, 2))]
            sub = registry.make_resolve_dispute(cid, a, action=action, public_key_b64=key_b64,
                                                dispute_id=r.choice(["D-1", "D-2"]),
                                                reason=r.choice(["account_takeover", "other", "nope"]),
                                                summary="ruling", prev=prev, register_index=reg, revoke=revoke)
            return sub, [a], self.proof(key)
        if kind == "reverify":
            k = self.pick(self.owners)
            return registry.make_reverify(cid, k, prev=prev), [k], self.proof(k)
        if kind == "log_reverify":
            active = [k for k in self.owners if self.state and self.kid(k) in self.state.keys
                      and self.state.keys[self.kid(k)].status.value == "active"]
            k = self.pick(active) if active and r.random() < 0.8 else self.pick(self.owners)
            result = r.choice(["ok", "failed", "failed", "weird"])
            sub = registry.make_log_reverify(cid, self.kid(k), result, prev=prev)
            proof = self.proof(k) if result == "ok" else r.choice([{"error": "dns timeout"}] * 3 + [{}, None])
            return sub, [], proof
        # anchor: mostly by a key that can anchor right now, so check_anchor gets real work
        usable = [k for k in ks if self.state and self.kid(k) in self.state.keys
                  and self.state.keys[self.kid(k)].status.value in ("active", "delegated")]
        k = self.pick(usable) if usable and r.random() < 0.8 else self.pick(ks)
        seals = [os.urandom(32) for _ in range(r.randint(1, 3))]
        sub = registry.make_anchor(cid, k, seals)
        sub["_seals"] = seals
        return sub, [k], None

    def mutate(self, sub: dict, signers: list[CreatorKey], proof):
        r = self.rng
        rec = sub["record"]
        what = r.random()
        if what < 0.55:
            field = self.pick(list(rec) + ["extra", "prev", "creator_id"])
            choices = ODD + [self.kid(self.pick(self.known())), self.b64(self.pick(self.known())), self.head(),
                             self.cid.upper(), self.cid + ".", "example.org"]
            if r.random() < 0.15:
                rec.pop(field, None)
            else:
                rec[field] = self.pick(choices)
            sub["signatures"] = [sign_record(rec, k) for k in signers]
        elif what < 0.7:
            sub["signatures"] = r.choice([[], [{"key_id": "x"}], ["junk"], sub["signatures"][1:],
                                          [{"key_id": s["key_id"], "sig": base64.b64encode(os.urandom(64)).decode()}
                                           for s in sub["signatures"]],
                                          [{"key_id": s.get("key_id"), "sig": 5} for s in sub["signatures"]]])
        elif what < 0.85 and isinstance(proof, dict) and proof:
            proof = dict(proof)
            proof[self.pick(list(proof))] = self.pick(ODD)
        return sub, proof

    def logged_at(self) -> str | None:
        r = self.rng
        x = r.random()
        if x < 0.85:
            return self.t.isoformat()
        return r.choice([self.t.replace(tzinfo=None).isoformat(), self.t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         self.t.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),
                         "yesterday", "2026-13-01T00:00:00+00:00", ""])

    def leaf(self, sub, proof) -> bytes:
        seals = sub.pop("_seals", None)
        sub.pop("seal_hashes", None)
        leaf = make_entry(sub, proof=proof, logged_at=self.logged_at())
        r = self.rng
        if r.random() < 0.03:
            entry = json.loads(leaf)
            entry["v"] = r.choice([1.0, True, 2, "1"])
            leaf = canonical_json(entry)
        elif r.random() < 0.02:
            leaf = r.choice([leaf + b" ", b"\xff" + leaf, leaf[:-1], b"[]"])
        return leaf, seals

    def run(self, steps: int):
        for _ in range(steps):
            self.advance()
            sub, signers, proof = self.action()
            if self.rng.random() < 0.3:
                sub, proof = self.mutate(sub, signers, proof)
            leaf, seals = self.leaf(sub, proof)
            self.leaves.append(leaf)
            try:
                self.state = apply_entry(self.state, leaf, self.index)
            except Exception:  # noqa: BLE001 - every exception is a rejection, as on the server
                continue
            entry = parse_entry(leaf)
            if entry["record"].get("type") == "anchor":
                self.anchors.append({"key_id": entry["record"].get("key_id"), "logged_at": entry["logged_at"]})
                if seals:
                    i = self.rng.randrange(len(seals))
                    key = next((k for k in self.known() if self.kid(k) == entry["record"].get("key_id")),
                               self.owners[0])
                    self.anchor_checks.append({
                        "index": self.index, "leaf": base64.b64encode(leaf).decode(), "seal": seals[i].hex(),
                        "batch_index": i, "proof": [p.hex() for p in anchor_proof(seals, i)],
                        "key": self.b64(self.pick([key, key, self.owners[1]])),
                        "checkpoint_time": self.rng.choice([None, int(self.t.timestamp()) + 60,
                                                            int(self.t.timestamp()) - 3600])})
            self.index += 1


def _cases(n_logs: int = 80, steps: int = 40):
    ids = ["example.com", "news.example.co.uk", "youtube:Alice_1", "tiktok:bob.c", "twitch:x-y"]
    logs, gens = [], []
    for seed in range(n_logs):
        g = Gen(seed, ids[seed % len(ids)])
        g.run(steps)
        gens.append(g)
        trusted = [[], [g.kid(g.attesters[0])], [g.kid(a) for a in g.attesters]]
        nows = [g.t.isoformat(), (g.t + timedelta(days=20)).isoformat(), (g.t - timedelta(days=60)).isoformat(),
                (T0 + timedelta(days=3)).isoformat()]
        logs.append({
            "leaves": [base64.b64encode(x).decode() for x in g.leaves],
            "nows": nows,
            "attester_sets": trusted,
            "keys": [g.b64(k) for k in g.known()] + ["not base64!", base64.b64encode(b"short").decode()],
            "anchors": g.anchors[:3],
            "anchor_checks": g.anchor_checks[:6],
        })
    odd_ids = ["Example.COM", "example.com.", " example.com ", "example.com\n", "exa mple.com", "xn--abc.com",
               "1.2.3.4", "a.b", "-a.com", "a-.com", "a" * 64 + ".com", "nyt1mes.com", "nytirnes.com",
               "Youtube:Alice", "youtube:", "youtube:a b", "youtube:al\n", "myspace:x", "exämple.com",
               "Kelvin.com", "ex ample.com", "example。com", "a." * 127 + "com", "EXAMPLE.Com..",
               "youtube:" + "a" * 129, "0.com", "o.com", "rn.co", "m.co", "a:b:c"]
    return {"logs": logs, "ids": odd_ids, "isos": ISOS, "fuzz_isos": _fuzz_isos(), "jsons": JSONS,
            "stamps": _stamp_cases()}, gens


def _stamp_cases() -> list[str]:
    """Strings for registry.parse_timestamp: everything the fromisoformat cases try, plus the
    accepted and rejected lists of tests/timestamp_cases.py."""
    from tests.timestamp_cases import ACCEPTED, REJECTED
    return [*ACCEPTED, *REJECTED, *ISOS, *_fuzz_isos()]


def _fuzz_isos(n: int = 4000) -> list[str]:
    """ISOS with characters swapped, dropped, doubled or inserted."""
    rng = random.Random(20)
    alphabet = "0123456789-:+.,TZW tz\u0661"
    out = []
    for _ in range(n):
        s = list(rng.choice(ISOS[:20]))
        for _ in range(rng.randint(1, 3)):
            i = rng.randrange(len(s) + 1)
            op = rng.random()
            if op < 0.3 and i < len(s):
                s[i] = rng.choice(alphabet)
            elif op < 0.55 and i < len(s):
                del s[i]
            elif op < 0.8:
                s.insert(i, rng.choice(alphabet))
            else:
                s = s[:i]
        out.append("".join(s))
    return out


# Timestamps as they can appear in records (expires_at, compromised_since, logged_at): every
# form fromisoformat takes, and near misses. Kept to forms Python 3.11-3.13 agree on.
PINNED_312_STRINGS = ["2026-06-01T00:00:00.+00:00", "2026-06-01T00:00,+00:00", "2026-06-01T00:00:00.",
                      "2026-06-01T00:00:00+00:00:00.000001"]
ISOS = [*PINNED_312_STRINGS, "2026-06-01T00:00:00+00:00", "2026-06-01T00:00:00Z", "2026-06-01T00:00:00", "2026-06-01",
        "2026-06-01 12:30", "2026-06-01T12", "2026-06-01T12:30:45.5+05:30", "2026-06-01T12:30:45,123456-08:00",
        "2026-06-01T12:30:45.1234567+00:00", "20260601T123045Z", "2026-W22-1T00:00Z", "2026W221",
        "2026-06-01T23:59:59.999999+23:59", "2026-06-01T00:00+24:00", "2026-02-29T00:00:00+00:00",
        "2024-02-29T00:00:00+00:00", "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59+00:00",
        "2026-06-01T00:00:00+00:00:30", "2026-06-01T00:00:00+0530", "2026-06-01T00:00:00+05",
        "2026-06-01T25:00:00", "2026-6-1", "2026-06-01T00:00:00 ", " 2026-06-01", "2026-06-01T",
        "2026-06-01T00:00:00+", "2026-06-01T00:00:00.+00:00", "yesterday", "", "2026-06-01T00:00:00١",
        "2026-06-01T00:00:00.000000Z", "2026-06-01X00:00:00", "2026-13-01T00:00:00+00:00"]

JSONS = ['{"b":1,"a":[1.0,2.5,1e100,1E-7,-0.0,0.1,123456789012345678901234567890]}', '{"a":NaN}',
         '{"a":Infinity,"b":-Infinity}', '"\\ud83d\\ude00"', '"\\ud83d"', '{"\\u00e9":1,"z":2,"\\ud83d\\ude00":3,"\\uffff":4}',
         '[true,false,null]', '{"a":1,"a":2}', '1e16', '1e15', '12345678901234567.0', '0.0001', '0.00001',
         '{"__proto__":{"x":1}}', '[1,]', '01', '"\x01"', '{"a" : 1 }', '  [ ] ', '"\\/"', '9007199254740993',
         '-9007199254740993', '1.7976931348623157e308', '5e-324', '[1.5e300, 2.5e-300]']


def _step_evals(state, leaf, log):
    """Statuses right after an entry, at its own logged time and just past the freshness
    windows: catches boundary slips (<= vs <) that the end-of-log checks would miss."""
    at = registry._parse_time(parse_entry(leaf).get("logged_at"))
    out = []
    if at is None:
        return out
    for now in (at, at + timedelta(days=30), at + timedelta(days=30, microseconds=1), at + timedelta(days=90),
                at + timedelta(days=3)):
        for trusted in (set(), set(log["attester_sets"][-1])):
            st = state.under_policy(trusted)
            try:
                out.append(st.settled(now).identity_status(registry.DEFAULT_POLICY, now))
            except Exception:  # noqa: BLE001
                out.append("!error")
            for key in log["keys"][:6]:
                try:
                    out.append(evaluate_key(st, key, now=now))
                except Exception:  # noqa: BLE001
                    out.append("!error")
    return out


def _reference(cases):
    out = {"logs": []}
    for log in cases["logs"]:
        state, index, steps, accepted = None, 0, [], []
        for leaf_b64 in log["leaves"]:
            leaf = base64.b64decode(leaf_b64)
            try:
                new = apply_entry(state, leaf, index)
            except RegistryError:
                steps.append({"ok": False, "error": "RegistryError"})
                continue
            except Exception:  # noqa: BLE001
                steps.append({"ok": False, "error": "other"})
                continue
            accepted.append((index, leaf, new is state))
            state = new
            index += 1
            steps.append({"ok": True, "state": canonical_json(state.to_dict()).decode(),
                          "evals": _step_evals(state, leaf, log)})
        evals = []

        def ev(kind, fn):
            try:
                evals.append({"kind": kind, "value": fn()})
            except Exception:  # noqa: BLE001 - e.g. naive vs aware times; JS must raise too
                evals.append({"kind": kind, "value": "!error"})

        if state is not None:
            for now_iso in log["nows"]:
                now = datetime.fromisoformat(now_iso)
                for trusted in log["attester_sets"]:
                    st = state.under_policy(set(trusted))
                    ev("identity", lambda: canonical_json(st.identity(set(trusted), now)).decode())
                    for key in log["keys"]:
                        ev("key", lambda: evaluate_key(st, key, now=now))
                        for a in log["anchors"]:
                            anchor = AnchorInfo(st.creator_id, a["key_id"], 0, a["logged_at"], "", 1, "", 0)
                            ev("anchored", lambda: evaluate_key(st, key, now=now, anchor=anchor))

                            def covers():
                                info = st.settled(now).key_for(key)
                                return anchor_covers(info, anchor) if info else None
                            ev("covers", covers)
                        ev("delegation", lambda: canonical_json(delegation_for(st, key)).decode())
        chain = [(i, leaf) for i, leaf, is_anchor in accepted if not is_anchor]
        anchors = []
        for a in log["anchor_checks"]:
            leaf = next(x[1] for x in accepted if x[0] == a["index"])
            try:
                info = check_anchor(chain, a["index"], leaf, bytes.fromhex(a["seal"]), a["batch_index"],
                                    [bytes.fromhex(p) for p in a["proof"]], a["key"],
                                    checkpoint_time=a["checkpoint_time"])
                anchors.append({"ok": True, "value": canonical_json(info.to_dict()).decode()})
            except RegistryError:
                anchors.append({"ok": False, "error": "RegistryError"})
            except Exception:  # noqa: BLE001
                anchors.append({"ok": False, "error": "other"})
        out["logs"].append({"steps": steps, "evals": evals, "anchors": anchors})
    ids = []
    for cid in cases["ids"]:
        try:
            norm = normalize_creator_id(cid)
        except RegistryError:
            norm = "!RegistryError"
        except Exception:  # noqa: BLE001
            norm = "!other"
        sk = skeleton(cid) if cid.isascii() and "xn--" not in cid else None
        ids.append({"norm": norm, "skeleton": sk})
    out["ids"] = ids
    return out


@pytest.fixture(scope="module")
def replayed(tmp_path_factory):
    if NODE is None:
        pytest.skip("needs node")
    cases, _ = _cases()
    path = tmp_path_factory.mktemp("trust") / "cases.json"
    path.write_text(json.dumps(cases))
    run = subprocess.run([NODE, str(EXT / "tests" / "trust.mjs"), str(path)], capture_output=True, text=True,
                         timeout=600)
    assert run.returncode == 0, run.stderr
    return cases, _reference(cases), json.loads(run.stdout)


@needs_node
def _accepts(s: str) -> bool:
    try:
        datetime.fromisoformat(s)
        return True
    except ValueError:
        return False


# The server runs Python 3.12 (Dockerfile), so 3.12's fromisoformat decides what is in the log,
# and the port follows it. CPython 3.13.14+ changed two corners of the C parser
# (Modules/_datetimemodule.c, v3.13.13 -> v3.13.18): a decimal mark with no digits after it is
# rejected, and a zero UTC offset with microseconds is no longer folded into UTC. On a Python
# with those changes the comparison skips strings that reach them; PINNED_312 checks them
# against 3.12's answers on every version.
NEWER_PARSER = not _accepts("2026-06-01T00:00:00.+00:00")
VERSION_DEPENDENT = re.compile(r"[.,](?![0-9])|[+-]\d\d:?\d\d:?\d\d[.,]")
PINNED_312 = {
    "2026-06-01T00:00:00.+00:00": "2026-06-01T00:00:00+00:00|1780272000.0",
    "2026-06-01T00:00,+00:00": "2026-06-01T00:00:00+00:00|1780272000.0",
    "2026-06-01T00:00:00.": "!",
    "2026-06-01T00:00:00+00:00:00.000001": "2026-06-01T00:00:00+00:00|1780272000.0",
}


def _py_iso(s: str) -> str:
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return "!"
    return f"{d.isoformat()}|{repr(d.timestamp()) if d.tzinfo else 'naive'}"


def test_js_fromisoformat_and_json_match_python(replayed):
    cases, _, js = replayed
    for s, got in zip(cases["isos"], js["isos"]):
        if s in PINNED_312:
            assert got == PINNED_312[s], s
            if not NEWER_PARSER:
                assert _py_iso(s) == PINNED_312[s], s          # the pins are what 3.12 says
        elif not (NEWER_PARSER and VERSION_DEPENDENT.search(s)):
            assert got == _py_iso(s), s
    if sys.version_info >= (3, 12):
        # Fuzzed strings reach corners where 3.11's parser differs; the server runs 3.12.
        for s, got in zip(cases["fuzz_isos"], js["fuzz_isos"]):
            if not (NEWER_PARSER and VERSION_DEPENDENT.search(s)):
                assert got == _py_iso(s), repr(s)
    for s, got in zip(cases["jsons"], js["jsons"]):
        try:
            want = canonical_json(json.loads(s)).decode()
        except (ValueError, UnicodeEncodeError):
            want = "!"
        assert got == want, s


def test_js_parse_timestamp_matches_python(replayed):
    """Record times go through registry.parse_timestamp (one format, the same on every Python;
    docs/trust-registry.md §4.4), so the port is compared on every Python, with no skips."""
    from framemark.registry import RegistryError, parse_timestamp

    cases, _, js = replayed
    assert len(js["stamps"]) == len(cases["stamps"])
    accepted = 0
    for s, got in zip(cases["stamps"], js["stamps"]):
        try:
            d = parse_timestamp(s)
        except RegistryError:
            want = "!"
        else:
            try:
                want = f"{d.isoformat()}|{d.timestamp()!r}"
            except (OverflowError, ValueError):
                want = "!overflow"
            accepted += 1
        if want == "!overflow":
            continue                                    # year-1 edge: Python can't take a timestamp
        assert got == want, repr(s)
    assert accepted >= 20                               # the comparison isn't vacuous


def test_generated_logs_exercise_every_record_type():
    """The fuzzer is only worth something if it reaches every branch of apply_entry with valid
    records, and rejects plenty too."""
    cases, _ = _cases()
    accepted, rejected = set(), 0
    for log in _reference(cases)["logs"]:
        rejected += sum(not s["ok"] for s in log["steps"])
    for log in cases["logs"]:
        state, idx = None, 0
        for leaf_b64 in log["leaves"]:
            leaf = base64.b64decode(leaf_b64)
            try:
                state = apply_entry(state, leaf, idx)
            except Exception:  # noqa: BLE001
                continue
            idx += 1
            accepted.add(parse_entry(leaf)["record"]["type"])
    assert accepted == set(registry.RECORD_TYPES), set(registry.RECORD_TYPES) - accepted
    assert rejected > 200


@needs_node
def test_js_replay_accepts_and_rejects_the_same_entries(replayed):
    cases, ref, js = replayed
    for n, (r, j) in enumerate(zip(ref["logs"], js["logs"])):
        for i, (a, b) in enumerate(zip(r["steps"], j["steps"])):
            assert a["ok"] == b["ok"], (n, i, a, b, base64.b64decode(cases["logs"][n]["leaves"][i])[:600])
            if a["ok"]:
                assert a["state"] == b["state"], (n, i)
                assert a["evals"] == b["evals"], (n, i)
            else:
                # A RegistryError in Python is one in JS: the same rule refused it.
                assert (a["error"] == "RegistryError") == (b["error"] == "RegistryError"), (n, i, a, b)


@needs_node
def test_js_evaluate_key_gives_the_same_status(replayed):
    _, ref, js = replayed
    total = 0
    for n, (r, j) in enumerate(zip(ref["logs"], js["logs"])):
        assert len(r["evals"]) == len(j["evals"]), n
        for i, (a, b) in enumerate(zip(r["evals"], j["evals"])):
            assert a == b, (n, i)
            total += 1
    assert total > 5000


@needs_node
def test_js_check_anchor_agrees(replayed):
    _, ref, js = replayed
    seen_ok = 0
    for n, (r, j) in enumerate(zip(ref["logs"], js["logs"])):
        for a, b in zip(r["anchors"], j["anchors"]):
            assert a["ok"] == b["ok"], (n, a, b)
            if a["ok"]:
                assert a["value"] == b["value"]
                seen_ok += 1
            else:
                assert (a["error"] == "RegistryError") == (b["error"] == "RegistryError"), (n, a, b)
    assert seen_ok > 3


@needs_node
def test_js_creator_ids_match(replayed):
    cases, ref, js = replayed
    for cid, a, b in zip(cases["ids"], ref["ids"], js["ids"]):
        assert (a["norm"].startswith("!"), a["norm"]) == (b["norm"].startswith("!"), b["norm"]) \
            or (a["norm"].startswith("!") and b["norm"].startswith("!")), cid
        assert a["skeleton"] == b["skeleton"], cid
