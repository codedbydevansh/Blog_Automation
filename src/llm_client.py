"""Provider routing for LLM calls: local Ollama, hosted OpenRouter, or both.

Settings (.env):
  LLM_PROVIDER           ollama | openrouter | auto   (default ollama)
                         auto = Ollama first, then LLM_FALLBACK_PROVIDER
  LLM_FALLBACK_PROVIDER  openrouter | ollama | none   (used when the first
                         provider errors or returns nothing)
  QUALITY_JUDGE_PROVIDER same values; the quality judge's provider
                         (default: LLM_PROVIDER)
  OPENROUTER_API_KEY, OPENROUTER_MODEL, OPENROUTER_JUDGE_MODEL (default
  OPENROUTER_MODEL), OPENROUTER_SITE_URL, OPENROUTER_APP_NAME,
  OPENROUTER_REASONING   off | low | medium | high (default off)
  OPENROUTER_STALL_SECONDS  give up on a call (and retry) when the model
                         sends no output for this long (default 30). Calls
                         are streamed, so a slow model that is still writing
                         is never cut off, but a hung provider is noticed in
                         seconds, not minutes.
  OPENROUTER_GAP_SECONDS when an attempt's connection goes silent this long
                         (default 15, 5-600: no output and no keep-alive), a
                         second attempt starts alongside it and the first
                         complete reply wins. The silent stream stays open:
                         silences on the network path to OpenRouter often end
                         and the (already finished) reply then arrives at once.
  OPENROUTER_GIVEUP_SECONDS a stream silent this long is abandoned for good
                         (default 90, 20-900, never under the stall limit).

Every LLM call (OpenRouter or Ollama) adds its provider:model, token counts
and dollar cost to USAGE so each execution can log real spend. Ollama is
local, so its cost is $0. An OpenRouter attempt that is abandoned mid-stream
is still billed for what was generated: its usage is recorded when the stream
sent it, and otherwise it is logged and counted in USAGE["unpriced_calls"].

LLM_RETRY_ATTEMPTS (default 3) bounds retries of transient Ollama errors
when no fallback provider is configured; OpenRouter retries internally.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from typing import Any
from collections.abc import Callable

import requests

import llm_spend
from reliability import backoff_delay, classify_error, one_line, retry_call

logger = logging.getLogger("llm-client")

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
_VALID = {"ollama", "openrouter"}

_usage_lock = threading.Lock()
USAGE: dict[str, Any] = {
    "calls": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "cost_usd": 0.0,
    "hosted_calls": 0,   # calls that cost money (OpenRouter)
    "unpriced_calls": 0,  # abandoned OpenRouter attempts whose cost is unknown
    "abandoned_calls": 0,  # attempts closed before their reply was used (priced, inside "calls")
    "image_calls": 0,      # featured-image generations (inside "calls")
    "models": [],        # "provider:model", in first-use order
}


def _copy(usage: dict[str, Any]) -> dict[str, Any]:
    out = dict(usage)
    out["models"] = list(usage["models"])
    return out


# Abandoned attempts priced later from OpenRouter's generation record (the usage chunk never came).
# A lookup only lands in the usage it started in: _usage_epoch moves on with every reset.
_usage_epoch = 0
_pricing: list[threading.Thread] = []
GENERATION_URL = "https://openrouter.ai/api/v1/generation"
PRICE_RETRY_DELAYS = (3.0, 6.0, 12.0, 24.0)   # the record appears once the provider finishes


def reset_usage() -> dict[str, Any]:
    global _usage_epoch
    with _usage_lock:
        _usage_epoch += 1
        snapshot = _copy(USAGE)
        USAGE.update(
            calls=0, prompt_tokens=0, completion_tokens=0, cost_usd=0.0, hosted_calls=0, unpriced_calls=0,
            abandoned_calls=0, image_calls=0, models=[],
        )
    return snapshot


def usage_snapshot(settle: float = 0.0) -> dict[str, Any]:
    """The usage so far; with `settle`, first wait up to that many seconds for abandoned
    attempts still being priced, so the logged spend includes them."""
    if settle > 0:
        settle_pricing(settle)
    with _usage_lock:
        return _copy(USAGE)


def settle_pricing(timeout: float) -> None:
    deadline = time.monotonic() + timeout
    for thread in list(_pricing):   # noqa: PERF101 - a copy: lookups may start meanwhile
        thread.join(max(0.0, deadline - time.monotonic()))
    _pricing[:] = [t for t in _pricing if t.is_alive()]


def _generation_cost(gen_id: str) -> dict | None:
    """OpenRouter's record of one generation (tokens and cost), or None while it is not ready."""
    try:
        resp = requests.get(GENERATION_URL, headers=_headers(), params={"id": gen_id}, timeout=15)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        data = (resp.json() or {}).get("data") or {}
    except ValueError:
        return None
    return data if data.get("total_cost") is not None else None


