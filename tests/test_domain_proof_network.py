"""DomainProofChecker's real network path (roadmap #17), against a local HTTP server rather than
the fakes, so ``_NoRedirect``, ``default_http_get`` and ``default_txt_lookup`` actually run.

The redirect refusal is an SSRF and proof-spoofing guard: a domain's ``.well-known`` must not be
able to send the registry to another host (or downgrade to plain HTTP) and have that host's
answer count as the domain's proof."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from framemark import registry
from framemark.keys import CreatorKey
from framemark.registry import DomainProofChecker, DomainProofError, default_http_get, default_txt_lookup

CID = "example.com"


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}
    hits: list = []

    def do_GET(self):  # noqa: N802
        self.hits.append(self.path)
        status, headers, body = self.routes.get(self.path.split("?")[0], (404, {}, b""))
        if callable(body):
            body = body(self.path)
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    handler = type("H", (_Handler,), {"routes": {}, "hits": []})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    srv.base = f"http://127.0.0.1:{srv.server_address[1]}"
    srv.routes, srv.hits = handler.routes, handler.hits
    yield srv
    srv.shutdown()
    srv.server_close()


def _well_known(key: CreatorKey) -> bytes:
    return json.dumps({"creator_id": CID, "public_key_b64": key.public_key.to_base64()}).encode()


# ---------------------------------------------------------------------------
# _NoRedirect / default_http_get
# ---------------------------------------------------------------------------

def test_plain_fetch_works(server):
    server.routes["/ok"] = (200, {}, b"hello")
    assert default_http_get(server.base + "/ok") == (200, b"hello")


def test_redirect_downgrading_to_http_is_refused(server):
    """Same host, but the target is not https: refused, and the target is never fetched."""
    server.routes["/start"] = (302, {"Location": server.base + "/target"}, b"")
    server.routes["/target"] = (200, {}, b"spoofed")
    status, body = default_http_get(server.base + "/start")
    assert (status, body) == (302, b"")
    assert "/target" not in server.hits


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_redirect_to_another_host_is_refused(server, code):
    """127.0.0.1 → localhost: a different hostname, even on the same port."""
    port = server.server_address[1]
    server.routes["/start"] = (code, {"Location": f"https://localhost:{port}/target"}, b"")
    status, _ = default_http_get(server.base + "/start")
    assert status == code
    assert server.hits == ["/start"]


def test_response_is_capped_at_64k(server):
    server.routes["/big"] = (200, {}, b"x" * (200 * 1024))
    status, body = default_http_get(server.base + "/big")
    assert status == 200 and len(body) == 64 * 1024


def test_http_error_returns_status_without_body(server):
    server.routes["/gone"] = (500, {}, b"stack trace")
    assert default_http_get(server.base + "/gone") == (500, b"")


def _checker_via(server, path: str) -> DomainProofChecker:
    """A checker whose https://<domain>/.well-known fetch really goes to the local server's ``path``."""
    return DomainProofChecker(http_get=lambda url: default_http_get(server.base + path),
                              txt_lookup=lambda name: [])


def test_well_known_behind_a_cross_host_redirect_is_not_a_proof(server):
    key = CreatorKey.generate()
    port = server.server_address[1]
    server.routes["/wk"] = (302, {"Location": f"http://localhost:{port}/attacker"}, b"")
    server.routes["/attacker"] = (200, {}, _well_known(key))
    with pytest.raises(DomainProofError, match="HTTP 302"):
        _checker_via(server, "/wk").check(CID, key.public_key.to_base64(), "well-known")
    assert "/attacker" not in server.hits


def test_well_known_served_directly_is_a_proof(server):
    key = CreatorKey.generate()
    server.routes["/wk"] = (200, {}, _well_known(key))
    ev = _checker_via(server, "/wk").check(CID, key.public_key.to_base64(), "well-known")
    assert ev["method"] == "well-known" and ev["url"] == f"https://{CID}/.well-known/framemark.json"


@pytest.mark.parametrize("body,match", [
    (b"{not json", "not valid JSON"),
    (b"\xff\xfe\x00", "not valid JSON"),
    (b"[1, 2]", "JSON object"),
    (b'"a string"', "JSON object"),
    (b'{"creator_id": "evil.com", "public_key_b64": "KEY"}', "different creator_id"),
    (b'{"keys": [null, 3, {"public_key_b64": null}]}', "does not list this key"),
    (b"", "not valid JSON"),
])
def test_malformed_well_known_is_refused(server, body, match):
    key = CreatorKey.generate()
    server.routes["/wk"] = (200, {}, body.replace(b"KEY", key.public_key.to_base64().encode()))
    with pytest.raises(DomainProofError, match=match):
        _checker_via(server, "/wk").check(CID, key.public_key.to_base64(), "well-known")


