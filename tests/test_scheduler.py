"""TK-1523: per-client publishing schedules."""
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import scheduler as sch
from scheduler import HeldRow, Schedule, ScheduleRun

IST = "Asia/Kolkata"
MON = datetime(2026, 12, 14, tzinfo=UTC)          # a Monday, 00:00 UTC (05:30 IST)


def schedule_row(client_id="CL-0001", **kw):
    row = {"client_id": client_id, "enabled": True, "period": "week", "blogs_per_period": 2, "days": [2, 4],
           "time_of_day": "10:00:00", "timezone": IST, "start_date": None,
           "effective_from": "2026-12-01T00:00:00+00:00"}
    row.update(kw)
    return row


class MemoryRegistry:
    """The registry calls ScheduleRun makes, with the database's unique keys."""

    def __init__(self, schedules=(), slots=(), backlog=()):
        self.schedules = [dict(s) for s in schedules]
        self.slots = []
        for s in slots:
            self._add(dict(s))
        self.backlog = {p: "CL-0001" for p in backlog}
        self.state = {}
        self.fail_reads = False

    def _add(self, row):
        row.setdefault("slot_id", len(self.slots) + 1)
        row.setdefault("planned_at", row["slot_at"])
        row.setdefault("plan_id", None)
        row.setdefault("pinned", False)
        self.slots.append(row)
        return row

    def list_schedules(self):
        if self.fail_reads:
            raise RuntimeError("network down")
        return self.schedules

    def list_slots(self, ids, since):
        def ts(v):
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        return [dict(s) for s in self.slots if s["client_id"] in ids and (ts(s["slot_at"]) >= since or ts(s["planned_at"]) >= since)]

    def list_topic_plans(self, *, client_id="", statuses=(), columns="*", **_):
        return [{"plan_id": p} for p, c in self.backlog.items() if c == client_id and "backlog" in statuses]

    def record_slot(self, client_id, slot_at, status, *, note="", worker=""):
        if any(s["client_id"] == client_id and s["slot_at"] == slot_at for s in self.slots):
            return None
        return dict(self._add({"client_id": client_id, "slot_at": slot_at, "status": status, "note": note}))

    def _slot(self, slot_id):
        return next(s for s in self.slots if s["slot_id"] == slot_id)

    def set_slot_plan(self, slot_id, plan_id, *, current=None):
        s = self._slot(slot_id)
        if s["status"] != "planned" or s.get("plan_id") != current:
            return False
        if plan_id and any(o.get("plan_id") == plan_id for o in self.slots):
            return False                                    # unique plan_id
        s["plan_id"] = plan_id
        return True

    def claim_planned_slot(self, slot_id, plan_id, *, blog_id="", worker=""):
        s = self._slot(slot_id)
        if s["status"] != "planned" or s.get("plan_id") != plan_id:
            return False
        s["status"] = "claimed"
        return True

    def miss_slot(self, slot_id, note=""):
        s = self._slot(slot_id)
        if s["status"] != "planned":
            return False
        s.update(status="missed", plan_id=None, note=note)
        return True

    def finish_slot(self, client_id, plan_id, status, *, request_id="", blog_id=""):
        for s in self.slots:
            if s["client_id"] == client_id and s.get("plan_id") == plan_id and s["status"] == "claimed":
                s["status"] = status

    def update_schedule_state(self, client_id, *, next_slot_at, last_checked_at):
        self.state[client_id] = next_slot_at

    # -- what the panel's calendar_* functions do --
    def move(self, slot_at, to, client_id="CL-0001"):
        s = next(s for s in self.slots if s["slot_at"] == slot_at and s["client_id"] == client_id)
        assert s["status"] == "planned"
        s.update(planned_at=to, pinned=True)

    def plan_of(self, slot_at, client_id="CL-0001"):
        return next(s for s in self.slots if s["slot_at"] == slot_at and s["client_id"] == client_id).get("plan_id")

    def by_status(self, status, client_id="CL-0001"):
        return sorted(s["slot_at"] for s in self.slots if s["status"] == status and s["client_id"] == client_id)


def topics(client_id="CL-0001", n=10, start_row=2):
    return [HeldRow(start_row + i, client_id, f"tp_{client_id[-1]}{i:09d}", title=f"Topic {i}") for i in range(n)]


