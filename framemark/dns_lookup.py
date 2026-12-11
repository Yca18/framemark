"""TXT lookups for domain proofs (``registry.DomainProofChecker``).

Public resolvers (Cloudflare, Google) cache a TXT record for its TTL, often hours, so an owner
who has just changed ``_framemark.<domain>`` kept failing the check with the old value. Instead
we ask the domain's own nameservers, the way certificate authorities validate domains, and so
see a change as soon as one of them has it.

* Answers from every nameserver are united. During an update some still serve the old value,
  and each of them belongs to the domain's owner, so any one serving the record is enough.
* Nameservers that resolve to private, loopback, link-local or otherwise non-public addresses
  are never queried: a domain can point its NS records anywhere, including the registry's own
  network.
* The whole lookup has a time budget and a cap on nameservers.
* When nothing authoritative answers (no dnspython, blocked port 53, a CNAME to another zone),
  ``authoritative_txt`` returns None.

Corroboration (``corroborated_txt``, what domain proofs use)
-----------------------------------------------------------
One lookup from one place can be fooled: a spoofed answer on the path to the registry, a
hijacked route to the domain's nameservers, one resolver serving a poisoned cache. So, like
certificate authorities that validate a domain from several places, a record counts only when
at least ``FRAMEMARK_DNS_QUORUM`` (default 2) independent *perspectives* return it:

* the domain's own nameservers (``authoritative_txt``), and
* each DNS-over-HTTPS resolver in ``FRAMEMARK_DOH_URLS`` (default Cloudflare and Google), which
  resolve from their own networks.

The perspectives are asked at the same time. An attacker now has to fool two unrelated networks
at once. Records seen by fewer perspectives are reported (``TxtAnswers.partial``) so the owner
is told to wait for public DNS to catch up rather than that the record is missing.

dnspython is optional (in the ``api`` extra). Without it, the two DoH resolvers must agree.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

DEFAULT_DOH_URLS = ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve")
AUTHORITATIVE = "the domain's nameservers"

MAX_NAMESERVERS = 8          # NS records consulted per lookup
MAX_ADDRESSES = 2            # addresses tried per nameserver
QUERY_TIMEOUT = 3.0          # seconds per query
BUDGET = 8.0                 # seconds for the whole authoritative lookup

_now = time.monotonic


def _is_public(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def _zone_nameservers(name: str, resolver) -> list[str]:
    """NS hosts of the closest enclosing zone of *name* (walking up its labels)."""
    labels = name.rstrip(".").split(".")
    for i in range(len(labels) - 1):            # never the bare TLD
        try:
            answer = resolver.resolve(".".join(labels[i:]), "NS")
        except Exception:
            continue
        hosts = sorted({str(r.target).rstrip(".").lower() for r in answer})
        if hosts:
            return hosts[:MAX_NAMESERVERS]
    return []


def _addresses(host: str, resolver) -> list[str]:
    out: list[str] = []
    for rtype in ("A", "AAAA"):
        try:
            out += [str(r.address) for r in resolver.resolve(host, rtype)]
        except Exception:
            pass
    return [ip for ip in out if _is_public(ip)][:MAX_ADDRESSES]


def authoritative_txt(name: str, *, resolver=None, query: Callable | None = None,
                      budget: float = BUDGET) -> list[str] | None:
    """TXT strings at *name* according to its zone's own nameservers, united across them.

    ``[]``: they answered, and there is no TXT record. ``None``: no authoritative answer, so
    the caller should fall back to a recursive lookup."""
    try:
        import dns.message
        import dns.query
        import dns.rcode
        import dns.rdatatype
        import dns.resolver
    except ImportError:
        return None
    deadline = _now() + budget
    try:
        resolver = resolver or dns.resolver.Resolver()
    except Exception:                            # no usable resolver configuration
        return None
    if query is None:
        def query(msg, ip):
            return dns.query.udp_with_fallback(msg, ip, timeout=QUERY_TIMEOUT)[0]

    try:
        hosts = _zone_nameservers(name, resolver)
    except Exception:
        return None
    values: set[str] = set()
    answered = False
    for host in hosts:
        if _now() >= deadline:
            break
        for ip in _addresses(host, resolver):
            if _now() >= deadline:
                break
            try:
                resp = query(dns.message.make_query(name, "TXT"), ip)
            except Exception:
                continue
            if resp.rcode() not in (dns.rcode.NOERROR, dns.rcode.NXDOMAIN):
                continue                         # REFUSED, SERVFAIL: try another address
            txt = [rr for rr in resp.answer if rr.rdtype == dns.rdatatype.TXT]
            if not txt and any(rr.rdtype == dns.rdatatype.CNAME for rr in resp.answer):
                return None                      # delegated elsewhere: let a resolver follow it
            answered = True
            for rrset in txt:
                values |= {b"".join(r.strings).decode("utf-8", "replace") for r in rrset}
            break                                # one answer per nameserver is enough
    return sorted(values) if answered else None


def recursive_txt(name: str) -> list[str]:
    """TXT strings via dnspython's resolver if installed, else DNS-over-HTTPS. Any failure,
    or an answer of the wrong shape, means no records (a crash would skip the other method)."""
    try:
        import dns.resolver
    except ImportError:
        return _doh_txt(name)
    try:
        return [b"".join(r.strings).decode() for r in dns.resolver.resolve(name, "TXT")]
    except Exception:
        return []


def _doh_txt(name: str, doh: str | None = None) -> list[str]:
    doh = doh or os.environ.get("FRAMEMARK_DOH_URL", DEFAULT_DOH_URLS[0])
    url = f"{doh}?name={urllib.parse.quote(name)}&type=TXT"
    req = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
    except Exception:
        return []
    answers = data.get("Answer") if isinstance(data, dict) else None
    out = []
    for ans in answers if isinstance(answers, list) else []:
        if isinstance(ans, dict) and ans.get("type") == 16 and isinstance(ans.get("data", ""), str):
            # DoH JSON returns quoted character-strings: "part1" "part2"
            out.append("".join(re.findall(r'"((?:[^"\\]|\\.)*)"', ans.get("data", ""))) or ans.get("data", ""))
    return out


class TxtAnswers(list):
    """TXT values that enough perspectives agree on (the list), plus what fell short.

    ``partial``: value -> the perspectives that did return it (fewer than the quorum).
    ``perspectives``: every perspective asked, in order."""

    def __init__(self, values=(), *, partial: dict[str, list[str]] | None = None,
                 perspectives: list[str] | None = None) -> None:
        super().__init__(values)
        self.partial = partial or {}
        self.perspectives = perspectives or []


def doh_urls() -> list[str]:
    """``FRAMEMARK_DOH_URLS`` (comma-separated), else the defaults; ``FRAMEMARK_DOH_URL``, the
    older single setting, replaces the first default."""
    raw = os.environ.get("FRAMEMARK_DOH_URLS", "").strip()
    if raw:
        return [u.strip() for u in raw.split(",") if u.strip()]
    first = os.environ.get("FRAMEMARK_DOH_URL", "").strip()
    return [first or DEFAULT_DOH_URLS[0], *DEFAULT_DOH_URLS[1:]]


def quorum() -> int:
    raw = os.environ.get("FRAMEMARK_DNS_QUORUM", "").strip()
    try:
        value = int(raw) if raw else 2
    except ValueError:
        value = 0
    if value < 1:
        raise ValueError("FRAMEMARK_DNS_QUORUM must be a whole number of at least 1")
    return value


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or url


def corroborated_txt(name: str, *, need: int | None = None, urls: list[str] | None = None,
                     authoritative: Callable[[str], list[str] | None] | None = None,
                     doh: Callable[[str, str], list[str]] | None = None) -> TxtAnswers:
    """TXT values at *name* returned by at least ``need`` independent perspectives (module
    docstring). Whitespace inside a value is normalized before comparing."""
    need = quorum() if need is None else need
    urls = doh_urls() if urls is None else urls
    authoritative = authoritative or authoritative_txt
    doh = doh or _doh_txt
    names = [AUTHORITATIVE, *(_host(u) for u in urls)]
    jobs = [lambda: authoritative(name), *(lambda u=u: doh(name, u) for u in urls)]

    def run(job):
        try:
            return job()
        except Exception:                 # one broken perspective must not hide the others
            return None

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(run, jobs))
    seen: dict[str, list[str]] = {}
    for who, values in zip(names, results):
        for v in {" ".join(str(v).split()) for v in values or []}:
            seen.setdefault(v, []).append(who)
    agreed = sorted(v for v, who in seen.items() if len(who) >= need)
    partial = {v: who for v, who in seen.items() if len(who) < need}
    return TxtAnswers(agreed, partial=partial, perspectives=names)
