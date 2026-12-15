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
