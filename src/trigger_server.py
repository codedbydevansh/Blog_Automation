"""Authenticated HTTPS endpoint that starts one batch run.

POST /run with ``Authorization: Bearer <key>`` starts ``run_batch`` in the
background and answers 202 straight away (a batch takes minutes; Apps Script
gives up after about a minute). Anything else is refused before the
automation is touched:

* no credentials             -> 401
* a key that is not on file  -> 403
* credentials in the URL     -> 400 (keys belong in the header only)
* a batch already running    -> 409

Keys live in TRIGGER_API_KEYS as ``label:key`` pairs, comma-separated, in
``.env`` or the environment. The value is read again on every request, so
adding, rotating or revoking a key is an edit to ``.env`` with no restart and
no code change. The label (``gsheet``, ``n8n`` ...) is what the logs show;
the key itself is never logged.

HTTPS only: give TRIGGER_TLS_CERT and TRIGGER_TLS_KEY to serve TLS directly,
or keep the default loopback bind and put an HTTPS reverse proxy or tunnel in
front. The server refuses to listen on a public interface without TLS, and
refuses requests a proxy reports as plain HTTP.

In Docker (docker-compose.yml) the proxy is another container, so the server
must listen on the private container network. TRIGGER_BEHIND_PROXY=true allows
that, and then every request to /run must come through the proxy with
X-Forwarded-Proto: https (a request without it is refused). Never publish the
port to the outside in that mode.

    python src/trigger_server.py
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import secrets
import ssl
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

logger = logging.getLogger("trigger-server")

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
KEYS_VAR = "TRIGGER_API_KEYS"
MIN_KEY_LENGTH = 32
MAX_BODY_BYTES = 8192
RUN_PATH = "/run"
HEALTH_PATH = "/health"
# A client gets this long to finish the TLS handshake, and then this long
# between reads/writes of a request. Idle or silent connections are closed,
# so they cannot hold a worker thread (or, before, the accept loop) forever.
HANDSHAKE_TIMEOUT_SECONDS = 10.0
# Connections handled at once (#33). Each takes a thread; past this, new connections are
# closed at once instead of piling up threads. The endpoint gets a few calls a day.
MAX_CONCURRENT_CONNECTIONS = 16
REQUEST_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class ApiKey:
    label: str
    secret: str


def parse_keys(raw: str) -> list[ApiKey]:
    """``gsheet:KEY,n8n:KEY2`` -> keys. Entries shorter than MIN_KEY_LENGTH are dropped."""
    keys: list[ApiKey] = []
    for n, entry in enumerate(p.strip() for p in (raw or "").split(",")):
        if not entry:
            continue
        label, sep, secret = entry.partition(":")
        if not sep:
            label, secret = f"key{n + 1}", entry
        label, secret = label.strip() or f"key{n + 1}", secret.strip()
        if len(secret) < MIN_KEY_LENGTH:
            logger.warning("Ignoring trigger key %r: shorter than %d characters", label, MIN_KEY_LENGTH)
            continue
        keys.append(ApiKey(label, secret))
    return keys


def _env_file_value(path: Path, name: str) -> str | None:
    """The value of ``name`` in a .env file, parsed the way runner.py parses it."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        # Unreadable (e.g. permissions in a container): fall back to the environment, loudly.
        logger.warning("Cannot read %s (%s); using %s from the environment", path, type(exc).__name__, name)
        return None
    value = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key.strip() != name:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        value = val
    return value


def load_keys(env_path: Path = ENV_PATH) -> list[ApiKey]:
    """Current keys: .env wins over the process environment, like the rest of the agent."""
    raw = _env_file_value(env_path, KEYS_VAR)
    if raw is None:
        raw = os.environ.get(KEYS_VAR, "")
    return parse_keys(raw)


def keys_source(env_path: Path = ENV_PATH) -> str:
    """Where load_keys reads from, for the startup log: edits to .env apply at once, the environment does not."""
    if _env_file_value(env_path, KEYS_VAR) is not None:
        return f"{env_path} (re-read on every request: adding or revoking a key needs no restart)"
    return ("the process environment (fixed when the server started: restart it after adding or revoking a key; "
            "in Docker run `docker compose up -d`)")


def match_key(presented: str, keys: list[ApiKey]) -> ApiKey | None:
    """Constant-time comparison against every key (no early exit on a match)."""
    found = None
    given = presented.encode("utf-8")
    for key in keys:
        if hmac.compare_digest(given, key.secret.encode("utf-8")):
            found = key
    return found


def _bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, value = header.strip().partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


class BatchStarter:
    """Runs at most one batch at a time from this server, in a background thread."""

    def __init__(self, run_fn: Callable[[], object]):
        self._run_fn = run_fn
        self._busy = threading.Lock()

    def start(self, run_id: str, caller: str) -> bool:
        if not self._busy.acquire(blocking=False):
            return False
        threading.Thread(target=self._run, args=(run_id, caller), name=f"batch-{run_id}").start()
        return True

    def _run(self, run_id: str, caller: str) -> None:
        try:
            logger.info("Trigger %s from %s: batch started", run_id, caller)
            self._run_fn()
            logger.info("Trigger %s: batch finished", run_id)
        except Exception:
            logger.exception("Trigger %s: batch raised", run_id)
        finally:
            self._busy.release()

    @property
    def running(self) -> bool:
        return self._busy.locked()


def make_handler(starter: BatchStarter, keys_fn: Callable[[], list[ApiKey]], *, direct_tls: bool,
                 behind_proxy: bool = False):
    class TriggerHandler(BaseHTTPRequestHandler):
        server_version = "BlogAutomationTrigger"
        sys_version = ""
        timeout = REQUEST_TIMEOUT_SECONDS  # an idle keep-alive connection is closed, freeing its thread

        # --- logging: path only, never the query string or headers ---
        def log_message(self, fmt, *args):  # noqa: A003 - BaseHTTPRequestHandler API
            pass

        def log_request(self, code="-", size="-"):
            path = urlsplit(getattr(self, "path", "") or "").path
            logger.info("%s %s %s -> %s", self.client_address[0], getattr(self, "command", "-"), path, code)

        def _send(self, code: int, body: dict, extra_headers: dict | None = None) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if direct_tls:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _insecure_hop(self) -> bool:
            """A proxy in front said the caller used plain HTTP (behind_proxy: or said nothing)."""
            proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            if behind_proxy:
                return proto != "https"
            return bool(proto) and proto != "https"

        def _discard_body(self) -> str:
            """ok, bad (Content-Length is not a length: 400) or large (over the limit: 413)."""
            raw = (self.headers.get("Content-Length") or "0").strip()
            if not raw.isdigit():
                return "bad"
            length = int(raw)
            if length > MAX_BODY_BYTES:
                return "large"
            if length:
                self.rfile.read(length)
            return "ok"

        def do_GET(self):  # noqa: N802
            if urlsplit(self.path).path == HEALTH_PATH:
                return self._send(200, {"status": "ok"})
            if urlsplit(self.path).path == RUN_PATH:
                return self._send(405, {"error": "use POST"}, {"Allow": "POST"})
            return self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            parts = urlsplit(self.path)
            if parts.path != RUN_PATH:
                return self._send(404, {"error": "not found"})
            if self._insecure_hop():
                logger.warning("Refused %s: request reached the proxy over plain HTTP", self.client_address[0])
                return self._send(403, {"error": "HTTPS required"})
            if parts.query:
                # Keys must never travel in a URL (proxy logs, browser history).
                logger.warning("Refused %s: query string on %s (credentials belong in the Authorization header)",
                               self.client_address[0], RUN_PATH)
                return self._send(400, {"error": "send credentials in the Authorization header, not the URL"})

            presented = _bearer(self.headers.get("Authorization"))
            if presented is None:
                logger.warning("Refused %s: no bearer credentials", self.client_address[0])
                return self._send(401, {"error": "authentication required"},
                                  {"WWW-Authenticate": 'Bearer realm="blog-automation"'})
            key = match_key(presented, keys_fn())
            if key is None:
                logger.warning("Refused %s: invalid credentials", self.client_address[0])
                return self._send(403, {"error": "invalid credentials"})

            body = self._discard_body()
            if body == "bad":
                return self._send(400, {"error": "malformed Content-Length"})
            if body == "large":
                return self._send(413, {"error": "request body too large"})
            run_id = "trg_" + secrets.token_hex(5)
            if not starter.start(run_id, key.label):
                logger.info("Trigger from %s refused: a batch is already running", key.label)
                return self._send(409, {"status": "already_running"})
            return self._send(202, {"status": "started", "run_id": run_id})

        def do_PUT(self):  # noqa: N802
            self._send(405, {"error": "use POST"}, {"Allow": "POST"})

        do_DELETE = do_PATCH = do_PUT

    return TriggerHandler


class TriggerHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server that, with TLS, runs each handshake in the connection's own thread.

    Wrapping the listening socket instead would run the handshake inside
    accept() on the single serving thread: one client that connects and never
    sends a ClientHello would block every later request.
    """

    def __init__(self, address, handler, ssl_context: ssl.SSLContext | None = None):
        self.ssl_context = ssl_context
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT_CONNECTIONS)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        # A bounded number of worker threads (#33): a flood of connections is turned away
        # at once instead of starting a thread each.
        if not self._slots.acquire(blocking=False):
            logger.warning("Refused a connection from %s: %d already open", client_address[0],
                           MAX_CONCURRENT_CONNECTIONS)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def get_request(self):
        sock, addr = self.socket.accept()
        if self.ssl_context is not None:
            # Wrap only: the handshake waits for finish_request in the worker thread.
            sock = self.ssl_context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, addr

    def finish_request(self, request, client_address):
        if self.ssl_context is not None:
            request.settimeout(HANDSHAKE_TIMEOUT_SECONDS)
            try:
                request.do_handshake()
            except (ssl.SSLError, OSError) as exc:
                logger.info("TLS handshake with %s failed: %s", client_address[0], type(exc).__name__)
                return  # process_request_thread closes the socket
        super().finish_request(request, client_address)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def build_server(
    run_fn: Callable[[], object],
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    tls_cert: str = "",
    tls_key: str = "",
    keys_fn: Callable[[], list[ApiKey]] = load_keys,
    behind_proxy: bool = False,
) -> TriggerHTTPServer:
    direct_tls = bool(tls_cert and tls_key)
    if bool(tls_cert) != bool(tls_key):
        raise SystemExit("error: set both TRIGGER_TLS_CERT and TRIGGER_TLS_KEY, or neither")
    if not direct_tls and not behind_proxy and not _is_loopback(host):
        raise SystemExit(
            f"error: refusing to serve plain HTTP on {host}. Set TRIGGER_TLS_CERT/TRIGGER_TLS_KEY, "
            "or keep TRIGGER_HOST=127.0.0.1 behind an HTTPS reverse proxy or tunnel "
            "(in Docker behind the bundled proxy: TRIGGER_BEHIND_PROXY=true)."
        )
    if not keys_fn():
        raise SystemExit(f"error: {KEYS_VAR} has no usable key (each needs at least {MIN_KEY_LENGTH} characters)")

    ctx = None
    if direct_tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(tls_cert, tls_key)

    starter = BatchStarter(run_fn)
    handler = make_handler(starter, keys_fn, direct_tls=direct_tls, behind_proxy=behind_proxy and not direct_tls)
    server = TriggerHTTPServer((host, port), handler, ssl_context=ctx)
    server.starter = starter  # type: ignore[attr-defined]
    return server


def main() -> None:
    # Importing runner loads .env and sets up redacted logging, as for any run.
    import runner

    runner._setup_file_logging()
    host = os.environ.get("TRIGGER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("TRIGGER_PORT", "8787").strip() or 8787)
    server = build_server(
        runner.run_batch,
        host=host,
        port=port,
        tls_cert=os.environ.get("TRIGGER_TLS_CERT", "").strip(),
        tls_key=os.environ.get("TRIGGER_TLS_KEY", "").strip(),
        behind_proxy=os.environ.get("TRIGGER_BEHIND_PROXY", "").strip().lower() in {"1", "true", "yes", "on"},
    )
    scheme = "https" if os.environ.get("TRIGGER_TLS_CERT") else "http (behind an HTTPS proxy)"
    labels = ", ".join(k.label for k in load_keys())
    logger.info("Trigger endpoint listening on %s://%s:%d%s, keys: %s", scheme, host, port, RUN_PATH, labels)
    logger.info("Trigger keys are read from %s", keys_source())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
