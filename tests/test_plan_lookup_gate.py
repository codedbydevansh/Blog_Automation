"""A planned row whose topic plan cannot be loaded waits: pause and schedule checks never fail open (issue #25)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_client_registry import _plan, registry, row, Resp  # noqa: E402

import client_registry as cr  # noqa: E402
import runner  # noqa: E402
import sheets_client  # noqa: E402
import topic_planner as tp  # noqa: E402
from sheets_client import COLUMNS, MAIN_COLUMNS  # noqa: E402

PLAN_ID = "tp_bbbbbbbbbb"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(cr.time, "sleep", lambda s: None)


# -- load_plan: "not found" and "lookup failed" are different answers ---------------
class _Supabase:
    def __init__(self, error=None, row_=None):
        self.error, self.row = error, row_

    def get_topic_plan(self, plan_id):
        if self.error:
            raise cr.RegistryError(self.error)
        return self.row


@pytest.fixture
def sources(monkeypatch):
    """Supabase configured, the local registry empty; each test sets Supabase and the sheet."""
    monkeypatch.setattr(cr, "configured", lambda: True)
    monkeypatch.setattr(tp, "TopicRegistry", lambda: SimpleNamespace(find=lambda pid: None))

    def install(supabase, sheet):
        monkeypatch.setattr(cr, "ClientRegistry", lambda: supabase)
        monkeypatch.setattr(sheets_client, "find_topic_plan", sheet)

    return install


def _sheet_down(plan_id):
    raise RuntimeError("sheet quota exceeded")


def test_failed_lookups_raise_only_when_strict(sources):
    sources(_Supabase(error="timeout"), _sheet_down)
    assert tp.load_plan(PLAN_ID) is None                     # old callers: generate from the row alone
    with pytest.raises(tp.PlanLookupError, match="Supabase: timeout.*sheet: sheet quota exceeded"):
        tp.load_plan(PLAN_ID, strict=True)


def test_supabase_down_and_sheet_without_the_plan_still_counts_as_failed(sources):
    sources(_Supabase(error="timeout"), lambda plan_id: None)
    with pytest.raises(tp.PlanLookupError):
        tp.load_plan(PLAN_ID, strict=True)


def test_a_plan_no_source_has_is_not_found(sources):
    sources(_Supabase(row_=None), lambda plan_id: None)
    assert tp.load_plan(PLAN_ID, strict=True) is None


def test_a_failed_source_does_not_matter_when_another_has_the_plan(sources):
    plan = _plan("CL-0002")
    plan.plan_id = PLAN_ID
    sources(_Supabase(error="timeout"), lambda plan_id: plan.to_dict())
    assert tp.load_plan(PLAN_ID, strict=True).client_id == "CL-0002"


def _damaged_sheet(plan_id):
    return ["not", "a", "plan"]     # TopicPlan.from_dict raises TypeError


def test_supabase_down_and_a_damaged_sheet_copy_counts_as_failed(sources):
    sources(_Supabase(error="timeout"), _damaged_sheet)
    assert tp.load_plan(PLAN_ID) is None                     # old callers: generate from the row alone
    with pytest.raises(tp.PlanLookupError, match="Supabase: timeout.*damaged row"):
        tp.load_plan(PLAN_ID, strict=True)


def test_supabase_down_and_a_sheet_dict_from_dict_rejects_counts_as_failed(sources, monkeypatch):
    def reject(data):
        raise ValueError("bad plan field")

    monkeypatch.setattr(tp.TopicPlan, "from_dict", staticmethod(reject))
    sources(_Supabase(error="timeout"), lambda plan_id: {"plan_id": PLAN_ID, "title": "T"})
    assert tp.load_plan(PLAN_ID) is None                     # non-strict callers still get None
    with pytest.raises(tp.PlanLookupError, match="Supabase: timeout.*damaged row: bad plan field"):
        tp.load_plan(PLAN_ID, strict=True)


def test_a_damaged_supabase_plan_with_no_other_copy_counts_as_failed(sources):
    damaged = {"plan_id": PLAN_ID, "status": "planned", "plan": ["not", "a", "plan"]}
    sources(_Supabase(row_=damaged), lambda plan_id: None)
    assert tp.load_plan(PLAN_ID) is None                     # old callers: generate from the row alone
    with pytest.raises(tp.PlanLookupError, match="Supabase: damaged plan row"):
        tp.load_plan(PLAN_ID, strict=True)


def test_a_damaged_supabase_plan_is_recovered_from_the_sheet(sources):
    plan = _plan("CL-0002")
    plan.plan_id = PLAN_ID
    damaged = {"plan_id": PLAN_ID, "status": "planned", "plan": "not a dict"}
    sources(_Supabase(row_=damaged), lambda plan_id: plan.to_dict())
    assert tp.load_plan(PLAN_ID, strict=True).client_id == "CL-0002"


def test_a_backlog_idea_in_supabase_is_not_a_lookup_failure(sources):
    idea = {"plan_id": PLAN_ID, "status": "backlog", "plan": "not a dict"}
    sources(_Supabase(row_=idea), lambda plan_id: None)
    assert tp.load_plan(PLAN_ID, strict=True) is None


def test_a_damaged_sheet_copy_alone_is_not_a_lookup_failure(sources):
    sources(_Supabase(row_=None), _damaged_sheet)            # Supabase answered: no such plan
    assert tp.load_plan(PLAN_ID, strict=True) is None


def test_plan_of_turns_any_lookup_crash_into_plan_lookup_error(monkeypatch):
    def crash(plan_id, registry=None, strict=False):
        raise OSError("disk gone")

    monkeypatch.setattr(tp, "load_plan", crash)
    with pytest.raises(tp.PlanLookupError, match="OSError"):
        runner._plan_of(SimpleNamespace(plan_id=PLAN_ID))
    assert runner.brand_site_for(SimpleNamespace(plan_id=PLAN_ID), []) == ""   # the logo lookup never raises


# -- the gate ----------------------------------------------------------------------
def test_gate_waits_when_a_planned_rows_plan_is_unavailable():
    gate = runner.ClientGate([cr.Client.from_row(row("CL-0001"))])
    req = SimpleNamespace(plan_id=PLAN_ID, website="https://pub.example")
    reason = gate.blocked(req, None, "topic plan tp_bbbbbbbbbb could not be loaded (Supabase: timeout)")
    assert "topic plan is unavailable, waiting" in reason
    typed = SimpleNamespace(plan_id="", website="https://pub.example")
    assert gate.blocked(typed, None, "") == ""                # typed-in rows are not affected


def test_unloadable_plan_is_not_held_for_a_schedule_slot(monkeypatch):
    def unavailable(req):
        raise tp.PlanLookupError("topic plan could not be loaded")

    monkeypatch.setattr(runner, "_plan_of", unavailable)
    gate = runner.ClientGate([cr.Client.from_row(row("CL-0001"))])
    sched = SimpleNamespace(scheduled=lambda cid: pytest.fail("client is unknown; must not be asked"))
    rows = [[h for _, h in MAIN_COLUMNS], _sheet_row(PLAN_ID)]
    assert runner._held_rows(rows, gate, sched) == ([], {PLAN_ID})   # unsure: its calendar slot keeps the topic


# -- the whole batch: a paused client's row is not generated -----------------------
def _sheet_row(plan_id):
    r = [""] * len(MAIN_COLUMNS)
    r[COLUMNS["topic"]], r[COLUMNS["audience"]], r[COLUMNS["tone"]] = "T", "a", "t"
    r[COLUMNS["status"]], r[COLUMNS["keywords"]], r[COLUMNS["website"]] = "NEW", "k", "https://pub.example"
    r[COLUMNS["topic_plan_id"]] = plan_id
    return r


def test_paused_clients_planned_row_is_not_generated_when_load_plan_raises(monkeypatch):
    def failed_lookup(plan_id):
        raise tp.PlanLookupError(f"topic plan {plan_id} could not be loaded (Supabase: timeout)")

    _run_paused_batch(monkeypatch, failed_lookup)


def test_paused_clients_planned_row_is_not_generated_when_supabase_is_down_and_sheet_copy_damaged(
        monkeypatch, sources):
    real_load_plan = tp.load_plan
    _run_paused_batch(monkeypatch, lambda plan_id: real_load_plan(plan_id, strict=True),
                      install=lambda: sources(_Supabase(error="timeout"), _damaged_sheet))


def _run_paused_batch(monkeypatch, paused_lookup, install=lambda: None):
    from pipeline import GspreadSheet

    class Sheet(GspreadSheet):
        def __init__(self, rows):
            self._rows = rows

        def rows(self):
            return self._rows

        def ensure_headers(self, rows):
            pass

        def update(self, row, fields):
            pass

    class Notifier:
        def system_alert(self, title, msg):
            pytest.fail(msg)

        def flush_suppressed(self):
            pass

    active = _plan("CL-0001")
    active.plan_id = "tp_aaaaaaaaaa"

    def load_plan(plan_id, registry=None, strict=False):
        if plan_id == PLAN_ID:   # the paused client's plan cannot be loaded
            return paused_lookup(plan_id)
        return active

    reg = registry({("GET", "/rest/v1/clients"): Resp(200, [row("CL-0001"), row(
                        "CL-0002", website_url="https://paused.example", status="paused")]),
                    ("POST", "/rest/v1/blogs"): Resp(201),
                    ("GET", "/rest/v1/client_schedules"): Resp(200, [])})
    install()    # after the fake registry is built: it may replace cr.ClientRegistry
    monkeypatch.setattr(runner, "_open_registry", lambda notifier: (reg, ""))
    monkeypatch.setattr(runner, "research_sites", lambda **k: [])
    monkeypatch.setattr(tp, "load_plan", load_plan)
    monkeypatch.setenv("TOPIC_PLANNER_ENABLED", "false")
    processed = []

    class Processor:
        def __init__(self, **k):
            pass

        def process(self, req, trigger, index, note=""):
            processed.append(req.plan_id)
            return SimpleNamespace(status="PENDING_APPROVAL", request_id="req_000000000001")

    monkeypatch.setattr(runner, "RequestProcessor", Processor)
    monkeypatch.setattr(runner, "_log_summary", lambda records: None)
    rows = [[h for _, h in MAIN_COLUMNS], _sheet_row("tp_aaaaaaaaaa"), _sheet_row(PLAN_ID)]
    runner.run_batch(services=object(), sheet=Sheet(rows), store=object(), exec_log=object(), notifier=Notifier(),
                     config=object(), use_lock=False, load_env=False)
    assert processed == ["tp_aaaaaaaaaa"]          # the row whose plan did not load waits
