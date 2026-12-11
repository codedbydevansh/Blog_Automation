"""Publishing schedules (TK-1523): which blogs are due, and for which client.

Each client can have a schedule in the admin panel (Supabase `client_schedules`):
N blogs a week or a month, on chosen weekdays, at a time of day in its time zone.
The batch run (runner.run_batch) is the scheduler: run it every few minutes
(`python src/runner.py --mode scheduler`). On each run, for every active client
with a schedule:

  * its planned topics (rows with a Topic Plan ID) are held: they are generated
    only when a slot claims them, never as soon as they are queued;
  * the earliest due slot is claimed in `schedule_slots` and gets the client's
    oldest waiting topic. The unique keys (client, slot time) and (plan) make a
    second run, a restart or a retry unable to fill a slot twice or to use one
    topic for two slots;
  * a slot found more than SCHEDULER_GRACE_HOURS late (the scheduler was down)
    is recorded as missed instead of generating a burst of catch-up blogs;
  * a slot whose period (week or month) already has its N blogs is skipped, so a
    schedule changed mid-week still gives N blogs that week.

Clients without a schedule (or with it switched off) work as before: their
planned topics are generated as soon as they are queued. Rows typed in by hand
(no Topic Plan ID) are never held.

Settings (.env), all optional:
  SCHEDULER_TICK_MINUTES      how often --mode scheduler runs the batch (default 5)
  SCHEDULER_GRACE_HOURS       a slot this late is still filled; later = missed (default 6)
  SCHEDULER_PLAN_DAYS         the topic queue is filled up to the slots in this many days (default 21)
"""
from __future__ import annotations

import logging
import os
import secrets
import socket
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger("scheduler")

MISSED_LOOKBACK = timedelta(days=14)   # unrecorded slots older than this are not reported again
RECORDS_LOOKBACK = timedelta(days=40)  # enough to count a whole month's slots
NEXT_SLOT_HORIZON = timedelta(days=62)
COUNTED = {"claimed", "filled", "failed"}  # slots that use up the period's quota


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(lo, min(hi, int(raw))) if raw else default
    except ValueError:
        return default


def grace() -> timedelta:
    return timedelta(hours=_env_int("SCHEDULER_GRACE_HOURS", 6, 0, 72))


def plan_days() -> int:
    return _env_int("SCHEDULER_PLAN_DAYS", 21, 1, 62)


