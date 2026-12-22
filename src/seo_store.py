"""Local SQLite store of the SEO features (content index, vectors, topic reviews).

One file, logs/seo.sqlite (SEO_DB_PATH), in the logs volume every service shares. WAL mode and a
busy timeout let the scheduler and the Discord bot use it at the same time. Nothing here is the
only copy of anything published: deleting the file costs a re-sync.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS content_items (
  host TEXT NOT NULL, ref TEXT NOT NULL, kind TEXT NOT NULL, post_id INTEGER, url TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', focus_keyword TEXT NOT NULL DEFAULT '', h2s TEXT NOT NULL DEFAULT '[]',
  summary TEXT NOT NULL DEFAULT '', author_id INTEGER, own INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '', modified TEXT NOT NULL DEFAULT '', synced_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (host, ref));
CREATE TABLE IF NOT EXISTS embeddings (
  host TEXT NOT NULL, ref TEXT NOT NULL, model TEXT NOT NULL, text_hash TEXT NOT NULL, vector BLOB NOT NULL,
  PRIMARY KEY (host, ref, model));
CREATE TABLE IF NOT EXISTS index_sync (
  host TEXT PRIMARY KEY, last_modified TEXT NOT NULL DEFAULT '', synced_at TEXT NOT NULL DEFAULT '',
  signed_in INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS topic_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, host TEXT NOT NULL, topic_key TEXT NOT NULL, title TEXT NOT NULL,
  focus_keyword TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', conflicts TEXT NOT NULL DEFAULT '[]',
  entry TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'held', notified INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, decided_by TEXT NOT NULL DEFAULT '', decided_at TEXT NOT NULL DEFAULT '',
  UNIQUE (host, topic_key));
"""


def db_path() -> Path:
    raw = os.environ.get("SEO_DB_PATH", "").strip() or "logs/seo.sqlite"
    p = Path(raw)
    return p if p.is_absolute() else _ROOT / p


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """A connection with the schema in place: committed on success, rolled back on error, always closed."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(_SCHEMA)
        with con:
            yield con
    finally:
        con.close()
