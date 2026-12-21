"""Publishing schedules (TK-1523) and the content calendar (TK-1528).

Each client can have a schedule in the admin panel (Supabase `client_schedules`):
N blogs a week or a month, on chosen weekdays, at a time of day in its time zone.
The batch run (runner.run_batch) is the scheduler: run it every few minutes
(`python src/runner.py --mode scheduler`). On each run, for every active client
with a schedule:

  * the content calendar is kept: every slot the rules give in the next
    SCHEDULER_PLAN_DAYS is written to `schedule_slots` as planned, and each planned
    slot without a topic gets the client's oldest waiting topic. The team can move
    a planned slot, swap topics between slots or pick another queued topic or
    backlog idea in the admin panel; the scheduler follows those changes;
  * its planned topics (rows with a Topic Plan ID) are held: they are generated
    only when their planned slot comes, never as soon as they are queued;
  * the earliest due planned slot is claimed (planned -> claimed, which only one run
    can do) and its row is generated. The unique keys (client, slot time) and (plan)
    make a second run, a restart or a retry unable to fill a slot twice or to put
    one topic in two slots;
  * a slot found more than SCHEDULER_GRACE_HOURS late (the scheduler was down, or
    no topic was waiting) is recorded as missed instead of generating a burst of
    catch-up blogs; its topic stays queued for a later slot;
  * a slot whose period (week or month) already has its N blogs is skipped, so a
    schedule changed mid-week still gives N blogs that week. A rule change removes
    the future planned slots the team did not touch (database trigger), and the
    next run plans them again under the new rules.

Paused clients are not scheduled: nothing new is planned or generated for them, and
their calendar slots wait (and are missed if they pass while the client is paused).
Clients without a schedule (or with it switched off) work as before: their
planned topics are generated as soon as they are queued. Rows typed in by hand
(no Topic Plan ID) are never held.

Settings (.env), all optional:
  SCHEDULER_TICK_MINUTES      how often --mode scheduler runs the batch (default 5)
  SCHEDULER_GRACE_HOURS       a slot this late is still filled; later = missed (default 6)
  SCHEDULER_PLAN_DAYS         days of slots in the content calendar; the topic queue is
                              filled up to them (default 28)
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
    return _env_int("SCHEDULER_PLAN_DAYS", 28, 1, 62)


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
    slot_at: datetime            # the time the rules gave it (with client_id, its key)
    status: str
    plan_id: str = ""
    slot_id: int | None = None
    planned_at: datetime | None = None   # when it is generated: slot_at, or where the team moved it
    pinned: bool = False                 # changed by the team in the content calendar

    def __post_init__(self) -> None:
        if self.planned_at is None:
            self.planned_at = self.slot_at

    @property
    def when(self) -> datetime:
        return self.planned_at or self.slot_at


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
    # Each scheduled client's backlog ideas (plan ids); None = could not be read this run.
    backlog: dict[str, set[str] | None] = field(default_factory=dict)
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
                    if at is None:
                        continue
                    run.records.append(SlotRecord(
                        str(r["client_id"]), at, str(r.get("status") or ""), str(r.get("plan_id") or ""),
                        int(r["slot_id"]) if r.get("slot_id") is not None else None,
                        _parse_ts(r.get("planned_at")) or at, bool(r.get("pinned"))))
            except Exception as exc:  # noqa: BLE001
                run.error = f"{type(exc).__name__}: {str(exc)[:200]}"
                logger.error("Could not read schedule slots (%s): planned rows of scheduled clients wait", run.error)
                return run
        for cid in ids:
            # Backlog ideas the team put in a slot wait there until planning queues them.
            try:
                run.backlog[cid] = {str(r.get("plan_id")) for r in registry.list_topic_plans(
                    client_id=cid, statuses=("backlog",), columns="plan_id")}
            except Exception as exc:  # noqa: BLE001 - unknown: no slot loses its topic this run
                run.backlog[cid] = None
                logger.warning("Could not read the backlog of %s: %s", cid, exc)
        return run

    # -- questions the runner asks -------------------------------------------------------
    def scheduled(self, client_id: str) -> bool:
        return client_id in self.schedules

    def _mine(self, client_id: str) -> list[SlotRecord]:
        return [r for r in self.records if r.client_id == client_id]

    def upcoming(self, client_id: str, days: int) -> int:
        """Slots in the next `days`: the calendar's planned ones plus those the rules add."""
        s = self.schedules.get(client_id)
        if not s:
            return 0
        end = self.now + timedelta(days=days)
        mine = self._mine(client_id)
        recorded = {r.slot_at for r in mine}
        planned = sum(1 for r in mine if r.status == "planned" and self.now - grace() <= r.when < end)
        return planned + sum(1 for at in s.slots(self.now, end) if at not in recorded)

    def backlog_wanted(self, client_id: str, days: int) -> list[str]:
        """Backlog ideas the team put in a slot in the next `days`, soonest first: planning queues
        these before any other topic, so they are in the sheet when their slot comes."""
        ideas = self.backlog.get(client_id) or set()
        end = self.now + timedelta(days=days)
        return [r.plan_id for r in sorted(self._mine(client_id), key=lambda r: r.when)
                if r.status == "planned" and r.plan_id in ideas and r.when < end]

    def holds(self, row: int, client_id: str, plan_id: str) -> bool:
        """True when this NEW planned row must wait (it is not this run's slot)."""
        if not plan_id or not client_id:
            return False
        if self.error:
            return True
        return client_id in self.schedules and row not in self.assignments

    # -- the scheduling pass -----------------------------------------------------------
    def assign(self, held: list[HeldRow], unsure: set[str] | frozenset[str] = frozenset()) -> dict[int, Assignment]:
        """Keep each client's content calendar and start its due slots. Returns {row: assignment}.

        held: the NEW planned rows of scheduled clients. unsure: plan ids of NEW rows whose
        plan could not be loaded this run (their slots keep their topic).
        """
        if self.error:
            return {}
        for cid, schedule in self.schedules.items():
            if schedule is None:
                continue
            rows = sorted((h for h in held if h.client_id == cid), key=lambda h: h.row)
            self._resume(cid, schedule, rows)
            self._extend(cid, schedule)
            self._tidy_topics(cid, schedule, rows, unsure)
            self._fill_topics(cid, schedule, rows)
            self._start_due(cid, schedule, rows)
            self._save_state(cid, schedule)
        return self.assignments

    def _resume(self, cid: str, schedule: Schedule, rows: list[HeldRow]) -> None:
        """Slots an earlier run claimed but never finished (crash, deferral): same topic again."""
        for rec in self._mine(cid):
            if rec.status == "claimed" and rec.plan_id:
                row = next((h for h in rows if h.plan_id == rec.plan_id), None)
                if row is not None:
                    self.assignments[row.row] = Assignment(cid, rec.slot_at, rec.plan_id, resumed=True)
                    self._event("decide", f"{cid}: slot {self._local(schedule, rec.when)} resumed with row {row.row}",
                                {"topic": row.title, "plan id": rec.plan_id,
                                 "why": "claimed by an earlier run that did not finish it"})

    def _extend(self, cid: str, schedule: Schedule) -> None:
        """Write the slots the rules give for the next SCHEDULER_PLAN_DAYS into the calendar."""
        g = grace()
        recorded = {r.slot_at for r in self._mine(cid)}
        window_start = max(schedule.effective_from, self.now - MISSED_LOOKBACK)
        added = []
        for slot in schedule.slots(window_start, self.now + timedelta(days=plan_days())):
            if slot in recorded:
                continue
            late = self.now - slot
            if late > g:
                if self._record(cid, slot, "missed", note=f"not filled within {self._hours(g)} (found {self._hours(late)} "
                                                        "late): the scheduler was not running"):
                    self._event("skip", f"{cid}: slot {self._local(schedule, slot)} missed", {
                        "late by": self._hours(late), "grace (SCHEDULER_GRACE_HOURS)": self._hours(g),
                        "what happens": "nothing is generated for it, so no burst of catch-up blogs"}, "warning")
                continue
            key = schedule.period_key(slot)
            used = sum(1 for r in self._mine(cid) if r.status in COUNTED | {"planned"} and schedule.period_key(r.when) == key)
            if used >= schedule.blogs:
                if self._record(cid, slot, "skipped", note=f"{used} blog(s) already planned this {schedule.period}"):
                    self._event("skip", f"{cid}: slot {self._local(schedule, slot)} skipped", {
                        "why": f"this {schedule.period} already has its {schedule.blogs} blog(s) ({used} slot(s) used)"})
                continue
            if self._record(cid, slot, "planned"):
                added.append(self._local(schedule, slot))
            elif slot <= self.now:
                self._event("skip", f"{cid}: slot {self._local(schedule, slot)} was taken by another run", {
                    "what happens": "nothing: the unique slot record means only one run fills it"})
        if added:
            self._event("decide", f"{cid}: {len(added)} slot(s) added to the content calendar", {
                "slots": added, "schedule": schedule.describe()})

    def _planned(self, cid: str) -> list[SlotRecord]:
        return sorted((r for r in self._mine(cid) if r.status == "planned" and r.slot_id is not None),
                      key=lambda r: (r.when, r.slot_at))

    def _tidy_topics(self, cid: str, schedule: Schedule, rows: list[HeldRow], unsure: set[str] | frozenset[str]) -> None:
        """A slot whose topic is no longer waiting (generated by hand, dropped, deleted) gets another one."""
        ideas = self.backlog.get(cid)
        if ideas is None:
            return
        waiting = {h.plan_id for h in rows}
        for rec in self._planned(cid):
            if not rec.plan_id or rec.plan_id in waiting or rec.plan_id in ideas or rec.plan_id in unsure:
                continue
            if self._set_plan(rec, None, current=rec.plan_id):
                self._event("skip", f"{cid}: slot {self._local(schedule, rec.when)} lost its topic", {
                    "plan id": rec.plan_id, "why": "the topic is no longer waiting in the sheet or the backlog",
                    "what happens": "the slot gets the next waiting topic"}, "warning")

    def _fill_topics(self, cid: str, schedule: Schedule, rows: list[HeldRow]) -> None:
        """Planned slots without a topic get the oldest waiting topics, soonest slot first."""
        taken = {r.plan_id for r in self._mine(cid) if r.plan_id}
        free = [h for h in rows if h.plan_id not in taken and h.row not in self.assignments]
        filled = []
        for rec in self._planned(cid):
            if rec.plan_id:
                continue
            while free:
                topic = free.pop(0)
                if self._set_plan(rec, topic.plan_id, current=None):
                    filled.append(f"{self._local(schedule, rec.when)}: {topic.title or topic.plan_id}")
                    break
            if not free:
                break
        if filled:
            self._event("decide", f"{cid}: {len(filled)} calendar slot(s) given a topic", {
                "slots": filled, "why": "oldest waiting topic first; the team can change them in the content calendar"})

    def _start_due(self, cid: str, schedule: Schedule, rows: list[HeldRow]) -> None:
        """The calendar's due slots: the first one starts its topic; one too late is missed."""
        g = grace()
        by_plan = {h.plan_id: h for h in rows}
        started = any(a.client_id == cid for a in self.assignments.values())
        for rec in self._planned(cid):
            if rec.when > self.now:
                break
            late = self.now - rec.when
            if late > g:
                if self._call(self.registry.miss_slot, rec.slot_id,
                              f"not filled within {self._hours(g)} (found {self._hours(late)} late): the scheduler was "
                              "not running or no topic was waiting"):
                    rec.status, rec.plan_id = "missed", ""
                    self._event("skip", f"{cid}: slot {self._local(schedule, rec.when)} missed", {
                        "late by": self._hours(late), "grace (SCHEDULER_GRACE_HOURS)": self._hours(g),
                        "what happens": "nothing is generated for it; its topic stays queued for a later slot"}, "warning")
                continue
            if started:
                continue   # at most one new slot per client per run; the next run takes the next one
            started = True
            topic = by_plan.get(rec.plan_id) if rec.plan_id else None
            if topic is None or topic.row in self.assignments:
                why = (f"its topic {rec.plan_id} is a backlog idea that is not queued yet" if rec.plan_id
                       else "no topic is waiting")
                self._event("skip", f"{cid}: slot {self._local(schedule, rec.when)} is due but {why}", {
                    "what happens": f"topic planning refills the queue; the slot is filled by a later run while it "
                                    f"is less than {self._hours(g)} late, and recorded as missed after that"}, "warning")
                continue
            if not self._call(self.registry.claim_planned_slot, rec.slot_id, topic.plan_id,
                              blog_id=topic.blog_id, worker=self.worker):
                self._event("skip", f"{cid}: slot {self._local(schedule, rec.when)} was taken by another run", {
                    "what happens": "nothing: only one run can start a planned slot (or the team changed its topic "
                                    "a moment ago; the next run uses the new one)"})
                continue
            rec.status = "claimed"
            self.assignments[topic.row] = Assignment(cid, rec.slot_at, topic.plan_id)
            key = schedule.period_key(rec.when)
            used = sum(1 for r in self._mine(cid) if r.status in COUNTED and schedule.period_key(r.when) == key)
            self._event("decide", f"{cid}: slot {self._local(schedule, rec.when)} claimed for row {topic.row}", {
                "topic": topic.title, "blog id": topic.blog_id or topic.plan_id,
                "schedule": schedule.describe(), f"blogs this {schedule.period}": f"{used} of {schedule.blogs}",
                "moved by the team": "yes" if rec.when != rec.slot_at else "no"})

    def finish(self, client_id: str, plan_id: str, status: str, request_id: str = "", blog_id: str = "") -> None:
        """Mark the slot of this topic filled (COMPLETED) or failed (FAILED). Other statuses: still running."""
        if not plan_id or client_id not in self.schedules:
            return
        outcome = {"COMPLETED": "filled", "FAILED": "failed", "NEEDS_RESEARCH": "failed"}.get((status or "").upper())
        if outcome is None:
            return
        try:
            self.registry.finish_slot(client_id, plan_id, outcome, request_id=request_id, blog_id=blog_id)
        except Exception as exc:  # noqa: BLE001 - the row's own status is the source of truth
            logger.warning("Could not mark the schedule slot of %s as %s: %s", plan_id, outcome, exc)
            return
        self._event("decide", f"{client_id}: slot of {blog_id or plan_id} {outcome}", {"row status": status})

    # -- helpers -----------------------------------------------------------------------
    def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - the next run tries again
            logger.warning("Scheduler: %s failed: %s", getattr(fn, "__name__", "call"), exc)
            return None

    def _set_plan(self, rec: SlotRecord, plan_id: str | None, *, current: str | None) -> bool:
        if not self._call(self.registry.set_slot_plan, rec.slot_id, plan_id, current=current):
            return False
        rec.plan_id = plan_id or ""
        return True

    def _record(self, cid: str, slot: datetime, status: str, note: str = "") -> bool:
        row = self._call(self.registry.record_slot, cid, iso(slot), status, note=note, worker=self.worker)
        if not row:
            return False
        slot_id = row.get("slot_id") if isinstance(row, dict) else None
        self.records.append(SlotRecord(cid, slot, status, slot_id=int(slot_id) if slot_id is not None else None))
        return True

    def _save_state(self, cid: str, schedule: Schedule) -> None:
        planned = [r.when for r in self._mine(cid) if r.status == "planned" and r.when > self.now]
        upcoming = schedule.slots(self.now + timedelta(seconds=1), self.now + NEXT_SLOT_HORIZON)
        recorded = {r.slot_at for r in self._mine(cid)}
        nxt = min(planned + [at for at in upcoming if at not in recorded], default=None)
        try:
            self.registry.update_schedule_state(cid, next_slot_at=iso(nxt) if nxt else None,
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
