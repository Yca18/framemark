"""Abuse cases for the shared state machine: every record ``apply_entry`` must refuse, and every
anchor ``check_anchor`` must refuse (docs §4.2, §4.6).

The server and every client replay the log with this code, so a check missing here is missing
everywhere.  Each case builds a record a forger, a replayer or a buggy registry could produce
and asserts it is rejected for the stated reason, not by accident (a KeyError, a typo).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest

from framemark.keys import CreatorKey
from framemark.registry import (
    AnchorIdentityNotFresh,
    RegistryError,
    anchor_proof,
    anchor_tree,
    apply_entry,
    check_anchor,
    make_add_key,
    make_anchor,
    make_attest,
    make_entry,
    make_log_reverify,
    make_register,
    make_resolve_dispute,
    make_revoke,
    make_revoke_attest,
    make_rotate,
    make_veto,
    parse_entry,
    sign_record,
)
from framemark.translog import key_id_for

CID = "example.com"
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _kid(key: CreatorKey) -> str:
    return key_id_for(key.public_key.to_base64())


def _proof(key: CreatorKey, cid: str = CID) -> dict:
    return {"method": "dns", "key_id": _kid(key), "name": f"_framemark.{cid}", "value": "x"}


@dataclass
class Log:
    """A creator's log, built like the server builds it: (index, leaf) in order."""
    key: CreatorKey = field(default_factory=CreatorKey.generate)
    leaves: list[tuple[int, bytes]] = field(default_factory=list)
    state: object = None

    def __post_init__(self) -> None:
        self.add(make_register(CID, self.key), proof=_proof(self.key), at=T0)

    @property
    def head(self) -> str:
        return self.state.head

    def leaf(self, submission: dict, *, proof: dict | None = None, at: datetime | None = None) -> bytes:
        return make_entry(submission, proof=proof, logged_at=(at or T0 + timedelta(minutes=len(self.leaves)))
                          .isoformat())

    def add(self, submission: dict, *, proof: dict | None = None, at: datetime | None = None) -> bytes:
        leaf = self.leaf(submission, proof=proof, at=at)
        idx = len(self.leaves)
        self.state = apply_entry(self.state, leaf, idx)
        self.leaves.append((idx, leaf))
        return leaf

    def reject(self, submission: dict, match: str, *, proof: dict | None = None,
               at: datetime | None = None, state: object = "current") -> None:
        leaf = self.leaf(submission, proof=proof, at=at)
        with pytest.raises(RegistryError, match=match):
            apply_entry(self.state if state == "current" else state, leaf, len(self.leaves))


def _forge(submission: dict, signer_kid: str, forger: CreatorKey) -> dict:
    """Replace the signature listed under ``signer_kid`` with one by ``forger`` (wrong signer)."""
    sigs = []
    for s in submission["signatures"]:
        if s["key_id"] == signer_kid:
            s = {"key_id": signer_kid, "sig": sign_record(submission["record"], forger)["sig"]}
        sigs.append(s)
    return {**submission, "signatures": sigs}


def _edit(submission: dict, **changes) -> dict:
    """Change record fields after signing (tampering): signatures no longer cover the record."""
    return {**submission, "record": {**submission["record"], **changes}}


def _resign(record: dict, *keys: CreatorKey) -> dict:
    return {"record": record, "signatures": [sign_record(record, k) for k in keys]}


# ---------------------------------------------------------------------------
# Entry framing and creator binding
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("leaf,match", [
    (b"\xff\xfe", "not valid JSON"),
    (b"{not json", "not valid JSON"),
    (b"[]", "unsupported entry version"),
    (json.dumps({"v": 999, "record": {}, "signatures": []}).encode(), "unsupported entry version"),
    (json.dumps({"v": 1, "record": "x", "signatures": []}).encode(), "missing record or signatures"),
    (json.dumps({"v": 1, "record": {}, "signatures": {}}).encode(), "missing record or signatures"),
])
def test_malformed_leaf_is_rejected(leaf, match):
    with pytest.raises(RegistryError, match=match):
        parse_entry(leaf)
    with pytest.raises(RegistryError, match=match):
        apply_entry(None, leaf, 0)