def test_unreachable_well_known_is_refused(server):
    key = CreatorKey.generate()
    dead = f"http://127.0.0.1:{_closed_port()}/wk"
    checker = DomainProofChecker(http_get=lambda url: default_http_get(dead), txt_lookup=lambda n: [])
    with pytest.raises(DomainProofError, match="could not fetch"):
        checker.check(CID, key.public_key.to_base64(), "well-known")


def _closed_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------------------
# Method selection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["ftp", "DNS", "well_known", "dns,well-known"])
def test_unknown_method_is_refused_without_trying_others(method):
    key = CreatorKey.generate()
    calls = []
    checker = DomainProofChecker(http_get=lambda url: calls.append(url) or (200, _well_known(key)),
                                 txt_lookup=lambda name: calls.append(name) or [registry.dns_record_value(
                                     registry.key_id_for(key.public_key.to_base64()))])
    with pytest.raises(DomainProofError, match="unknown proof method"):
        checker.check(CID, key.public_key.to_base64(), method)
    assert calls == []


# ---------------------------------------------------------------------------
# default_txt_lookup: dnspython, else DNS-over-HTTPS
# ---------------------------------------------------------------------------

def _one_doh(monkeypatch, url):
    """One DoH resolver, trusted alone (``FRAMEMARK_DNS_QUORUM=1``), so these tests exercise the
    HTTP and parsing path; agreement between perspectives is tested in test_dns_corroboration.py."""
    monkeypatch.setenv("FRAMEMARK_DOH_URLS", url)
    monkeypatch.setenv("FRAMEMARK_DNS_QUORUM", "1")


@pytest.fixture
def no_dnspython(monkeypatch):
    """Force the DoH branch even where dnspython is installed."""
    monkeypatch.setitem(sys.modules, "dns", None)
    monkeypatch.setitem(sys.modules, "dns.resolver", None)


def test_doh_lookup_parses_quoted_strings(server, monkeypatch, no_dnspython):
    answer = {"Answer": [
        {"type": 16, "data": '"framemark-v1 " "key=abc"'},
        {"type": 5, "data": '"cname-not-txt"'},
        {"type": 16, "data": "unquoted"},
    ]}
    server.routes["/dns-query"] = (200, {}, json.dumps(answer).encode())
    _one_doh(monkeypatch, server.base + "/dns-query")
    assert default_txt_lookup("_framemark.example.com") == ["framemark-v1 key=abc", "unquoted"]
    assert server.hits == ["/dns-query?name=_framemark.example.com&type=TXT"]


def test_doh_lookup_quotes_the_name(server, monkeypatch, no_dnspython):
    server.routes["/dns-query"] = (200, {}, b"{}")
    _one_doh(monkeypatch, server.base + "/dns-query")
    assert default_txt_lookup("x.com&type=A&evil=1") == []
    assert server.hits == ["/dns-query?name=x.com%26type%3DA%26evil%3D1&type=TXT"]


@pytest.mark.parametrize("status,body", [
    (200, b"not json"), (500, b"{}"), (200, b"[]"), (200, b'{"Answer": "x"}'),
    (200, b'{"Answer": [1, null, {"type": 16, "data": 5}]}'),
])
def test_doh_failure_means_no_records(server, monkeypatch, no_dnspython, status, body):
    server.routes["/dns-query"] = (status, {}, body)
    _one_doh(monkeypatch, server.base + "/dns-query")
    try:
        assert default_txt_lookup("_framemark.example.com") == []
    except AttributeError:
        pytest.fail("a non-object DoH answer must mean no records, not a crash")


def test_doh_unreachable_means_no_records(monkeypatch, no_dnspython):
    _one_doh(monkeypatch, f"http://127.0.0.1:{_closed_port()}/dns-query")
    assert default_txt_lookup("_framemark.example.com") == []


def test_dnspython_errors_mean_no_records(monkeypatch):
    import types

    def boom(name, rtype):
        raise RuntimeError("NXDOMAIN")

    resolver = types.SimpleNamespace(resolve=boom)
    monkeypatch.setitem(sys.modules, "dns", types.SimpleNamespace(resolver=resolver))
    monkeypatch.setitem(sys.modules, "dns.resolver", resolver)
    _one_doh(monkeypatch, f"http://127.0.0.1:{_closed_port()}/dns-query")
    assert default_txt_lookup("_framemark.example.com") == []


