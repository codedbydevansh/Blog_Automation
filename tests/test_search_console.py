"""Search Console sync, signals, topic priority and rewrites. No network, no live post is touched."""

import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import content_index as ci
import rewrites
import search_console as gsc
import search_signals as sig
import seo_config
import seo_jobs
import seo_store
import topic_planner as tp
import wp_publisher as wp

HOST, PROP = "client.example", "sc-domain:client.example"
A, B = f"https://{HOST}/a/", f"https://{HOST}/b/"
END = date(2026, 12, 18)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    real = seo_config.section
    extra = {"search_console": {"enabled": True, "properties": {HOST: PROP}, "backfill_days": 3, "refetch_days": 1},
             "rewrites": {"enabled": True}}
    monkeypatch.setattr(seo_config, "section", lambda n: {**real(n), **extra.get(n, {})})


class Resp:
    def __init__(self, status=200, rows=None, text=""):
        self.status_code, self._rows, self.text = status, rows, text

    def json(self):
        return {} if self._rows is None else {"rows": self._rows}


class Google:
    """Answers per (day, dimensions) in pages, and records every request body."""

    def __init__(self, rows=None, answers=()):
        self.rows, self.answers, self.bodies = rows or (lambda day, dims: []), list(answers), []

    def post(self, url, json=None, timeout=None):
        self.url = url
        self.bodies.append(json)
        assert timeout
        if self.answers:
            return self.answers.pop(0)
        rows = self.rows(json["startDate"], json["dimensions"])
        return Resp(rows=rows[json["startRow"]: json["startRow"] + json["rowLimit"]] or None)


def row(*keys, clicks=1, impressions=10, position=5.0):
    return {"keys": list(keys), "clicks": clicks, "impressions": impressions, "ctr": 0.5, "position": position}


def store(day, pages=(), queries=()):
    d = day.isoformat()
    with seo_store.db() as con:
        con.executemany("INSERT INTO gsc_page_daily VALUES (?,?,?,?,?,?)", [(PROP, d, *p) for p in pages])
        con.executemany("INSERT INTO gsc_query_daily VALUES (?,?,?,?,?,?,?)", [(PROP, d, *q) for q in queries])
        con.execute("INSERT OR REPLACE INTO gsc_days VALUES (?,?,?,?,?)", (PROP, d, len(pages), len(queries), "x"))


def fill(days, end=END):
    for n in range(days):
        store(end - timedelta(days=n))


# -- client and sync ---------------------------------------------------------
def test_a_day_is_read_in_pages_with_final_data_only():
    real = seo_config.section
    seo_config.section = lambda n: {**real(n), **({"row_limit": 2} if n == "search_console" else {})}
    try:
        g = Google(lambda day, dims: [row(f"https://{HOST}/{i}") for i in range(5)])
        rows = gsc.query(g, PROP, END, ["page"])
    finally:
        seo_config.section = real
    assert len(rows) == 5 and [b["startRow"] for b in g.bodies] == [0, 2, 4]
    assert g.bodies[0]["dataState"] == "final" and g.bodies[0]["startDate"] == g.bodies[0]["endDate"] == "2026-12-18"
    assert "sc-domain%3Aclient.example/searchAnalytics" in g.url


def test_sync_can_be_run_again_and_only_reads_what_is_needed():
    g = Google(lambda day, dims: [row(A, clicks=2, impressions=10, position=4)] if dims == ["page"] else [row(A, "q")])
    assert gsc.sync(PROP, session=g, until=END) == 3
    assert gsc.sync(PROP, session=g, until=END) == 1, "only the newest day is read again"
    totals = sig.page_totals(PROP, END - timedelta(days=2), END)
    assert totals[A].clicks == 6 and totals[A].impressions == 30, "nothing is counted twice"


def test_fragments_of_one_page_are_added_up():
    g = Google(lambda day, dims: [row(A, impressions=10, position=2), row(A + "#faq", impressions=30, position=6)]
               if dims == ["page"] else [])
    gsc.sync(PROP, session=g, until=END)
    t = sig.page_totals(PROP, END, END)[A]
    assert t.impressions == 40 and t.position == pytest.approx(5.0)


def test_totals_recalculate_ctr_and_weight_position():
    store(END, [(A, 10, 100, 2.0)])
    store(END - timedelta(days=1), [(A, 0, 300, 10.0)])
    t = sig.page_totals(PROP, END - timedelta(days=1), END)[A]
    assert t.ctr == pytest.approx(10 / 400) and t.position == pytest.approx(8.0)


