"""Decision log for one website research run (crawl -> site profile -> topic plan).

Every run of topic_planner.plan_topics writes two files, one pair per run:

    logs/site_runs/<host>/<UTC time>_<run id>.jsonl   one JSON object per event, written as it happens
    logs/site_runs/<host>/<UTC time>_<run id>.md      the same events as a readable report, written at the end

Events fall in four sections:

    read    what the run read: pages crawled, posts found, what the site profile says
    decide  what it chose: topics, keywords, audience, tone, outline, links, each with a reason
    skip    what it considered and did not use, and why
    step    everything else in time order: LLM calls, retries, fallbacks, warnings, errors

The JSON lines file is written line by line, so a run that crashes still leaves its
log behind. Writing the log never stops a run: file errors are logged and ignored.

Settings: SITE_RUN_LOG_DIR (default logs/site_runs).
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import secrets
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("run-trace")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
SECTIONS = {
    "read": "1. What it read",
    "decide": "2. What it decided",
    "skip": "3. What it skipped",
    "step": "4. Steps",
}
# Log records from these loggers become "step" events while a trace is active.
TRACED_LOGGERS = ("site-crawler", "topic-planner", "llm-client", "reliability", "content-generator", "sheets-client")

_current: contextvars.ContextVar[RunTrace | _Buffer | None] = contextvars.ContextVar("run_trace", default=None)


class _Buffer:
    """What a worker thread records for a run, kept apart and replayed in one block (see in_worker)."""

    def __init__(self, parent: RunTrace):
        self.parent = parent
        self.events: list[dict] = []

    def add(self, section: str, title: str, detail: Any = None, level: str = "info") -> None:
        self.events.append({"ts": _iso(_now()), "section": section, "title": title, "detail": detail, "level": level})


def in_worker(fn: Callable[[], Any]) -> Callable[[], tuple[Any, BaseException | None, list[dict]]]:
    """Wrap `fn` to run in a worker thread: returns (value, error, events) instead of raising.

    Call it on the run's own thread (it captures the active trace there); run
    the returned function in the worker.

    A worker thread does not see the run's trace, and two jobs logging into it
    at once would interleave their entries. So the worker records into its own
    buffer; the caller hands the events to replay() when the job is done, and
    the decision log reads as if the job had run on its own.
    """
    parent = _current.get()

    def run() -> tuple[Any, BaseException | None, list[dict]]:
        buf = _Buffer(parent) if isinstance(parent, RunTrace) else None
        token = _current.set(buf)
        try:
            return fn(), None, buf.events if buf else []
        except Exception as exc:  # noqa: BLE001 - handed back to the caller
            return None, exc, buf.events if buf else []
        finally:
            _current.reset(token)

    return run


def replay(events: list[dict]) -> None:
    """Add a worker's events (from in_worker) to the active trace, with their original times."""
    trace = current()
    if trace is not None:
        for e in events:
            trace.add(e["section"], e["title"], e["detail"], e["level"], ts=e["ts"])


def default_dir() -> Path:
    raw = os.environ.get("SITE_RUN_LOG_DIR", "").strip() or "logs/site_runs"
    p = Path(raw)
    return p if p.is_absolute() else _PROJECT_ROOT / p


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._") or "site"


class _Capture(logging.Handler):
    """Copies log records from the traced loggers into the trace as steps."""

    def __init__(self, trace: RunTrace):
        super().__init__(logging.INFO)
        self.trace = trace

    def emit(self, record: logging.LogRecord) -> None:
        cur = _current.get()
        if not record.name.startswith(TRACED_LOGGERS):
            return
        if cur is not self.trace and not (isinstance(cur, _Buffer) and cur.parent is self.trace):
            return
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad log call must not break the run
            msg = str(record.msg)
        level = "error" if record.levelno >= logging.ERROR else "warning" if record.levelno >= logging.WARNING else "info"
        cur.add("step", msg[:500], {"logger": record.name}, level=level)


class RunTrace:
    def __init__(self, site: str, kind: str = "topic_planning", root: Path | str | None = None):
        self.site = site
        self.kind = kind
        self.run_id = "run_" + secrets.token_hex(5)
        self.started = _now()
        self.finished: datetime | None = None
        self.status = "RUNNING"
        self.summary: dict[str, Any] = {}
        self.events: list[dict] = []
        host = re.sub(r"^https?://", "", site).split("/")[0].removeprefix("www.")
        folder = Path(root) if root else default_dir()
        stem = f"{self.started.strftime('%Y%m%d-%H%M%S')}Z_{self.run_id}"
        self.dir = folder / _safe_name(host)
        self.jsonl_path = self.dir / f"{stem}.jsonl"
        self.md_path = self.dir / f"{stem}.md"
        self._write_ok = True
        self._handler: _Capture | None = None
        self._token: contextvars.Token | None = None
        self._lock = threading.Lock()
        self.add("step", f"Run started for {site}", {"run_id": self.run_id, "kind": kind})

    # -- recording ---------------------------------------------------------------
    def add(self, section: str, title: str, detail: Any = None, level: str = "info", ts: str = "") -> None:
        if section not in SECTIONS:
            section = "step"
        event = {"ts": ts or _iso(_now()), "run_id": self.run_id, "section": section, "level": level, "title": title}
        if detail not in (None, {}, []):
            event["detail"] = detail
        with self._lock:
            self.events.append(event)
            self._append(event)

    def _append(self, event: dict) -> None:
        if not self._write_ok:
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        except OSError as exc:
            self._write_ok = False
            logger.warning("Could not write the run log %s: %s", self.jsonl_path, exc)

    # -- lifecycle -----------------------------------------------------------------
    def __enter__(self) -> RunTrace:
        self._token = _current.set(self)
        self._handler = _Capture(self)
        logging.getLogger().addHandler(self._handler)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc is not None:
            self.add("step", f"Run failed: {type(exc).__name__}: {str(exc)[:300]}", level="error")
            self.status = "FAILED"
        self.finish(self.status if self.status != "RUNNING" else "FINISHED")
        if self._handler is not None:
            logging.getLogger().removeHandler(self._handler)
        if self._token is not None:
            _current.reset(self._token)

    def finish(self, status: str, summary: dict | None = None) -> Path | None:
        if summary:
            self.summary.update(summary)
        if self.finished is not None:
            self.status = status
            return self._write_md()
        self.status = status
        self.finished = _now()
        self.add("step", f"Run {status.lower()}", {"seconds": round((self.finished - self.started).total_seconds(), 1)})
        return self._write_md()

    def _write_md(self) -> Path | None:
        if not self._write_ok:
            return None
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.md_path.write_text(render_markdown(self), encoding="utf-8")
            return self.md_path
        except OSError as exc:
            logger.warning("Could not write the run log %s: %s", self.md_path, exc)
            return None


def current() -> RunTrace | None:
    cur = _current.get()
    return cur if isinstance(cur, RunTrace) else None


def record(section: str, title: str, detail: Any = None, level: str = "info") -> None:
    """Add an event to the active trace, if there is one (a no-op otherwise)."""
    trace = _current.get()
    if trace is not None:
        trace.add(section, title, detail, level)


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def _fmt_value(value: Any, indent: int) -> list[str]:
    pad = "  " * indent
    if isinstance(value, dict):
        lines = []
        for k, v in value.items():
            if v in (None, "", [], {}):
                continue
            if isinstance(v, (dict, list)) and not _is_flat_list(v):
                lines.append(f"{pad}- **{k}**:")
                lines += _fmt_value(v, indent + 1)
            else:
                lines.append(f"{pad}- **{k}**: {_inline(v)}")
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict):
                sub = _fmt_value(item, indent + 1)
                if sub:
                    lines.append(f"{pad}- " + sub[0].strip().removeprefix("- "))
                    lines += sub[1:]
            else:
                lines.append(f"{pad}- {_inline(item)}")
        return lines
    return [f"{pad}- {_inline(value)}"]


def _is_flat_list(v: Any) -> bool:
    return isinstance(v, list) and all(not isinstance(i, (dict, list)) for i in v) and len(v) <= 8 and \
        sum(len(str(i)) for i in v) <= 300


def _inline(v: Any) -> str:
    if isinstance(v, list):
        return ", ".join(str(i) for i in v)
    return " ".join(str(v).split())


def _time(ts: str) -> str:
    return ts[11:19] if len(ts) >= 19 else ts


def render_markdown(trace: RunTrace) -> str:
    end = trace.finished or _now()
    out = [
        f"# Website research log: {trace.site}",
        "",
        f"- **Run**: `{trace.run_id}` ({trace.kind})",
        f"- **Started**: {_iso(trace.started)}",
        f"- **Finished**: {_iso(end)} ({round((end - trace.started).total_seconds(), 1)} s)",
        f"- **Status**: {trace.status}",
    ]
    for k, v in trace.summary.items():
        out.append(f"- **{k}**: {_inline(v)}")
    problems = [e for e in trace.events if e["level"] in ("warning", "error")]
    out.append(f"- **Warnings / errors**: {len(problems)}")
    out.append(f"- **Machine-readable copy**: `{trace.jsonl_path.name}`")
    for section, heading in SECTIONS.items():
        out += ["", f"## {heading}", ""]
        events = [e for e in trace.events if e["section"] == section]
        if not events:
            out.append("_Nothing recorded._")
            continue
        if section == "step":
            for e in events:
                mark = {"warning": " ⚠️", "error": " ❌"}.get(e["level"], "")
                out.append(f"- `{_time(e['ts'])}`{mark} {e['title']}")
                detail = {k: v for k, v in (e.get("detail") or {}).items() if k != "logger"} \
                    if isinstance(e.get("detail"), dict) else e.get("detail")
                if detail:
                    out += _fmt_value(detail, 1)
            continue
        for e in events:
            mark = {"warning": " ⚠️", "error": " ❌"}.get(e["level"], "")
            out += [f"### {e['title']}{mark}", "", f"_{_time(e['ts'])} UTC_", ""]
            if e.get("detail") is not None:
                out += _fmt_value(e["detail"], 0)
            out.append("")
    return "\n".join(out).rstrip() + "\n"
