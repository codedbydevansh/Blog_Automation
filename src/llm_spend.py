"""Every paid model call, one JSON line each (logs/llm_calls.jsonl), and the spend limits built on it.

The log says which article, client and stage a call belonged to, when it started, how long it took,
and its tokens, cached tokens and cost, so speed and cost can be measured instead of guessed.

Limits, in US dollars (.env; 0 = no limit):
  MAX_COST_PER_ARTICLE_USD     one run of one article (default 0.50; a normal one is about 0.06)
  MAX_COST_PER_CLIENT_DAY_USD  one client, per UTC day (default 3)
  MAX_COST_PER_DAY_USD         everything, per UTC day (default 6)

A call over a limit is refused before it is sent (BudgetExceeded). The gate already
treats a judge or fact check that could not run as "needs review", so an article stopped half way is
flagged, never passed. An article stopped by a day limit goes back in the queue and waits for the next day;
one that reached its own limit needs a person. The article limit covers calls made for an article only,
not planning or client research. Limits are checked between calls: one call can go slightly over.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from reliability import PipelineError, env_float

logger = logging.getLogger("llm-spend")

_ROOT = Path(__file__).resolve().parent.parent
_lock = threading.Lock()
_context: dict[str, str] = {"request_id": "", "client_id": "", "stage": ""}
_article_cost = 0.0
_totals: dict[str, Any] = {"path": "", "day": "", "offset": 0, "all": 0.0, "clients": {}}


class BudgetExceeded(PipelineError):
    kind = "budget"
    retryable = False


def log_path() -> Path:
    p = Path(os.environ.get("LLM_CALL_LOG_PATH", "").strip() or "logs/llm_calls.jsonl")
    return p if p.is_absolute() else _ROOT / p


def set_context(**values: str) -> None:
    """What the next calls belong to: request_id, client_id, stage."""
    with _lock:
        _context.update({k: str(v or "") for k, v in values.items() if k in _context})


def start_article() -> None:
    """A new article run: its own cost starts at zero."""
    global _article_cost
    with _lock:
        _article_cost = 0.0


def record(*, model: str, kind: str, schema: str = "", backend: str = "", seconds: float | None = None,
           first_output_s: float | None = None, prompt_tokens: int = 0, completion_tokens: int = 0,
           cached_tokens: int = 0, cost_usd: float = 0.0) -> None:
    """Add one finished call to the log. Never raises: a full disk must not stop an article."""
    global _article_cost
    now = datetime.now(UTC)
    with _lock:
        if _context["request_id"]:
            _article_cost += float(cost_usd or 0.0)
        row = {
            "at": now.isoformat(timespec="milliseconds"),
            "started_at": (now - timedelta(seconds=seconds)).isoformat(timespec="milliseconds") if seconds else "",
            **_context, "call": schema, "kind": kind, "model": model, "backend": backend,
            "seconds": None if seconds is None else round(seconds, 2),
            "first_output_s": None if first_output_s is None else round(first_output_s, 2),
            "prompt_tokens": int(prompt_tokens or 0), "completion_tokens": int(completion_tokens or 0),
            "cached_tokens": int(cached_tokens or 0), "cost_usd": round(float(cost_usd or 0.0), 6),
        }
        try:
            path = log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning("Could not write the model call log: %s", type(exc).__name__)


def _today() -> tuple[float, dict[str, float]]:
    """(spent today, spent today per client), from the log: the bot and the scheduler share it.
    Only lines added since the last look are read. Call with _lock held."""
    path, day = log_path(), datetime.now(UTC).date().isoformat()
    size = path.stat().st_size if path.exists() else 0
    if _totals["path"] != str(path) or _totals["day"] != day or size < _totals["offset"]:
        _totals.update(path=str(path), day=day, offset=0, all=0.0, clients={})
    if size > _totals["offset"]:
        with path.open("rb") as f:
            f.seek(_totals["offset"])
            data = f.read()
        end = data.rfind(b"\n") + 1           # a line another process is still writing waits
        _totals["offset"] += end
        for line in data[:end].splitlines():
            try:
                row = json.loads(line)
                if not str(row["at"]).startswith(day):
                    continue
                cost = float(row["cost_usd"])
            except (ValueError, KeyError, TypeError):
                continue
            _totals["all"] += cost
            client = str(row.get("client_id") or "")
            _totals["clients"][client] = _totals["clients"].get(client, 0.0) + cost
    return _totals["all"], _totals["clients"]


def _limit(name: str, default: float) -> float:
    return env_float(name, default, 0.0, 100000.0)


def problem(client_id: str | None = None, *, article: bool = True) -> str:
    """Why no more may be spent now, '' when it may. client_id: default, the one set in the context."""
    with _lock:
        client = _context["client_id"] if client_id is None else client_id
        cap = _limit("MAX_COST_PER_ARTICLE_USD", 0.50)
        if article and cap and _context["request_id"] and _article_cost >= cap:
            return f"this article reached its limit of ${cap:.2f} (MAX_COST_PER_ARTICLE_USD)"
        try:
            total, clients = _today()
        except OSError as exc:
            return f"today's spend could not be read ({type(exc).__name__})"
        cap = _limit("MAX_COST_PER_DAY_USD", 6.0)
        if cap and total >= cap:
            return f"today's limit of ${cap:.2f} is used up (MAX_COST_PER_DAY_USD)"
        cap = _limit("MAX_COST_PER_CLIENT_DAY_USD", 3.0)
        if client and cap and clients.get(client, 0.0) >= cap:
            return f"{client} reached its limit of ${cap:.2f} for today (MAX_COST_PER_CLIENT_DAY_USD)"
    return ""


def check() -> None:
    """Called before every paid call."""
    day = problem(article=False)
    why = day or problem()
    if why:
        raise BudgetExceeded(f"Spend limit: {why}", retryable=bool(day))
