"""Reliability primitives shared by the pipeline: lifecycle, IDs, errors, retries.

Processing lifecycle of one request (main sheet column D):

    NEW -> READY -> PROCESSING -> CONTENT_GENERATED -> WP_DRAFT_CREATED -> COMPLETED
                         \\______________ on error ______________/
                          RETRY_REQUIRED (transient, retried automatically)
                          FAILED         (permanent, or retries exhausted)

A person can type RETRY into column D (or use `runner.py --retry`, or the
Discord Retry button) to run a FAILED request again on the same row with a
fresh attempt budget.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import socket
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from typing import TypeVar
from collections.abc import Callable

logger = logging.getLogger("reliability")

T = TypeVar("T")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def env_flag(name: str, default: bool) -> bool:
    """On/off setting: 1/true/yes/on or 0/false/no/off; empty or unrecognised -> default."""
    raw = os.environ.get(name, "").strip().lower()
    return True if raw in _TRUE else False if raw in _FALSE else default


def env_float(name: str, default: float, lo: float, hi: float) -> float:
    """Numeric setting clamped to [lo, hi]; a non-number logs a warning and uses default."""
    raw = os.environ.get(name, "").strip()
    try:
        val = float(raw) if raw else default
    except ValueError:
        logger.warning("%s=%r is not a number; using %s", name, raw, default)
        val = default
    return max(lo, min(hi, val))


def one_line(exc: BaseException | str, limit: int = 200) -> str:
    """An error's text on one log line: a validation error's detail sits on later lines,
    so the lines are joined rather than cut to the first one."""
    text = " ".join(part.strip() for part in str(exc).splitlines() if part.strip())
    return text[:limit]


class Status(str, Enum):
    NEW = "NEW"
    READY = "READY"
    PROCESSING = "PROCESSING"
    CONTENT_GENERATED = "CONTENT_GENERATED"
    WP_DRAFT_CREATED = "WP_DRAFT_CREATED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    RETRY_REQUIRED = "RETRY_REQUIRED"
    # Research found too few current sources (src/research.py): the post was not written, and a
    # person must act (add trusted sites, change the topic), then set RETRY. Treated like FAILED.
    NEEDS_RESEARCH = "NEEDS_RESEARCH"
    # Its topic left the queue before it started (the client's schedule was switched off).
    CANCELLED = "CANCELLED"


# Typed by a person to request a manual retry with a fresh attempt budget.
RETRY_KEYWORD = "RETRY"

# Statuses written by an execution that never finished (the process crashed
# or was killed). The run lock guarantees no other run is active, so they
# are resumed from their last checkpoint.
IN_FLIGHT = {Status.READY.value, Status.PROCESSING.value, Status.CONTENT_GENERATED.value, Status.WP_DRAFT_CREATED.value}

# Values from before the lifecycle existed.
_LEGACY_NEW = {"", "PENDING"}
_LEGACY_RETRY = {"ERROR"}


class Trigger(str, Enum):
    NEW = "new"                    # first execution of a request
    AUTO_RETRY = "auto_retry"      # RETRY_REQUIRED picked up by a later run
    MANUAL_RETRY = "manual_retry"  # RETRY typed by a person / CLI / Discord button
    RESUME = "resume"              # previous execution was interrupted mid-flight


def trigger_for_status(raw_status: str) -> Trigger | None:
    """How a row with this status should be run, or None when it must be skipped."""
    status = (raw_status or "").strip().upper()
    if status in _LEGACY_NEW or status == Status.NEW.value:
        return Trigger.NEW
    if status == Status.RETRY_REQUIRED.value or status in _LEGACY_RETRY:
        return Trigger.AUTO_RETRY
    if status == RETRY_KEYWORD:
        return Trigger.MANUAL_RETRY
    if status in IN_FLIGHT:
        return Trigger.RESUME
    return None  # COMPLETED, FAILED, NEEDS_RESEARCH, and legacy approval statuses


# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------
def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex[:12]}"


def new_execution_id() -> str:
    return f"exe_{uuid.uuid4().hex[:12]}"


def approval_id_for(request_id: str) -> str:
    """Deterministic, so a retried request can never get a second approval record."""
    return "apr_" + hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class PipelineError(Exception):
    """An error that already knows whether retrying can help."""

    kind = "internal"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        kind: str | None = None,
        retryable: bool | None = None,
        details: list[str] | None = None,
    ):
        super().__init__(message)
        self.details = list(details or [])
        if kind is not None:
            self.kind = kind
        if retryable is not None:
            self.retryable = retryable


class RequestValidationError(PipelineError):
    kind = "validation"
    retryable = False


class DuplicateRequestError(PipelineError):
    kind = "duplicate"
    retryable = False


class ConfigError(PipelineError):
    kind = "config"
    retryable = False


@dataclass(frozen=True)
class ErrorInfo:
    kind: str        # timeout, network, rate_limit, server, auth, billing, config, llm_output, validation, duplicate, internal ...
    retryable: bool
    type: str        # exception class name
    message: str     # redacted, single line

    def as_dict(self) -> dict:
        return {"kind": self.kind, "retryable": self.retryable, "type": self.type, "message": self.message}


_SECRET_PATTERNS = [
    # PEM private keys (the Google service-account key)
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.DOTALL), "[PRIVATE KEY REDACTED]"),
    # OpenRouter / OpenAI-style keys
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    # Tavily search keys
    (re.compile(r"tvly-[A-Za-z0-9_\-]{8,}"), "tvly-***"),
    # Supabase secret keys, JSON Web Tokens (its older service key) and Jina keys, also when they stand alone
    (re.compile(r"sb_secret_[A-Za-z0-9_\-]{8,}"), "sb_secret_***"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[TOKEN REDACTED]"),
    (re.compile(r"\bjina_[A-Za-z0-9]{16,}"), "jina_***"),
    # Discord bot tokens: <base64 user id>.<timestamp>.<hmac>
    (re.compile(r"\b[MNO][A-Za-z\d_-]{23,27}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,40}\b"), "[DISCORD TOKEN REDACTED]"),
    # Authorization header values
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{6,}"), r"\1 ***"),
    # Credentials embedded in URLs: https://user:pass@host
    (re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1***:***@"),
    # WordPress Application Passwords: six groups of four with at least one digit
    (re.compile(r"\b(?=[A-Za-z0-9 ]*\d)(?:[A-Za-z0-9]{4} ){5}[A-Za-z0-9]{4}\b"), "[APP PASSWORD REDACTED]"),
    # key=value / "key": "value" for anything named like a secret
    (re.compile(r"(?i)((?:api[_-]?key|token|password|passwd|secret|private[_-]?key)[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,]+"), r"\1***"),
]


def redact(text: str) -> str:
    """Mask credentials before text reaches a log, a sheet cell or Discord."""
    if not text:
        return text
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    """Masks secrets in every log record, including formatted tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not break logging
            message = str(record.msg)
        if "\n" in message:
            # One entry, one line: a multi-line error (pydantic) otherwise leaves lines with no
            # timestamp that break grep and line-based parsing (TK-1584). Tracebacks stay as they are.
            message = " | ".join(part.strip() for part in message.splitlines() if part.strip())
        record.msg, record.args = redact(message), None
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def utf8_console() -> None:
    """Write the console log (stdout/stderr) as UTF-8, like logs/agent.log (TK-1584).

    On Windows a redirected or captured console uses the ANSI code page (cp1252). The same run's
    output was then partly UTF-8 (the log file) and partly cp1252, and reading it back one way
    garbled the other: "Blog · Factual" became "Blog Â· Factual", and characters cp1252 lacks
    (arrows, emoji) failed with "--- Logging error ---". Characters that still cannot be written
    are replaced, never raised.
    """
    import sys

    for stream in (sys.stdout, sys.stderr):
        if str(getattr(stream, "encoding", "") or "").lower().replace("-", "") == "utf8":
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):   # not a text stream we can change (e.g. a test capture)
            pass


