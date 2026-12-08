"""SSRF guard: DNS is resolved once per connection and the socket goes to the checked address."""
import http.server
import socket
import sys
import threading
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import safe_http
import site_crawler as sc

PUBLIC = "93.184.216.34"


def _addrinfo(ip, port=443):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]


@pytest.fixture
def connects(monkeypatch):
    """Record where sockets would be opened, without touching the network."""
    seen = []

    def fake_create_connection(address, *a, **k):
        seen.append(address)
        raise ConnectionRefusedError("test: no network")

    monkeypatch.setattr(safe_http._u3conn, "create_connection", fake_create_connection)
    return seen


@pytest.fixture(autouse=True)
def _fresh_session():
    safe_http._local.session = None
    yield
    safe_http._local.session = None


def test_connects_to_the_validated_ip_not_the_hostname(monkeypatch, connects):
    lookups = []

    def fake_getaddrinfo(host, port, *a, **k):
        lookups.append(host)
        return _addrinfo(PUBLIC, port)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(requests.ConnectionError):
        safe_http.get("https://public.example/x", timeout=5)
    assert lookups == ["public.example"]            # resolved once, by the guard
    assert connects == [(PUBLIC, 443)]                # connected to that exact address


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "100.64.0.1", "::1", "::ffff:127.0.0.1"])
def test_private_answer_at_connect_time_is_refused(monkeypatch, connects, ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: _addrinfo(ip, port))
    with pytest.raises(safe_http.UnsafeAddressError):
        safe_http.get("https://rebind.example/x", timeout=5)
    assert connects == []


def test_one_private_address_among_public_ones_is_refused(monkeypatch, connects):
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda host, port, *a, **k: _addrinfo(PUBLIC, port) + _addrinfo("127.0.0.1", port))
    with pytest.raises(safe_http.UnsafeAddressError):
        safe_http.get("https://mixed.example/x", timeout=5)
    assert connects == []


def test_crawler_dns_rebinding_between_check_and_connect(monkeypatch, connects):
    """The pre-check sees a public address; the connection-time lookup sees loopback."""
    monkeypatch.delenv("PLANNER_ALLOW_PRIVATE_HOSTS", raising=False)
    answers = iter([PUBLIC, "127.0.0.1"])
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: _addrinfo(next(answers), port or 443))
    with pytest.raises(sc.CrawlError, match="non-public"):
        sc.http_fetch("https://rebind.example/")
    assert connects == []                              # 127.0.0.1 was never connected to


def test_environment_proxy_is_ignored(monkeypatch, connects):
    monkeypatch.setenv("HTTPS_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: _addrinfo(PUBLIC, port))
    with pytest.raises(requests.ConnectionError):
        safe_http.get("https://public.example/x", timeout=5)
    assert connects == [(PUBLIC, 443)]


def test_real_loopback_server_is_unreachable():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://localhost:{server.server_port}/"
        assert requests.get(url, timeout=5).text == "secret"     # reachable without the guard
        with pytest.raises(safe_http.UnsafeAddressError):
            safe_http.get(url, timeout=5)
    finally:
        server.shutdown()