def test_unknown_record_type_is_rejected():
    log = Log()
    log.reject(_resign({"type": "transfer_ownership", "creator_id": CID, "prev": log.head}, log.key),
               "unknown record type")


def test_non_canonical_creator_id_is_rejected():
    k = CreatorKey.generate()
    sub = make_register(CID, k)
    sub = _resign({**sub["record"], "creator_id": "Example.COM"}, k)
    with pytest.raises(RegistryError, match="canonical form"):
        apply_entry(None, make_entry(sub, proof=_proof(k), logged_at=T0.isoformat()), 0)


def test_entry_for_another_creator_cannot_extend_this_chain():
    log, other = Log(), CreatorKey.generate()
    sub = make_register("other.example", other, prev=log.head)
    log.reject(sub, "different creator", proof=_proof(other, "other.example"))


@pytest.mark.parametrize("logged_at", ["", "yesterday", None])
def test_entry_without_a_valid_logged_at_is_rejected(logged_at):
    log = Log()
    sub = make_add_key(CID, log.key, CreatorKey.generate(), prev=log.head)
    leaf = json.loads(make_entry(sub, proof=None, logged_at="x"))
    leaf["logged_at"] = logged_at
    with pytest.raises(RegistryError, match="no valid logged_at"):
        apply_entry(log.state, json.dumps(leaf).encode(), 1)


def test_replayed_record_is_rejected_by_prev():
    log, k2 = Log(), CreatorKey.generate()
    sub = make_add_key(CID, log.key, k2, prev=log.head)
    log.add(sub)
    log.reject(sub, "prev does not match")


# ---------------------------------------------------------------------------
# Wrong signer / tampered records
# ---------------------------------------------------------------------------

def test_add_key_with_forged_authorising_signature_is_rejected():
    log, new, forger = Log(), CreatorKey.generate(), CreatorKey.generate()
    sub = make_add_key(CID, log.key, new, prev=log.head)
    log.reject(_forge(sub, _kid(log.key), forger), "invalid signature by the authorising key")


def test_add_key_not_signed_by_the_new_key_is_rejected():
    log, new, forger = Log(), CreatorKey.generate(), CreatorKey.generate()
    sub = make_add_key(CID, log.key, new, prev=log.head)
    log.reject(_forge(sub, _kid(new), forger), "add_key must also be signed by the new key")


def test_add_key_edited_after_signing_is_rejected():
    log, new, swapped = Log(), CreatorKey.generate(), CreatorKey.generate()
    sub = make_add_key(CID, log.key, new, prev=log.head)
    log.reject(_edit(sub, public_key_b64=swapped.public_key.to_base64()), "invalid signature")


def test_add_key_with_a_naive_or_past_expiry_is_rejected():
    log = Log()
    for exp, match in [("soon", "ISO-8601"), ("2026-06-01T00:00:00", "timezone-aware"),
                       ((T0 - timedelta(days=1)).isoformat(), "after the entry is logged")]:
        sub = make_add_key(CID, log.key, CreatorKey.generate(), prev=log.head, expires_at=exp)
        log.reject(sub, match)


def test_rotate_signed_only_by_the_old_key_is_rejected():
    log, new, forger = Log(), CreatorKey.generate(), CreatorKey.generate()
    sub = make_rotate(CID, log.key, new, prev=log.head)
    log.reject(_forge(sub, _kid(new), forger), "rotate must also be signed by the new key")


def test_revoke_signed_by_a_stranger_is_rejected():
    log, stranger = Log(), CreatorKey.generate()
    log.reject(make_revoke(CID, stranger, _kid(log.key), reason="compromised", prev=log.head),
               "signed by the key itself or an active key")


def test_attest_with_a_forged_attester_signature_is_rejected():
    log, attester, forger = Log(), CreatorKey.generate(), CreatorKey.generate()
    sub = make_attest(CID, attester, {"level": "organization", "name": "Example Inc"}, prev=log.head)
    log.reject(_forge(sub, _kid(attester), forger), "attest must be signed by the attester")


@pytest.mark.parametrize("expires_at", ["next week", 12])
def test_attest_with_an_unreadable_expiry_is_rejected(expires_at):
    log, attester = Log(), CreatorKey.generate()
    sub = make_attest(CID, attester, {"level": "organization", "name": "Example Inc"}, prev=log.head,
                      expires_at=expires_at)
    log.reject(sub, "ISO-8601")