def test_dns_check_with_real_doh_lookup(server, monkeypatch, no_dnspython):
    key = CreatorKey.generate()
    want = registry.dns_record_value(registry.key_id_for(key.public_key.to_base64()))
    server.routes["/dns-query"] = (200, {}, json.dumps({"Answer": [{"type": 16, "data": f'"{want}"'}]}).encode())
    _one_doh(monkeypatch, server.base + "/dns-query")
    ev = DomainProofChecker(http_get=lambda u: (404, b"")).check(CID, key.public_key.to_base64(), "dns")
    assert ev["method"] == "dns" and ev["value"] == want
    other = CreatorKey.generate()      # the record names the first key: say so, not "no record"
    with pytest.raises(DomainProofError, match="framemark record for a different key"):
        DomainProofChecker(http_get=lambda u: (404, b"")).check(CID, other.public_key.to_base64(), "dns")


# ---------------------------------------------------------------------------
# Which redirects the .well-known fetch may follow (registry._redirect_allowed)
# ---------------------------------------------------------------------------
# Many hosts (Squarespace, Wix, most CMSs) send yourdomain.com to www.yourdomain.com, so the
# well-known check follows that one hop. Anything that leaves the domain, adds another label, or
# drops HTTPS is still refused: those are the SSRF and proof-spoofing cases.

@pytest.mark.parametrize("old, new", [
    ("https://example.com/.well-known/framemark.json", "https://example.com/other"),          # same host
    ("https://example.com/.well-known/framemark.json", "https://www.example.com/.well-known/framemark.json"),
    ("https://Example.COM/.well-known/framemark.json", "https://WWW.example.com/x"),           # case
    ("https://www.example.com/a", "https://www.example.com/b"),                                # then within www
])
def test_redirects_allowed(old, new):
    assert registry._redirect_allowed(old, new)


@pytest.mark.parametrize("old, new", [
    ("https://example.com/x", "http://www.example.com/x"),             # downgrade, even to www
    ("https://example.com/x", "http://example.com/x"),                 # downgrade, same host
    ("https://example.com/x", "https://attacker.test/x"),              # another host
    ("https://example.com/x", "https://www.attacker.test/x"),          # www of another domain
    ("https://example.com/x", "https://example.com.attacker.test/x"),  # suffix trick
    ("https://example.com/x", "https://wwwexample.com/x"),             # not a label
    ("https://example.com/x", "https://www.www.example.com/x"),        # more than one label
    ("https://example.com/x", "https://shop.example.com/x"),           # other subdomains
    ("https://www.example.com/x", "https://example.com/x"),            # www back to apex: not needed
    ("https://example.com/x", "https://www.example.com:8443/x"),       # another port
    ("https://example.com/x", "https://user@www.example.com/x"),       # credentials in the URL
])
def test_redirects_refused(old, new):
    assert not registry._redirect_allowed(old, new)


# ---------------------------------------------------------------------------
# A slow server can't hold the fetch past its overall deadline (per-read timeouts alone don't)

def _drip_server(head: bytes, body_bytes: int, head_delay: float = 0.05):
    import socket
    import time
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        conn.recv(4096)
        try:
            for i in range(len(head)):           # headers a byte at a time, then the body
                conn.sendall(head[i:i + 1])
                time.sleep(head_delay if i > 20 else 0)
            for _ in range(body_bytes):
                conn.sendall(b"x")
                time.sleep(0.2)
        except OSError:
            pass
        finally:
            conn.close()
    threading.Thread(target=serve, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.getsockname()[1]}/.well-known/framemark.json"


@pytest.mark.parametrize("head,head_delay", [
    (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n", 0),          # headers at once, slow body
    (b"HTTP/1.1 200 OK\r\n" + b"X-Pad: " + b"a" * 400 + b"\r\nContent-Length: 1\r\n\r\n", 0.05),  # slow headers
], ids=["slow-body", "slow-headers"])
def test_slow_server_hits_the_overall_deadline(head, head_delay):
    import time
    srv, url = _drip_server(head, 1000, head_delay)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        default_http_get(url, timeout=2.0, deadline=1.0)   # every read is well inside 2 s
    assert time.monotonic() - start < 3.0
    srv.close()


def test_slow_well_known_is_a_proof_error_not_a_hang():
    srv, url = _drip_server(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n", 1000)
    checker = DomainProofChecker(http_get=lambda u: default_http_get(url, timeout=2.0, deadline=1.0),
                                 txt_lookup=lambda n: [])
    with pytest.raises(DomainProofError, match="within 1 s"):
        checker.check(CID, CreatorKey.generate().public_key.to_base64(), method="well-known")
    srv.close()