def _price_later(gen_id: str, label: str, schema_name: str) -> None:
    """Look up an abandoned attempt's real cost and move it from unpriced into the spend."""
    epoch = _usage_epoch

    def run() -> None:
        from reliability import _sleep

        for delay in PRICE_RETRY_DELAYS:
            _sleep(delay)
            data = _generation_cost(gen_id)
            if data is None:
                continue
            with _usage_lock:
                if epoch != _usage_epoch:
                    return   # the run it belonged to has already been logged
                USAGE["unpriced_calls"] = max(0, int(USAGE["unpriced_calls"]) - 1)
            record_usage("openrouter", str(data.get("model") or label),
                         int(data.get("tokens_prompt") or 0), int(data.get("tokens_completion") or 0),
                         float(data.get("total_cost") or 0.0), kind="abandoned", schema=schema_name)
            logger.info("Abandoned OpenRouter %s attempt priced from its generation record: %d tokens, $%.4f",
                        schema_name, int(data.get("tokens_prompt") or 0) + int(data.get("tokens_completion") or 0),
                        float(data.get("total_cost") or 0.0))
            return
        logger.warning("Abandoned OpenRouter %s attempt %s: no cost found; it stays out of the logged spend",
                       schema_name, gen_id)

    thread = threading.Thread(target=run, daemon=True)
    _pricing.append(thread)
    thread.start()


def record_usage(
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost_usd: float = 0.0,
    kind: str = "text",
    **details: Any,
) -> None:
    """Add one call to the run's usage and to the call log (llm_spend.record gets `details`:
    schema, backend, seconds, first_output_s, cached_tokens); kind is "text", "image" or "abandoned" (an attempt
    closed before its reply was used, so calls = text + image + abandoned)."""
    label = f"{provider}:{model}"
    with _usage_lock:
        USAGE["calls"] += 1
        if kind == "abandoned":
            USAGE["abandoned_calls"] += 1
        elif kind == "image":
            USAGE["image_calls"] += 1
        USAGE["prompt_tokens"] += int(prompt_tokens or 0)
        USAGE["completion_tokens"] += int(completion_tokens or 0)
        USAGE["cost_usd"] += float(cost_usd or 0.0)
        if provider == "openrouter":
            USAGE["hosted_calls"] += 1
        if label not in USAGE["models"]:
            USAGE["models"].append(label)
    llm_spend.record(model=label, kind=kind, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                     cost_usd=cost_usd, **details)


def cached_tokens(usage: dict[str, Any]) -> int:
    """Prompt tokens read from the provider's cache (usage.prompt_tokens_details.cached_tokens)."""
    found = usage.get("prompt_tokens_details")
    return int(found.get("cached_tokens") or 0) if isinstance(found, dict) else 0


def provider_chain(kind: str = "generator") -> list[str]:
    """Providers to try, in order, for 'generator' or 'judge' calls."""
    base = os.environ.get("LLM_PROVIDER", "").strip().lower() or "ollama"
    primary = base
    if kind == "judge":
        primary = os.environ.get("QUALITY_JUDGE_PROVIDER", "").strip().lower() or base
    fallback = os.environ.get("LLM_FALLBACK_PROVIDER", "").strip().lower()

    if primary == "auto":
        chain = ["ollama", fallback if fallback in _VALID else "openrouter"]
    elif primary in _VALID:
        chain = [primary] + ([fallback] if fallback in _VALID else [])
    else:
        logger.warning("Unknown LLM provider %r; using ollama", primary)
        chain = ["ollama"]
    # De-duplicate, and skip OpenRouter when no key is configured.
    out: list[str] = []
    for p in chain:
        if p in out:
            continue
        if p == "openrouter" and not os.environ.get("OPENROUTER_API_KEY", "").strip():
            if p == chain[0]:
                raise RuntimeError("LLM provider is openrouter but OPENROUTER_API_KEY is not set")
            continue
        out.append(p)
    return out


