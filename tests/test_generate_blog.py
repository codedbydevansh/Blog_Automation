"""'Generate blog' in the admin panel: one click -> one new topic planned and written now."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import runner  # noqa: E402
import topic_planner  # noqa: E402
from client_registry import RegistryError  # noqa: E402
from execution_log import ExecutionRecord  # noqa: E402

CLIENT = SimpleNamespace(client_id="CL-0001", name="Bakshi", platform="wordpress")


class FakeRegistry:
    def __init__(self, queued=True, claim=None):
        self.queued = queued
        self.claim = claim if claim is not None else {"id": 7, "client_id": "CL-0001", "status": "planning"}
        self.updates: list[tuple[int, dict]] = []

    def has_queued_generate_request(self):
        if isinstance(self.queued, Exception):
            raise self.queued
        return self.queued

    def claim_generate_request(self, worker=""):
        self.claimed_by = worker
        return self.claim or None

    def release_generate_requests(self, worker):
        self.released = getattr(self, "released", []) + [worker]
        return 1

    def update_generate_request(self, request_id, fields):
        self.updates.append((request_id, dict(fields)))


def site(client=CLIENT):
    return runner.ResearchSite(url="https://bakshiandassociates.com", min_queue=1, max_per_day=1, client=client)


@pytest.fixture
def planner(monkeypatch):
    calls = {}

    def plan_topics(url, count, **kw):
        calls.update(url=url, count=count, **kw)
        return calls.get("result") or SimpleNamespace(
            plans=[SimpleNamespace(title="Maintenance lawyer guide", blog_id="CL-0001-tp_0123456789", plan_id="tp_0123456789")],
            queued_rows=[73], skipped=[])

    monkeypatch.setattr(topic_planner, "plan_topics", plan_topics)
    monkeypatch.setattr(topic_planner, "SheetsTopicSink", lambda: "sink")
    monkeypatch.setattr(topic_planner, "topic_store", lambda client, registry, url: "store")
    monkeypatch.setattr(runner, "_record_blogs", lambda registry, plans: calls.setdefault("recorded", plans))
    monkeypatch.setattr(runner, "_plan_site_problem", lambda url, publish: "")
    monkeypatch.setattr(runner, "publish_site_url", lambda *a: "https://test-site.example")
    return calls


def notifier():
    return SimpleNamespace(system_alert=lambda *a, **k: None)


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------
def test_a_waiting_click_starts_a_generate_batch():
    runs = []
    watch = runner.GenerateWatch(registry_factory=lambda: FakeRegistry(queued=True), run=lambda **kw: runs.append(kw))
    watch.poll()
    assert runs == [{"generate": True}]


def test_no_click_no_batch():
    runs = []
    runner.GenerateWatch(registry_factory=lambda: FakeRegistry(queued=False), run=lambda **kw: runs.append(kw)).poll()
    assert runs == []


def test_a_registry_outage_is_not_a_batch():
    runs = []
    reg = FakeRegistry(queued=RegistryError("Supabase timed out"))
    runner.GenerateWatch(registry_factory=lambda: reg, run=lambda **kw: runs.append(kw)).poll()
    assert runs == []


# ---------------------------------------------------------------------------
# Taking a click and planning its topic
# ---------------------------------------------------------------------------
def test_one_topic_is_planned_whatever_the_queue_limits(planner):
    reg = FakeRegistry()
    job = runner._start_generate_job(reg, "", True, [site()], notifier())
    assert job is not None and job.row == 73 and job.blog_id == "CL-0001-tp_0123456789"
    assert planner["count"] == 1 and planner["client"] is CLIENT and planner["url"] == "https://bakshiandassociates.com"
    assert "queue limits and schedule not applied" in planner["reason"]
    assert planner["recorded"], "the planned blog is recorded in Supabase"
    (rid, fields), = reg.updates
    assert rid == 7 and fields["status"] == "writing" and fields["title"] == "Maintenance lawyer guide"


def test_nothing_waiting_means_no_job(planner):
    assert runner._start_generate_job(FakeRegistry(claim={}), "", True, [site()], notifier()) is None
    assert "count" not in planner


@pytest.mark.parametrize("registry_error,real_sheet", [("Supabase down", True), ("", False)])
def test_no_registry_or_no_sheet_takes_nothing(planner, registry_error, real_sheet):
    reg = FakeRegistry()
    assert runner._start_generate_job(reg, registry_error, real_sheet, [site()], notifier()) is None
    assert reg.updates == [], "the click stays queued for a run that can answer it"


def test_a_client_no_longer_active_fails_the_click(planner):
    reg = FakeRegistry()
    other = site(SimpleNamespace(client_id="CL-0002"))
    assert runner._start_generate_job(reg, "", True, [other], notifier()) is None
    assert reg.updates[-1][1]["status"] == "failed" and "paused" in reg.updates[-1][1]["message"]
    assert "count" not in planner


def test_no_new_topic_says_why(planner):
    planner["result"] = SimpleNamespace(plans=[], queued_rows=[], skipped=[{"title": "x", "reason": "repeats an existing post"}])
    reg = FakeRegistry()
    assert runner._start_generate_job(reg, "", True, [site()], notifier()) is None
    last = reg.updates[-1][1]
    assert last["status"] == "failed" and "repeats an existing post" in last["message"] and last["finished_at"]


def test_a_planner_crash_fails_the_click(planner, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("LLM down")

    monkeypatch.setattr(topic_planner, "plan_topics", boom)
    reg = FakeRegistry()
    assert runner._start_generate_job(reg, "", True, [site()], notifier()) is None
    assert reg.updates[-1][1]["status"] == "failed" and "LLM down" in reg.updates[-1][1]["message"]


# ---------------------------------------------------------------------------
# Reporting the result back to the panel
# ---------------------------------------------------------------------------
def record(row, status, stage="", message=""):
    return ExecutionRecord(execution_id="exe_1", request_id="req_abc123def456", sheet_row=row, trigger="new",
                           started_at="2026-12-15T10:00:00Z", status=status, error_stage=stage, error_message=message)


def test_a_written_blog_is_done():
    reg = FakeRegistry()
    job = runner.GenerateJob(reg, 7, "CL-0001", row=73)
    job.finish([record(72, "FAILED"), record(73, "COMPLETED")])
    assert reg.updates[-1][1]["status"] == "done" and job.closed


def test_a_failed_write_says_where_and_whether_it_is_retried():
    reg = FakeRegistry()
    runner.GenerateJob(reg, 7, "CL-0001", row=73).finish([record(73, "RETRY_REQUIRED", "content_generation", "timed out")])
    msg = reg.updates[-1][1]["message"]
    assert reg.updates[-1][1]["status"] == "failed" and "content_generation" in msg and "timed out" in msg and "tries again" in msg


def test_a_row_that_did_not_run_fails_the_click():
    reg = FakeRegistry()
    runner.GenerateJob(reg, 7, "CL-0001", row=73).finish([])
    assert reg.updates[-1][1]["status"] == "failed"


def test_a_progress_write_that_fails_never_breaks_the_run():
    reg = FakeRegistry()

    def broken(*a, **k):
        raise RegistryError("Supabase timed out")

    reg.update_generate_request = broken
    runner.GenerateJob(reg, 7, "CL-0001", row=73).update("writing", "x")   # no exception


def test_a_restarted_pipeline_frees_what_it_had_taken_once(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPELINE_WORKER_NAME", "blog-scheduler")
    monkeypatch.setenv("LOCK_FILE_PATH", str(tmp_path / "agent.lock"))
    reg = FakeRegistry(queued=False)
    watch = runner.GenerateWatch(registry_factory=lambda: reg, run=lambda **kw: None)
    watch.poll()
    watch.poll()
    assert reg.released == ["blog-scheduler"], "once per start, with this pipeline's name"


def test_leftovers_wait_while_a_run_holds_the_lock(monkeypatch, tmp_path):
    lock = str(tmp_path / "agent.lock")
    monkeypatch.setenv("LOCK_FILE_PATH", lock)
    reg = FakeRegistry(queued=False)
    watch = runner.GenerateWatch(registry_factory=lambda: reg, run=lambda **kw: None)
    with runner.run_lock(lock):
        watch.poll()
    assert not getattr(reg, "released", [])
    watch.poll()
    assert len(reg.released) == 1


def test_the_request_records_which_pipeline_took_it(planner, monkeypatch):
    monkeypatch.setenv("PIPELINE_WORKER_NAME", "vps-1")
    reg = FakeRegistry()
    runner._start_generate_job(reg, "", True, [site()], notifier())
    assert reg.claimed_by == "vps-1"


def test_a_failed_clean_up_never_blocks_new_clicks(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCK_FILE_PATH", str(tmp_path / "agent.lock"))
    runs = []
    reg = FakeRegistry(queued=True)

    def broken(worker):
        raise RegistryError("function release_generate_requests does not exist")

    reg.release_generate_requests = broken
    runner.GenerateWatch(registry_factory=lambda: reg, run=lambda **kw: runs.append(kw)).poll()
    assert runs == [{"generate": True}]