def test_an_auth_error_is_not_retried_and_alerts_once_while_the_rest_goes_on(monkeypatch):
    g = Google(answers=[Resp(403, text="User does not have sufficient permission")] * 4)
    monkeypatch.setattr(gsc, "_session", lambda: g)
    ran = []
    monkeypatch.setattr(seo_jobs, "JOBS", [("Search Console", seo_jobs._search_console),
                                           ("next", lambda s, n: ran.append(s.host) or "")])
    posted = []
    notifier = SimpleNamespace(client_alert=lambda title, msg, **kw: posted.append(msg) or True)
    site = seo_jobs.Site(HOST, f"https://{HOST}")
    seo_jobs.run(notifier, only=[site])
    lines = seo_jobs.run(notifier, only=[site])
    assert len(g.bodies) == 2, "one try per pass"
    assert "failed" in lines[0] and ran == [HOST, HOST]
    assert len(posted) == 1 and "No access to sc-domain:client.example" in posted[0]


def test_a_server_error_is_retried():
    g = Google(lambda *a: [row(A)], answers=[Resp(503), Resp(429)])
    assert len(gsc.query(g, PROP, END, ["page"])) == 1 and len(g.bodies) == 3


@pytest.mark.parametrize("value,ok", [("sc-domain:x.example", True), ("https://x.example/", True), ("x.example", False)])
def test_property_forms(monkeypatch, value, ok):
    monkeypatch.setattr(seo_config, "section", lambda n: {"properties": {"x.example": value}})
    if ok:
        assert gsc.property_for("x.example") == value and gsc.property_for("other.example") == ""
    else:
        with pytest.raises(gsc.SearchConsoleError):
            gsc.property_for("x.example")


# -- signals -----------------------------------------------------------------
CFG = seo_config.DEFAULTS["search_signals"]
T = sig.Totals


@pytest.mark.parametrize("position,impressions,found", [(8, 50, 1), (20, 50, 1), (7.9, 500, 0), (20.1, 500, 0), (12, 49, 0)])
def test_low_hanging_limits(position, impressions, found):
    assert len(sig.low_hanging({(A, "q"): T(0, impressions, position)}, CFG)) == found


def test_low_ctr_is_against_this_sites_own_pages():
    pages = {f"p{i}": T(50, 500, 3) for i in range(3)}
    assert [s.page for s in sig.low_ctr({**pages, A: T(10, 500, 3)}, CFG)] == [A]
    assert sig.low_ctr({**pages, A: T(30, 500, 3)}, CFG) == [], "a little below average is normal"
    assert sig.low_ctr({"p0": T(50, 500, 3), A: T(1, 500, 3)}, CFG) == [], "too few pages to compare with"


def test_decay_needs_volume_and_a_real_drop():
    assert sig.decay({A: T(5, 100, 5)}, {A: T(50, 1000, 5)}, CFG)[0].page == A
    assert sig.decay({A: T(5, 10, 5)}, {A: T(50, 100, 5)}, CFG) == []
    assert sig.decay({A: T(50, 900, 5)}, {A: T(50, 1000, 5)}, CFG) == []
    assert sig.decay({}, {A: T(50, 1000, 5)}, CFG), "a page that vanished has decayed"


def test_two_pages_sharing_a_query():
    q = {(A, "bail"): T(1, 60, 5), (B, "bail"): T(1, 40, 9), ("c", "bail"): T(0, 1, 50), (A, "solo"): T(1, 100, 3)}
    found = sig.shared_queries(q, CFG)
    assert len(found) == 1 and found[0].pages == (A, B) and "60%" not in found[0].query


def test_a_missing_day_is_never_read_as_a_loss():
    store(END, [(A, 5, 50, 5)])
    store(END - timedelta(days=40), [(A, 50, 5000, 5)])
    assert not any(s.kind == "decay" for s in sig.signals(HOST))
    fill(56)
    with seo_store.db() as con:
        con.execute("INSERT OR REPLACE INTO gsc_page_daily VALUES (?,?,?,?,?,?)", (PROP, (END - timedelta(days=40)).isoformat(), A, 50, 5000, 5))
    assert any(s.kind == "decay" for s in sig.signals(HOST))