def tick(reg, now, held, active=("CL-0001",)):
    run = ScheduleRun.load(reg, set(active), now=now)
    return run, run.assign(held)


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Slot times
# ---------------------------------------------------------------------------
def test_two_a_week_on_tuesday_and_thursday_at_ten_ist():
    s = Schedule.from_row(schedule_row())
    slots = s.slots(MON, MON + timedelta(days=7))
    assert slots == [utc(2026, 12, 15, 4, 30), utc(2026, 12, 17, 4, 30)]   # 10:00 IST = 04:30 UTC


def test_no_days_spreads_evenly():
    s = Schedule.from_row(schedule_row(blogs_per_period=3, days=[]))
    local = [d.astimezone(s.tz).strftime("%a") for d in s.slots(MON, MON + timedelta(days=7))]
    assert local == ["Mon", "Wed", "Fri"]


def test_monthly_on_chosen_weekdays_and_evenly():
    s = Schedule.from_row(schedule_row(period="month", blogs_per_period=4, days=[1]))
    jan = s.slots(utc(2026, 12, 31, 20), utc(2027, 1, 31, 20))
    assert [d.astimezone(s.tz).date() for d in jan] == [date(2027, 1, d) for d in (4, 11, 18, 25)]   # the Mondays
    s2 = Schedule.from_row(schedule_row(period="month", blogs_per_period=2, days=[]))
    jan2 = s2.slots(utc(2026, 12, 31, 20), utc(2027, 1, 31, 20))
    assert [d.astimezone(s2.tz).day for d in jan2] == [1, 16]


def test_start_date_and_rule_changes_limit_the_slots():
    s = Schedule.from_row(schedule_row(start_date="2026-12-17"))
    assert s.slots(MON, MON + timedelta(days=7)) == [utc(2026, 12, 17, 4, 30)]
    s = Schedule.from_row(schedule_row(effective_from="2026-12-16T00:00:00Z"))   # rules changed on Wednesday
    assert s.slots(MON, MON + timedelta(days=7)) == [utc(2026, 12, 17, 4, 30)]


def test_bad_rows_are_refused():
    for bad in ({"timezone": "Mars/Base"}, {"period": "day"}, {"blogs_per_period": 8}):
        with pytest.raises(ValueError):
            Schedule.from_row(schedule_row(**bad))


# ---------------------------------------------------------------------------
# A week of scheduler runs
# ---------------------------------------------------------------------------
def _run_week(reg, clients, every=timedelta(minutes=30)):
    """Run the scheduler every 30 minutes for a week; each claimed topic is generated at once."""
    held = {cid: topics(cid, start_row=2 + 20 * i) for i, cid in enumerate(clients)}
    generated = []
    now = MON
    while now < MON + timedelta(days=7):
        run, assigned = tick(reg, now, [h for rows in held.values() for h in rows], active=clients)
        for row, a in assigned.items():
            generated.append((a.client_id, a.slot_at, a.plan_id))
            run.finish(a.client_id, a.plan_id, "COMPLETED")
            held[a.client_id] = [h for h in held[a.client_id] if h.row != row]
        now += every
    return generated


def test_exactly_two_blogs_a_week_on_the_chosen_days_and_time():
    reg = MemoryRegistry([schedule_row()])
    generated = _run_week(reg, ("CL-0001",))
    assert [(c, at) for c, at, _ in generated] == [("CL-0001", utc(2026, 12, 15, 4, 30)), ("CL-0001", utc(2026, 12, 17, 4, 30))]
    assert reg.by_status("filled") == ["2026-12-15T04:30:00Z", "2026-12-17T04:30:00Z"]
    assert [p for *_, p in generated] == ["tp_1000000000", "tp_1000000001"]           # oldest topic first


def test_two_clients_are_handled_on_their_own():
    reg = MemoryRegistry([schedule_row(), schedule_row("CL-0002", blogs_per_period=1, days=[5], time_of_day="18:30",
                                                       timezone="Europe/London")])
    generated = _run_week(reg, ("CL-0001", "CL-0002"))
    assert sorted((c, at) for c, at, _ in generated) == [
        ("CL-0001", utc(2026, 12, 15, 4, 30)), ("CL-0001", utc(2026, 12, 17, 4, 30)),
        ("CL-0002", utc(2026, 12, 18, 18, 30))]


