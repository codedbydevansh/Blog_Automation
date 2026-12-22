"""Google Search Console: daily page and page+query numbers, kept locally (read-only access).

Uses the Search Analytics API (searchAnalytics.query) with the service account the Google Sheets
step already uses (GOOGLE_CREDS_FILE) and the scope webmasters.readonly. The service account's email
must be added as a user of each property, and the "Google Search Console API" switched on in its
Google Cloud project. Properties are listed in config/seo.json, per site host:

    "properties": {"example.com": "sc-domain:example.com", "blog.example.org": "https://blog.example.org/"}

Only final data is stored. Google returns the top rows, not every row, so a query that is missing
here means "not reported", never "nobody searches for it".
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

import seo_config
import seo_store
from reliability import redact, retry_call

logger = logging.getLogger("search-console")

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
API = "https://www.googleapis.com/webmasters/v3/sites/{site}/searchAnalytics/query"
MAX_ROWS = 25000
_ROOT = Path(__file__).resolve().parents[1]


class SearchConsoleError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False, kind: str = "error"):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind            # auth | config | error


def property_for(host: str) -> str:
    """The Search Console property of a site, '' when none is set."""
    props = seo_config.section("search_console")["properties"]
    value = str(props.get(host) or props.get(f"www.{host}") or "").strip()
    if not value:
        return ""
    if re.fullmatch(r"sc-domain:[a-z0-9.-]+", value):
        return value
    if re.match(r"https?://[^/\s]+/", value):
        return value
    raise SearchConsoleError(f"Search Console property {value!r} must be sc-domain:example.com or a full address "
                             "ending with / (config/seo.json)", kind="config")


def _session() -> Any:
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    raw = os.environ.get("GOOGLE_CREDS_FILE", "").strip()
    path = Path(raw) if Path(raw).is_absolute() else _ROOT / raw
    if not raw or not path.is_file():
        raise SearchConsoleError("GOOGLE_CREDS_FILE is not set or does not exist", kind="config")
    try:
        return AuthorizedSession(Credentials.from_service_account_file(str(path), scopes=[SCOPE]))
    except ValueError as exc:
        raise SearchConsoleError("The Google service account file cannot be read", kind="config") from exc


def query(session: Any, prop: str, day: date, dimensions: list[str]) -> list[dict]:
    """Every row Google returns for one day, read in pages of up to 25,000."""
    from google.auth.exceptions import GoogleAuthError, TransportError

    cfg = seo_config.section("search_console")
    limit = max(1, min(int(cfg["row_limit"]), MAX_ROWS))
    url = API.format(site=quote(prop, safe=""))

    def page(start: int) -> list[dict]:
        body = {"startDate": day.isoformat(), "endDate": day.isoformat(), "dimensions": dimensions, "type": "web",
                "dataState": "final", "rowLimit": limit, "startRow": start}
        try:
            resp = session.post(url, json=body, timeout=cfg["timeout_seconds"])
        except TransportError as exc:
            raise SearchConsoleError("Google sign-in could not be reached", retryable=True) from exc
        except GoogleAuthError as exc:
            raise SearchConsoleError(f"Google refused the service account: {redact(str(exc))[:200]}", kind="auth") from exc
        except requests.RequestException as exc:
            raise SearchConsoleError(f"Search Console did not answer: {type(exc).__name__}", retryable=True) from exc
        if resp.status_code in (401, 403):
            raise SearchConsoleError(f"No access to {prop} (HTTP {resp.status_code}): {redact(resp.text[:250])}",
                                     retryable="rateLimitExceeded" in resp.text or "quotaExceeded" in resp.text, kind="auth")
        if resp.status_code != 200:
            raise SearchConsoleError(f"Search Console HTTP {resp.status_code}: {redact(resp.text[:250])}",
                                     retryable=resp.status_code == 429 or resp.status_code >= 500)
        try:
            rows = resp.json().get("rows") or []
        except (ValueError, AttributeError) as exc:
            raise SearchConsoleError("Search Console reply is not JSON", retryable=True) from exc
        return [r for r in rows if isinstance(r, dict) and len(r.get("keys") or []) == len(dimensions)]

    out: list[dict] = []
    while True:
        start = len(out)
        rows = retry_call(lambda s=start: page(s), attempts=3, base_delay=3.0, label="Search Console",
                          is_retryable=lambda e: getattr(e, "retryable", False))
        out += rows
        if len(rows) < limit:
            return out


def last_final_day(now: datetime | None = None) -> date:
    """The newest day expected to be final. Search Console days are Pacific Time days."""
    here = now or datetime.now(ZoneInfo("America/Los_Angeles"))
    return here.date() - timedelta(days=int(seo_config.section("search_console")["final_after_days"]))


def _page_key(url: str) -> str:
    return url.split("#")[0]


def sync(prop: str, *, session: Any = None, until: date | None = None) -> int:
    """Store every missing day of the last backfill_days, and read the newest refetch_days again.
    Safe to re-run: a day is replaced whole, in one transaction. Returns the days stored."""
    cfg = seo_config.section("search_console")
    until = until or last_final_day()
    days = [until - timedelta(days=n) for n in range(max(1, int(cfg["backfill_days"])))][::-1]
    with seo_store.db() as con:
        have = {r["date"] for r in con.execute("SELECT date FROM gsc_days WHERE property=?", (prop,))}
    again = until - timedelta(days=int(cfg["refetch_days"]))
    todo = [d for d in days if d.isoformat() not in have or d > again]
    session = session or _session()
    for day in todo:
        pages = query(session, prop, day, ["page"])
        queries = query(session, prop, day, ["page", "query"])
        d = day.isoformat()
        with seo_store.db() as con:
            con.execute("DELETE FROM gsc_page_daily WHERE property=? AND date=?", (prop, d))
            con.execute("DELETE FROM gsc_query_daily WHERE property=? AND date=?", (prop, d))
            con.executemany("INSERT INTO gsc_page_daily VALUES (?,?,?,?,?,?)",
                            [(prop, d, *k, *v) for k, v in _merged(pages).items()])
            con.executemany("INSERT INTO gsc_query_daily VALUES (?,?,?,?,?,?,?)",
                            [(prop, d, *k, *v) for k, v in _merged(queries).items()])
            con.execute("INSERT OR REPLACE INTO gsc_days VALUES (?,?,?,?,?)",
                        (prop, d, len(pages), len(queries), seo_store.now_iso()))
    logger.info("Search Console %s: %d day(s) stored up to %s", prop, len(todo), until)
    return len(todo)


def _merged(rows: list[dict]) -> dict[tuple, tuple[float, float, float]]:
    """(page[, query]) -> (clicks, impressions, position). #fragment addresses of one page are one page."""
    out: dict[tuple, tuple[float, float, float]] = {}
    for r in rows:
        key = (_page_key(str(r["keys"][0])), *[str(k) for k in r["keys"][1:]])
        clicks, impressions = float(r.get("clicks") or 0), float(r.get("impressions") or 0)
        position = float(r.get("position") or 0)
        c0, i0, p0 = out.get(key, (0.0, 0.0, 0.0))
        total = i0 + impressions
        out[key] = (c0 + clicks, total, (p0 * i0 + position * impressions) / total if total else 0.0)
    return out