def test_revoke_attest_of_a_missing_or_withdrawn_attestation_is_rejected():
    log, attester = Log(), CreatorKey.generate()
    log.reject(make_revoke_attest(CID, attester, 99, prev=log.head), "no such active attestation")
    log.add(make_attest(CID, attester, {"level": "person", "name": "Ann"}, prev=log.head))
    att_index = len(log.leaves) - 1
    log.add(make_revoke_attest(CID, attester, att_index, prev=log.head))
    log.reject(make_revoke_attest(CID, attester, att_index, prev=log.head), "no such active attestation")


# ---------------------------------------------------------------------------
# Records for creators that don't exist yet
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("build,match", [
    (lambda k: make_add_key(CID, k, CreatorKey.generate(), prev=None), "register before adding keys"),
    (lambda k: make_rotate(CID, k, CreatorKey.generate(), prev=None), "register before rotating"),
    (lambda k: make_revoke(CID, k, _kid(k), reason="compromised", prev=None), "not registered"),
    (lambda k: make_veto(CID, k, 0, prev=None), "not registered"),
    (lambda k: make_attest(CID, k, {"level": "person", "name": "A"}, prev=None), "not registered"),
    (lambda k: make_revoke_attest(CID, k, 0, prev=None), "not registered"),
    (lambda k: make_log_reverify(CID, _kid(k), "ok", prev=None), "not registered"),
    (lambda k: make_resolve_dispute(CID, k, action="activate", public_key_b64=k.public_key.to_base64(),
                                    dispute_id="d1", reason="stolen", summary="s", prev=None),
     "not registered"),
])
def test_records_before_registration_are_rejected(build, match):
    k = CreatorKey.generate()
    with pytest.raises(RegistryError, match=match):
        apply_entry(None, make_entry(build(k), proof=None, logged_at=T0.isoformat()), 0)


def test_new_creator_cannot_supersede_anything():
    k = CreatorKey.generate()
    sub = make_register(CID, k, supersedes=[{"key_id": "00" * 32, "reason": "compromised"}])
    with pytest.raises(RegistryError, match="nothing to supersede"):
        apply_entry(None, make_entry(sub, proof=_proof(k), logged_at=T0.isoformat()), 0)


# ---------------------------------------------------------------------------
# Key lifecycle: no double-ending, no unknown keys, no made-up reasons
# ---------------------------------------------------------------------------

def test_revoke_of_an_unknown_key_is_rejected():
    log = Log()
    log.reject(make_revoke(CID, log.key, "ab" * 32, reason="compromised", prev=log.head), "unknown key")


def test_revoke_with_a_made_up_reason_is_rejected():
    log = Log()
    log.reject(make_revoke(CID, log.key, _kid(log.key), reason="because", prev=log.head),
               "reason must be one of")


def test_revoked_key_cannot_be_revoked_again():
    log, k2 = Log(), CreatorKey.generate()
    log.add(make_add_key(CID, log.key, k2, prev=log.head))
    log.add(make_revoke(CID, log.key, _kid(k2), reason="compromised", prev=log.head))
    log.reject(make_revoke(CID, log.key, _kid(k2), reason="compromised", prev=log.head), "already revoked")


def test_retired_key_cannot_be_retired_again():
    log, k2 = Log(), CreatorKey.generate()
    log.add(make_add_key(CID, log.key, k2, prev=log.head))
    log.add(make_revoke(CID, log.key, _kid(k2), reason="superseded", prev=log.head))
    log.reject(make_revoke(CID, log.key, _kid(k2), reason="superseded", prev=log.head), "already retired")


def test_retired_key_cannot_authorise_new_keys():
    log, k2 = Log(), CreatorKey.generate()
    old = log.key
    log.add(make_rotate(CID, old, k2, prev=log.head))
    log.reject(make_add_key(CID, old, CreatorKey.generate(), prev=log.head), "not an active key")