def openrouter_model(kind: str = "generator") -> str:
    model = os.environ.get("OPENROUTER_MODEL", "").strip()
    if kind == "judge":
        model = os.environ.get("OPENROUTER_JUDGE_MODEL", "").strip() or model
    if not model:
        raise RuntimeError("OPENROUTER_MODEL is not set")
    return model


def _headers() -> dict[str, str]:
    h = {
        "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY'].strip()}",
        "Content-Type": "application/json",
    }
    site = os.environ.get("OPENROUTER_SITE_URL", "").strip()
    app = os.environ.get("OPENROUTER_APP_NAME", "").strip()
    if site:
        h["HTTP-Referer"] = site
    if app:
        h["X-Title"] = app
    return h


class StreamStalled(RuntimeError):
    """The model stopped sending output (a hung upstream provider)."""


class StreamCutOff(RuntimeError):
    """The stream closed mid-reply: no "[DONE]" and no finish_reason arrived."""


DEFAULT_STALL_SECONDS = 30.0
# Once the model is writing, chunks arrive many times a second: a gap this long means it hung.
DEFAULT_GAP_SECONDS = 15.0


def _env_seconds(name: str, default: float, low: float, high: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return max(low, min(float(raw), high)) if raw else default
    except ValueError:
        return default


def _stall_seconds() -> float:
    return _env_seconds("OPENROUTER_STALL_SECONDS", DEFAULT_STALL_SECONDS, 10.0, 600.0)


def _gap_seconds() -> float:
    return _env_seconds("OPENROUTER_GAP_SECONDS", DEFAULT_GAP_SECONDS, 5.0, 600.0)


# A stream silent this long is dead. Shorter silences are usually the network path to
# OpenRouter: every stalled attempt checked on 2026-12-17 had finished upstream ("stop").
DEFAULT_GIVEUP_SECONDS = 90.0


def _fallback_model(model: str) -> str:
    """OPENROUTER_FALLBACK_MODEL, when set and different from `model` ('' = none)."""
    fallback = os.environ.get("OPENROUTER_FALLBACK_MODEL", "").strip()
    return fallback if fallback and fallback != model else ""


MAX_AVOIDED_PROVIDERS = 3   # an ignore list this long still leaves the model's other providers


def _giveup_seconds() -> float:
    return _env_seconds("OPENROUTER_GIVEUP_SECONDS", DEFAULT_GIVEUP_SECONDS, 20.0, 900.0)


def _read_stream(
    resp,
    *,
    stall: float,
    total: float,
    gap: float | None = None,
    progress: dict[str, Any] | None = None,
    sent_at: float | None = None,
) -> dict:
    """Collect an OpenRouter SSE stream into the non-streaming response shape.

    OpenRouter sends ": OPENROUTER PROCESSING" comments while it waits on the
    provider, so a quiet socket alone does not reveal a hung provider: the
    call is abandoned when no output token arrives for `stall` seconds before
    the first one, or when the whole call runs past `total` seconds. Once
    output has started, the stream is abandoned when nothing at all (output or
    keep-alive comment) arrives for `gap` seconds (capped at `stall`), or when
    keep-alives arrive but no output does for `stall` seconds.

    A stream that stops before "[DONE]" or a finish_reason was cut off (the
    connection closed mid-reply): that raises StreamCutOff so the call is
    retried, instead of returning half a JSON reply as if it were whole.

    `progress`, when given, is filled as the stream is read (model, generation
    id, usage, characters received, monotonic time of the last line in
    "last_activity") so a caller can watch the attempt and still account for
    one that raises part way through.

    `gap` defaults to OPENROUTER_GAP_SECONDS capped at `stall`; an explicit
    `gap` is used as given (openrouter_chat passes its give-up limit).

    `sent_at` is the monotonic time the request was sent: first output, the wait for it and
    the whole-call limit count from there, not from when the response headers came back
    (a provider can hold the headers for most of the wait).
    """
    gap = min(_gap_seconds(), stall) if gap is None else gap
    progress = {} if progress is None else progress
    progress.setdefault("chars", 0)
    last_alive = time.monotonic()
    started = last_output = last_alive if sent_at is None else min(sent_at, last_alive)
    first_output: float | None = None
    parts: list[str] = []
    done = False
    out: dict[str, Any] = {"choices": [{"message": {"content": ""}, "finish_reason": None}]}
    # Read bytes and decode each line as UTF-8 ourselves. The SSE response
    # has no charset, so decode_unicode=True would use Latin-1: emoji become
    # mojibake ("🚨" -> "ð¨"), and "✅" decodes to a \x85 that splitlines()
    # treats as a line break, cutting chunks in half so they were dropped.
    for raw_bytes in resp.iter_lines():
        raw = raw_bytes.decode("utf-8", errors="replace") if raw_bytes else ""
        now = time.monotonic()
        if first_output is None:
            if now - last_output > stall:
                raise StreamStalled(f"no output for {now - last_output:.0f}s before the first output (limit {stall:.0f}s)")
        elif now - last_alive > gap:
            raise StreamStalled(f"nothing received for {now - last_alive:.0f}s mid-reply (limit {gap:.0f}s)")
        elif now - last_output > stall:
            raise StreamStalled(f"no output for {now - last_output:.0f}s mid-reply, keep-alives only (limit {stall:.0f}s)")
        if now - started > total:
            raise StreamStalled(f"call exceeded its {total:.0f}s limit")
        progress["last_activity"] = now
        if raw.startswith(":"):
            last_alive = now  # OpenRouter keep-alive: the provider is still working
            continue
        if not raw.startswith("data:"):
            continue
        payload = raw[5:].strip()
        if payload == "[DONE]":
            done = True
            break
        try:
            chunk = json.loads(payload)
        except ValueError:
            continue
        if "error" in chunk:
            return {"error": chunk["error"]}
        if chunk.get("id"):
            progress["id"] = chunk["id"]
        if chunk.get("model"):
            out["model"] = progress["model"] = chunk["model"]
        if chunk.get("provider"):
            out["provider"] = progress["provider"] = chunk["provider"]
        if chunk.get("usage"):
            out["usage"] = progress["usage"] = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = (choice.get("delta") or {}).get("content")
            if delta:
                parts.append(delta)
                progress["chars"] += len(delta)
                last_output = last_alive = now
                if first_output is None:
                    first_output = now - started
            if choice.get("finish_reason"):
                out["choices"][0]["finish_reason"] = choice["finish_reason"]
    text = "".join(parts)
    if not done and not out["choices"][0]["finish_reason"]:
        raise StreamCutOff(f"stream ended after {len(text)} characters without [DONE] or a finish reason")
    out["choices"][0]["message"]["content"] = text
    out["first_output_s"] = first_output
    return out


def _record_abandoned(model: str, schema_name: str, progress: dict[str, Any]) -> None:
    """Account for an attempt that was abandoned after OpenRouter accepted it.

    OpenRouter bills the tokens generated before a stream is cut off or
    dropped, so the attempt goes into USAGE: with its real numbers when the
    usage chunk arrived, otherwise counted as unpriced and logged.
    """
    usage = progress.get("usage") or {}
    label = str(progress.get("model") or model)
    if usage:
        cost = float(usage.get("cost") or 0.0)
        record_usage(
            "openrouter", label,
            int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), cost,
            kind="abandoned", schema=schema_name, cached_tokens=cached_tokens(usage),
        )
        logger.info("Abandoned OpenRouter %s attempt still billed: %d tokens, $%.4f", schema_name,
                    int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0), cost)
        return
    with _usage_lock:
        USAGE["unpriced_calls"] += 1
        if f"openrouter:{label}" not in USAGE["models"]:
            USAGE["models"].append(f"openrouter:{label}")
    if progress.get("id"):
        logger.info("Abandoned OpenRouter %s attempt after %d characters; pricing generation %s from OpenRouter",
                    schema_name, int(progress.get("chars") or 0), progress["id"])
        _price_later(str(progress["id"]), label, schema_name)
        return
    logger.warning(
        "Abandoned OpenRouter %s attempt after %d characters; cost unknown (not in the logged spend)",
        schema_name, int(progress.get("chars") or 0),
    )


