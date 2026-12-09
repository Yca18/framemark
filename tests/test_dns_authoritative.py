"""Domain proofs ask the domain's own nameservers (framemark.dns_lookup.authoritative_txt).

Public resolvers cache a TXT record for its TTL (often hours), so an owner who just changed it
kept failing the check. Asking the authoritative nameservers sees the change as soon as one of
them has it. The answers are united: a half-updated set of nameservers still passes, and every
one of them is the domain owner's. Nameservers on private or internal addresses are never
queried (a domain must not be able to aim the registry at internal hosts), and when nothing
authoritative answers, the lookup falls back to the public-resolver path."""

from __future__ import annotations

import types

import pytest

dns = pytest.importorskip("dns")
import dns.message  # noqa: E402
import dns.rcode  # noqa: E402
import dns.rrset  # noqa: E402

from framemark import dns_lookup  # noqa: E402
from framemark import registry  # noqa: E402

NAME = "_framemark.example.com"
OLD = "framemark-v1 key=" + "a" * 64
NEW = "framemark-v1 key=" + "b" * 64


class FakeResolver:
    """Recursive answers: NS for the zone, A/AAAA for each nameserver."""

    def __init__(self, ns: dict[str, list[str]], addrs: dict[str, list[str]]):
        self.ns, self.addrs, self.calls = ns, addrs, []

    def resolve(self, name, rtype):
        name = str(name).rstrip(".")
        self.calls.append((name, rtype))
        if rtype == "NS" and name in self.ns:
            return [types.SimpleNamespace(target=t + ".") for t in self.ns[name]]
        if rtype in ("A", "AAAA"):
            got = [a for a in self.addrs.get(name, []) if (":" in a) == (rtype == "AAAA")]
            if got:
                return [types.SimpleNamespace(address=a) for a in got]
        raise RuntimeError(f"no {rtype} for {name}")


def _answer(query, *texts, rcode=dns.rcode.NOERROR, cname=None):
    resp = dns.message.make_response(query)
    resp.set_rcode(rcode)
    if cname:
        resp.answer.append(dns.rrset.from_text(query.question[0].name, 300, "IN", "CNAME", cname))
    if texts:
        resp.answer.append(dns.rrset.from_text(query.question[0].name, 300, "IN", "TXT",
                                               *[f'"{t}"' for t in texts]))
    return resp


def _servers(by_ip: dict[str, object]):
    """A query function: each IP answers with its texts (a tuple), raises, or is missing."""
    asked = []

    def query(msg, ip):
        asked.append(ip)
        spec = by_ip.get(ip)
        if spec is None or isinstance(spec, Exception):
            raise spec or OSError("timeout")
        return spec(msg) if callable(spec) else _answer(msg, *spec)
    return query, asked


ZONE = {"example.com": ["ns1.dns.test", "ns2.dns.test", "ns3.dns.test"]}
ADDRS = {"ns1.dns.test": ["203.0.113.10"],                     # RFC 5737 documentation ranges
         "ns2.dns.test": ["198.51.100.20"], "ns3.dns.test": ["8.8.4.4"]}


@pytest.fixture(autouse=True)
def public_test_ranges(monkeypatch):
    """The RFC 5737 documentation ranges count as public here; real private ranges stay private."""
    real = dns_lookup._is_public

    def is_public(ip):
        return ip.startswith(("203.0.113.", "198.51.100.")) or real(ip)
    monkeypatch.setattr(dns_lookup, "_is_public", is_public)


def test_reads_every_nameserver_and_unites_the_answers():
    # Mid-update: one server has the new value, the others still the old one (the vznary.io case).
    query, asked = _servers({"203.0.113.10": (NEW,), "198.51.100.20": (OLD,), "8.8.4.4": (OLD,)})
    got = dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(ZONE, ADDRS), query=query)
    assert got == sorted({NEW, OLD})
    assert sorted(asked) == ["198.51.100.20", "203.0.113.10", "8.8.4.4"]


def test_finds_the_zone_by_walking_up_the_name():
    zone = {"example.co.uk": ["ns1.dns.test"]}
    query, _ = _servers({"203.0.113.10": (NEW,)})
    r = FakeResolver(zone, ADDRS)
    assert dns_lookup.authoritative_txt("_framemark.example.co.uk", resolver=r, query=query) == [NEW]
    assert ("_framemark.example.co.uk", "NS") in r.calls and ("example.co.uk", "NS") in r.calls


