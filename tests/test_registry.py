"""Registry records, the shared state machine, identifiers and domain proofs."""

import json

import pytest

from framemark.keys import CreatorKey
from datetime import datetime, timedelta, timezone

from framemark.registry import (
    RECOVERY_DELAY,
    make_veto,
    DomainProofChecker,
    DomainProofError,
    KeyStatus,
    RegistryError,
    apply_entry,
    challenge,
    make_add_key,
    make_entry,
    make_register,
    make_revoke,
    make_rotate,
    normalize_creator_id,
    skeleton,
)
from framemark.translog import key_id_for

CID = "example.com"


def _kid(key: CreatorKey) -> str:
    return key_id_for(key.public_key.to_base64())


def _proof(key: CreatorKey) -> dict:
    return {"method": "dns", "key_id": _kid(key), "name": f"_framemark.{CID}", "value": "x"}


class Chain:
    """Applies entries in order like the server does."""

    def __init__(self):
        self.state = None
        self.index = 0

    def apply(self, submission, proof=None, at=None):
        leaf = make_entry(submission, proof=proof, logged_at=at.isoformat() if at else None)
        self.state = apply_entry(self.state, leaf, self.index)
        self.index += 1
        return self.state

    @property
    def head(self):
        return self.state.head if self.state else None


# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("Example.COM", "example.com"),
    ("news.example.com.", "news.example.com"),
    ("  example.co.uk ", "example.co.uk"),
])
def test_normalize_accepts_domains(raw, expected):
    assert normalize_creator_id(raw) == expected


@pytest.mark.parametrize("bad", [
    "alice", "exämple.com", "xn--exmple-cua.com", "-bad.com", "a..com", "1.2.3.4", "a" * 64 + ".com",
    "exa mple.com",
])
def test_normalize_rejects(bad):
    with pytest.raises(RegistryError):
        normalize_creator_id(bad)


def test_skeleton_flags_lookalikes():
    assert skeleton("nytimes.com") == skeleton("nyt1mes.com") == skeleton("nytirnes.com")
    assert skeleton("example.com") != skeleton("examples.com")


def test_challenge_contents():
    key = CreatorKey.generate()
    ch = challenge("Example.com", key.public_key.to_base64())
    assert ch["creator_id"] == CID
    assert ch["dns"] == {"name": "_framemark.example.com", "type": "TXT",
                         "value": f"framemark-v1 key={_kid(key)}"}
    assert ch["well_known"]["url"] == "https://example.com/.well-known/framemark.json"
    assert ch["well_known"]["body"]["public_key_b64"] == key.public_key.to_base64()


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

def test_register_then_rotate_then_revoke():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    s = c.apply(make_register(CID, k1), proof=_proof(k1))
    assert [k.key_id for k in s.active_keys()] == [_kid(k1)]
    assert s.proof_methods == ["dns"]

    s = c.apply(make_rotate(CID, k1, k2, prev=c.head))
    assert s.keys[_kid(k1)].status == KeyStatus.RETIRED
    assert s.keys[_kid(k2)].status == KeyStatus.ACTIVE
    assert s.keys[_kid(k1)].ended_index == 1

    s = c.apply(make_revoke(CID, k2, _kid(k1), reason="compromised", prev=c.head,
                            compromised_since="2026-01-01T00:00:00+00:00"))
    assert s.keys[_kid(k1)].status == KeyStatus.REVOKED
    assert s.keys[_kid(k1)].compromised_since == "2026-01-01T00:00:00+00:00"
    assert s.entry_indexes == [0, 1, 2]


def test_register_requires_domain_proof_for_that_key():
    k = CreatorKey.generate()
    with pytest.raises(RegistryError, match="domain proof"):
        Chain().apply(make_register(CID, k), proof=None)
    with pytest.raises(RegistryError, match="different key"):
        Chain().apply(make_register(CID, k), proof=_proof(CreatorKey.generate()))


