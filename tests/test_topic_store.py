"""TK-1531 Part B: topic planner state in Supabase.

MemoryDB stands in for the two tables and enforces what the migration enforces: one
live topic per (client, normalised title) and per (client, normalised focus keyword).
The REST layer (ClientRegistry) is tested against a fake HTTP session at the end.
"""
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_client_registry import Resp, registry
from test_planning_queue import CountingCrawl, D, no_crawl
from test_topic_backlog import A, B, C, _ideas_calls
from test_topic_planner import SITE, FakeLLM, MemorySink, crawl_fn

import client_registry as cr
import topic_planner as tp

CID = "CL-0001"


def key(text):
    return re.sub(r"[\W_]+", " ", (text or "").lower()).strip()


class MemoryDB:
    """site_profiles + topic_plans, with the migration's unique indexes."""

    def __init__(self):
        self.profiles: dict[str, dict] = {}
        self.topics: dict[str, dict] = {}
        self.blogs: dict[str, str] = {}
        self.calls: list[str] = []

    # site_profiles
    def get_site_profile(self, client_id):
        self.calls.append("get_site_profile")
        return dict(self.profiles[client_id]) if client_id in self.profiles else None

    def save_site_profile(self, client_id, fields):
        self.calls.append("save_site_profile")
        self.profiles.setdefault(client_id, {"client_id": client_id}).update(json.loads(json.dumps(fields)))

    # topic_plans
    def _clash(self, row, skip=""):
        for other in self.topics.values():
            if other["plan_id"] == skip or other["client_id"] != row["client_id"] or other["status"] == "dropped":
                continue
            if row["status"] == "dropped":
                continue
            for k in ("title", "focus_keyword"):
                if key(row.get(k)) and key(row.get(k)) == key(other.get(k)):
                    return True
        return False

    def insert_topic_plan(self, row):
        self.calls.append("insert_topic_plan")
        cr._check_topic_row(row)
        row = {"title": "", "focus_keyword": "", "publish_host": "", "plan": {}, "blog_id": "", "sheet_row": None,
               "created_at": datetime.now(UTC).isoformat(), **json.loads(json.dumps(row))}
        if row["plan_id"] in self.topics or self._clash(row):
            return False
        self.topics[row["plan_id"]] = row
        return True

    def update_topic_plan(self, plan_id, fields, *, only_status=""):
        self.calls.append("update_topic_plan")
        cur = self.topics.get(plan_id)
        if cur is None or (only_status and cur["status"] != only_status):
            return False
        new = {**cur, **json.loads(json.dumps(fields))}
        if self._clash(new, skip=plan_id):
            return False
        self.topics[plan_id] = new
        return True

    def drop_topic_plans(self, plan_ids, *, only_status="backlog"):
        for pid in plan_ids:
            if pid in self.topics and self.topics[pid]["status"] == only_status:
                self.topics[pid]["status"] = "dropped"

    def list_topic_plans(self, *, client_id="", publish_host="", statuses=(), since=None, columns="*"):
        self.calls.append("list_topic_plans")
        return [dict(t) for t in self.topics.values()
                if (t["client_id"] == client_id or (publish_host and t["publish_host"] == publish_host))
                and (not statuses or t["status"] in statuses)]

    def get_topic_plan(self, plan_id):
        return dict(self.topics[plan_id]) if plan_id in self.topics else None

    def by_status(self, status):
        return [t for t in self.topics.values() if t["status"] == status]

    # for the runner and the import script
    def upsert_blogs(self, records):
        for r in records:
            self.blogs[r["plan_id"]] = r.get("status") or self.blogs.get(r["plan_id"], "QUEUED")

    def blog_statuses(self, client_id):
        return dict(self.blogs)

    def find_by_host(self, host):
        return SimpleNamespace(client_id=CID) if host in ("acme-crm.example", SITE) else None


def client(**kw):
    base = {"client_id": CID, "name": "Acme", "website_url": SITE, "niche": "", "target_audience": "",
            "tone_of_voice": "", "keywords": (), "content_pillars": ()}
    base.update(kw)
    return SimpleNamespace(**base)


def store(db=None):
    return tp.SupabaseTopicStore(db or MemoryDB(), CID, SITE)


def _plan(st, llm, count, crawl=crawl_fn, sink=None, **kw):
    return tp.plan_topics(SITE, count, ask=llm, sink=sink or MemorySink(), registry=st, crawl=crawl,
                          max_rounds=1, client=kw.pop("client", client()), **kw)