def install_log_redaction() -> None:
    """Attach the redacting filter to every root-logger handler (safe to call repeatedly)."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())


class _DiscordVoiceFilter(logging.Filter):
    """Drop discord.py's 'X is not installed, voice will NOT be supported' notices.

    The bot only sends text messages, so missing voice libraries (PyNaCl,
    davey) are expected; the notice looked like an error on every run.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "voice will NOT be supported" not in record.getMessage()


def install_discord_voice_filter() -> None:
    """Silence the voice-support notice on discord.client (safe to call repeatedly)."""
    target = logging.getLogger("discord.client")
    if not any(isinstance(f, _DiscordVoiceFilter) for f in target.filters):
        target.addFilter(_DiscordVoiceFilter())


def _status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    resp = getattr(exc, "response", None)
    val = getattr(resp, "status_code", None)
    return val if isinstance(val, int) else None


def _kind_for_status(code: int) -> tuple[str, bool]:
    if code in (401, 403):
        return "auth", False
    if code == 402:
        return "billing", False
    if code in (408, 425):
        return "timeout", True
    if code == 429:
        return "rate_limit", True
    if code >= 500:
        return "server", True
    if code == 404:
        return "not_found", False
    return "client_error", False


_TEXT_RULES: list[tuple[re.Pattern, str, bool]] = [
    (re.compile(r"\bHTTP (401|403)\b|unauthori[sz]ed|invalid api key|incorrect password", re.IGNORECASE), "auth", False),
    (re.compile(r"\bHTTP 402\b|insufficient (credit|balance|funds)", re.IGNORECASE), "billing", False),
    (re.compile(r"\bHTTP 429\b|rate.?limit|too many requests", re.IGNORECASE), "rate_limit", True),
    (re.compile(r"\bHTTP 5\d\d\b|bad gateway|service unavailable|gateway time", re.IGNORECASE), "server", True),
    (re.compile(r"timed? ?out|timeout", re.IGNORECASE), "timeout", True),
    (re.compile(r"connection (refused|reset|aborted)|failed to establish|name resolution|max retries exceeded", re.IGNORECASE), "network", True),
    (re.compile(r"missing required environment variable|is not set\b|must use https|must be a numeric", re.IGNORECASE), "config", False),
    (re.compile(r"model .*not found|pull the model", re.IGNORECASE), "config", False),
]