def test_joins_multi_string_txt_records():
    query, _ = _servers({"203.0.113.10": _multi})
    got = dns_lookup.authoritative_txt(NAME, resolver=FakeResolver({"example.com": ["ns1.dns.test"]}, ADDRS),
                                       query=query)
    assert got == [NEW]


def _multi(query):
    resp = dns.message.make_response(query)
    resp.answer.append(dns.rrset.from_text(query.question[0].name, 300, "IN", "TXT",
                                           f'"{NEW[:20]}" "{NEW[20:]}"'))
    return resp


@pytest.mark.parametrize("ip", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.1.1",
                                "172.16.0.1", "100.64.0.1", "::1", "fd00::1", "0.0.0.0"])
def test_never_queries_private_or_internal_nameservers(ip):
    """A domain can point its NS records anywhere, including the registry's own network."""
    addrs = {"ns1.dns.test": [ip]}
    query, asked = _servers({ip: (NEW,)})
    got = dns_lookup.authoritative_txt(NAME, resolver=FakeResolver({"example.com": ["ns1.dns.test"]}, addrs),
                                       query=query)
    assert asked == [] and got is None


def test_no_authoritative_answer_means_fall_back():
    query, _ = _servers({})                                    # every server times out
    assert dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(ZONE, ADDRS), query=query) is None
    assert dns_lookup.authoritative_txt(NAME, resolver=FakeResolver({}, ADDRS), query=query) is None


def test_refused_or_failing_servers_are_skipped():
    query, _ = _servers({"203.0.113.10": lambda m: _answer(m, rcode=dns.rcode.REFUSED),
                         "198.51.100.20": lambda m: _answer(m, rcode=dns.rcode.SERVFAIL),
                         "8.8.4.4": (NEW,)})
    assert dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(ZONE, ADDRS), query=query) == [NEW]


def test_an_authoritative_no_record_is_an_empty_answer():
    query, _ = _servers({"203.0.113.10": (), "198.51.100.20": lambda m: _answer(m, rcode=dns.rcode.NXDOMAIN),
                         "8.8.4.4": ()})
    assert dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(ZONE, ADDRS), query=query) == []


def test_a_cname_falls_back_to_the_recursive_path():
    """_framemark delegated by CNAME to another zone: its own servers only return the CNAME."""
    query, _ = _servers({ip: (lambda m: _answer(m, cname="proofs.elsewhere.test."))
                         for ip in ("203.0.113.10", "198.51.100.20", "8.8.4.4")})
    assert dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(ZONE, ADDRS), query=query) is None


def test_stops_at_the_time_budget(monkeypatch):
    # Reads: the deadline, then before the first nameserver and its first address (in time),
    # then before the second nameserver (past the budget).
    clock = iter([0.0, 0.0, 0.0] + [9.0] * 10)
    monkeypatch.setattr(dns_lookup, "_now", lambda: next(clock))
    query, asked = _servers({"203.0.113.10": (OLD,), "198.51.100.20": (NEW,), "8.8.4.4": (NEW,)})
    got = dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(ZONE, ADDRS), query=query, budget=8.0)
    assert len(asked) == 1 and got == [OLD]


def test_caps_the_number_of_nameservers():
    many = {"example.com": [f"ns{i}.dns.test" for i in range(20)]}
    addrs = {f"ns{i}.dns.test": ["203.0.113.10"] for i in range(20)}
    query, asked = _servers({"203.0.113.10": (NEW,)})
    dns_lookup.authoritative_txt(NAME, resolver=FakeResolver(many, addrs), query=query)
    assert len(asked) <= dns_lookup.MAX_NAMESERVERS


def test_default_lookup_asks_the_nameservers_and_public_resolvers(monkeypatch):
    asked = []
    monkeypatch.setattr(dns_lookup, "authoritative_txt", lambda name, **kw: asked.append("auth") or [NEW])
    monkeypatch.setattr(dns_lookup, "_doh_txt", lambda name, url: asked.append(url) or [NEW])
    monkeypatch.delenv("FRAMEMARK_DOH_URLS", raising=False)
    monkeypatch.delenv("FRAMEMARK_DOH_URL", raising=False)
    assert registry.default_txt_lookup(NAME) == [NEW]
    assert sorted(asked) == sorted(["auth", *dns_lookup.DEFAULT_DOH_URLS])