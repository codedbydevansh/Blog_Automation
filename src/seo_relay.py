"""A per-run relay between the SEO audit's Claude process and the model API (GitHub #37, #40).

The Claude process reads untrusted web pages, so it never gets the real API key: it talks
to this relay on 127.0.0.1 with a one-run token, and the relay adds the real key on the way
out. It forwards only the Messages API (POST /v1/messages and /v1/messages/count_tokens), so
it cannot be used to reach anything else.

It also counts what the run really spends. OpenRouter puts the charge in `usage.cost` of each
answer (streamed or not); when an answer has no cost (a broken stream), the generation id is
priced afterwards from OpenRouter's generation record. Once the spend reaches the run's
budget, further calls are refused, so the cap holds even though the CLI's own
--max-budget-usd is only an estimate from the model name. With the Anthropic API directly,
there is no cost in the answer: the relay counts tokens, and the CLI's own figure is used.

    with ModelRelay("openrouter", key, budget_usd=2.0) as relay:
        env["ANTHROPIC_BASE_URL"] = relay.base_url
        env["ANTHROPIC_AUTH_TOKEN"] = relay.token
        ...
        relay.spent()     # dollars so far (OpenRouter)
"""
from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests

log = logging.getLogger("seo-relay")

UPSTREAM = {"openrouter": "https://openrouter.ai/api", "anthropic": "https://api.anthropic.com"}
GENERATION_URL = "https://openrouter.ai/api/v1/generation"
ALLOWED_PATHS = ("/v1/messages", "/v1/messages/count_tokens")
PASS_HEADERS = ("content-type", "anthropic-version", "anthropic-beta", "accept")
MAX_BODY = 20 * 1024 * 1024


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