def test_a_double_run_or_restart_never_fills_a_slot_twice():
    reg = MemoryRegistry([schedule_row()])
    now = utc(2026, 12, 15, 4, 35)
    held = topics()
    first, a1 = tick(reg, now, held)
    second, a2 = tick(reg, now, held)                      # an overlapping run with the same view
    assert len(a1) == 1
    # The second run sees the slot claimed (it re-reads the slots) and resumes the same topic, never a new one.
    assert [a.plan_id for a in a2.values()] == [a.plan_id for a in a1.values()] and all(a.resumed for a in a2.values())
    assert len([s for s in reg.slots if s["status"] == "claimed"]) == 1


def test_a_run_racing_on_a_stale_view_loses_the_claim():
    reg = MemoryRegistry([schedule_row()])
    now = utc(2026, 12, 15, 4, 35)
    stale = ScheduleRun.load(reg, {"CL-0001"}, now=now)     # loaded before the other run claimed
    tick(reg, now, topics())
    assert stale.assign(topics()) == {}                     # the unique slot key refuses its claim
    assert any("taken by another run" in title for _, title, *_ in stale.events)


def test_a_crashed_run_is_resumed_with_the_same_topic():
    reg = MemoryRegistry([schedule_row()])
    held = topics()
    _, a1 = tick(reg, utc(2026, 12, 15, 4, 35), held)       # claimed, then the process died
    _, a2 = tick(reg, utc(2026, 12, 15, 4, 50), held)
    assert list(a2) == list(a1) and next(iter(a2.values())).resumed


# ---------------------------------------------------------------------------
# Missed slots, quotas, topics
# ---------------------------------------------------------------------------
def test_a_scheduler_that_was_down_records_missed_slots_instead_of_a_burst(monkeypatch):
    monkeypatch.setenv("SCHEDULER_GRACE_HOURS", "6")
    reg = MemoryRegistry([schedule_row(blogs_per_period=7, days=[], effective_from="2026-12-14T00:00:00Z")])  # one a day
    run, assigned = tick(reg, utc(2026, 12, 18, 6, 0), topics())                    # down since Monday
    assert len(assigned) == 1                                                       # only today's (1.5 h late)
    assert next(iter(assigned.values())).slot_at == utc(2026, 12, 18, 4, 30)
    assert reg.by_status("missed") == [f"2026-12-{d}T04:30:00Z" for d in (14, 15, 16, 17)]
    assert run.write_trace()                                                        # the decision log is written


def test_a_frequency_change_mid_week_keeps_the_weekly_count(monkeypatch):
    # Tue and Thu were filled under the old rules; the new rules (changed Thursday) add a Saturday slot.
    reg = MemoryRegistry([schedule_row(days=[2, 6], effective_from="2026-12-17T12:00:00Z")], slots=[
        {"client_id": "CL-0001", "slot_at": "2026-12-15T04:30:00Z", "status": "filled", "plan_id": "tp_0000000001"},
        {"client_id": "CL-0001", "slot_at": "2026-12-17T04:30:00Z", "status": "filled", "plan_id": "tp_0000000002"}])
    _, assigned = tick(reg, utc(2026, 12, 19, 4, 40), topics())
    assert assigned == {}
    assert reg.by_status("skipped") == ["2026-12-19T04:30:00Z"]
    # Next week the new rules apply in full.
    _, assigned = tick(reg, utc(2026, 12, 22, 4, 40), topics())
    assert len(assigned) == 1


def test_a_due_slot_with_no_topic_waits_then_is_missed(monkeypatch):
    monkeypatch.setenv("SCHEDULER_GRACE_HOURS", "6")
    monday = "2026-12-14T00:00:00Z"
    reg = MemoryRegistry([schedule_row(effective_from=monday)])
    run, assigned = tick(reg, utc(2026, 12, 15, 5, 0), [])
    assert assigned == {} and reg.by_status("claimed") == [] and reg.plan_of("2026-12-15T04:30:00Z") is None
    assert any("no topic is waiting" in title for _, title, *_ in run.events)
    _, assigned = tick(reg, utc(2026, 12, 15, 8, 0), topics(n=1))               # a topic arrived in time
    assert len(assigned) == 1
    reg2 = MemoryRegistry([schedule_row(effective_from=monday)])
    tick(reg2, utc(2026, 12, 15, 12, 0), [])                                    # too late now
    assert reg2.by_status("missed") == ["2026-12-15T04:30:00Z"]


