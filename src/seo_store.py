"""Local SQLite store of the SEO features (content index, vectors, topic reviews).

One file, logs/seo.sqlite (SEO_DB_PATH), in the logs volume every service shares. WAL mode and a
busy timeout let the scheduler and the Discord bot use it at the same time. Nothing here is the
only copy of anything published: deleting the file costs a re-sync.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger("seo-store")

_ROOT = Path(__file__).resolve().parents[1]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS content_items (
  host TEXT NOT NULL, ref TEXT NOT NULL, kind TEXT NOT NULL, post_id INTEGER, url TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', focus_keyword TEXT NOT NULL DEFAULT '', h2s TEXT NOT NULL DEFAULT '[]',
  summary TEXT NOT NULL DEFAULT '', author_id INTEGER, own INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '', modified TEXT NOT NULL DEFAULT '', published TEXT NOT NULL DEFAULT '',
  synced_at TEXT NOT NULL DEFAULT '', PRIMARY KEY (host, ref));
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
CREATE TABLE IF NOT EXISTS gsc_page_daily (
  property TEXT NOT NULL, date TEXT NOT NULL, page TEXT NOT NULL,
  clicks REAL NOT NULL, impressions REAL NOT NULL, position REAL NOT NULL,
  PRIMARY KEY (property, date, page));
CREATE TABLE IF NOT EXISTS gsc_query_daily (
  property TEXT NOT NULL, date TEXT NOT NULL, page TEXT NOT NULL, query TEXT NOT NULL,
  clicks REAL NOT NULL, impressions REAL NOT NULL, position REAL NOT NULL,
  PRIMARY KEY (property, date, page, query));
CREATE TABLE IF NOT EXISTS gsc_days (
  property TEXT NOT NULL, date TEXT NOT NULL, page_rows INTEGER NOT NULL, query_rows INTEGER NOT NULL,
  synced_at TEXT NOT NULL, PRIMARY KEY (property, date));
CREATE TABLE IF NOT EXISTS rewrites (
  id INTEGER PRIMARY KEY AUTOINCREMENT, host TEXT NOT NULL, client_id TEXT NOT NULL DEFAULT '',
  post_id INTEGER NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, reason TEXT NOT NULL,
  queries TEXT NOT NULL DEFAULT '[]', previous_content TEXT NOT NULL, new_content TEXT NOT NULL DEFAULT '',
  score INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  before_metrics TEXT NOT NULL DEFAULT '{}', after_metrics TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL, decided_by TEXT NOT NULL DEFAULT '', applied_at TEXT NOT NULL DEFAULT '',
  notified INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS published_posts (
  host TEXT NOT NULL, post_id INTEGER NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
  focus_keyword TEXT NOT NULL DEFAULT '', client_id TEXT NOT NULL DEFAULT '', noted_at TEXT NOT NULL,
  schema_state TEXT NOT NULL DEFAULT 'waiting', schema_tries INTEGER NOT NULL DEFAULT 0,
  links_state TEXT NOT NULL DEFAULT 'waiting', links_tries INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (host, post_id));
CREATE TABLE IF NOT EXISTS link_suggestions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, host TEXT NOT NULL, target_id INTEGER NOT NULL, target_url TEXT NOT NULL,
  target_title TEXT NOT NULL DEFAULT '', source_id INTEGER NOT NULL, source_title TEXT NOT NULL DEFAULT '',
  edit_link TEXT NOT NULL, sentence TEXT NOT NULL, anchor TEXT NOT NULL, reason TEXT NOT NULL, score REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', decided_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
  notified INTEGER NOT NULL DEFAULT 0, logged INTEGER NOT NULL DEFAULT 0, UNIQUE (host, target_id, source_id));
CREATE TABLE IF NOT EXISTS notes (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_rewrite ON rewrites (host, post_id) WHERE state IN ('pending', 'applying');
"""


def db_path() -> Path:
    raw = os.environ.get("SEO_DB_PATH", "").strip() or "logs/seo.sqlite"
    p = Path(raw)
    return p if p.is_absolute() else _ROOT / p


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def note_published(url: str, post_id: int, title: str = "", focus_keyword: str = "", client_id: str = "") -> None:
    """A post of the agent went live: seo_jobs checks its page and looks for links to it. Never raises."""
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    if not host or not post_id:
        return
    try:
        with db() as con:
            con.execute("INSERT INTO published_posts (host, post_id, url, title, focus_keyword, client_id, noted_at) "
                        "VALUES (?,?,?,?,?,?,?) ON CONFLICT (host, post_id) DO NOTHING",
                        (host, int(post_id), url, title, focus_keyword, client_id, now_iso()))
    except sqlite3.Error:
        logger.exception("Post %s could not be noted for the checks after publishing", post_id)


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
