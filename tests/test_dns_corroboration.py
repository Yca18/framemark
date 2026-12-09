"""A DNS proof needs independent perspectives to agree (framemark.dns_lookup.corroborated_txt):
the domain's own nameservers and public DNS-over-HTTPS resolvers. One spoofed or hijacked path,
or one poisoned resolver, can't prove a domain on its own."""

from __future__ import annotations

import pytest

from framemark import dns_lookup, registry
from framemark.keys import CreatorKey
from framemark.registry import DomainProofChecker, DomainProofError

CID = "example.com"
NAME = "_framemark.example.com"
URLS = ["https://doh-a.test/dns-query", "https://doh-b.test/resolve"]


def _record(key):
    return registry.dns_record_value(registry.key_id_for(key.public_key.to_base64()))


def _lookup(auth, a, b, need=2):
    answers = {URLS[0]: a, URLS[1]: b}

    def doh(name, url):
        v = answers[url]
        if isinstance(v, Exception):
            raise v
        return v
    return dns_lookup.corroborated_txt(NAME, need=need, urls=URLS, authoritative=lambda n: auth, doh=doh)


def test_two_perspectives_agreeing_is_enough():
    assert _lookup(["v"], ["v"], []) == ["v"]
    assert _lookup(None, ["v"], ["v"]) == ["v"]            # no dnspython: both resolvers agree
    assert _lookup(["v"], [], ["v"]) == ["v"]


def test_one_perspective_alone_is_not_enough():
    got = _lookup(["forged"], [], [])
    assert got == [] and got.partial == {"forged": [dns_lookup.AUTHORITATIVE]}
    assert _lookup(None, ["v"], RuntimeError("down")) == []  # the other resolver failing doesn't help


def test_whitespace_is_normalised_before_comparing():
    assert _lookup(["framemark-v1  key=abc"], ["framemark-v1 key=abc"], []) == ["framemark-v1 key=abc"]


def test_quorum_from_the_environment(monkeypatch):
    monkeypatch.setenv("FRAMEMARK_DNS_QUORUM", "3")
    assert dns_lookup.quorum() == 3
    for bad in ("0", "-1", "x"):
        monkeypatch.setenv("FRAMEMARK_DNS_QUORUM", bad)
        with pytest.raises(ValueError):
            dns_lookup.quorum()


def test_doh_urls_setting(monkeypatch):
    monkeypatch.delenv("FRAMEMARK_DOH_URLS", raising=False)
    monkeypatch.delenv("FRAMEMARK_DOH_URL", raising=False)
    assert dns_lookup.doh_urls() == list(dns_lookup.DEFAULT_DOH_URLS)
    monkeypatch.setenv("FRAMEMARK_DOH_URL", "https://mine.test/q")     # the older single setting
    assert dns_lookup.doh_urls() == ["https://mine.test/q", *dns_lookup.DEFAULT_DOH_URLS[1:]]
    monkeypatch.setenv("FRAMEMARK_DOH_URLS", "https://a.test/q, https://b.test/q")
    assert dns_lookup.doh_urls() == ["https://a.test/q", "https://b.test/q"]


def test_check_explains_a_record_seen_in_one_place_only():
    key = CreatorKey.generate()
    want = _record(key)
    checker = DomainProofChecker(txt_lookup=lambda n: _lookup([want], [], []),
                                 http_get=lambda u: (404, b""))
    with pytest.raises(DomainProofError, match="has the record at the domain's nameservers but not yet at doh-a.test, doh-b.test"):
        checker.check(CID, key.public_key.to_base64(), "dns")
    ok = DomainProofChecker(txt_lookup=lambda n: _lookup([want], [want], []), http_get=lambda u: (404, b""))
    assert ok.check(CID, key.public_key.to_base64(), "dns")["value"] == want