def test_a_topic_never_fills_two_slots():
    reg = MemoryRegistry([schedule_row(blogs_per_period=7, days=[])], slots=[
        {"client_id": "CL-0001", "slot_at": "2026-12-14T04:30:00Z", "status": "filled", "plan_id": "tp_1000000000"}])
    _, assigned = tick(reg, utc(2026, 12, 15, 4, 40), topics(n=2))
    assert [a.plan_id for a in assigned.values()] == ["tp_1000000001"]


# ---------------------------------------------------------------------------
# Holding rows
# ---------------------------------------------------------------------------
def test_only_the_claimed_row_runs_and_unscheduled_clients_are_untouched():
    reg = MemoryRegistry([schedule_row()])
    held = topics(n=3)
    run, assigned = tick(reg, utc(2026, 12, 15, 4, 35), held)
    [row] = assigned
    assert not run.holds(row, "CL-0001", held[0].plan_id)
    assert run.holds(held[1].row, "CL-0001", held[1].plan_id)
    assert not run.holds(50, "CL-0009", "tp_9999999999")        # no schedule: generated as before
    assert not run.holds(51, "CL-0001", "")                     # typed in by hand: never held


def test_unreadable_schedules_hold_every_planned_row():
    reg = MemoryRegistry([schedule_row()])
    reg.fail_reads = True
    run, assigned = tick(reg, utc(2026, 12, 15, 4, 35), topics())
    assert assigned == {} and run.error
    assert run.holds(2, "CL-0009", "tp_9999999999")


def test_a_broken_schedule_holds_its_client_and_paused_clients_are_ignored():
    reg = MemoryRegistry([schedule_row(timezone="Nowhere/Land"), schedule_row("CL-0002")])
    run, _ = tick(reg, utc(2026, 12, 15, 4, 35), topics(), active=("CL-0001",))   # CL-0002 is paused
    assert run.holds(2, "CL-0001", "tp_1000000000")
    assert not run.scheduled("CL-0002")


def test_a_switched_off_schedule_is_unscheduled():
    reg = MemoryRegistry([schedule_row(enabled=False)])
    run, assigned = tick(reg, utc(2026, 12, 15, 4, 35), topics())
    assert assigned == {} and not run.holds(2, "CL-0001", "tp_1000000000")


def test_missing_table_means_nobody_is_scheduled():
    reg = MemoryRegistry()
    reg.list_schedules = lambda: None
    run, _ = tick(reg, utc(2026, 12, 15, 4, 35), topics())
    assert not run.error and not run.holds(2, "CL-0001", "tp_1000000000")


def test_upcoming_slots_set_the_planning_target():
    reg = MemoryRegistry([schedule_row()])
    run = ScheduleRun.load(reg, {"CL-0001"}, now=MON)
    assert run.upcoming("CL-0001", 21) == 6
    assert reg.state == {}                                     # state is saved by assign(), not load()
    run.assign([])
    assert reg.state["CL-0001"] == "2026-12-15T04:30:00Z"     # next slot shown in the panel


# ---------------------------------------------------------------------------
# Content calendar (TK-1528)
# ---------------------------------------------------------------------------
FROM_MON = "2026-12-14T00:00:00Z"   # rules in force from this Monday: no earlier slots


def test_the_calendar_shows_four_weeks_with_the_oldest_topics_first():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    run, assigned = tick(reg, MON, topics(n=5))
    assert assigned == {}                                                   # nothing is due on Monday
    planned = reg.by_status("planned")
    assert len(planned) == 8 and planned[0] == "2026-12-15T04:30:00Z" and planned[-1] == "2027-01-07T04:30:00Z"
    assert [reg.plan_of(at) for at in planned[:6]] == [f"tp_100000000{i}" for i in range(5)] + [None]
    assert reg.state["CL-0001"] == "2026-12-15T04:30:00Z"
    _, again = tick(reg, MON + timedelta(minutes=5), topics(n=5))           # the next run changes nothing
    assert again == {} and len(reg.slots) == 8


def test_a_paused_client_gets_no_new_slots():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    run, _ = tick(reg, MON, topics(), active=())
    assert reg.slots == [] and not run.scheduled("CL-0001")