def _is_instance(exc: BaseException, dotted: list[str]) -> bool:
    names = {f"{c.__module__}.{c.__name__}" for c in type(exc).__mro__}
    return any(d in names for d in dotted)


def classify_error(exc: BaseException) -> ErrorInfo:
    """Decide whether an exception is worth retrying, and label it for logs/alerts."""
    etype = type(exc).__name__
    message = redact(" ".join(str(exc).split()) or etype)[:1500]

    if _is_instance(exc, ["google.auth.exceptions.TransportError"]):
        # google-auth marks every TransportError retryable=False, but it is
        # raised for network failures while refreshing the access token.
        kind = "timeout" if re.search(r"timed? ?out", message, re.IGNORECASE) else "network"
        return ErrorInfo(kind, True, etype, message)

    explicit = getattr(exc, "retryable", None)
    if isinstance(explicit, bool):
        return ErrorInfo(str(getattr(exc, "kind", "") or "internal"), explicit, etype, message)

    if isinstance(exc, (TimeoutError, socket.timeout)) or _is_instance(
        exc, ["requests.exceptions.Timeout", "httpx.TimeoutException"]
    ):
        return ErrorInfo("timeout", True, etype, message)
    if isinstance(exc, ConnectionError) or _is_instance(
        exc,
        [
            "requests.exceptions.ConnectionError",
            "urllib3.exceptions.ProtocolError",
            "httpx.TransportError",
            "http.client.RemoteDisconnected",
        ],
    ):
        return ErrorInfo("network", True, etype, message)

    code = _status_code(exc)
    if code is not None:
        kind, retryable = _kind_for_status(code)
        if kind == "not_found" and _is_instance(exc, ["ollama._types.ResponseError"]):
            kind = "config"  # Ollama answers 404 when the model is not pulled
        return ErrorInfo(kind, retryable, etype, message)

    if _is_instance(exc, ["pydantic_core._pydantic_core.ValidationError"]) or isinstance(exc, json.JSONDecodeError):
        return ErrorInfo("llm_output", True, etype, message)

    for pattern, kind, retryable in _TEXT_RULES:
        if pattern.search(message):
            return ErrorInfo(kind, retryable, etype, message)

    if isinstance(exc, ValueError) and re.search(r"empty output|too short|invalid json", message, re.IGNORECASE):
        return ErrorInfo("llm_output", True, etype, message)

    # Unknown Python failure: retry a bounded number of times, then escalate.
    return ErrorInfo("internal", True, etype, message)


# ---------------------------------------------------------------------------
# Retry with exponential backoff
# ---------------------------------------------------------------------------
_sleep: Callable[[float], None] = time.sleep


def set_sleep(fn: Callable[[float], None]) -> None:
    """Tests replace the backoff sleep so retries run instantly."""
    global _sleep
    _sleep = fn


def backoff_delay(attempt: int, base_delay: float, max_delay: float) -> float:
    delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
    return delay * (0.75 + random.random() * 0.5)  # +/-25% jitter


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    label: str = "call",
    is_retryable: Callable[[BaseException], bool] | None = None,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    """Run fn, retrying transient failures with exponential backoff and jitter.

    Permanent failures (bad credentials, validation, 4xx) are raised at once.
    """
    attempts = max(1, attempts)
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:
            retryable = is_retryable(exc) if is_retryable else classify_error(exc).retryable
            if not retryable or attempt >= attempts:
                raise
            delay = backoff_delay(attempt, base_delay, max_delay)
            logger.warning(
                "%s failed (attempt %d/%d, %s: %s); retrying in %.1fs",
                label, attempt, attempts, type(exc).__name__, redact(str(exc))[:200], delay,
            )
            if on_retry:
                on_retry(attempt, exc)
            _sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover
