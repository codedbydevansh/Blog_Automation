"""One record per execution: who ran, how long, which models, tokens, cost, outcome.

Records go to an append-only JSON Lines file (EXECUTION_LOG_PATH, default
logs/executions.jsonl, includes tracebacks) and are mirrored to the
Execution_Log worksheet. A logging failure never fails the execution.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from collections.abc import Callable

logger = logging.getLogger("execution-log")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def default_log_path() -> Path:
    raw = os.environ.get("EXECUTION_LOG_PATH", "logs/executions.jsonl").strip()
    p = Path(raw)
    return p if p.is_absolute() else _PROJECT_ROOT / p


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class ExecutionRecord:
    execution_id: str
    request_id: str
    sheet_row: int
    trigger: str
    started_at: str
    attempt: int = 0
    ended_at: str = ""
    duration_s: float = 0.0
    status: str = ""                 # final lifecycle status of the request after this execution
    stage_reached: str = ""          # last stage entered
    stages: list[dict[str, Any]] = field(default_factory=list)  # [{stage, seconds, result}]
    models: list[str] = field(default_factory=list)
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    wp_post_id: int | None = None
    approval_id: str = ""
    reused_checkpoints: list[str] = field(default_factory=list)
    error_stage: str = ""
    error_kind: str = ""
    error_type: str = ""
    error_retryable: bool | None = None
    error_message: str = ""
    traceback: str = ""
    notifications: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def sheet_row_dict(self) -> dict[str, Any]:
        d = self.to_dict()
        d["models"] = ", ".join(self.models)
        d["cost_usd"] = f"{self.cost_usd:.6f}"
        d["error_retryable"] = "" if self.error_retryable is None else str(self.error_retryable).upper()
        return d


class ExecutionLogger:
    def __init__(
        self,
        path: Path | str | None = None,
        sheet_sink: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.path = Path(path) if path else default_log_path()
        self.sheet_sink = sheet_sink
        self._lock = threading.Lock()

    def write(self, record: ExecutionRecord) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record.to_dict(), ensure_ascii=False)
            with self._lock, self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            logger.exception("Could not write execution %s to %s", record.execution_id, self.path)
        if self.sheet_sink is not None:
            try:
                self.sheet_sink(record.sheet_row_dict())
            except Exception as exc:
                logger.warning("Could not mirror execution %s to the Execution_Log sheet: %s", record.execution_id, exc)

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
        return out