def openrouter_chat(
    system: str,
    user: str,
    schema: dict | None,
    *,
    model: str,
    temperature: float,
    max_tokens: int,
    schema_name: str = "response",
    timeout: float = 300,
    top_p: float | None = None,
    reasoning_effort: str | None = None,
    attempts: int = 3,
    frequency_penalty: float | None = None,
) -> str | None:
    """One OpenRouter chat call returning the message text (JSON when schema is given)."""
    llm_spend.check()
    body: dict = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "usage": {"include": True},
    }
    if top_p is not None:
        body["top_p"] = top_p
    if frequency_penalty:
        body["frequency_penalty"] = frequency_penalty
    effort = (reasoning_effort if reasoning_effort is not None else os.environ.get("OPENROUTER_REASONING", "off")).strip().lower()
    body["reasoning"] = {"enabled": False} if effort in ("", "off", "none", "false") else {"effort": effort, "exclude": True}
    if schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": False, "schema": schema},
        }

    body["stream"] = True
    stall = _stall_seconds()
    if "effort" in body["reasoning"]:
        stall = max(stall, 180.0)  # hidden reasoning sends no output while the model thinks
    gap = _gap_seconds()
    giveup = max(_giveup_seconds(), stall)
    changed = threading.Event()
    running: list[_Attempt] = []
    started = 0
    last_err = ""
    wait_before_next = True
    fallback = _fallback_model(model)
    avoid: list[str] = []   # providers that stalled or failed in this call: a retry never goes back to them

    def avoid_provider(attempt: _Attempt) -> None:
        name = str(attempt.progress.get("provider") or "")
        if name and name not in avoid:
            avoid.append(name)
            del avoid[:-MAX_AVOIDED_PROVIDERS]

    def start() -> None:
        nonlocal started
        started += 1
        sent = copy.deepcopy(body)
        use = model
        if fallback:
            # OpenRouter's own fallback list; the last attempt leads with the fallback model.
            last = attempts > 1 and started == attempts
            use = fallback if last else model
            sent["model"], sent["models"] = use, ([fallback, model] if last else [model, fallback])
        if avoid:
            sent["provider"] = {"ignore": list(avoid)}
        # Logged before the call: a long wait now shows what it is waiting on.
        logger.info(
            "OpenRouter %s call to %s%s (attempt %d/%d; limits: first output %.0fs, silence %.0fs starts "
            "a second attempt, connection dropped after %.0fs with nothing received, %.0fs in all)...",
            schema_name, use, f", avoiding {', '.join(avoid)}" if avoid else "", started, attempts,
            stall, gap, giveup, timeout,
        )
        running.append(_Attempt(started, sent, stall, giveup, timeout, changed, schema_name))

    def drop_others(reason: str) -> None:
        for other in running:
            other.cancel(reason)
            if other.status is None:
                # Still waiting for OpenRouter's headers: if the request is accepted, the
                # attempt's own thread accounts for it, and the run's spend waits for that.
                _pricing.append(other.thread)
            other.account_abandoned()
        running.clear()

    start()
    while True:
        changed.wait(0.25)
        changed.clear()
        for a in [a for a in running if a.finished]:
            running.remove(a)
            if a.status == 200 and not a.error:
                drop_others(f"attempt {a.number} finished first")
                data = a.data or {}
                usage = data.get("usage") or {}
                record_usage(
                    "openrouter",
                    str(data.get("model") or model),
                    int(usage.get("prompt_tokens") or 0),
                    int(usage.get("completion_tokens") or 0),
                    float(usage.get("cost") or 0.0),
                    schema=schema_name, backend=str(data.get("provider") or ""),
                    seconds=time.monotonic() - a.started, first_output_s=data.get("first_output_s"),
                    cached_tokens=cached_tokens(usage),
                )
                choice = (data.get("choices") or [{}])[0]
                first = data.get("first_output_s")
                logger.info(
                    "OpenRouter %s call done in %.1fs via %s (first output after %s, %d tokens, $%.4f)",
                    schema_name, time.monotonic() - a.started, data.get("provider") or "unknown provider",
                    f"{first:.1f}s" if first is not None else "n/a",
                    int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0),
                    float(usage.get("cost") or 0.0),
                )
                if choice.get("finish_reason") == "length":
                    logger.warning("OpenRouter output hit max_tokens=%d", max_tokens)
                return ((choice.get("message") or {}).get("content") or "").strip() or None
            if a.status in (401, 402, 403):
                # Bad key / no credit: retrying will not help. Never log the key.
                drop_others("the key was refused")
                raise RuntimeError(f"OpenRouter HTTP {a.status}: {a.text}")
            if a.status == 400 and schema is not None and body["response_format"].get("type") == "json_schema":
                # Provider rejected structured output: fall back to JSON mode
                # with the schema spelled out in the prompt.
                logger.warning("OpenRouter rejected json_schema; retrying in json_object mode")
                body["response_format"] = {"type": "json_object"}
                body["messages"][0]["content"] = (
                    f"{system}\n\nReturn ONLY a JSON object matching this JSON schema:\n{schema}"
                )
                wait_before_next = False
                continue
            if a.status == 404 and avoid:
                # Every provider left was ignored ("no endpoints"): try again with all of them.
                logger.warning("OpenRouter has no provider left after avoiding %s; retrying with all of them",
                               ", ".join(avoid))
                avoid.clear()
                wait_before_next = False
                continue
            last_err = a.error or f"HTTP {a.status}: {a.text}"
            a.account_abandoned()
            avoid_provider(a)
            logger.warning(
                "OpenRouter %s attempt %d/%d failed%s: %s%s",
                schema_name, a.number, attempts,
                f" on {a.progress['provider']}" if a.progress.get("provider") else "", last_err[:200],
                "; retrying" if started < attempts or running else "",
            )
        if not running:
            if started >= attempts:
                raise RuntimeError(f"OpenRouter call failed after retries ({last_err})")
            if wait_before_next:
                from reliability import _sleep

                # Rate limited (free models): wait longer instead of hammering.
                _sleep(20.0 * started if last_err.startswith("HTTP 429") else backoff_delay(started, 2.0, 20.0))
            wait_before_next = True
            start()
        elif len(running) == 1 and started < attempts:
            a = running[0]
            silent = time.monotonic() - a.progress["last_activity"]
            if silent >= gap:
                # Keep the silent stream open (its reply often arrives once the network recovers)
                # and race a fresh connection against it.
                logger.warning(
                    "OpenRouter %s attempt %d silent for %.0fs after %d characters%s; starting attempt %d "
                    "alongside it, first complete reply wins",
                    schema_name, a.number, silent, int(a.progress.get("chars") or 0),
                    f" on {a.progress['provider']}" if a.progress.get("provider") else "", started + 1,
                )
                avoid_provider(a)
                start()