def test_register_requires_proof_of_possession():
    k, other = CreatorKey.generate(), CreatorKey.generate()
    sub = make_register(CID, k)
    sub["signatures"] = make_register(CID, other)["signatures"]
    with pytest.raises(RegistryError, match="signed by the key"):
        Chain().apply(sub, proof=_proof(k))


def test_tampered_record_fails_signature():
    k = CreatorKey.generate()
    sub = make_register(CID, k)
    sub["record"]["creator_id"] = "evil.com"
    with pytest.raises(RegistryError):
        Chain().apply(sub, proof=_proof(k))


def test_prev_chain_blocks_replay_and_stale_records():
    k1, k2, k3 = (CreatorKey.generate() for _ in range(3))
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1))
    stale_head = c.head
    rot = make_rotate(CID, k1, k2, prev=stale_head)
    c.apply(rot)
    with pytest.raises(RegistryError, match="prev"):
        c.apply(rot)  # replay
    with pytest.raises(RegistryError, match="prev"):
        c.apply(make_add_key(CID, k2, k3, prev=stale_head))
    with pytest.raises(RegistryError, match="prev"):
        c.apply(make_register(CID, k3), proof=_proof(k3))  # second "first" register


def test_rotate_needs_both_signatures_and_active_old_key():
    k1, k2, k3 = (CreatorKey.generate() for _ in range(3))
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1))
    sub = make_rotate(CID, k1, k2, prev=c.head)
    sub["signatures"] = sub["signatures"][:1]
    with pytest.raises(RegistryError, match="new key"):
        c.apply(sub)
    impostor = make_rotate(CID, k3, k2, prev=c.head)
    with pytest.raises(RegistryError, match="not an active key"):
        c.apply(impostor)


def test_add_key_for_second_device():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1))
    s = c.apply(make_add_key(CID, k1, k2, prev=c.head))
    assert {k.key_id for k in s.active_keys()} == {_kid(k1), _kid(k2)}
    assert s.active_keys()[0].key_id == _kid(k2)  # newest first


def test_revoked_key_cannot_return():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1))
    c.apply(make_add_key(CID, k1, k2, prev=c.head))
    c.apply(make_revoke(CID, k2, _kid(k1), reason="compromised", prev=c.head))
    with pytest.raises(RegistryError, match="already registered"):
        c.apply(make_add_key(CID, k2, k1, prev=c.head))


def test_revoke_by_outsider_rejected_and_retire_reason():
    k1, k2, outsider = (CreatorKey.generate() for _ in range(3))
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1))
    c.apply(make_add_key(CID, k1, k2, prev=c.head))
    with pytest.raises(RegistryError, match="signed by the key itself"):
        c.apply(make_revoke(CID, outsider, _kid(k1), reason="compromised", prev=c.head))
    s = c.apply(make_revoke(CID, k1, _kid(k1), reason="retired", prev=c.head))
    assert s.keys[_kid(k1)].status == KeyStatus.RETIRED
    # A retired key can later be marked compromised.
    s = c.apply(make_revoke(CID, k2, _kid(k1), reason="compromised", prev=c.head))
    assert s.keys[_kid(k1)].status == KeyStatus.REVOKED


T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _recovery(c, k1, k2, reason="lost", at=T0 + timedelta(hours=1)):
    return c.apply(make_register(CID, k2, prev=c.head, supersedes=[{"key_id": _kid(k1), "reason": reason}]),
                   proof=_proof(k2), at=at)


def test_proof_only_reregistration_is_time_locked():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    s = _recovery(c, k1, k2)
    # Nothing changes yet: the current owner keeps control.
    assert s.keys[_kid(k1)].status == KeyStatus.ACTIVE
    assert s.keys[_kid(k2)].status == KeyStatus.PENDING
    logged = T0 + timedelta(hours=1)
    assert s.pending[0]["effective_at"] == (logged + RECOVERY_DELAY).isoformat()
    assert s.identity()["pending"][0]["key_id"] == _kid(k2)
    early = s.settled(logged + RECOVERY_DELAY - timedelta(seconds=1))
    assert early.keys[_kid(k2)].status == KeyStatus.PENDING
    due = s.settled(logged + RECOVERY_DELAY)
    assert due.keys[_kid(k2)].status == KeyStatus.ACTIVE
    # "lost": whoever finds the key isn't the owner, so it becomes untrusted (not merely retired).
    assert due.keys[_kid(k1)].status == KeyStatus.REVOKED and due.keys[_kid(k1)].reason == "lost"
    assert due.pending == [] and due.proof_methods == ["dns", "dns"]


def test_pending_key_has_no_power_until_effective():
    k1, k2, k3 = (CreatorKey.generate() for _ in range(3))
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    _recovery(c, k1, k2, reason="compromised")
    head = c.head
    with pytest.raises(RegistryError, match="not an active key"):
        c.apply(make_add_key(CID, k2, k3, prev=head), at=T0 + timedelta(hours=2))
    with pytest.raises(RegistryError, match="signed by the key itself"):
        c.apply(make_revoke(CID, k2, _kid(k1), reason="compromised", prev=head), at=T0 + timedelta(hours=2))
    # A later entry logged after the delay sees the re-registration in effect.
    s = c.apply(make_add_key(CID, k2, k3, prev=head), at=T0 + timedelta(hours=1) + RECOVERY_DELAY)
    assert s.keys[_kid(k1)].status == KeyStatus.REVOKED      # superseded as compromised
    assert {k.key_id for k in s.active_keys()} == {_kid(k2), _kid(k3)}


def test_owner_veto_cancels_pending_registration():
    k1, attacker = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    _recovery(c, k1, attacker)
    with pytest.raises(RegistryError, match="not an active key"):
        c.apply(make_veto(CID, attacker, 1, prev=c.head), at=T0 + timedelta(hours=2))
    s = c.apply(make_veto(CID, k1, 1, prev=c.head), at=T0 + timedelta(hours=2))
    assert s.pending == []
    assert s.keys[_kid(attacker)].status == KeyStatus.REVOKED and s.keys[_kid(attacker)].reason == "vetoed"
    assert s.settled(T0 + timedelta(days=30)).keys[_kid(k1)].status == KeyStatus.ACTIVE


def test_veto_after_effective_time_is_too_late():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    _recovery(c, k1, k2)
    with pytest.raises(RegistryError):  # k1 was retired when the delay passed
        c.apply(make_veto(CID, k1, 1, prev=c.head), at=T0 + timedelta(hours=2) + RECOVERY_DELAY)


def test_only_one_pending_registration_at_a_time():
    k1, k2, k3 = (CreatorKey.generate() for _ in range(3))
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    _recovery(c, k1, k2)
    with pytest.raises(RegistryError, match="already pending"):
        _recovery(c, k1, k3, at=T0 + timedelta(hours=2))


def test_cosigned_reregistration_is_immediate():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    s = c.apply(make_register(CID, k2, prev=c.head, supersedes=[{"key_id": _kid(k1), "reason": "transferred"}],
                              co_signers=[k1]), proof=_proof(k2), at=T0 + timedelta(hours=1))
    assert s.pending == []
    # A transferred domain's previous keys are untrusted: the old owner could keep signing.
    assert s.keys[_kid(k2)].status == KeyStatus.ACTIVE and s.keys[_kid(k1)].status == KeyStatus.REVOKED


def test_reregistration_without_any_active_key_is_immediate():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1), at=T0)
    c.apply(make_revoke(CID, k1, _kid(k1), reason="compromised", prev=c.head), at=T0 + timedelta(hours=1))
    s = c.apply(make_register(CID, k2, prev=c.head), proof=_proof(k2), at=T0 + timedelta(hours=2))
    assert s.keys[_kid(k2)].status == KeyStatus.ACTIVE


def test_key_owner_enforces_one_creator_per_key():
    k = CreatorKey.generate()
    leaf = make_entry(make_register(CID, k), proof=_proof(k))
    with pytest.raises(RegistryError, match="another creator"):
        apply_entry(None, leaf, 0, key_owner=lambda kid: "other.com")


def test_state_roundtrip():
    k1, k2 = CreatorKey.generate(), CreatorKey.generate()
    c = Chain()
    c.apply(make_register(CID, k1), proof=_proof(k1))
    s = c.apply(make_rotate(CID, k1, k2, prev=c.head))
    from framemark.registry import CreatorState
    assert CreatorState.from_dict(json.loads(json.dumps(s.to_dict()))).to_dict() == s.to_dict()


# ---------------------------------------------------------------------------
# Domain proofs
# ---------------------------------------------------------------------------

def test_dns_proof():
    k = CreatorKey.generate()
    records = {"_framemark.example.com": ["v=spf1 -all", f"framemark-v1   key={_kid(k)}"]}
    checker = DomainProofChecker(txt_lookup=lambda n: records.get(n, []),
                                 http_get=lambda u: (404, b""))
    ev = checker.check(CID, k.public_key.to_base64())
    assert ev["method"] == "dns" and ev["key_id"] == _kid(k)
    with pytest.raises(DomainProofError):
        checker.check(CID, CreatorKey.generate().public_key.to_base64())


def test_dns_proof_error_names_the_key_it_found():
    """A record for a different key (the owner made a new key, or DNS still serves the old value)
    must say so, with both key ids, instead of claiming there is no record."""
    old, new = CreatorKey.generate(), CreatorKey.generate()
    checker = DomainProofChecker(txt_lookup=lambda n: [f"framemark-v1 key={_kid(old)}"],
                                 http_get=lambda u: (404, b""))
    with pytest.raises(DomainProofError) as e:
        checker.check(CID, new.public_key.to_base64(), "dns")
    msg = str(e.value)
    assert _kid(old)[:12] in msg and _kid(new)[:12] in msg
    assert "different key" in msg and "still be updating" in msg
    assert "no TXT record" not in msg


def test_dns_proof_error_without_any_framemark_record():
    k = CreatorKey.generate()
    checker = DomainProofChecker(txt_lookup=lambda n: ["v=spf1 -all"], http_get=lambda u: (404, b""))
    with pytest.raises(DomainProofError, match="no TXT record") as e:
        checker.check(CID, k.public_key.to_base64(), "dns")
    assert "different key" not in str(e.value)


@pytest.mark.parametrize("body_fn", [
    lambda b64: {"creator_id": CID, "public_key_b64": b64},                   # legacy format
    lambda b64: {"creator_id": CID, "keys": [{"public_key_b64": "old"}, {"public_key_b64": b64}]},
])
def test_well_known_proof(body_fn):
    k = CreatorKey.generate()
    b64 = k.public_key.to_base64()
    seen = []

    def http_get(url):
        seen.append(url)
        return 200, json.dumps(body_fn(b64)).encode()

    checker = DomainProofChecker(txt_lookup=lambda n: [], http_get=http_get)
    ev = checker.check(CID, b64)
    assert ev["method"] == "well-known"
    assert seen[-1] == "https://example.com/.well-known/framemark.json"
    assert len(ev["sha256"]) == 64


def test_well_known_rejects_other_creator_or_key():
    k = CreatorKey.generate()
    b64 = k.public_key.to_base64()
    checker = DomainProofChecker(
        txt_lookup=lambda n: [],
        http_get=lambda u: (200, json.dumps({"creator_id": "evil.com", "public_key_b64": b64}).encode()))
    with pytest.raises(DomainProofError, match="different creator_id"):
        checker.check(CID, b64, "well-known")
    checker = DomainProofChecker(txt_lookup=lambda n: [], http_get=lambda u: (500, b""))
    with pytest.raises(DomainProofError, match="HTTP 500"):
        checker.check(CID, b64)