def test_proof_only_reregistration_cannot_supersede_unknown_keys_or_use_made_up_reasons():
    log, claimant = Log(), CreatorKey.generate()
    for sup, match in [({"key_id": "cd" * 32}, "unknown or already revoked"),
                       ({"key_id": _kid(log.key), "reason": "because"}, "reason must be one of")]:
        log.reject(make_register(CID, claimant, prev=log.head, supersedes=[sup]), match,
                   proof=_proof(claimant))


def test_veto_of_a_pending_index_that_does_not_exist_is_rejected():
    log = Log()
    log.reject(make_veto(CID, log.key, 42, prev=log.head), "no such pending re-registration")


# ---------------------------------------------------------------------------
# Re-verification records
# ---------------------------------------------------------------------------

def test_reverify_with_an_unknown_result_is_rejected():
    log = Log()
    log.reject(make_log_reverify(CID, _kid(log.key), "maybe", prev=log.head), "result must be one of")


def test_failed_reverify_must_carry_evidence():
    log = Log()
    log.reject(make_log_reverify(CID, _kid(log.key), "failed", prev=log.head), "failure evidence",
               proof={"method": "dns"})


def test_passing_reverify_must_carry_a_proof_for_this_key():
    log, other = Log(), CreatorKey.generate()
    log.reject(make_log_reverify(CID, _kid(log.key), "ok", prev=log.head), "domain proof evidence")
    log.reject(make_log_reverify(CID, _kid(log.key), "ok", prev=log.head), "different key",
               proof=_proof(other))


# ---------------------------------------------------------------------------
# Anchors: refused records
# ---------------------------------------------------------------------------

def _anchor_sub(key: CreatorKey, n: int = 1) -> tuple[dict, list[bytes]]:
    digests = [bytes([i]) * 32 for i in range(1, n + 1)]
    return make_anchor(CID, key, digests), digests


@pytest.mark.parametrize("change,match", [
    ({"root": "AB" * 32}, "64 lowercase hex"),
    ({"root": "ab" * 31}, "64 lowercase hex"),
    ({"root": 7}, "64 lowercase hex"),
    ({"size": 0}, "anchor size must be"),
    ({"size": True}, "anchor size must be"),
    ({"size": "1"}, "anchor size must be"),
    ({"size": 10**9}, "anchor size must be"),
])
def test_anchor_with_a_malformed_batch_is_rejected(change, match):
    log = Log()
    sub, _ = _anchor_sub(log.key)
    log.reject(_resign({**sub["record"], **change}, log.key), match)


def test_anchor_without_a_valid_logged_at_is_rejected():
    log = Log()
    sub, _ = _anchor_sub(log.key)
    leaf = json.loads(make_entry(sub, proof=None, logged_at="x"))
    leaf["logged_at"] = "not a time"
    with pytest.raises(RegistryError, match="no valid logged_at"):
        apply_entry(log.state, json.dumps(leaf).encode(), 1)


def test_anchor_by_a_stranger_or_with_a_forged_signature_is_rejected():
    log, stranger = Log(), CreatorKey.generate()
    sub, _ = _anchor_sub(stranger)
    log.reject(sub, "active or delegated")
    sub, _ = _anchor_sub(log.key)
    log.reject(_forge(sub, _kid(log.key), stranger), "signed by the named key")


@pytest.mark.parametrize("digests,match", [
    ([], "at least one seal"),
    ([b"\x01" * 31], "32-byte"),
    (["ab" * 32], "32-byte"),
])
def test_anchor_tree_refuses_bad_seal_lists(digests, match):
    with pytest.raises(RegistryError, match=match):
        anchor_tree(digests)


# ---------------------------------------------------------------------------
# check_anchor: what a client accepts as proof of a signing time
# ---------------------------------------------------------------------------

def _anchored_log(anchor_at: datetime, *, later: bool = True) -> tuple[Log, int, bytes, list[bytes]]:
    """register at T0, an anchor logged at ``anchor_at``, then (``later``) an add_key at T0+2h."""
    log = Log()
    sub, digests = _anchor_sub(log.key, 2)
    anchor_leaf = log.add(sub, at=anchor_at)
    anchor_index = len(log.leaves) - 1
    if later:
        log.add(make_add_key(CID, log.key, CreatorKey.generate(), prev=log.head), at=T0 + timedelta(hours=2))
    return log, anchor_index, anchor_leaf, digests