class _Attempt:
    """One streamed OpenRouter request, read on its own thread so a silent one can be raced."""

    def __init__(self, number: int, body: dict, stall: float, giveup: float, total: float,
                 changed: threading.Event, schema_name: str = "response") -> None:
        self.number = number
        self.model = str(body.get("model") or "")   # what this attempt was sent with (fallback or primary)
        self.schema_name = schema_name
        self.epoch = _usage_epoch
        self.started = time.monotonic()
        self.progress: dict[str, Any] = {"chars": 0, "last_activity": self.started}
        self.status: int | None = None
        self.text = ""
        self.data: dict | None = None
        self.error = ""
        self.finished = False
        self.cancelled = False
        self.cancel_reason = ""
        self._accounted = False
        self._lock = threading.Lock()
        self._resp = None
        self.thread = threading.Thread(target=self._run, args=(body, stall, giveup, total, changed), daemon=True)
        self.thread.start()

    def account_abandoned(self) -> None:
        """Put this attempt in the run's usage once, if OpenRouter accepted it (HTTP 200).

        Called by whoever drops it, and by its own thread when the headers arrive only after
        it was cancelled; the lock makes sure only one of them counts it.
        """
        with self._lock:
            if self.status != 200 or self._accounted:
                return
            self._accounted = True
        if self.epoch != _usage_epoch:
            return   # the run it belonged to has already been logged
        if self.cancel_reason:
            logger.info("OpenRouter %s attempt %d closed: %s", self.schema_name, self.number, self.cancel_reason)
        _record_abandoned(self.model, self.schema_name, self.progress)

    def cancel(self, reason: str = "") -> None:
        self.cancel_reason = reason
        self.cancelled = True
        resp = self._resp
        if resp is not None:
            try:
                resp.close()  # unblocks the reading thread
            except Exception:  # noqa: BLE001 - closing a half-read stream may raise; it is abandoned anyway
                pass

    def _run(self, body: dict, stall: float, giveup: float, total: float, changed: threading.Event) -> None:
        try:
            # The read timeout covers a connection that sends nothing at all, keep-alives included.
            resp = requests.post(OPENROUTER_URL, headers=_headers(), json=body,
                                 timeout=(15, giveup), stream=True)
        except requests.Timeout:
            # Named like the stream's own stall messages (TK-1582), not as a bare "Read timed out".
            self.error = f"request failed: no response within {giveup:.0f}s (connection limit {giveup:.0f}s)"
        except requests.RequestException as exc:
            self.error = f"request failed: {exc}"
        else:
            self._resp = resp
            self.status = resp.status_code
            try:
                if self.cancelled:
                    # Dropped while waiting for headers: OpenRouter accepted it all the same.
                    self.error = "cancelled"
                    self.account_abandoned()
                elif resp.status_code == 200:
                    try:
                        self.data = _read_stream(resp, stall=stall, total=total, gap=giveup, progress=self.progress,
                                                 sent_at=self.started)
                    except (requests.Timeout, requests.ConnectionError) as exc:
                        if not self.cancelled and "timed out" in str(exc).lower():
                            msg = f"nothing received for {giveup:.0f}s mid-reply (connection limit {giveup:.0f}s)"
                        else:
                            msg = str(exc)
                        self.data = {"error": f"stream failed: {msg}"}
                    except Exception as exc:  # noqa: BLE001 - stalls, cut-offs, and a close from cancel()
                        self.data = {"error": f"stream failed: {exc}"}
                    if "error" in self.data:
                        self.error = f"error: {str(self.data['error'])[:200]}"
                else:
                    self.text = resp.text[:200]
            finally:
                resp.close()
        finally:
            self.finished = True
            changed.set()