@pytest.fixture(autouse=True)
def _no_local_files(tmp_path, monkeypatch):
    """The planner must not touch logs/topic_plans for a registry client."""
    monkeypatch.setenv("TOPIC_PLAN_DIR", str(tmp_path / "topic_plans"))
    yield
    assert not (tmp_path / "topic_plans").exists()


# ---------------------------------------------------------------------------
# The planner on Supabase
# ---------------------------------------------------------------------------
def test_plans_profile_crawl_and_backlog_go_to_supabase():
    db = MemoryDB()
    sink = MemorySink()
    result = _plan(store(db), FakeLLM([[A, B, C]]), 1, sink=sink)

    [plan] = result.plans
    row = db.topics[plan.plan_id]
    assert row["status"] == "queued" and row["client_id"] == CID and row["title"] == A["title"]
    assert row["blog_id"] == f"{CID}-{plan.plan_id}" and row["publish_host"] == "acme-crm.example"
    assert row["sheet_row"] == 10 and row["plan"]["sheet_row"] == 10
    assert sorted(t["title"] for t in db.by_status("backlog")) == sorted([B["title"], C["title"]])
    prof = db.profiles[CID]
    assert prof["profile"]["business_purpose"] and prof["profile_version"] == tp.PROFILE_VERSION
    assert prof["crawl_cache"]["publish_host"] == "acme-crm.example" and prof["crawl_saved_at"]
    assert [p.plan_id for p in sink.rows] == [plan.plan_id]


def test_the_next_run_reuses_the_saved_profile_and_post_lists():
    db = MemoryDB()
    _plan(store(db), FakeLLM([[A]]), 1)
    llm = FakeLLM([[D]])
    result = _plan(store(db), llm, 1, crawl=no_crawl)
    assert result.source == "cache" and [p.title for p in result.plans] == [D["title"]]
    assert len(llm.prompts) == 1 and _ideas_calls(llm)          # ideas only: no profile call


def test_a_backlog_idea_becomes_the_plan_under_the_same_id(monkeypatch):
    db = MemoryDB()
    _plan(store(db), FakeLLM([[A, B, C]]), 1)
    ids = {t["title"]: t["plan_id"] for t in db.by_status("backlog")}
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")
    monkeypatch.setenv("TOPIC_PLANNER_PROFILE_DAYS", "0")

    llm = FakeLLM([])
    result = _plan(store(db), llm, 2, crawl=no_crawl)
    assert result.source == "backlog" and llm.prompts == []      # no crawl, no LLM call
    assert {p.title: p.plan_id for p in result.plans} == ids     # plan IDs kept
    assert all(db.topics[i]["status"] == "queued" for i in ids.values())
    assert db.by_status("backlog") == []


def test_an_expired_backlog_idea_is_dropped(monkeypatch):
    db = MemoryDB()
    _plan(store(db), FakeLLM([[A, B]]), 1)
    [entry] = db.by_status("backlog")
    entry["plan"]["saved_at"] = "2020-01-01T00:00:00+00:00"
    _plan(store(db), FakeLLM([[D]]), 1)
    assert db.topics[entry["plan_id"]]["status"] == "dropped"


def test_two_runs_at_once_never_queue_the_same_topic():
    """Run 2 picks the same topic as run 1 before run 1 wrote it: the database refuses it."""
    db = MemoryDB()
    _plan(store(db), FakeLLM([[A]]), 1)                          # profile + crawl saved

    racing = db
    real_insert = racing.insert_topic_plan
    raced = []

    def insert_after_the_other_run(row):
        if row["status"] == "queued" and not raced:              # run 1 stores D first
            raced.append(True)
            real_insert({**row, "plan_id": tp.new_plan_id(), "plan": {}})
        return real_insert(row)

    racing.insert_topic_plan = insert_after_the_other_run
    sink = MemorySink()
    result = _plan(store(racing), FakeLLM([[D]]), 1, sink=sink)
    assert result.plans == [] and sink.rows == []                # not queued twice
    assert sum(1 for t in db.topics.values() if t["title"] == D["title"] and t["status"] == "queued") == 1
    assert any(e["title"] == f"Topic not queued: {D['title']}" for e in _events(result))


