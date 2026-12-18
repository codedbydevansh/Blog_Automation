"""Run-on-save: a client added in the admin panel starts a batch at once (runner.NewClientWatch).
No network: Supabase and the batch are faked."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_client_registry import Resp, registry

import runner
from client_registry import RegistryError


class FakeRegistry:
    def __init__(self, newest="2026-12-15T09:00:00+00:00"):
        self.newest = newest
        self.rows = []          # every active client, as Supabase would hold them
        self.down = False
        self.asked = []

    def newest_client_created_at(self):
        if self.down:
            raise RegistryError("client registry unreachable")
        return self.newest

    def active_clients_created_after(self, since):
        if self.down:
            raise RegistryError("client registry unreachable")
        self.asked.append(since)
        return [r for r in self.rows if r["created_at"] > since]


class FakeBatch:
    """Stands in for run_batch: counts runs, and can act as if another process held the lock."""

    def __init__(self):
        self.calls = 0
        self.locked = False

    def __call__(self):
        self.calls += 1
        if not self.locked:
            runner._batches_started += 1


@pytest.fixture
def setup():
    reg, batch = FakeRegistry(), FakeBatch()
    watch = runner.NewClientWatch(registry_factory=lambda: reg, run=batch)
    watch.poll()   # first poll: remembers the newest client, runs nothing
    return reg, batch, watch


def test_first_poll_only_remembers_the_newest_client(setup):
    reg, batch, _ = setup
    assert batch.calls == 0 and reg.asked == []


def test_a_client_added_starts_one_batch(setup):
    reg, batch, watch = setup
    watch.poll()
    assert batch.calls == 0
    reg.rows.append({"client_id": "CL-0006", "created_at": "2026-12-15T10:00:00.123456+00:00"})
    watch.poll()
    assert batch.calls == 1
    watch.poll()   # the same client does not start another
    assert batch.calls == 1
    assert reg.asked[-1] == "2026-12-15T10:00:00.123456+00:00"


def test_clients_older_than_the_start_are_not_new(setup):
    reg, batch, watch = setup
    reg.rows.append({"client_id": "CL-0001", "created_at": "2026-12-11T08:00:00+00:00"})
    watch.poll()
    assert batch.calls == 0


def test_two_clients_added_together_start_one_batch(setup):
    reg, batch, watch = setup
    reg.rows += [{"client_id": "CL-0006", "created_at": "2026-12-15T10:00:00+00:00"},
                 {"client_id": "CL-0007", "created_at": "2026-12-15T10:00:05+00:00"}]
    watch.poll()
    assert batch.calls == 1


def test_lock_held_tries_again_until_a_batch_runs(setup):
    reg, batch, watch = setup
    batch.locked = True
    reg.rows.append({"client_id": "CL-0006", "created_at": "2026-12-15T10:00:00+00:00"})
    watch.poll()
    watch.poll()
    assert batch.calls == 2   # skipped twice: still waiting
    batch.locked = False
    watch.poll()
    watch.poll()
    assert batch.calls == 3   # ran once, then done


def test_registry_down_runs_nothing_and_recovers(setup, caplog):
    reg, batch, watch = setup
    reg.down = True
    watch.poll()
    watch.poll()
    assert batch.calls == 0
    assert sum("New-client check failed" in r.message for r in caplog.records) == 1   # logged once, not every poll
    reg.down = False
    reg.rows.append({"client_id": "CL-0006", "created_at": "2026-12-15T10:00:00+00:00"})
    watch.poll()
    assert batch.calls == 1


def test_no_clients_yet_then_the_first_one():
    reg, batch = FakeRegistry(newest=""), FakeBatch()
    watch = runner.NewClientWatch(registry_factory=lambda: reg, run=batch)
    watch.poll()
    reg.rows.append({"client_id": "CL-0001", "created_at": "2026-12-15T10:00:00+00:00"})
    watch.poll()
    assert batch.calls == 1


@pytest.mark.parametrize("raw,want", [("", 5), ("0", 0), ("-5", 0), ("3", 5), ("8", 8), ("45", 45), ("9999", 600), ("abc", 5)])
def test_poll_seconds_setting(monkeypatch, raw, want):
    monkeypatch.setenv("NEW_CLIENT_POLL_SECONDS", raw)
    assert runner.new_client_poll_seconds() == want


def test_registry_queries_ask_supabase_for_the_right_rows():
    reg = registry({("GET", "/rest/v1/clients"): [
        Resp(200, [{"client_id": "CL-0003", "created_at": "2026-12-11T08:00:00+00:00"}]),
        Resp(200, [{"client_id": "CL-0006", "created_at": "2026-12-15T10:00:00+00:00"}, {"bad": 1}]),
        Resp(200, []),
    ]})
    assert reg.newest_client_created_at() == "2026-12-11T08:00:00+00:00"
    assert reg.active_clients_created_after("2026-12-11T08:00:00+00:00") == [
        {"client_id": "CL-0006", "created_at": "2026-12-15T10:00:00+00:00"}]
    first, second = reg._session.calls[0].params, reg._session.calls[1].params
    assert first == {"select": "client_id,created_at", "order": "created_at.desc", "limit": "1"}
    assert second["status"] == "eq.active" and second["created_at"] == "gt.2026-12-11T08:00:00+00:00"
    assert second["order"] == "created_at.asc"
    assert reg.newest_client_created_at() == ""


# -- "Schedule blogs" in the admin panel (runner.ScheduleWatch) ----------------------------
class FakeSchedules:
    def __init__(self, newest="2026-12-15T09:00:00+00:00"):
        self.newest = newest
        self.rows = []          # switched-on schedules, as Supabase would hold them
        self.down = False

    def newest_schedule_change(self):
        if self.down:
            raise RegistryError("client registry unreachable")
        return self.newest

    def schedules_turned_on_after(self, since):
        if self.down:
            raise RegistryError("client registry unreachable")
        return [r for r in self.rows if r["effective_from"] > since]


@pytest.fixture
def sched_setup():
    reg, batch = FakeSchedules(), FakeBatch()
    watch = runner.ScheduleWatch(registry_factory=lambda: reg, run=batch)
    watch.poll()   # first poll: remembers the newest change, runs nothing
    return reg, batch, watch


def test_a_schedule_saved_in_the_panel_starts_one_batch(sched_setup):
    reg, batch, watch = sched_setup
    watch.poll()
    assert batch.calls == 0
    reg.rows.append({"client_id": "CL-0002", "effective_from": "2026-12-16T10:00:00.5+00:00"})
    watch.poll()
    watch.poll()   # the batch's own writes do not move effective_from: nothing more runs
    assert batch.calls == 1


def test_a_schedule_saved_while_a_run_is_busy_waits_for_it(sched_setup):
    reg, batch, watch = sched_setup
    batch.locked = True
    reg.rows.append({"client_id": "CL-0002", "effective_from": "2026-12-16T10:00:00+00:00"})
    watch.poll()
    batch.locked = False
    watch.poll()
    watch.poll()
    assert batch.calls == 2


def test_schedule_check_down_is_logged_once(sched_setup, caplog):
    reg, batch, watch = sched_setup
    reg.down = True
    watch.poll()
    watch.poll()
    assert batch.calls == 0
    assert sum("Schedule check failed" in r.message for r in caplog.records) == 1


def test_schedule_queries_ask_for_switched_on_rule_changes():
    reg = registry({("GET", "/rest/v1/client_schedules"): [
        Resp(200, [{"client_id": "CL-0002", "effective_from": "2026-12-16T10:00:00+00:00"}]),
        Resp(200, [{"client_id": "CL-0003", "effective_from": "2026-12-16T11:00:00+00:00"}, {"client_id": "bad"}]),
        Resp(404, {}),
    ]})
    assert reg.newest_schedule_change() == "2026-12-16T10:00:00+00:00"
    assert reg.schedules_turned_on_after("2026-12-16T10:00:00+00:00") == [
        {"client_id": "CL-0003", "effective_from": "2026-12-16T11:00:00+00:00"}]
    first, second = reg._session.calls[0].params, reg._session.calls[1].params
    assert first == {"select": "client_id,effective_from", "order": "effective_from.desc", "limit": "1"}
    assert second["enabled"] == "eq.true" and second["effective_from"] == "gt.2026-12-16T10:00:00+00:00"
    assert reg.newest_schedule_change() == ""   # no schedules table yet


# -- a scheduled blog starts at its time (runner.SlotWatch) ---------------------------------
from datetime import UTC, datetime, timedelta

NOW = datetime(2026, 12, 16, 16, 57, 2, tzinfo=UTC)


class FakeSlots:
    def __init__(self):
        self.slots = []          # planned slots: {"slot_id", "client_id", "planned_at"}
        self.down = False
        self.asked = []

    def due_planned_slots(self, since, until):
        if self.down:
            raise RegistryError("client registry unreachable")
        self.asked.append((since, until))
        return [s for s in self.slots if since <= s["planned_at"] <= until]


def _slot_watch(reg, batch):
    return runner.SlotWatch(registry_factory=lambda: reg, run=batch, clock=lambda: NOW)


def test_a_due_slot_starts_one_batch_at_once():
    reg, batch = FakeSlots(), FakeBatch()
    watch = _slot_watch(reg, batch)
    reg.slots.append({"slot_id": 7, "client_id": "CL-0001", "planned_at": NOW + timedelta(minutes=1)})
    watch.poll()
    assert batch.calls == 0                       # not due yet
    reg.slots[0]["planned_at"] = NOW - timedelta(seconds=2)
    watch.poll()
    assert batch.calls == 1
    watch.poll()                                  # still planned (no topic yet): the ticks retry, not this watch
    assert batch.calls == 1
    since, until = reg.asked[-1]
    assert until == NOW and NOW - since == timedelta(hours=6)   # SCHEDULER_GRACE_HOURS default


def test_a_due_slot_waits_while_another_run_is_busy():
    reg, batch = FakeSlots(), FakeBatch()
    watch = _slot_watch(reg, batch)
    reg.slots.append({"slot_id": 7, "client_id": "CL-0001", "planned_at": NOW})
    batch.locked = True
    watch.poll()
    batch.locked = False
    watch.poll()
    watch.poll()
    assert batch.calls == 2


def test_a_slot_moved_to_a_later_time_is_answered_again_when_due():
    reg, batch = FakeSlots(), FakeBatch()
    watch = _slot_watch(reg, batch)
    reg.slots.append({"slot_id": 7, "client_id": "CL-0001", "planned_at": NOW})
    watch.poll()
    reg.slots[0]["planned_at"] = NOW + timedelta(hours=1)   # the team moved it
    watch.poll()
    reg.slots[0]["planned_at"] = NOW
    watch.poll()
    assert batch.calls == 2


def test_due_slot_check_down_is_logged_once(caplog):
    reg, batch = FakeSlots(), FakeBatch()
    reg.down = True
    watch = _slot_watch(reg, batch)
    watch.poll()
    watch.poll()
    assert batch.calls == 0 and sum("Due-slot check failed" in r.message for r in caplog.records) == 1


def test_due_slot_query_asks_for_planned_slots_in_the_window():
    reg = registry({("GET", "/rest/v1/schedule_slots"): [
        Resp(200, [{"slot_id": 7, "client_id": "CL-0001", "planned_at": "2026-12-16T16:57:00+00:00"}, {"slot_id": 8, "client_id": "x"}]),
    ]})
    rows = reg.due_planned_slots(NOW - timedelta(hours=6), NOW)
    assert [r["slot_id"] for r in rows] == [7]
    params = reg._session.calls[0].params
    assert params["status"] == "eq.planned"
    assert params["and"] == "(planned_at.gte.2026-12-16T10:57:02Z,planned_at.lte.2026-12-16T16:57:02Z)"


# -- A content profile edited in the admin panel (runner.ProfileWatch) ---------------------------
class FakeProfiles:
    def __init__(self, newest="2026-12-15T09:00:00+00:00"):
        self.newest = newest
        self.rows = []
        self.clients = {}
        self.refreshed_lists = 0

    def newest_profile_change(self):
        return self.newest

    def profiles_changed_after(self, since):
        return [r for r in self.rows if r["profile_changed_at"] > since]

    def list_clients(self, refresh=False):
        self.refreshed_lists += refresh
        return list(self.clients.values())

    def get_client(self, client_id):
        return self.clients.get(client_id)


def test_an_edited_profile_is_researched_within_seconds_without_a_batch(monkeypatch, tmp_path):
    import client_research
    from client_registry import Client

    monkeypatch.setenv("LOCK_FILE_PATH", str(tmp_path / "agent.lock"))
    reg, batch, done = FakeProfiles(), FakeBatch(), []
    monkeypatch.setattr(client_research, "refresh_if_changed", lambda c, r: done.append(c.client_id))
    watch = runner.ProfileWatch(registry_factory=lambda: reg, run=batch)
    watch.poll()
    reg.clients["CL-0001"] = Client(client_id="CL-0001", name="Law", website_url="https://law.example",
                                    tone_of_voice="Formal", profile_changed_at="2026-12-18T07:01:00+00:00")
    reg.rows.append({"client_id": "CL-0001", "profile_changed_at": "2026-12-18T07:01:00+00:00"})
    watch.poll()
    watch.poll()   # the research's own writes do not move the stamp: nothing more runs
    assert done == ["CL-0001"] and batch.calls == 0 and reg.refreshed_lists == 1


def test_an_edited_profile_waits_while_another_run_holds_the_lock(monkeypatch, tmp_path):
    import client_research
    from client_registry import Client

    lock = str(tmp_path / "agent.lock")
    monkeypatch.setenv("LOCK_FILE_PATH", lock)
    reg, done = FakeProfiles(), []
    monkeypatch.setattr(client_research, "refresh_if_changed", lambda c, r: done.append(c.client_id))
    watch = runner.ProfileWatch(registry_factory=lambda: reg, run=FakeBatch())
    watch.poll()
    reg.clients["CL-0001"] = Client(client_id="CL-0001", name="Law", website_url="https://law.example",
                                    profile_changed_at="2026-12-18T07:01:00+00:00")
    reg.rows.append({"client_id": "CL-0001", "profile_changed_at": "2026-12-18T07:01:00+00:00"})
    with runner.run_lock(lock):
        watch.poll()
    assert done == []
    watch.poll()
    assert done == ["CL-0001"]


def test_a_queued_topic_is_written_with_the_clients_current_tone_and_audience():
    from client_registry import Client

    c = Client(client_id="CL-0001", name="Law", website_url="https://law.example",
               tone_of_voice="Formal and reassuring", target_audience="Families in Faridabad")
    assert runner.client_voice(c, "Landlords with a holdover tenant", "Chatty") == (
        "Families in Faridabad. This article in particular: Landlords with a holdover tenant", "Formal and reassuring")
    assert runner.client_voice(c, "", "") == ("Families in Faridabad", "Formal and reassuring")
    blank = Client(client_id="CL-0002", name="X", website_url="https://x.example")
    assert runner.client_voice(blank, "Landlords", "Chatty") == ("Landlords", "Chatty")   # nothing set: the topic's own
    assert runner.client_voice(None, "Landlords", "Chatty") == ("Landlords", "Chatty")


def test_generation_passes_the_clients_current_tone_and_audience_to_the_writer(monkeypatch):
    from types import SimpleNamespace

    from client_registry import Client

    seen = {}
    monkeypatch.setattr(runner.link_pool, "candidates_for_article", lambda **k: [])

    def gen(**k):
        seen.update(k)
        raise RuntimeError("stop here")

    monkeypatch.setattr(runner, "generate_content_package", gen)
    c = Client(client_id="CL-0001", name="Law", website_url="https://law.example", tone_of_voice="Formal")
    req = SimpleNamespace(keywords=("legal eviction",), title="Legal Eviction Guide", plan_id="", row=2,
                          audience="Landlords", tone="Chatty, planned before the edit", experience="")
    with runner._filing(c, None), pytest.raises(RuntimeError, match="stop here"):
        runner._generate(req)
    assert seen["tone"] == "Formal" and seen["audience"] == "Landlords"