def _llm_retry_attempts() -> int:
    raw = os.environ.get("LLM_RETRY_ATTEMPTS", "").strip()
    return max(1, min(int(raw), 6)) if raw.isdigit() else 3


# When Ollama is not running, every call would first wait on a refused
# connection and log a warning. After one refusal, skip Ollama (while a
# fallback exists) until this many seconds pass, then probe it again.
OLLAMA_DOWN_SECONDS = 600
_ollama_down_until = 0.0

_UNREACHABLE_MARKERS = (
    "actively refused",
    "connection refused",
    "10061",
    "failed to connect to ollama",
    "failed to establish a new connection",
    "max retries exceeded",
)


def _is_unreachable(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, requests.ConnectionError)):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return "connecterror" in text or any(m in text for m in _UNREACHABLE_MARKERS)


def _ollama_skipped() -> bool:
    return time.monotonic() < _ollama_down_until


def call_with_fallback(kind: str, calls: dict[str, Callable[[], str | None]]) -> str | None:
    """Try each provider in provider_chain(kind); move on when one errors or returns nothing."""
    global _ollama_down_until
    chain = provider_chain(kind)
    if len(chain) > 1 and "ollama" in chain and _ollama_skipped():
        chain = [p for p in chain if p != "ollama"]
    last_exc: Exception | None = None
    failures = 0
    for i, name in enumerate(chain):
        has_next = i + 1 < len(chain)
        if name == "ollama":
            logger.info("%s call via ollama (local)...", kind)
        try:
            if name == "ollama" and not has_next:
                # Last provider standing: ride out timeouts and dropped
                # connections instead of failing the whole request.
                text = retry_call(
                    calls[name],
                    attempts=_llm_retry_attempts(),
                    base_delay=3.0,
                    label=f"{kind} call via ollama",
                    is_retryable=lambda e: classify_error(e).retryable,
                )
            else:
                text = calls[name]()
        except Exception as exc:  # noqa: BLE001 - any provider failure triggers the fallback
            last_exc = exc
            failures += 1
            if name == "ollama" and _is_unreachable(exc) and i + 1 < len(chain):
                _ollama_down_until = time.monotonic() + OLLAMA_DOWN_SECONDS
                logger.warning(
                    "Ollama is not reachable (%s); switching to %s for the next %d minutes",
                    one_line(exc, 120), chain[i + 1], OLLAMA_DOWN_SECONDS // 60,
                )
            else:
                logger.warning("%s call via %s failed: %s", kind, name, one_line(exc))
            continue
        if text:
            if i > 0:
                logger.info("%s call served by fallback provider %s", kind, name)
            return text
        logger.warning("%s call via %s returned no content", kind, name)
    if last_exc is not None and failures == len(chain):
        # Every provider raised: surface the real error (auth, timeout, ...)
        # so the pipeline can tell a retryable failure from a permanent one.
        raise last_exc
    return None