def test_registry_settings_let_an_old_profile_be_reused(monkeypatch):
    db = MemoryDB()
    _plan(store(db), FakeLLM([[A]]), 1)
    monkeypatch.setenv("TOPIC_PLANNER_PROFILE_DAYS", "0")
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")
    full = client(niche="B2B CRM", target_audience="Sales managers", tone_of_voice="Plain",
                  content_pillars=("Sales process",))

    crawl = CountingCrawl()
    llm = FakeLLM([[D]])
    _plan(store(db), llm, 1, crawl=crawl, client=full)
    assert crawl.calls == [(SITE, False)]                        # posts only, no deep re-read
    assert len(llm.prompts) == 1 and _ideas_calls(llm)          # no profile call

    crawl, llm = CountingCrawl(), FakeLLM([[C]])
    _plan(store(db), llm, 1, crawl=crawl, client=client(niche="B2B CRM"))   # only partly set
    assert crawl.calls == [(SITE, True)] and len(llm.prompts) == 2      # profile rebuilt


def test_known_topics_include_other_clients_on_the_same_publishing_site():
    db = MemoryDB()
    db.insert_topic_plan({"plan_id": "tp_aaaaaaaaaa", "client_id": "CL-0002", "status": "queued",
                          "title": "Other client post", "publish_host": "acme-crm.example",
                          "plan": tp.TopicPlan("tp_aaaaaaaaaa", SITE, "Other client post", "", "", "other kw", []).to_dict()})
    st = store(db)
    assert [p.title for p in st.plans("acme-crm.example")] == []   # its own host: only CL-0001's plans
    assert [p.title for p in st.plans("blog.publisher.example")] == []
    db.topics["tp_aaaaaaaaaa"]["publish_host"] = "blog.publisher.example"
    assert [p.title for p in st.plans("blog.publisher.example")] == ["Other client post"]


def test_find_and_load_plan(monkeypatch):
    db = MemoryDB()
    result = _plan(store(db), FakeLLM([[A, B]]), 1)
    plan = result.plans[0]
    assert store(db).find(plan.plan_id).title == A["title"]
    [backlog] = db.by_status("backlog")
    assert store(db).find(backlog["plan_id"]) is None            # an idea is not a plan yet

    monkeypatch.setattr(cr, "configured", lambda: True)
    monkeypatch.setattr(cr, "ClientRegistry", lambda: db)
    assert tp.load_plan(plan.plan_id).title == A["title"]


def test_topic_store_picks_supabase_only_for_registry_clients(monkeypatch):
    monkeypatch.setattr(cr, "configured", lambda: False)
    assert isinstance(tp.topic_store(client()), tp.TopicRegistry)          # no Supabase settings
    assert isinstance(tp.topic_store(None, MemoryDB(), SITE), tp.TopicRegistry)   # not a client
    assert isinstance(tp.topic_store(client(), MemoryDB()), tp.SupabaseTopicStore)


def test_a_completed_blog_marks_its_topic_used():
    import runner
    from reliability import Status

    db = MemoryDB()
    result = _plan(store(db), FakeLLM([[A]]), 1)
    plan = result.plans[0]
    store_ = SimpleNamespace(load=lambda request_id: None)
    req = SimpleNamespace(row=2, website="")
    runner._record_blog(db, plan, None, req, SimpleNamespace(status=Status.WP_DRAFT_CREATED.value, request_id="req_1"),
                        store_, None)
    assert db.topics[plan.plan_id]["status"] == "queued"
    runner._record_blog(db, plan, None, req, SimpleNamespace(status=Status.COMPLETED.value, request_id="req_1"),
                        store_, None)
    assert db.topics[plan.plan_id]["status"] == "used"


def _events(result):
    from test_topic_backlog import _events as ev
    return ev(result)


# ---------------------------------------------------------------------------
# Import of the local JSON files
# ---------------------------------------------------------------------------
def _local_file(tmp_path):
    reg = tp.TopicRegistry(tmp_path / "old")
    tp.plan_topics(SITE, 2, ask=FakeLLM([[A, B, C]]), sink=MemorySink(), registry=reg, crawl=crawl_fn, max_rounds=1)
    return reg


