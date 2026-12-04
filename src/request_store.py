"""Durable per-request state: checkpoints that make retries idempotent.

One JSON file per Request ID under REQUEST_STATE_DIR (default logs/requests/).
After each stage succeeds its result is saved here, so a retried or resumed
execution skips stages that already happened instead of repeating them:

    content     generated package + quality report  -> no second LLM run
    wp          WordPress post id / preview URL       -> no second draft
    audit       Audit_Log record written              -> no second record
    card_sent   Discord approval card posted          -> no second card

Writes are atomic (temp file + rename), so a crash never leaves a half file.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SAFE_ID = re.compile(r"^req_[A-Za-z0-9]{6,40}$")


def default_store_dir() -> Path:
    raw = os.environ.get("REQUEST_STATE_DIR", "logs/requests").strip()
    p = Path(raw)
    return p if p.is_absolute() else _PROJECT_ROOT / p


class RequestStore:
    def __init__(self, root: Path | str | None = None):
        self.root = Path(root) if root else default_store_dir()

    def _path(self, request_id: str) -> Path:
        if not _SAFE_ID.match(request_id or ""):
            raise ValueError(f"Invalid request id {request_id!r}")
        return self.root / f"{request_id}.json"

    def load(self, request_id: str) -> dict[str, Any] | None:
        path = self._path(request_id)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            # A corrupt file loses checkpoints, not correctness: the WordPress
            # marker and deterministic approval ID still prevent duplicates.
            return None

    def new_state(self, request_id: str) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return {
            "request_id": request_id,
            "created_at": now,
            "updated_at": now,
            "status": "NEW",
            "attempts": 0,
            "manual_retries": 0,
            "sheet_row": None,
            "fingerprint": "",
            "inputs": {},
            "content": None,
            "wp": None,
            "audit": None,
            "card_sent": False,
            "executions": [],
            "last_error": None,
        }

    def save(self, state: dict[str, Any]) -> None:
        state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        path = self._path(state["request_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def all(self) -> Iterator[dict[str, Any]]:
        if not self.root.exists():
            return
        for path in sorted(self.root.glob("req_*.json")):
            try:
                yield json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue

    def find_drafted_duplicate(self, fingerprint: str, exclude_request_id: str) -> dict[str, Any] | None:
        """An earlier request for the same content that already produced a WordPress draft."""
        for state in self.all():
            if (
                state.get("fingerprint") == fingerprint
                and state.get("request_id") != exclude_request_id
                and state.get("wp")
            ):
                return state
        return None