def test_a_moved_slot_is_generated_at_its_new_time_only():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    held = topics(n=3)
    tick(reg, MON, held)
    reg.move("2026-12-15T04:30:00Z", "2026-12-16T09:00:00Z")                 # Tue 10:00 IST -> Wed 14:30 IST
    _, at_rule_time = tick(reg, utc(2026, 12, 15, 4, 35), held)
    assert at_rule_time == {} and reg.by_status("planned")[0] == "2026-12-15T04:30:00Z"   # not made again
    _, moved = tick(reg, utc(2026, 12, 16, 9, 5), held)
    assert [a.plan_id for a in moved.values()] == ["tp_1000000000"]
    assert reg.by_status("claimed") == ["2026-12-15T04:30:00Z"]             # the rule slot's record, at its new time


def test_swapped_topics_are_generated_in_the_new_order():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    held = topics(n=3)
    tick(reg, MON, held)
    tue, thu = "2026-12-15T04:30:00Z", "2026-12-17T04:30:00Z"
    a, b = reg.plan_of(tue), reg.plan_of(thu)
    for slot in reg.slots:                                                  # calendar_swap_topics
        if slot["slot_at"] == tue:
            slot["plan_id"] = b
        elif slot["slot_at"] == thu:
            slot["plan_id"] = a
    _, assigned = tick(reg, utc(2026, 12, 15, 4, 35), held)
    assert [x.plan_id for x in assigned.values()] == [b]


def test_a_backlog_idea_in_a_slot_waits_to_be_queued():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)], backlog=["tp_bbbbbbbbbb"])
    held = topics(n=3)
    tick(reg, MON, held)
    tue = "2026-12-15T04:30:00Z"
    reg.slots[0]["plan_id"] = "tp_bbbbbbbbbb"                               # calendar_set_topic with a backlog idea
    run = ScheduleRun.load(reg, {"CL-0001"}, now=MON + timedelta(minutes=5))
    assert run.backlog_wanted("CL-0001", 28) == ["tp_bbbbbbbbbb"]           # planning queues it first
    run.assign(held)
    assert reg.plan_of(tue) == "tp_bbbbbbbbbb"                              # kept, not replaced
    # Queued by planning: it is now a waiting row, generated in its slot.
    queued = held + [HeldRow(40, "CL-0001", "tp_bbbbbbbbbb", title="Backlog idea")]
    _, assigned = tick(reg, utc(2026, 12, 15, 4, 35), queued)
    assert [x.plan_id for x in assigned.values()] == ["tp_bbbbbbbbbb"]


def test_a_slot_whose_topic_left_the_queue_gets_the_next_one():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    held = topics(n=3)
    tick(reg, MON, held)
    tue = "2026-12-15T04:30:00Z"
    gone = reg.plan_of(tue)
    later = topics(n=4)[1:]                                                 # its row was generated by hand; a new one came
    run, _ = tick(reg, MON + timedelta(minutes=5), later)
    assert reg.plan_of(tue) == later[-1].plan_id and gone not in [s["plan_id"] for s in reg.slots]
    assert any("lost its topic" in title for _, title, *_ in run.events)


def test_a_topic_whose_plan_did_not_load_keeps_its_slot():
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    held = topics(n=2)
    tick(reg, MON, held)
    run = ScheduleRun.load(reg, {"CL-0001"}, now=MON + timedelta(minutes=5))
    run.assign(held[1:], unsure={held[0].plan_id})
    assert reg.plan_of("2026-12-15T04:30:00Z") == held[0].plan_id


def test_a_planned_slot_passed_while_paused_is_missed_and_frees_its_topic(monkeypatch):
    monkeypatch.setenv("SCHEDULER_GRACE_HOURS", "6")
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)])
    held = topics(n=3)
    tick(reg, MON, held)
    tick(reg, utc(2026, 12, 15, 4, 35), held, active=())                    # paused: nothing happens
    assert reg.by_status("claimed") == []
    run, assigned = tick(reg, utc(2026, 12, 16, 0, 0), held)                 # reactivated 19.5 h late
    assert assigned == {} and reg.by_status("missed") == ["2026-12-15T04:30:00Z"]
    assert reg.plan_of("2026-12-15T04:30:00Z") is None