def test_topic_priority_and_its_reason():
    found = [sig.Signal("low_hanging", A, "bail bond amount", 70, "position 12")]
    neutral = sig.topic_priority(found, "tenant rights", [])
    up = sig.topic_priority(found, "bail hearing", ["bail bond"])
    down = sig.topic_priority(found, "bail bond amount", [])
    assert down[0] < neutral[0] < up[0] and "already has a page" in down[1]
    assert neutral == (50, "no Search Console signal for this topic"), "no data is not a penalty"


def test_the_planner_gets_the_numbers_and_orders_by_priority(monkeypatch, tmp_path):
    from test_topic_planner import FakeLLM, MemorySink, crawl_fn, idea

    monkeypatch.setattr(sig, "signals", lambda host: [sig.Signal("low_hanging", A, "forecast review template", 80, "position 11")])
    llm = FakeLLM([[idea("Onboarding New Sales Hires Well", "sales onboarding"),
                    idea("Quarterly Forecast Reviews That Work", "quarterly forecast review")]])
    res = tp.plan_topics("https://acme-crm.example", 1, ask=llm, sink=MemorySink(), registry=tp.TopicRegistry(tmp_path),
                         crawl=crawl_fn, max_rounds=1)
    assert [p.focus_keyword for p in res.plans] == ["quarterly forecast review"]
    assert any(n.startswith("Search priority") for n in res.plans[0].seo["notes"])
    assert "close to page one" in llm.prompts[-1][1].lower()


# -- rewrites ----------------------------------------------------------------
SITE = wp.WPSite(f"https://{HOST}", "agent", "pw", "CL-1")
LIVE = ('<!-- wp:paragraph -->\n<p>Bail is release before trial.</p>\n<!-- /wp:paragraph -->\n\n'
        '<!-- wp:heading -->\n<h2 class="wp-block-heading" id="x">How to apply</h2>\n<!-- /wp:heading -->\n\n'
        '<!-- wp:image {"sizeSlug":"full"} -->\n<figure class="wp-block-image size-full">'
        f'<img src="https://{HOST}/g.png" alt="Steps"/></figure>\n<!-- /wp:image -->\n'
        '<!-- content-agent:request=req_abcdef123456 -->')