def tick_minutes() -> int:
    return _env_int("SCHEDULER_TICK_MINUTES", 5, 1, 1440)


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Schedule rules -> slot times
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Schedule:
    client_id: str
    period: str                  # week | month
    blogs: int                   # per period
    days: tuple[int, ...]        # ISO weekdays 1..7; empty = spread evenly
    at: time
    tz: ZoneInfo
    start_date: date | None
    effective_from: datetime     # slots before it never count (rules changed then)
    enabled: bool = True

    @classmethod
    def from_row(cls, row: dict) -> Schedule:
        try:
            tz = ZoneInfo(str(row.get("timezone") or "Asia/Kolkata"))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {row.get('timezone')!r}") from exc
        period = str(row.get("period") or "week")
        if period not in ("week", "month"):
            raise ValueError(f"unknown period {period!r}")
        blogs = int(row.get("blogs_per_period") or 0)
        if not 1 <= blogs <= (7 if period == "week" else 31):
            raise ValueError(f"{blogs} blogs a {period} is out of range")
        days = tuple(sorted({int(d) for d in row.get("days") or [] if 1 <= int(d) <= 7}))
        raw_time = str(row.get("time_of_day") or "10:00")
        at = time.fromisoformat(raw_time[:8] if len(raw_time) >= 8 else raw_time)
        start = date.fromisoformat(str(row["start_date"])[:10]) if row.get("start_date") else None
        effective = _parse_ts(row.get("effective_from")) or datetime.now(UTC)
        return cls(str(row["client_id"]), period, blogs, days, at, tz, start, effective, bool(row.get("enabled", True)))

    def describe(self) -> str:
        names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        on = f" on {', '.join(names[d - 1] for d in self.days)}" if self.days else ""
        return f"{self.blogs} a {self.period}{on} at {self.at.strftime('%H:%M')} {self.tz.key}"

    # -- dates in one period ---------------------------------------------------------
    def _week_dates(self, monday: date) -> list[date]:
        if self.days:
            offsets = [d - 1 for d in self.days][: self.blogs]
        else:
            offsets = sorted({(i * 7) // self.blogs for i in range(self.blogs)})
        return [monday + timedelta(days=o) for o in offsets]

    def _month_dates(self, first: date) -> list[date]:
        nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        all_days = [first + timedelta(days=i) for i in range((nxt - first).days)]
        candidates = [d for d in all_days if not self.days or d.isoweekday() in self.days]
        n = min(self.blogs, len(candidates))
        return [candidates[(i * len(candidates)) // n] for i in range(n)] if n else []

    def period_key(self, dt: datetime) -> tuple[int, int]:
        local = dt.astimezone(self.tz).date()
        if self.period == "week":
            y, w, _ = local.isocalendar()
            return (y, w)
        return (local.year, local.month)

    def slots(self, start: datetime, end: datetime) -> list[datetime]:
        """Slot times (UTC) with start <= slot < end, on or after effective_from and start_date."""
        if not self.enabled or end <= start:
            return []
        first_local = start.astimezone(self.tz).date() - timedelta(days=1)
        last_local = end.astimezone(self.tz).date() + timedelta(days=1)
        dates: list[date] = []
        if self.period == "week":
            monday = first_local - timedelta(days=first_local.weekday())
            while monday <= last_local:
                dates += self._week_dates(monday)
                monday += timedelta(days=7)
        else:
            month = first_local.replace(day=1)
            while month <= last_local:
                dates += self._month_dates(month)
                month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        out = []
        for d in dates:
            if self.start_date and d < self.start_date:
                continue
            at = datetime.combine(d, self.at, tzinfo=self.tz).astimezone(UTC)
            if start <= at < end and at >= self.effective_from:
                out.append(at)
        return sorted(set(out))


# ---------------------------------------------------------------------------
# One scheduler pass, inside a batch run
# ---------------------------------------------------------------------------
@dataclass
class SlotRecord:
    client_id: str
    slot_at: datetime
    status: str
    plan_id: str = ""


@dataclass
class HeldRow:
    """A planned row waiting for a slot: NEW status, a Topic Plan ID and a scheduled client."""

    row: int
    client_id: str
    plan_id: str
    blog_id: str = ""
    title: str = ""


@dataclass
class Assignment:
    client_id: str
    slot_at: datetime
    plan_id: str
    resumed: bool = False        # claimed by an earlier run that did not finish it


@dataclass
class ScheduleRun:
    """The scheduler's view for one batch run. Build with ScheduleRun.load()."""

    registry: Any
    now: datetime
    schedules: dict[str, Schedule] = field(default_factory=dict)
    records: list[SlotRecord] = field(default_factory=list)
    error: str = ""              # schedules could not be read: every planned row of a client waits
    worker: str = ""
    events: list[tuple[str, str, Any, str]] = field(default_factory=list)
    assignments: dict[int, Assignment] = field(default_factory=dict)

    # -- loading -----------------------------------------------------------------------
    @classmethod
    def load(cls, registry: Any, active_client_ids: set[str], now: datetime | None = None) -> ScheduleRun:
        now = now or datetime.now(UTC)
        run = cls(registry, now, worker=f"{socket.gethostname()[:40]}:{secrets.token_hex(3)}")
        try:
            rows = registry.list_schedules()
        except Exception as exc:  # noqa: BLE001 - never guess: the client's planned rows wait
            run.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            logger.error("Could not read publishing schedules (%s): planned rows of registry clients wait", run.error)
            return run
        if rows is None:   # the schedules table does not exist yet (migration not applied)
            logger.info("No publishing schedules table in the client registry: every client is unscheduled")
            return run
        for row in rows:
            cid = str(row.get("client_id") or "")
            if cid not in active_client_ids or not row.get("enabled", True):
                continue
            try:
                run.schedules[cid] = Schedule.from_row(row)
            except (ValueError, KeyError, TypeError) as exc:
                # A broken schedule holds that client's rows rather than publishing them all at once.
                run.schedules[cid] = None  # type: ignore[assignment]
                run._event("skip", f"{cid}: schedule cannot be read, its planned topics wait", {"problem": str(exc)}, "warning")
        ids = [c for c, s in run.schedules.items() if s is not None]
        if ids:
            try:
                for r in registry.list_slots(ids, now - RECORDS_LOOKBACK):
                    at = _parse_ts(r.get("slot_at"))
                    if at is not None:
                        run.records.append(SlotRecord(str(r["client_id"]), at, str(r.get("status") or ""),
                                                      str(r.get("plan_id") or "")))
            except Exception as exc:  # noqa: BLE001
                run.error = f"{type(exc).__name__}: {str(exc)[:200]}"
                logger.error("Could not read schedule slots (%s): planned rows of scheduled clients wait", run.error)
        return run

    # -- questions the runner asks -------------------------------------------------------
    def scheduled(self, client_id: str) -> bool:
        return client_id in self.schedules

    def upcoming(self, client_id: str, days: int) -> int:
        s = self.schedules.get(client_id)
        return len(s.slots(self.now, self.now + timedelta(days=days))) if s else 0

    def holds(self, row: int, client_id: str, plan_id: str) -> bool:
        """True when this NEW planned row must wait (it is not this run's slot)."""
        if not plan_id or not client_id:
            return False
        if self.error:
            return True
        return client_id in self.schedules and row not in self.assignments

    # -- the scheduling pass -----------------------------------------------------------
    def assign(self, held: list[HeldRow]) -> dict[int, Assignment]:
        """Claim this run's due slots and match each with a waiting topic. Returns {row: assignment}."""
        if self.error:
            return {}
        g = grace()
        by_client: dict[str, list[HeldRow]] = {}
        for h in held:
            by_client.setdefault(h.client_id, []).append(h)
        for cid, schedule in self.schedules.items():
            if schedule is None:
                continue
            rows = sorted(by_client.get(cid, []), key=lambda h: h.row)
            mine = [r for r in self.records if r.client_id == cid]
            recorded = {r.slot_at for r in mine}
            used_plans = {r.plan_id for r in mine if r.plan_id}

            # 1. Slots an earlier run claimed but never finished (crash, deferral): same topic again.
            for rec in mine:
                if rec.status == "claimed" and rec.plan_id:
                    row = next((h for h in rows if h.plan_id == rec.plan_id), None)
                    if row is not None:
                        self.assignments[row.row] = Assignment(cid, rec.slot_at, rec.plan_id, resumed=True)
                        self._event("decide", f"{cid}: slot {self._local(schedule, rec.slot_at)} resumed with row {row.row}",
                                    {"topic": row.title, "plan id": rec.plan_id,
                                     "why": "claimed by an earlier run that did not finish it"})

            window_start = max(schedule.effective_from, self.now - MISSED_LOOKBACK)
            past = [s for s in schedule.slots(window_start, self.now + timedelta(seconds=1)) if s not in recorded]
            claimed_now = False
            for slot in past:
                late = self.now - slot
                if late > g:
                    self._record(cid, slot, "missed", note=f"not filled within {self._hours(g)} (found {self._hours(late)} "
                                                          "late): the scheduler was not running or no topic was waiting")
                    self._event("skip", f"{cid}: slot {self._local(schedule, slot)} missed", {
                        "late by": self._hours(late), "grace (SCHEDULER_GRACE_HOURS)": self._hours(g),
                        "what happens": "nothing is generated for it, so no burst of catch-up blogs"}, "warning")
                    continue
                if claimed_now:
                    continue   # at most one new slot per client per run; the next run takes the next one
                key = schedule.period_key(slot)
                used = sum(1 for r in self.records if r.client_id == cid and r.status in COUNTED
                           and schedule.period_key(r.slot_at) == key)
                if used >= schedule.blogs:
                    self._record(cid, slot, "skipped", note=f"{used} blog(s) already scheduled this {schedule.period}")
                    self._event("skip", f"{cid}: slot {self._local(schedule, slot)} skipped", {
                        "why": f"this {schedule.period} already has its {schedule.blogs} blog(s) ({used} slot(s) used)"})
                    continue
                free = [h for h in rows if h.row not in self.assignments and h.plan_id not in used_plans]
                if not free:
                    self._event("skip", f"{cid}: slot {self._local(schedule, slot)} is due but no topic is waiting", {
                        "what happens": f"topic planning refills the queue; the slot is filled by a later run while it "
                                        f"is less than {self._hours(g)} late, and recorded as missed after that"}, "warning")
                    claimed_now = True
                    continue
                topic = free[0]
                if not self._claim(cid, slot, topic.plan_id, topic.blog_id):
                    self._event("skip", f"{cid}: slot {self._local(schedule, slot)} was taken by another run", {
                        "what happens": "nothing: the unique slot record means only one run fills it"})
                    claimed_now = True
                    continue
                self.records.append(SlotRecord(cid, slot, "claimed", topic.plan_id))
                used_plans.add(topic.plan_id)
                self.assignments[topic.row] = Assignment(cid, slot, topic.plan_id)
                claimed_now = True
                self._event("decide", f"{cid}: slot {self._local(schedule, slot)} claimed for row {topic.row}", {
                    "topic": topic.title, "blog id": topic.blog_id or topic.plan_id,
                    "schedule": schedule.describe(), f"blogs this {schedule.period}": f"{used + 1} of {schedule.blogs}",
                    "waiting topics after this": len(free) - 1})
            self._save_state(cid, schedule)
        return self.assignments

    def finish(self, client_id: str, plan_id: str, status: str, request_id: str = "", blog_id: str = "") -> None:
        """Mark the slot of this topic filled (COMPLETED) or failed (FAILED). Other statuses: still running."""
        if not plan_id or client_id not in self.schedules:
            return
        outcome = {"COMPLETED": "filled", "FAILED": "failed"}.get((status or "").upper())
        if outcome is None:
            return
        try:
            self.registry.finish_slot(client_id, plan_id, outcome, request_id=request_id, blog_id=blog_id)
        except Exception as exc:  # noqa: BLE001 - the row's own status is the source of truth
            logger.warning("Could not mark the schedule slot of %s as %s: %s", plan_id, outcome, exc)
            return
        self._event("decide", f"{client_id}: slot of {blog_id or plan_id} {outcome}", {"row status": status})

    # -- helpers -----------------------------------------------------------------------
    def _claim(self, cid: str, slot: datetime, plan_id: str, blog_id: str) -> bool:
        try:
            return bool(self.registry.claim_slot(cid, iso(slot), plan_id=plan_id, blog_id=blog_id, worker=self.worker))
        except Exception as exc:  # noqa: BLE001 - an unclaimed slot is retried by the next run
            logger.warning("Could not claim the %s slot of %s: %s", iso(slot), cid, exc)
            return False

    def _record(self, cid: str, slot: datetime, status: str, note: str = "") -> None:
        try:
            self.registry.record_slot(cid, iso(slot), status, note=note, worker=self.worker)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not record the %s slot of %s as %s: %s", iso(slot), cid, status, exc)
            return
        self.records.append(SlotRecord(cid, slot, status))

    def _save_state(self, cid: str, schedule: Schedule) -> None:
        upcoming = schedule.slots(self.now + timedelta(seconds=1), self.now + NEXT_SLOT_HORIZON)
        try:
            self.registry.update_schedule_state(cid, next_slot_at=iso(upcoming[0]) if upcoming else None,
                                                last_checked_at=iso(self.now))
        except Exception as exc:  # noqa: BLE001 - shown in the panel only
            logger.warning("Could not save the next slot of %s: %s", cid, exc)

    def _event(self, section: str, title: str, detail: Any = None, level: str = "info") -> None:
        self.events.append((section, title, detail, level))
        getattr(logger, "warning" if level == "warning" else "info")("Scheduler: %s", title)

    @staticmethod
    def _local(schedule: Schedule, slot: datetime) -> str:
        return slot.astimezone(schedule.tz).strftime("%a %d %b %H:%M %Z")

    @staticmethod
    def _hours(td: timedelta) -> str:
        h = td.total_seconds() / 3600
        return f"{h:.1f} h" if h < 48 else f"{h / 24:.1f} days"

    def write_trace(self) -> str:
        """The run's decision log (logs/site_runs/scheduler/...), only when something happened."""
        if not self.events:
            return ""
        from run_trace import RunTrace

        trace = RunTrace("scheduler", kind="schedule")
        trace.add("step", "Schedules checked", {
            "clients with a schedule": {cid: (s.describe() if s else "unreadable") for cid, s in self.schedules.items()},
            "now (UTC)": iso(self.now), "grace (SCHEDULER_GRACE_HOURS)": self._hours(grace()), "worker": self.worker})
        for section, title, detail, level in self.events:
            trace.add(section, title, detail, level)
        trace.finish("FINISHED", {"Slots claimed": sum(1 for a in self.assignments.values() if not a.resumed),
                                  "Slots resumed": sum(1 for a in self.assignments.values() if a.resumed)})
        return str(trace.md_path)