def test_a_backlog_idea_in_the_calendar_is_planned_even_above_the_low_mark(monkeypatch, tmp_path):
    import runner
    import topic_planner as tp

    monkeypatch.setenv("WP_SITE_URL", "https://pub.example")
    monkeypatch.setenv("TOPIC_PLAN_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "_site_note", lambda site, result: None)
    monkeypatch.setattr(runner, "_waiting_rows", lambda rows, host, plan_ids=None: 5)   # queue above the low mark
    calls = []
    monkeypatch.setattr("topic_planner.plan_topics", lambda url, count, **k: calls.append(
        (count, k["prefer"], k["reason"])) or tp.PlanResult(url, None, [], [], 0))
    reg = MemoryRegistry([schedule_row(effective_from=FROM_MON)], slots=[{"client_id": "CL-0001", "slot_at": "2026-12-17T04:30:00Z",
                                                   "status": "planned", "plan_id": "tp_bbbbbbbbbb", "pinned": True}],
                         backlog=["tp_bbbbbbbbbb"])
    run = ScheduleRun.load(reg, {"CL-0001"}, now=MON)
    site = runner.ResearchSite("https://acme.example", 3, 10, client=SimpleNamespace(client_id="CL-0001"))

    class N:
        def system_alert(self, title, msg):
            pytest.fail(msg)

    runner._auto_plan_topics([["header"]], N(), [site], sched=run)
    [(count, prefer, reason)] = calls
    assert count == 1 and prefer == ["tp_bbbbbbbbbb"] and "content calendar go first" in reason
    calls.clear()
    runner._auto_plan_topics([["header"]], N(), [site], sched=None)          # no calendar: low mark applies
    assert calls == []


def test_planning_takes_the_calendar_backlog_ideas_first():
    saved = [{"plan_id": f"tp_00000000{i:02d}", "idea": {}} for i in range(3)]
    first = {pid: i for i, pid in enumerate(["tp_0000000002"])}
    ordered = sorted(saved, key=lambda e: first.get(e["plan_id"], len(first)))
    assert [e["plan_id"] for e in ordered] == ["tp_0000000002", "tp_0000000000", "tp_0000000001"]


# ---------------------------------------------------------------------------
# Runner: planning target and the batch loop
# ---------------------------------------------------------------------------
def test_a_scheduled_client_is_planned_up_to_its_upcoming_slots(monkeypatch, tmp_path):
    import runner
    import topic_planner as tp

    monkeypatch.setenv("WP_SITE_URL", "https://pub.example")
    monkeypatch.setenv("TOPIC_PLAN_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "_site_note", lambda site, result: None)
    calls = []
    monkeypatch.setattr("topic_planner.plan_topics",
                        lambda url, count, **k: calls.append((count, k["reason"])) or tp.PlanResult(url, None, [], [], 0))
    run = ScheduleRun.load(MemoryRegistry([schedule_row(blogs_per_period=3, days=[])]), {"CL-0001"}, now=MON)
    site = runner.ResearchSite("https://acme.example", 3, 10, client=SimpleNamespace(client_id="CL-0001"))
    runner._schedule_targets([site], run)

    class N:
        def system_alert(self, title, msg):
            pytest.fail(msg)

    runner._auto_plan_topics([["header"]], N(), [site])
    [(count, reason)] = calls
    assert count == 10 and "its schedule has 12 slot(s) in the next 28 days" in reason   # high mark 10 a run


def test_batch_generates_only_the_slots_topic(monkeypatch):
    import runner
    import topic_planner as tp
    from pipeline import GspreadSheet
    from sheets_client import COLUMNS, MAIN_COLUMNS
    from test_client_registry import Resp, registry, row

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    last = now - timedelta(hours=1)                         # a daily slot one hour ago
    sched = schedule_row(blogs_per_period=7, days=[], time_of_day=last.strftime("%H:%M:00"), timezone="UTC",
                         effective_from=(now - timedelta(hours=2)).isoformat())
    monkeypatch.setenv("SCHEDULER_PLAN_DAYS", "1")        # the calendar: this slot and tomorrow's
    planned = [{"slot_id": i, "client_id": "CL-0001", "slot_at": sch.iso(at), "status": "planned"}
               for i, at in ((1, last), (2, last + timedelta(days=1)))]
    reg = registry({("GET", "/rest/v1/clients"): Resp(200, [row("CL-0001")]),
                    ("GET", "/rest/v1/client_schedules"): Resp(200, [sched]),
                    ("PATCH", "/rest/v1/client_schedules"): Resp(204),
                    ("GET", "/rest/v1/schedule_slots"): Resp(200, []),
                    ("GET", "/rest/v1/topic_plans"): Resp(200, []),
                    ("POST", "/rest/v1/schedule_slots"): [Resp(201, [planned[0]]), Resp(201, [planned[1]])],
                    ("PATCH", "/rest/v1/schedule_slots"): Resp(200, [{"slot_id": 1}]),
                    ("PATCH", "/rest/v1/topic_plans"): Resp(200, []),
                    ("POST", "/rest/v1/blogs"): Resp(201),
                    ("POST", "/rest/v1/rpc/move_blog_status"): Resp(200, {"steps": []})})

    class Sheet(GspreadSheet):
        def __init__(self, rows):
            self._rows = rows

        def rows(self):
            return self._rows

        def ensure_headers(self, rows):
            pass

    class N:
        def system_alert(self, title, msg):
            pytest.fail(msg)

        def flush_suppressed(self):
            pass

    def sheet_row(plan_id, topic):
        r = [""] * len(MAIN_COLUMNS)
        r[COLUMNS["topic"]], r[COLUMNS["audience"]], r[COLUMNS["tone"]] = topic, "a", "t"
        r[COLUMNS["status"]], r[COLUMNS["keywords"]], r[COLUMNS["website"]] = "NEW", "k", "https://pub.example"
        r[COLUMNS["topic_plan_id"]] = plan_id
        return r

    plans = {}
    for pid in ("tp_aaaaaaaaaa", "tp_bbbbbbbbbb"):
        plans[pid] = tp.TopicPlan(plan_id=pid, website="https://pub.example", title="T", audience="", tone="",
                                  focus_keyword="k", secondary_keywords=[], client_id="CL-0001",
                                  blog_id=f"CL-0001-{pid}")
    monkeypatch.setattr(runner, "_open_registry", lambda notifier: (reg, ""))
    monkeypatch.setattr(runner, "research_sites", lambda **k: [])
    monkeypatch.setattr(runner, "_plan_of", lambda req: plans.get(req.plan_id))
    monkeypatch.setenv("TOPIC_PLANNER_ENABLED", "false")
    processed = []

    class Processor:
        def __init__(self, **k):
            pass

        def process(self, req, trigger, index, note=""):
            processed.append(req.plan_id or req.title)
            return SimpleNamespace(status="COMPLETED", request_id="req_000000000001")

    monkeypatch.setattr(runner, "RequestProcessor", Processor)
    monkeypatch.setattr(runner, "_log_summary", lambda records: None)
    rows = [[h for _, h in MAIN_COLUMNS], sheet_row("tp_aaaaaaaaaa", "First"), sheet_row("tp_bbbbbbbbbb", "Second"),
            sheet_row("", "Typed in by hand")]
    runner.run_batch(services=object(), sheet=Sheet(rows), store=object(), exec_log=object(), notifier=N(),
                     config=object(), use_lock=False, load_env=False)

    assert processed == ["tp_aaaaaaaaaa", "Typed in by hand"]      # the second topic waits for the next slot
    calls = reg._session.calls
    posts = [c for c in calls if c.method == "POST" and c.url.endswith("/schedule_slots")]
    assert [(p.json["slot_at"], p.json["status"]) for p in posts] == [(sch.iso(last), "planned"),
                                                                      (sch.iso(last + timedelta(days=1)), "planned")]
    assert posts[0].params == {"on_conflict": "client_id,slot_at"}
    patches = [c for c in calls if c.method == "PATCH" and c.url.endswith("/schedule_slots")]
    topics_set = [(p.params["slot_id"], p.json["plan_id"]) for p in patches if "plan_id" in p.json and "status" not in p.json]
    assert topics_set == [("eq.1", "tp_aaaaaaaaaa"), ("eq.2", "tp_bbbbbbbbbb")]   # the calendar gets both topics
    [claim] = [p for p in patches if p.json.get("status") == "claimed"]
    assert claim.params == {"slot_id": "eq.1", "status": "eq.planned", "plan_id": "eq.tp_aaaaaaaaaa"}
    [done] = [p for p in patches if p.json.get("status") == "filled"]
    assert done.params["plan_id"] == "eq.tp_aaaaaaaaaa" and done.params["status"] == "eq.claimed"


def test_a_dropped_topic_is_cancelled_not_generated(monkeypatch):
    """Schedule switched off: the database drops the queued topics, and their waiting rows are
    marked CANCELLED instead of being generated straight away (seen live 2026-12-17)."""
    import runner
    import topic_planner as tp
    from pipeline import GspreadSheet
    from sheets_client import COLUMNS, MAIN_COLUMNS
    from test_client_registry import Resp, registry, row

    reg = registry({("GET", "/rest/v1/clients"): Resp(200, [row("CL-0001")]),
                    ("GET", "/rest/v1/client_schedules"): Resp(200, []),     # no schedule on
                    ("GET", "/rest/v1/schedule_slots"): Resp(200, []),
                    ("GET", "/rest/v1/topic_plans"): Resp(200, []),
                    ("PATCH", "/rest/v1/topic_plans"): Resp(200, []),
                    ("POST", "/rest/v1/blogs"): Resp(201),
                    ("POST", "/rest/v1/rpc/move_blog_status"): Resp(200, {"steps": []})})
    updates = []

    class Sheet(GspreadSheet):
        def __init__(self, rows):
            self._rows = rows

        def rows(self):
            return self._rows

        def ensure_headers(self, rows):
            pass

        def update(self, row_idx, fields):
            updates.append((row_idx, fields))

    class N:
        def system_alert(self, title, msg):
            pytest.fail(msg)

        def flush_suppressed(self):
            pass

    def sheet_row(plan_id, topic):
        r = [""] * len(MAIN_COLUMNS)
        r[COLUMNS["topic"]], r[COLUMNS["audience"]], r[COLUMNS["tone"]] = topic, "a", "t"
        r[COLUMNS["status"]], r[COLUMNS["keywords"]], r[COLUMNS["website"]] = "NEW", "k", "https://pub.example"
        r[COLUMNS["topic_plan_id"]] = plan_id
        return r

    plans = {}
    for pid, status in (("tp_aaaaaaaaaa", "DROPPED"), ("tp_bbbbbbbbbb", "QUEUED")):
        plans[pid] = tp.TopicPlan(plan_id=pid, website="https://pub.example", title="T", audience="", tone="",
                                  focus_keyword="k", secondary_keywords=[], client_id="CL-0001",
                                  blog_id=f"CL-0001-{pid}", status=status)
    monkeypatch.setattr(runner, "_open_registry", lambda notifier: (reg, ""))
    monkeypatch.setattr(runner, "research_sites", lambda **k: [])
    monkeypatch.setattr(runner, "_plan_of", lambda req: plans.get(req.plan_id))
    monkeypatch.setenv("TOPIC_PLANNER_ENABLED", "false")
    processed = []

    class Processor:
        def __init__(self, **k):
            pass

        def process(self, req, trigger, index, note=""):
            processed.append(req.plan_id)
            return SimpleNamespace(status="COMPLETED", request_id="req_000000000001")

    monkeypatch.setattr(runner, "RequestProcessor", Processor)
    monkeypatch.setattr(runner, "_log_summary", lambda records: None)
    rows = [[h for _, h in MAIN_COLUMNS], sheet_row("tp_aaaaaaaaaa", "Dropped"), sheet_row("tp_bbbbbbbbbb", "Kept")]
    runner.run_batch(services=object(), sheet=Sheet(rows), store=object(), exec_log=object(), notifier=N(),
                     config=object(), use_lock=False, load_env=False)

    assert processed == ["tp_bbbbbbbbbb"]
    [(row_idx, fields)] = [u for u in updates if u[1].get("status") == "CANCELLED"]
    assert row_idx == 2 and "schedule was switched off" in fields["error"]


def test_a_dropped_plan_row_reads_as_dropped():
    import topic_planner as tp

    data = {"plan_id": "tp_aaaaaaaaaa", "website": "https://pub.example", "title": "T", "audience": "", "tone": "",
            "focus_keyword": "k", "secondary_keywords": []}
    assert tp._plan_from_row({"plan_id": "tp_aaaaaaaaaa", "status": "dropped", "plan": data}).status == "DROPPED"
    assert tp._plan_from_row({"plan_id": "tp_aaaaaaaaaa", "status": "queued", "plan": data}).status != "DROPPED"


def test_cancelled_rows_are_skipped_and_retry_still_works():
    from reliability import Trigger, trigger_for_status

    assert trigger_for_status("CANCELLED") is None
    assert trigger_for_status("RETRY") is Trigger.MANUAL_RETRY