def test_import_keeps_plan_ids_and_is_safe_to_run_again(tmp_path, capsys):
    import import_topic_plans as imp

    reg = _local_file(tmp_path)
    plans = reg.plans("acme-crm.example")
    db = MemoryDB()
    db.blogs[plans[0].plan_id] = "COMPLETED"
    path = next((tmp_path / "old").glob("*.json"))

    dry = imp.import_file(db, path, apply=False)
    assert dry["plans"] == 2 and dry["used"] == 1 and dry["backlog"] == 1 and dry["profile"] == "to import"
    assert db.topics == {} and db.profiles == {}

    out = imp.import_file(db, path, apply=True)
    assert out["client"] == CID and out["plans"] == 2 and out["used"] == 1 and out["backlog"] == 1
    assert {p.plan_id for p in plans} <= set(db.topics)
    assert db.topics[plans[0].plan_id]["status"] == "used" and db.topics[plans[1].plan_id]["status"] == "queued"
    assert db.profiles[CID]["profile"] and db.profiles[CID]["crawl_cache"]

    again = imp.import_file(db, path, apply=True)
    assert again["plans"] == 0 and again["already"] == 2 and again["backlog_repeats"] == 1
    assert again["profile"].startswith("kept")


def test_import_keeps_a_repeat_as_dropped_and_skips_unknown_hosts(tmp_path):
    import import_topic_plans as imp

    reg = _local_file(tmp_path)
    plans = reg.plans("acme-crm.example")
    db = MemoryDB()
    db.insert_topic_plan({"plan_id": "tp_bbbbbbbbbb", "client_id": CID, "status": "queued", "title": plans[0].title})
    path = next((tmp_path / "old").glob("*.json"))
    out = imp.import_file(db, path, apply=True)
    assert out["dropped"] == 1 and db.topics[plans[0].plan_id]["status"] == "dropped"

    other = tmp_path / "old" / "unknown.example.json"
    other.write_text(json.dumps({"host": "unknown.example", "plans": []}), encoding="utf-8")
    assert imp.import_file(db, other, apply=True)["client"] == ""


# ---------------------------------------------------------------------------
# REST layer
# ---------------------------------------------------------------------------
ROW = {"plan_id": "tp_aaaaaaaaaa", "client_id": CID, "status": "queued", "title": "T"}


def test_insert_reports_a_repeat_but_raises_on_other_conflicts():
    reg = registry({("POST", "/rest/v1/topic_plans"): [Resp(201), Resp(409, {"code": "23505", "message": "dup"}),
                                                       Resp(409, {"code": "23503", "message": "no client"})]})
    assert reg.insert_topic_plan(ROW) is True
    assert reg.insert_topic_plan(ROW) is False
    with pytest.raises(cr.RegistryError, match="no client"):
        reg.insert_topic_plan(ROW)


def test_a_missing_table_names_the_migration():
    reg = registry({("GET", "/rest/v1/site_profiles"): Resp(404, {"code": "PGRST205", "message": "not found"})})
    with pytest.raises(cr.RegistryError, match="20261213000000_topic_planner_state.sql"):
        reg.get_site_profile(CID)


def test_update_with_a_status_guard_and_inputs_are_validated():
    reg = registry({("PATCH", "/rest/v1/topic_plans"): [Resp(200, [ROW]), Resp(200, [])]})
    assert reg.update_topic_plan("tp_aaaaaaaaaa", {"status": "queued", "evil": 1}, only_status="backlog") is True
    call = reg._session.calls[0]
    assert call.params == {"plan_id": "eq.tp_aaaaaaaaaa", "status": "eq.backlog"} and call.json == {"status": "queued"}
    assert reg.update_topic_plan("tp_aaaaaaaaaa", {"status": "used"}, only_status="queued") is False
    for bad in (lambda: reg.list_topic_plans(publish_host="x.com,client_id.eq.CL-0002"),
                lambda: reg.list_topic_plans(client_id=CID, statuses=("live",)),
                lambda: reg.insert_topic_plan({**ROW, "plan_id": "tp_1"}),
                lambda: reg.insert_topic_plan({**ROW, "extra": 1}),
                lambda: reg.update_topic_plan("1;drop", {})):
        with pytest.raises(cr.RegistryError):
            bad()


def test_list_topic_plans_builds_one_or_filter():
    reg = registry({("GET", "/rest/v1/topic_plans"): Resp(200, [])})
    reg.list_topic_plans(client_id=CID, publish_host="blog.example.com", statuses=("queued", "used"))
    params = reg._session.calls[0].params
    assert params["or"] == f"(client_id.eq.{CID},publish_host.eq.blog.example.com)"
    assert params["status"] == "in.(queued,used)"