def item(**kw):
    old = (datetime.now(UTC) - timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%S")
    return ci.Item(**{"host": HOST, "ref": "post:7", "kind": "post", "title": "Bail", "url": A, "post_id": 7,
                      "focus_keyword": "bail", "own": True, "status": "publish", "published": old, **kw})


class Blog:
    def __init__(self, monkeypatch, author_is_agent=True):
        self.content, self.writes, self.mine = LIVE, [], author_is_agent
        monkeypatch.setattr(wp, "get_own_post", lambda i: {"id": i, "title": "Bail", "url": A, "content": self.content} if self.mine else None)
        monkeypatch.setattr(wp, "update_post_content", self.update)

    def update(self, post_id, content):
        self.writes.append(content)
        self.content = content


def make(monkeypatch, passed=True, reply=None):
    import json

    pack = SimpleNamespace(to_dict=lambda: {"sources": [], "categories": []})
    reply = reply or {"edits": [{"action": "insert_after", "block": 1, "html": "<p>You file it with a surety bond.</p>"}],
                      "queries": [{"query": "surety bond bail", "used": True, "reason": "Explains the bond."},
                                  {"query": "bail movie", "used": False, "reason": "Another intent."},
                                  {"query": "bail fees 2026", "used": True, "reason": "x"}]}
    monkeypatch.setattr("grounding.prompt_block", lambda p: "PACK")
    monkeypatch.setattr("grounding.pack_urls", lambda p: [])
    report = SimpleNamespace(passed=passed, overall_score=88 if passed else 60, failure_reasons=["weak"])
    why = [sig.Signal("low_hanging", A, q, 60, f"position 12 for {q}") for q in ("surety bond bail", "bail movie", "bail fees 2026")]
    return rewrites.propose(item(), why, SITE, client_id="CL-1", research_fn=lambda *a: pack, ask=lambda **k: json.dumps(reply),
                            gate=lambda pkg, req: SimpleNamespace(package=pkg, report=report))


@pytest.mark.parametrize("change,why", [({"own": False}, "written by a person"), ({"status": "draft"}, "not a published"),
                                        ({"published": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")}, "less than 28"),
                                        ({"published": ""}, "unknown")])
def test_posts_that_are_never_rewritten(change, why):
    assert why in rewrites.not_yet(item(**change))


def test_a_rewrite_waits_for_approval_and_lists_its_queries(monkeypatch):
    blog = Blog(monkeypatch)
    r = make(monkeypatch)
    assert r["state"] == "pending" and blog.writes == [], "nothing goes live by itself"
    used = {q["query"]: q for q in r["queries"]}
    assert used["surety bond bail"]["used"] and not used["bail movie"]["used"]
    assert not used["bail fees 2026"]["used"] and "not on the page" in used["bail fees 2026"]["reason"]
    assert "surety bond" in r["new_content"] and "g.png" in r["new_content"] and "req_abcdef123456" in r["new_content"]
    import discord_approval_bot as bot

    fields = {f.name: f.value for f in bot.build_rewrite_embed(r).fields}
    assert "surety bond bail" in fields["Search queries used"] and "bail movie" in fields["Search queries left out"]
    assert "waiting" in rewrites.not_yet(item()), "one rewrite at a time"


def test_a_rewrite_that_fails_the_gate_is_never_offered(monkeypatch):
    Blog(monkeypatch)
    r = make(monkeypatch, passed=False)
    sent: list = []
    assert r["state"] == "failed" and rewrites.send_pending(HOST, sent.append) == 0 and sent == []
    with pytest.raises(rewrites.RewriteError):
        rewrites.apply(r["id"], "Asha", SITE)
    assert "within the last" in rewrites.not_yet(item()), "a failed try cools down too"


def test_approve_then_roll_back(monkeypatch):
    blog = Blog(monkeypatch)
    r = make(monkeypatch)
    rewrites.apply(r["id"], "Asha (1)", SITE)
    assert blog.content == r["new_content"] and rewrites.get(r["id"])["previous_content"] == LIVE
    with pytest.raises(rewrites.RewriteError, match="already applied"):
        rewrites.apply(r["id"], "Asha (1)", SITE)
    rewrites.rollback(r["id"], SITE)
    assert blog.content == LIVE and rewrites.get(r["id"])["state"] == "rolled_back"


def test_a_post_edited_or_taken_over_since_is_left_alone(monkeypatch):
    blog = Blog(monkeypatch)
    r = make(monkeypatch)
    blog.content = LIVE + "<p>Edited by a person.</p>"
    with pytest.raises(rewrites.RewriteError, match="edited after"):
        rewrites.apply(r["id"], "Asha", SITE)
    assert blog.writes == [] and rewrites.get(r["id"])["state"] == "stale"
    blog.mine = False
    with pytest.raises(rewrites.RewriteError, match="own published posts"):
        make(monkeypatch) if not rewrites.not_yet(item()) else rewrites._live({"post_id": 7})


def test_a_wordpress_error_leaves_it_waiting(monkeypatch):
    Blog(monkeypatch)
    r = make(monkeypatch)

    def down(post_id, content):
        raise wp.WordPressError("HTTP 503", 503)

    monkeypatch.setattr(wp, "update_post_content", down)
    with pytest.raises(wp.WordPressError):
        rewrites.apply(r["id"], "Asha", SITE)
    assert rewrites.get(r["id"])["state"] == "pending"


def test_results_are_measured_after_the_window(monkeypatch):
    Blog(monkeypatch)
    r = make(monkeypatch)
    rewrites.apply(r["id"], "Asha", SITE)
    assert rewrites.record_results() == 0
    rewrites._set(r["id"], applied_at="2026-11-01T10:00:00+00:00")
    for n in range(28):
        store(date(2026, 11, 2) + timedelta(days=n), [(A, 1, 10, 6)])
    assert rewrites.record_results() == 1
    after = rewrites.get(r["id"])["after_metrics"]
    assert after["clicks"] == 28 and after["impressions"] == 280 and after["position"] == 6.0


def test_a_rewrite_that_cannot_be_made_is_not_tried_every_pass(monkeypatch):
    tries = []

    def no_sources(it, why, site, client_id=""):
        tries.append(it.post_id)
        raise RuntimeError("Needs research: too few sources")

    monkeypatch.setattr(rewrites, "propose", no_sources)
    monkeypatch.setattr(ci, "items", lambda host, kind="": [item()])
    monkeypatch.setattr(sig, "signals", lambda host: [sig.Signal("decay", A, "", 60, "fell")])
    site = seo_jobs.Site(HOST, f"https://{HOST}", SITE)
    assert "too few sources" in seo_jobs._rewrites(site, None)
    assert seo_jobs._rewrites(site, None) == "" and tries == [7]