def _chain(log: Log, anchor_index: int) -> list[tuple[int, bytes]]:
    return [(i, leaf) for i, leaf in log.leaves if i != anchor_index]


def _check(log, anchor_index, anchor_leaf, digests, *, seal=0, chain=None, **kw):
    return check_anchor(_chain(log, anchor_index) if chain is None else chain, anchor_index, anchor_leaf,
                        digests[seal], seal, anchor_proof(digests, seal), log.key.public_key.to_base64(),
                        **kw)


def test_check_anchor_accepts_a_genuine_anchor():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    info = _check(log, i, leaf, digests, seal=1, checkpoint_time=int((T0 + timedelta(hours=3)).timestamp()))
    assert info.index == i and info.seal_hash == digests[1].hex()


def test_check_anchor_refuses_an_anchor_backdated_before_the_previous_entry():
    """A registry that lies about ``logged_at`` to make a seal look older than a revocation."""
    log, i, leaf, digests = _anchored_log(T0 - timedelta(days=30), later=False)
    with pytest.raises(RegistryError, match="out of order"):
        _check(log, i, leaf, digests)


def test_check_anchor_refuses_an_anchor_dated_after_the_next_entry():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=5))
    with pytest.raises(RegistryError, match="out of order"):
        _check(log, i, leaf, digests)


def test_check_anchor_refuses_an_anchor_dated_after_the_tree_head():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1), later=False)
    with pytest.raises(RegistryError, match="after the tree head"):
        _check(log, i, leaf, digests, checkpoint_time=int(T0.timestamp()))


def test_check_anchor_refuses_an_anchor_index_that_is_a_chain_entry():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    with pytest.raises(RegistryError, match="collides"):
        _check(log, i, leaf, digests, chain=log.leaves)


def test_check_anchor_refuses_an_anchor_before_registration():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    with pytest.raises(RegistryError, match="precedes the creator's registration"):
        check_anchor([(i + 1, leaf) for _, leaf in log.leaves[:1]], i, leaf, digests[0], 0,
                     anchor_proof(digests, 0), log.key.public_key.to_base64())


def test_check_anchor_refuses_a_chain_record_passed_off_as_an_anchor():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    add_key_index, add_key_leaf = log.leaves[-1]
    with pytest.raises(RegistryError, match="not an anchor for this creator"):
        check_anchor(log.leaves[:1], add_key_index, add_key_leaf, digests[0], 0,
                     anchor_proof(digests, 0), log.key.public_key.to_base64())


def test_check_anchor_refuses_a_seal_outside_the_batch_or_a_tampered_batch_proof():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    pub = log.key.public_key.to_base64()
    with pytest.raises(RegistryError, match="not in the anchored batch"):
        check_anchor(_chain(log, i), i, leaf, b"\x09" * 32, 0, anchor_proof(digests, 0), pub)
    bad = [bytes([anchor_proof(digests, 0)[0][0] ^ 1]) + anchor_proof(digests, 0)[0][1:]]
    with pytest.raises(RegistryError, match="not in the anchored batch"):
        check_anchor(_chain(log, i), i, leaf, digests[0], 0, bad, pub)
    with pytest.raises(RegistryError, match="not in the anchored batch"):
        check_anchor(_chain(log, i), i, leaf, digests[0], 1, anchor_proof(digests, 0), pub)


def test_check_anchor_refuses_another_key_of_the_same_creator():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    with pytest.raises(RegistryError, match="different key than the seal"):
        check_anchor(_chain(log, i), i, leaf, digests[0], 0, anchor_proof(digests, 0),
                     CreatorKey.generate().public_key.to_base64())


def test_check_anchor_refuses_an_anchor_logged_once_the_identity_lapsed():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(days=400), later=False)
    with pytest.raises(AnchorIdentityNotFresh):
        _check(log, i, leaf, digests)


def test_tampered_anchor_leaf_fails_its_signature():
    log, i, leaf, digests = _anchored_log(T0 + timedelta(hours=1))
    entry = json.loads(leaf)
    entry["record"]["root"] = anchor_tree([b"\x07" * 32]).root().hex()
    with pytest.raises(RegistryError, match="signed by the named key"):
        _check(log, i, json.dumps(entry).encode(), digests)
