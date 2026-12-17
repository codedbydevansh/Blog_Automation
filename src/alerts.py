"""Alerts per client (TK-1529): what needs the team, posted to Discord and kept in Supabase.

At the end of each batch run the pipeline checks every client for:

  missed_slot        a planned calendar slot was missed (once per slot)
  generation_failed  a blog failed (generation, or any pipeline step), with its error
  publish_failed     an approved blog could not be sent to the client's WordPress site
  review_waiting     a blog has waited in review (for approval) longer than ALERT_REVIEW_HOURS
  behind             the client fell behind its publishing schedule this week / month

Each issue is one row in the `notifications` table (its dedupe_key), shown in the admin
panel. It is posted to Discord once; while the issue lasts it is posted again only after
ALERT_REPEAT_HOURS, at most ALERT_MAX_SENDS times in all (a missed slot is posted once).
When the issue goes away the notification is resolved, so a new one can open later.

A failure the run's own request alert already posted (notifier.Notifier.send) is only
recorded here, not posted a second time; nor is one the team chose not to hear about
(a failure that is retried automatically, ALERT_ON_RETRY off). If it is still failed
after ALERT_REPEAT_HOURS it is posted.

No secrets: messages hold client names, blog IDs, titles and error text, all passed
through reliability.redact() before they are stored or posted.

Settings (.env), all optional:
  ALERTS_ENABLED        on/off (default on when the client registry is configured)
  ALERT_REVIEW_HOURS    a blog in review longer than this raises review_waiting (default 48)
  ALERT_REPEAT_HOURS    an open issue is posted again after this long (default 24)
  ALERT_MAX_SENDS       times one issue is posted at most (default 3)
  ALERT_MAX_PER_RUN     Discord posts per run; the rest wait for the next run (default 10)
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from reliability import env_flag, redact

logger = logging.getLogger("alerts")

MISSED_LOOKBACK = timedelta(days=7)    # missed slots older than this are not reported
KINDS = ("missed_slot", "generation_failed", "publish_failed", "review_waiting", "behind")
TITLES = {
    "missed_slot": "Missed planned slot",
    "generation_failed": "Blog failed",
    "publish_failed": "Publishing to WordPress failed",
    "review_waiting": "Blog waiting for approval",
    "behind": "Client behind its schedule",
}
NEXT_STEPS = {
    "missed_slot": "Check that the scheduler runs, and that the client has queued topics. Nothing is generated "
                   "for a missed slot; the content calendar plans the next ones.",
    "generation_failed": "Open the client in the admin panel to see the error; once the cause is fixed, set the "
                         "row's Status to RETRY (or press Retry on its alert).",
    "publish_failed": "Check the client's WordPress login in the admin panel (Test connection). Failed sends are "
                      "retried automatically a few times.",
    "review_waiting": "Approve or reject it in Discord or in the admin panel.",
    "behind": "Open the client's content calendar: check missed slots, topics and that the scheduler runs.",
}
ONCE = {"missed_slot"}   # an event, not a lasting condition: never posted again


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(lo, min(hi, int(raw))) if raw else default
    except ValueError:
        return default


def enabled() -> bool:
    import client_registry

    return env_flag("ALERTS_ENABLED", True) and client_registry.configured()


@dataclass(frozen=True)
class Settings:
    review_hours: int = 48
    repeat_hours: int = 24
    max_sends: int = 3
    max_per_run: int = 10
    grace_hours: int = 6

    @classmethod
    def from_env(cls) -> Settings:
        from scheduler import grace

        return cls(
            review_hours=_env_int("ALERT_REVIEW_HOURS", 48, 1, 24 * 30),
            repeat_hours=_env_int("ALERT_REPEAT_HOURS", 24, 1, 24 * 30),
            max_sends=_env_int("ALERT_MAX_SENDS", 3, 1, 20),
            max_per_run=_env_int("ALERT_MAX_PER_RUN", 10, 0, 100),
            grace_hours=int(grace().total_seconds() // 3600),
        )


@dataclass
class Finding:
    kind: str
    key: str                 # the issue: one open notification per key
    client_id: str
    message: str
    blog_id: str = ""
    request_id: str = ""     # the request whose own alert may already have covered it
    client: str = ""         # "Name (CL-0001)" for the Discord post

    def row(self) -> dict:
        return {"client_id": self.client_id or None, "blog_id": self.blog_id, "kind": self.kind,
                "dedupe_key": self.key[:200], "title": TITLES[self.kind], "message": self.message[:1000]}


@dataclass
class Result:
    found: int = 0
    opened: int = 0
    posted: int = 0
    recorded: int = 0        # covered by the request's own alert: stored, not posted
    resolved: int = 0
    waiting: int = 0         # due but over ALERT_MAX_PER_RUN: posted by the next run
    problems: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        out = (f"{self.found} open issue(s): {self.opened} new, {self.posted} posted to Discord, "
               f"{self.resolved} resolved")
        if self.recorded:
            out += f", {self.recorded} already alerted by the run"
        if self.waiting:
            out += f", {self.waiting} left for the next run (ALERT_MAX_PER_RUN)"
        if self.problems:
            out += f"; not checked: {'; '.join(self.problems)}"
        return out


def _ts(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _clean(text: Any, limit: int = 400) -> str:
    return " ".join(redact(str(text or "")).split())[:limit]


def _local(ts: datetime, tz: str) -> str:
    try:
        zone = ZoneInfo(tz or "Asia/Kolkata")
    except Exception:  # noqa: BLE001 - an unknown zone: show IST, as the schedule does
        zone = ZoneInfo("Asia/Kolkata")
    return ts.astimezone(zone).strftime("%a %d %b %H:%M %Z")


def _hours(td: timedelta) -> str:
    h = td.total_seconds() / 3600
    return f"{h:.0f} h" if h < 48 else f"{h / 24:.1f} days"


# ---------------------------------------------------------------------------
# What is wrong now
# ---------------------------------------------------------------------------
def collect(registry: Any, settings: Settings, now: datetime) -> tuple[list[Finding], set[str], list[str]]:
    """(findings, kinds that were checked, problems). A kind that could not be checked is
    left out of `checked`, so its open notifications are not resolved by mistake."""
    findings: list[Finding] = []
    checked: set[str] = set()
    problems: list[str] = []

    clients: dict[str, dict] = {}
    try:
        rows = registry.client_overview("week", grace_hours=settings.grace_hours)
        if rows is None:
            problems.append("client_overview() is missing: apply the TK-1529 migration")
        else:
            clients = {str(r.get("client_id")): r for r in rows}
            checked.add("behind")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"overview: {_clean(exc, 200)}")

    def name(cid: str) -> str:
        c = clients.get(cid) or {}
        return f"{c.get('name') or cid} ({cid})" if c.get("name") else cid

    for cid, c in clients.items():
        if c.get("client_status") != "active":
            continue
        if c.get("on_track") == "behind":
            period = str(c.get("schedule_period") or "week")
            start = _ts(c.get("period_start"))
            findings.append(Finding(
                "behind", f"behind:{cid}:{start.date().isoformat() if start else period}", cid,
                f"{name(cid)} is behind its schedule ({c.get('blogs_per_period')} a {period}; "
                f"{c.get('period_done') or 0} done this {period}): {_clean(c.get('behind_reason'))}."))

    try:
        for s in registry.missed_slots(now - MISSED_LOOKBACK):
            cid = str(s.get("client_id") or "")
            when = _ts(s.get("planned_at")) or _ts(s.get("slot_at"))
            tz = str((clients.get(cid) or {}).get("timezone") or "Asia/Kolkata")
            note = _clean(s.get("note"), 300)
            findings.append(Finding(
                "missed_slot", f"missed_slot:{s.get('slot_id')}", cid,
                f"{name(cid)}: the slot planned for {_local(when, tz) if when else 'an earlier time'} was missed"
                + (f": {note}" if note else ".")))
        checked.add("missed_slot")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"missed slots: {_clean(exc, 200)}")

    try:
        for b in registry.alert_blogs(("failed", "in_review")):
            cid, bid = str(b.get("client_id") or ""), str(b.get("blog_id") or "")
            title = _clean(b.get("title"), 200) or "(untitled)"
            changed = _ts(b.get("status_changed_at"))
            if b.get("status") == "failed":
                error = _clean(b.get("last_error"), 600) or "no error was recorded"
                findings.append(Finding(
                    "generation_failed", f"generation_failed:{bid}", cid,
                    f"{name(cid)}: blog {bid} “{title}” failed: {error}", bid, str(b.get("request_id") or "")))
            elif changed and now - changed >= timedelta(hours=settings.review_hours):
                findings.append(Finding(
                    "review_waiting", f"review_waiting:{bid}", cid,
                    f"{name(cid)}: blog {bid} “{title}” has waited for approval for {_hours(now - changed)} "
                    f"(in review since {_local(changed, str((clients.get(cid) or {}).get('timezone') or ''))}).", bid))
        checked |= {"generation_failed", "review_waiting"}
    except Exception as exc:  # noqa: BLE001
        problems.append(f"blogs: {_clean(exc, 200)}")

    try:
        failed = registry.wordpress_deliveries(("failed",))
        titles = {str(b.get("blog_id")): _clean(b.get("title"), 200)
                  for b in (registry.alert_blogs(blog_ids=[d.get("blog_id") for d in failed]) if failed else [])}
        from client_wordpress import MAX_ATTEMPTS

        for d in failed:
            cid, bid = str(d.get("client_id") or ""), str(d.get("blog_id") or "")
            attempts = int(d.get("attempts") or 0)
            more = ("no more automatic retries" if attempts >= MAX_ATTEMPTS
                    else f"retried automatically, up to {MAX_ATTEMPTS} attempts")
            findings.append(Finding(
                "publish_failed", f"publish_failed:{bid}", cid,
                f"{name(cid)}: blog {bid} “{titles.get(bid) or '(untitled)'}” could not be sent to "
                f"WordPress after {attempts} attempt(s) ({more}): "
                f"{_clean(d.get('last_error'), 500) or 'no error was recorded'}", bid))
        checked.add("publish_failed")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"WordPress sends: {_clean(exc, 200)}")
    for f in findings:
        f.client = name(f.client_id)
    return findings, checked, problems


# ---------------------------------------------------------------------------
# Notify once, repeat after an interval, resolve when gone
# ---------------------------------------------------------------------------
def _discord_off_clients(registry: Any) -> set[str]:
    """Clients whose Discord notifications are switched off in the admin panel."""
    try:
        return {c.client_id for c in registry.list_clients() if getattr(c, "discord_notifications", False) is not True}
    except Exception as exc:  # noqa: BLE001 - unknown means on: an alert is never lost by mistake
        logger.warning("Could not read the clients' Discord switches: %s", str(exc)[:200])
        return set()


def run(registry: Any, notifier: Any, *, settings: Settings | None = None, now: datetime | None = None,
        handled_requests: set[str] | frozenset[str] = frozenset()) -> Result:
    settings = settings or Settings.from_env()
    now = now or datetime.now(UTC)
    result = Result()
    open_rows = registry.open_notifications()
    if open_rows is None:
        result.problems.append("the notifications table is missing: apply the TK-1529 migration")
        return result
    findings, checked, result.problems = collect(registry, settings, now)
    result.found = len(findings)
    by_key = {str(r.get("dedupe_key")): r for r in open_rows}
    stamp = now.isoformat()
    quiet = _discord_off_clients(registry)
    for f in findings:
        row = by_key.get(f.key)
        if row is None:
            row = registry.add_notification(f.row())
            if row is None:
                continue          # another run opened it a moment ago
            result.opened += 1
            by_key[f.key] = row
        elif str(row.get("message") or "") != f.row()["message"] or (
                now - (_ts(row.get("last_seen_at")) or now) >= timedelta(hours=1)):
            registry.update_notification(row["id"], {"message": f.row()["message"], "last_seen_at": stamp})
        sent_at, times = _ts(row.get("sent_at")), int(row.get("times_sent") or 0)
        if sent_at is None:
            due = True
        elif f.kind in ONCE or times >= settings.max_sends:
            due = False
        else:
            due = now - sent_at >= timedelta(hours=settings.repeat_hours)
        if not due:
            continue
        mark = {"sent_at": stamp, "times_sent": times + 1}
        if times and sent_at is not None:
            mark["read_at"] = None       # posted again: unread again in the panel
        if f.client_id and f.client_id in quiet:
            # Discord notifications are off for this client: the alert stays in the panel only.
            registry.update_notification(row["id"], mark)
            result.recorded += 1
            continue
        if sent_at is None and f.request_id and f.request_id in handled_requests:
            registry.update_notification(row["id"], mark)     # the run's own alert covered it
            result.recorded += 1
            continue
        if result.posted >= settings.max_per_run:
            result.waiting += 1
            continue
        if notifier.client_alert(TITLES[f.kind], f.message, client=f.client or f.client_id, blog_id=f.blog_id,
                                 next_step=NEXT_STEPS[f.kind]):
            registry.update_notification(row["id"], mark)
            result.posted += 1
    found = {f.key for f in findings}
    for key, row in by_key.items():
        kind = str(row.get("kind"))
        # a kind no longer raised (e.g. low_queue, retired) can never be found again: resolve it
        if key not in found and (kind in checked or kind not in KINDS):
            registry.update_notification(row["id"], {"resolved_at": stamp})
            result.resolved += 1
    return result
