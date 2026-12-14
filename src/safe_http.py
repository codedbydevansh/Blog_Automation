"""HTTP GET for URLs we don't trust, without a DNS-rebinding window (SSRF guard).

Checking a hostname with getaddrinfo() and then calling requests.get() resolves
the name twice. A hostile DNS server can answer the check with a public
address and the connection with 127.0.0.1 or 169.254.169.254.

Here the check happens inside the connection instead. Each new socket resolves
the host once, refuses the request if any address is not public, then connects
to one of those exact validated addresses. TLS still uses the hostname for SNI
and certificate checks, so HTTPS verification is unchanged. Keep-alive
connections are reused only to the address that was validated when they opened.

Proxies are not supported (the proxy would do its own DNS lookup), so the
session ignores HTTP(S)_PROXY and friends from the environment.
"""

from __future__ import annotations

import ipaddress
import socket
import threading

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util import connection as _u3conn


class UnsafeAddressError(ValueError):
    """The host resolves to a loopback, private, link-local or otherwise non-public address.

    A ValueError on purpose: urllib3 and requests pass it through unchanged
    instead of wrapping it in a ConnectionError, so callers can tell it apart.
    """


def is_public_ip(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    # is_global also refuses carrier-grade NAT, benchmarking and documentation
    # ranges that is_private misses; ::ffff:127.0.0.1 is checked as 127.0.0.1.
    mapped = getattr(ip, "ipv4_mapped", None)
    return ip.is_global and not ip.is_multicast and (mapped is None or mapped.is_global)


def resolve_public(host: str, port: "int | None" = None) -> list[str]:
    """Every address `host` resolves to, if all of them are public. Raises UnsafeAddressError otherwise.

    socket.gaierror (OSError) propagates when the name does not resolve.
    """
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise socket.gaierror(f"{host} does not resolve")
    addrs: list[str] = []
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]   # drop an IPv6 zone id
        ip = ipaddress.ip_address(raw)
        if not is_public_ip(ip):
            raise UnsafeAddressError(f"{host} resolves to a non-public address ({ip})")
        if raw not in addrs:
            addrs.append(raw)
    return addrs


class _PinnedConnectionMixin:
    """Resolve, validate and connect in one step, to the validated address."""

    def _new_conn(self) -> socket.socket:  # overrides urllib3's HTTPConnection._new_conn
        try:
            addrs = resolve_public(self._dns_host, self.port)
        except socket.gaierror as exc:
            raise NameResolutionError(self.host, self, exc) from exc
        last: Exception | None = None
        for addr in addrs:
            try:
                # An IP literal: create_connection does no further DNS lookup.
                return _u3conn.create_connection(
                    (addr, self.port), self.timeout,
                    source_address=self.source_address, socket_options=self.socket_options,
                )
            except TimeoutError as exc:
                last = ConnectTimeoutError(self, f"Connection to {self.host} timed out. (connect timeout={self.timeout})")
                last.__cause__ = exc
            except OSError as exc:
                last = NewConnectionError(self, f"Failed to establish a new connection: {exc}")
                last.__cause__ = exc
        assert last is not None
        raise last


class _PinnedHTTPConnection(_PinnedConnectionMixin, HTTPConnection):
    pass


class _PinnedHTTPSConnection(_PinnedConnectionMixin, HTTPSConnection):
    pass


class _PinnedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _PinnedHTTPConnection


class _PinnedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _PinnedHTTPSConnection


class _PinnedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _PinnedHTTPPool, "https": _PinnedHTTPSPool}

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        raise UnsafeAddressError("proxies are not supported for SSRF-guarded requests")


_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.trust_env = False          # no environment proxies (or .netrc credentials)
        adapter = _PinnedAdapter()
        s.mount("http://", adapter)
        s.mount("https://", adapter)
        _local.session = s
    return s


def get(url: str, **kwargs) -> requests.Response:
    """requests.get() that only ever connects to public addresses.

    Pass allow_redirects=False and check each Location yourself (or don't
    follow it): every hop goes through this guard anyway, but callers decide
    whether a redirect is acceptable at all.
    """
    return _session().get(url, **kwargs)


def post(url: str, **kwargs) -> requests.Response:
    """requests.post() that only ever connects to public addresses (see get())."""
    return _session().post(url, **kwargs)