class Usage:
    """What one run spent, from the answers that passed through the relay."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.cost_usd = 0.0
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.unpriced: list[str] = []   # generation ids whose answer carried no cost

    def add(self, *, cost: float | None, input_tokens: int, output_tokens: int, gen_id: str) -> None:
        with self._lock:
            self.calls += 1
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            if cost is not None:
                self.cost_usd += cost
            elif gen_id:
                self.unpriced.append(gen_id)

    def snapshot(self) -> dict:
        with self._lock:
            return {"cost_usd": round(self.cost_usd, 6), "calls": self.calls, "input_tokens": self.input_tokens,
                    "output_tokens": self.output_tokens, "unpriced": list(self.unpriced)}


class _Meter:
    """Reads usage out of one answer, streamed (SSE) or whole, as it passes through."""

    def __init__(self) -> None:
        self.gen_id = ""
        self.cost: float | None = None
        self.input_tokens = 0
        self.output_tokens = 0
        self._buf = b""

    def _usage(self, usage: Any) -> None:
        if not isinstance(usage, dict):
            return
        cost = _num(usage.get("cost"))
        if cost is not None:
            self.cost = cost   # each event carries the running total, so keep the latest
        for key, attr in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens")):
            n = usage.get(key)
            if isinstance(n, int) and n > getattr(self, attr):
                setattr(self, attr, n)

    def _event(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        message = data.get("message") if isinstance(data.get("message"), dict) else data
        if isinstance(message.get("id"), str) and not self.gen_id:
            self.gen_id = message["id"]
        self._usage(message.get("usage"))
        self._usage(data.get("usage"))

    def feed_stream(self, chunk: bytes) -> None:
        self._buf += chunk
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if line.startswith(b"data:"):
                try:
                    self._event(json.loads(line[5:].strip() or b"null"))
                except ValueError:
                    pass

    def feed_whole(self, body: bytes) -> None:
        try:
            self._event(json.loads(body or b"null"))
        except ValueError:
            pass


def _error(status: int, kind: str, message: str) -> bytes:
    return json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


class ModelRelay:
    """Start with `with ModelRelay(...) as relay:`; it stops when the block ends."""

    def __init__(self, provider: str, key: str, *, budget_usd: float | None = None, session: Any = None,
                 upstream: str | None = None) -> None:
        if provider not in UPSTREAM:
            raise ValueError(f"unknown provider {provider!r}")
        if not key:
            raise ValueError("the relay needs the API key")
        self.provider = provider
        self.budget_usd = budget_usd
        self.token = "relay-" + secrets.token_urlsafe(24)
        self.usage = Usage()
        self._key = key
        self._upstream = (upstream or UPSTREAM[provider]).rstrip("/")
        self._session = session or requests.Session()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- life cycle
    def __enter__(self) -> ModelRelay:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def start(self) -> None:
        relay = self

        class Handler(_Handler):
            pass

        Handler.relay = relay
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="seo-relay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def base_url(self) -> str:
        assert self._server is not None, "start the relay first"
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    # -- spend
    def over_budget(self) -> bool:
        return self.budget_usd is not None and self.provider == "openrouter" and self.usage.cost_usd >= self.budget_usd

    def settle(self, wait_s: float = 20.0, *, sleep=time.sleep) -> None:
        """Price the answers that carried no cost from OpenRouter's generation records (they
        can take a few seconds to appear). What stays unpriced is logged."""
        if self.provider != "openrouter":
            return
        pending = list(self.usage.snapshot()["unpriced"])
        deadline = time.monotonic() + wait_s
        while pending:
            left = []
            for gen_id in pending:
                cost = self._generation_cost(gen_id)
                if cost is None:
                    left.append(gen_id)
                else:
                    with self.usage._lock:
                        self.usage.cost_usd += cost
                        self.usage.unpriced.remove(gen_id)
            pending = left
            if not pending or time.monotonic() >= deadline:
                break
            sleep(2)
        if pending:
            log.warning("%d model call(s) of this audit have no cost from OpenRouter yet", len(pending))

    def _generation_cost(self, gen_id: str) -> float | None:
        try:
            resp = self._session.get(GENERATION_URL, params={"id": gen_id}, timeout=10,
                                     headers={"Authorization": f"Bearer {self._key}"})
            data = resp.json().get("data") if resp.status_code == 200 else None
        except (requests.RequestException, ValueError, AttributeError):
            return None
        return _num(data.get("total_cost")) if isinstance(data, dict) else None

    def spent(self) -> float | None:
        """Dollars spent so far, or None with the Anthropic API (the answers carry no cost)."""
        return round(self.usage.cost_usd, 6) if self.provider == "openrouter" else None

    def _auth_headers(self) -> dict:
        if self.provider == "openrouter":
            return {"Authorization": f"Bearer {self._key}"}
        return {"x-api-key": self._key}


class _Handler(BaseHTTPRequestHandler):
    relay: ModelRelay
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - no request lines in the log
        return

    def _discard_body(self) -> None:
        """Read what the caller is still sending, before refusing it. Closing a socket with unread data
        makes Windows drop the connection, and the caller sees a network error, not our answer."""
        try:
            left = min(int(self.headers.get("Content-Length") or 0), MAX_BODY)
        except ValueError:
            return
        while left > 0:
            chunk = self.rfile.read(min(left, 65536))
            if not chunk:
                return
            left -= len(chunk)

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _authorised(self) -> bool:
        token = self.relay.token.encode()
        bearer = self.headers.get("Authorization", "")
        given = bearer[7:] if bearer.startswith("Bearer ") else self.headers.get("x-api-key", "")
        return hmac.compare_digest(given.encode(), token)

    def do_GET(self):  # noqa: N802
        self._reply(404, _error(404, "not_found_error", "only the Messages API goes through this relay"))

    def do_POST(self):  # noqa: N802
        relay = self.relay
        path = self.path.split("?", 1)[0]
        if path not in ALLOWED_PATHS:
            self._discard_body()
            return self._reply(404, _error(404, "not_found_error", "only the Messages API goes through this relay"))
        if not self._authorised():
            self._discard_body()
            return self._reply(401, _error(401, "authentication_error", "wrong relay token"))
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            return self._reply(413, _error(413, "request_too_large", "request too large"))
        body = self.rfile.read(length)
        if path == "/v1/messages" and relay.over_budget():
            return self._reply(400, _error(400, "invalid_request_error",
                                           f"This SEO audit reached its ${relay.budget_usd:.2f} budget; stop now."))
        headers = {k: v for k, v in self.headers.items() if k.lower() in PASS_HEADERS}
        headers.update(relay._auth_headers())
        try:
            upstream = relay._session.post(relay._upstream + self.path, data=body,
                                           headers=headers, stream=True, timeout=(15, 600))
        except requests.RequestException as exc:
            return self._reply(502, _error(502, "api_error", f"the model API could not be reached ({type(exc).__name__})"))
        meter = _Meter()
        streamed = "text/event-stream" in (upstream.headers.get("Content-Type") or "")
        try:
            self.send_response(upstream.status_code)
            self.send_header("Content-Type", upstream.headers.get("Content-Type") or "application/json")
            if streamed:
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk in upstream.iter_content(chunk_size=None):
                    if not chunk:
                        continue
                    meter.feed_stream(chunk)
                    self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            else:
                data = upstream.content
                meter.feed_whole(data)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
        except (requests.RequestException, OSError):
            pass   # the CLI hung up or the stream broke; what came through is still counted
        finally:
            upstream.close()
            self.close_connection = True
            if path == "/v1/messages":
                relay.usage.add(cost=meter.cost, input_tokens=meter.input_tokens,
                                output_tokens=meter.output_tokens, gen_id=meter.gen_id)
