"""Client registry (Supabase) and how the pipeline uses it. No network: Supabase is faked."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_topic_planner import SITE, FakeLLM, MemorySink, crawl_fn, idea

import client_registry as cr
import topic_planner as tp
from sheets_client import COLUMNS, MAIN_COLUMNS, TOPIC_PLAN_HEADERS, topic_plan_row

URL = "https://proj.supabase.co"


def row(client_id="CL-0001", **kw):
    base = {"client_id": client_id, "name": "Acme", "website_url": SITE, "platform": "wordpress",
            "niche": "", "target_audience": "", "tone_of_voice": "", "keywords": [], "content_pillars": [],
            "logo_url": "", "logo_path": "", "status": "active", "min_queue": None, "max_per_day": None}
    base.update(kw)
    return base


class Resp:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self._body, self._content = status, body, content
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_content(self, n):
        for i in range(0, len(self._content), n):
            yield self._content[i:i + n]


class FakeSession:
    """Answers from a list of (method, path-suffix) -> Resp, recording every request."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append(SimpleNamespace(method=method, url=url, **kw))
        for (m, suffix), answer in self.routes.items():
            if m == method and url.endswith(suffix):
                return answer.pop(0) if isinstance(answer, list) else answer
        raise AssertionError(f"unexpected {method} {url}")


def registry(routes, key="sb_secret_abc", **kw):
    return cr.ClientRegistry(URL, key, session=FakeSession(routes), attempts=kw.pop("attempts", 2), **kw)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(cr.time, "sleep", lambda s: None)


# ---------------------------------------------------------------------------
# Records and IDs
# ---------------------------------------------------------------------------
def test_client_from_row_is_defensive():
    c = cr.Client.from_row(row(status="weird", platform="joomla", logo_url="http://x.com/l.png",
                               logo_path="../../etc/passwd", keywords=["a", 3, " ", "b"]))
    assert c.status == "paused" and not c.active        # unknown status never generates
    assert c.platform == "other"
    assert c.logo_url == "" and c.logo_path == ""        # not https / not a bucket path
    assert c.keywords == ("a", "b")
    with pytest.raises(cr.RegistryError):
        cr.Client.from_row(row(client_id="CL-1 or 1=1"))


def test_blog_ids_never_collide_across_clients():
    plan_id = "tp_0123456789"
    assert cr.blog_id_for("CL-0001", plan_id) == "CL-0001-tp_0123456789"
    assert cr.blog_id_for("CL-0001", plan_id) != cr.blog_id_for("CL-0002", plan_id)
    assert cr.blog_id_for("", plan_id) == plan_id       # no registry: the plan id alone


def test_configured_needs_url_and_key(monkeypatch):
    assert not cr.configured()
    monkeypatch.setenv("SUPABASE_URL", URL)
    assert not cr.configured()
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_x")
    assert cr.configured()


def test_http_supabase_url_is_refused():
    with pytest.raises(cr.RegistryError, match="https"):
        cr.ClientRegistry("http://proj.supabase.co", "k", session=FakeSession({}))
    cr.ClientRegistry("http://localhost:54321", "k", session=FakeSession({}))   # local dev stack is fine


# ---------------------------------------------------------------------------
# HTTP behaviour
# ---------------------------------------------------------------------------
def test_secret_key_goes_in_apikey_only_and_jwt_also_in_authorization():
    reg = registry({("GET", "/rest/v1/clients"): Resp(200, [row()])})
    assert [c.client_id for c in reg.list_clients()] == ["CL-0001"]
    h = reg._session.calls[0].headers
    assert h["apikey"] == "sb_secret_abc" and "Authorization" not in h
    reg2 = registry({("GET", "/rest/v1/clients"): Resp(200, [])}, key="eyJhbGciOi.legacy.jwt")
    reg2.list_clients()
    assert reg2._session.calls[0].headers["Authorization"] == "Bearer eyJhbGciOi.legacy.jwt"
    assert reg._session.calls[0].allow_redirects is False


def test_server_errors_are_retried_and_auth_errors_are_not():
    reg = registry({("GET", "/rest/v1/clients"): [Resp(503, {"message": "busy"}), Resp(200, [row()])]})
    assert len(reg.list_clients()) == 1 and len(reg._session.calls) == 2
    reg = registry({("GET", "/rest/v1/clients"): [Resp(401, {"message": "Invalid API key"})] * 3})
    with pytest.raises(cr.RegistryError, match="service key"):
        reg.list_clients()
    assert len(reg._session.calls) == 1
    reg = registry({("GET", "/rest/v1/clients"): [Resp(500, {})] * 3})
    with pytest.raises(cr.RegistryError, match="unreachable"):
        reg.list_clients()


def test_key_never_appears_in_errors():
    reg = registry({("GET", "/rest/v1/clients"): [Resp(500, {"message": "x"})] * 3})
    with pytest.raises(cr.RegistryError) as err:
        reg.list_clients()
    assert "sb_secret_abc" not in str(err.value)


def test_upsert_blogs_builds_ids_and_validates():
    reg = registry({("POST", "/rest/v1/blogs"): Resp(201)})
    n = reg.upsert_blogs([{"client_id": "CL-0002", "plan_id": "tp_aaaaaaaaaa", "title": "T", "status": "QUEUED",
                           "legacy_sheet_row": 32}])
    call = reg._session.calls[0]
    assert n == 1 and call.params == {"on_conflict": "blog_id"}
    # No status: a new blog starts as created and only move_blog_status changes it (TK-1525).
    assert call.json == [{"blog_id": "CL-0002-tp_aaaaaaaaaa", "client_id": "CL-0002", "plan_id": "tp_aaaaaaaaaa",
                          "title": "T", "legacy_sheet_row": 32}]
    assert "merge-duplicates" in call.headers["Prefer"]
    with pytest.raises(cr.RegistryError):
        reg.upsert_blogs([{"client_id": "CL-0002", "plan_id": "nope"}])
    with pytest.raises(cr.RegistryError):
        reg.record_planning("CL-0001,status.eq.paused", "x")   # nothing can ride along in the filter


def test_download_logo_checks_path_and_size():
    reg = registry({("GET", "/client-logos/CL-0001/logo.png"): Resp(200, content=b"\x89PNG" + b"0" * 10)})
    assert reg.download_logo("CL-0001/logo.png").startswith(b"\x89PNG")
    with pytest.raises(cr.RegistryError):
        reg.download_logo("../secrets/x.png")
    big = registry({("GET", "/client-logos/CL-0001/big.png"): Resp(200, content=b"0" * (cr._MAX_LOGO_BYTES + 1))})
    with pytest.raises(cr.RegistryError, match="5 MB"):
        big.download_logo("CL-0001/big.png")


# ---------------------------------------------------------------------------
# Which sites are researched
# ---------------------------------------------------------------------------
def _reg_with(*rows):
    return registry({("GET", "/rest/v1/clients"): Resp(200, list(rows))})


def test_registry_replaces_sites_tab_and_skips_paused(monkeypatch):
    import runner

    monkeypatch.setattr(runner, "_cli_sites", [])
    monkeypatch.setattr(runner, "_cli_clients", [])
    monkeypatch.setenv("TOPIC_PLANNER_MIN_QUEUE", "3")
    reg = _reg_with(row("CL-0001", min_queue=5), row("CL-0002", website_url="https://paused.example", status="paused"),
                    row("CL-0003", website_url="https://third.example"))
    sheet = lambda: pytest.fail("the Sites tab must not be read when the registry is in use")
    sites = runner.research_sites(sheet, registry=reg)
    assert [(s.client.client_id, s.min_queue) for s in sites] == [("CL-0001", 5), ("CL-0003", 3)]


def test_cli_client_and_site_selection(monkeypatch):
    import runner

    reg = _reg_with(row("CL-0001"), row("CL-0002", website_url="https://paused.example", status="paused"))
    monkeypatch.setattr(runner, "_cli_clients", ["CL-0002"])
    monkeypatch.setattr(runner, "_cli_sites", ["https://paused.example", "https://adhoc.example"])
    sites = runner.research_sites(registry=reg)
    # The paused client is skipped however it is named; an unknown site is researched without settings.
    assert [(s.url, s.client) for s in sites] == [("https://adhoc.example", None)]
    monkeypatch.setattr(runner, "_cli_clients", ["CL-0099"])
    monkeypatch.setattr(runner, "_cli_sites", [])
    with pytest.raises(cr.RegistryError, match="CL-0099"):
        runner.research_sites(registry=reg)


# ---------------------------------------------------------------------------
# Paused clients are not generated
# ---------------------------------------------------------------------------
def _plan(client_id="", website="https://test-publish.example", research_site=SITE):
    return tp.TopicPlan(plan_id="tp_0123456789", website=website, title="T", audience="", tone="",
                        focus_keyword="k", secondary_keywords=[], research_site=research_site, client_id=client_id)


def test_gate_holds_rows_of_paused_clients():
    import runner

    active, paused = cr.Client.from_row(row("CL-0001")), cr.Client.from_row(
        row("CL-0002", website_url="https://paused.example", status="paused"))
    gate = runner.ClientGate([active, paused])
    req = SimpleNamespace(plan_id="tp_0123456789", website="https://test-publish.example")
    assert gate.blocked(req, _plan("CL-0001")) == ""
    assert "paused" in gate.blocked(req, _plan("CL-0002"))
    # A plan made before the registry existed is matched by its research site.
    assert "paused" in gate.blocked(req, _plan("", research_site="https://www.paused.example"))
    assert gate.blocked(req, _plan("", research_site=SITE)) == ""
    assert "no longer" in gate.blocked(req, _plan("CL-0042"))
    typed = SimpleNamespace(plan_id="", website="https://paused.example")
    assert "paused" in gate.blocked(typed, None)


def test_gate_waits_on_planned_rows_when_registry_is_down():
    import runner

    gate = runner.ClientGate.build(None, "client registry unreachable: timeout")
    assert "unavailable" in gate.blocked(SimpleNamespace(plan_id="tp_0123456789", website=""), None)
    assert gate.blocked(SimpleNamespace(plan_id="", website="https://typed.example"), None) == ""
    assert runner.ClientGate.build(None, "") is None   # registry not configured: no gate at all


# ---------------------------------------------------------------------------
# Registry settings drive topic planning
# ---------------------------------------------------------------------------
def test_apply_client_settings_overrides_only_filled_fields():
    profile = tp.SiteProfile(site_name="Acme", business_purpose="p", target_audience="detected audience",
                             brand_tone="detected tone", niche="detected niche", content_pillars=["Detected"])
    client = cr.Client.from_row(row(niche="Payroll software", tone_of_voice="Warm, expert", content_pillars=["Payroll", "Compliance"],
                                    keywords=["payroll india"]))
    out, sources = tp.apply_client_settings(profile, client)
    assert out.niche == "Payroll software" and out.brand_tone == "Warm, expert"
    assert out.content_pillars == ["Payroll", "Compliance"]
    assert out.target_audience == "detected audience"          # blank in the registry: research wins
    assert sources["target audience"] == "detected" and sources["niche"] == "registry"
    assert profile.niche == "detected niche"                    # the saved profile is untouched


def test_planning_run_uses_client_settings_and_stamps_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    client = cr.Client.from_row(row("CL-0007", tone_of_voice="Cheerful and blunt", target_audience="Solo founders",
                                    keywords=["crm for freelancers"]))
    llm = FakeLLM([[idea("Sales Email Templates for B2B Follow Ups", "sales email templates")]])
    sink = MemorySink()
    result = tp.plan_topics(SITE, 1, ask=llm, sink=sink, registry=tp.TopicRegistry(tmp_path), crawl=crawl_fn,
                            max_rounds=1, client=client)
    plan = result.plans[0]
    assert plan.client_id == "CL-0007" and plan.blog_id == f"CL-0007-{plan.plan_id}"
    assert plan.site["brand_tone"] == "Cheerful and blunt"
    ideas_prompt = next(u for s, u in llm.prompts if "auditing a company's website" not in s)
    assert "Cheerful and blunt" in ideas_prompt and "Solo founders" in ideas_prompt
    assert "crm for freelancers" in ideas_prompt
    # The local registry keeps the IDs, so the plan can be found again by generation.
    again = tp.TopicRegistry(tmp_path).find(plan.plan_id)
    assert again.client_id == "CL-0007" and again.blog_id == plan.blog_id


def test_sheet_rows_link_by_blog_id_not_row_number(monkeypatch):
    plan = _plan("CL-0001").to_dict() | {"blog_id": "CL-0001-tp_0123456789", "sheet_row": 32}
    values = dict(zip(TOPIC_PLAN_HEADERS, topic_plan_row(plan)))
    assert values["blog_id"] == "CL-0001-tp_0123456789" and values["client_id"] == "CL-0001"
    assert values["sheet_row"] == ""                           # row numbers clashed between sites
    assert MAIN_COLUMNS[COLUMNS["blog_id"]] == ("blog_id", "Blog ID")
    queued = {}
    monkeypatch.setattr("sheets_client.append_main_rows", lambda rows: queued.setdefault("rows", rows) and [40])
    p = _plan("CL-0001")
    p.blog_id = "CL-0001-tp_0123456789"
    tp.SheetsTopicSink().queue_rows([p])
    assert queued["rows"][0]["blog_id"] == "CL-0001-tp_0123456789"
    assert queued["rows"][0]["topic_plan_id"] == "tp_0123456789"


# ---------------------------------------------------------------------------
# The client's logo from the registry
# ---------------------------------------------------------------------------
def test_registry_logo_wins_and_falls_back(monkeypatch, tmp_path):
    import io

    from PIL import Image

    import branding

    monkeypatch.setenv("BRAND_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(branding, "_cache_dir", lambda: tmp_path)
    monkeypatch.delenv("LOGO_PATH", raising=False)
    monkeypatch.setenv("LOGO_WATERMARK", "true")
    branding.clear_cache()
    buf = io.BytesIO()
    Image.new("RGBA", (40, 20), (200, 0, 0, 255)).save(buf, "PNG")
    png = buf.getvalue()
    monkeypatch.setattr(branding, "_cached_wordpress_logo", lambda: pytest.fail("registry logo must win"))
    with branding.for_site(SITE, logo=("CL-0001:CL-0001/logo.png", lambda: png)):
        logo = branding.load_logo()
    assert logo is not None and logo.size[0] > 0

    branding.clear_cache()
    fallback = []
    monkeypatch.setattr(branding, "_cached_wordpress_logo", lambda: fallback.append(1) or png)
    with branding.for_site(SITE, logo=("CL-0002:https://x.example/l.svg", lambda: b"<svg/>")):
        assert branding.load_logo() is not None
    assert fallback == [1]                                     # not a raster image: the usual lookup ran
    branding.clear_cache()


# ---------------------------------------------------------------------------
# The whole batch loop
# ---------------------------------------------------------------------------
def test_batch_generates_active_clients_only_and_records_status(monkeypatch):
    import runner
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

    class N:
        def system_alert(self, title, msg):
            pytest.fail(msg)

        def flush_suppressed(self):
            pass

    def sheet_row(plan_id):
        r = [""] * len(MAIN_COLUMNS)
        r[COLUMNS["topic"]], r[COLUMNS["audience"]], r[COLUMNS["tone"]] = "T", "a", "t"
        r[COLUMNS["status"]], r[COLUMNS["keywords"]], r[COLUMNS["website"]] = "NEW", "k", "https://pub.example"
        r[COLUMNS["topic_plan_id"]] = plan_id
        return r

    plans = {"tp_aaaaaaaaaa": _plan("CL-0001"), "tp_bbbbbbbbbb": _plan("CL-0002")}
    plans["tp_aaaaaaaaaa"].plan_id, plans["tp_bbbbbbbbbb"].plan_id = "tp_aaaaaaaaaa", "tp_bbbbbbbbbb"
    reg = registry({("GET", "/rest/v1/clients"): Resp(200, [row("CL-0001"), row(
                        "CL-0002", website_url="https://paused.example", status="paused")]),
                    ("POST", "/rest/v1/blogs"): Resp(201),
                    ("POST", "/rest/v1/rpc/move_blog_status"): Resp(200, {"steps": ["in_review"]}),
                    ("GET", "/rest/v1/client_schedules"): Resp(200, []),   # nobody is scheduled
                    # the client's featured image style, learned from its blog
                    ("GET", "/rest/v1/site_profiles"): Resp(200, [{"client_id": "CL-0001", "image_style": {
                        "style": "Editorial photo, navy and gold palette.", "text_on_image": True}}])})
    monkeypatch.setattr(runner, "_open_registry", lambda notifier: (reg, ""))
    monkeypatch.setattr(runner, "_research_new_clients", lambda registry: None)
    monkeypatch.setenv("FEATURED_IMAGE_ENABLED", "true")
    monkeypatch.setattr(runner, "research_sites", lambda **k: [])
    monkeypatch.setattr(runner, "_plan_of", lambda req: plans.get(req.plan_id))
    monkeypatch.setenv("TOPIC_PLANNER_ENABLED", "false")
    processed, styles = [], []

    class Processor:
        def __init__(self, **k):
            pass

        def process(self, req, trigger, index, note=""):
            import image_style

            processed.append(req.plan_id)
            styles.append(image_style.current())
            return SimpleNamespace(status="COMPLETED", request_id="req_000000000001")

    monkeypatch.setattr(runner, "RequestProcessor", Processor)
    monkeypatch.setattr(runner, "_log_summary", lambda records: None)
    rows = [[h for _, h in MAIN_COLUMNS], sheet_row("tp_aaaaaaaaaa"), sheet_row("tp_bbbbbbbbbb")]
    runner.run_batch(services=object(), sheet=Sheet(rows), store=object(), exec_log=object(), notifier=N(),
                     config=object(), use_lock=False, load_env=False)
    assert processed == ["tp_aaaaaaaaaa"]                     # the paused client's row waits
    # its featured image is drawn in the style learned from its blog, with the title on it
    assert styles[0].style == "Editorial photo, navy and gold palette." and styles[0].text_on_image
    posts = [c for c in reg._session.calls if c.method == "POST" and c.url.endswith("/rest/v1/blogs")]
    assert [p.json[0]["blog_id"] for p in posts] == ["CL-0001-tp_aaaaaaaaaa"]
    assert posts[0].json[0]["request_id"] == "req_000000000001"
    assert "status" not in posts[0].json[0]                   # TK-1525: only move_blog_status sets it
    moves = [(c.json["p_blog_id"], c.json["p_status"]) for c in reg._session.calls if c.url.endswith("/rpc/move_blog_status")]
    assert moves == [("CL-0001-tp_aaaaaaaaaa", "generating"), ("CL-0001-tp_aaaaaaaaaa", "in_review")]


# ---------------------------------------------------------------------------
# Content calendar slots (TK-1528)
# ---------------------------------------------------------------------------
def test_calendar_slot_calls_change_only_a_slot_that_is_still_planned():
    reg = registry({("POST", "/rest/v1/schedule_slots"): [Resp(201, [{"slot_id": 7}]), Resp(201, [])],
                    ("PATCH", "/rest/v1/schedule_slots"): [Resp(200, [{"slot_id": 7}]), Resp(409, {"code": "23505"}),
                                                           Resp(200, []), Resp(200, [{"slot_id": 7}]),
                                                           Resp(200, [{"slot_id": 7}])]})
    assert reg.record_slot("CL-0001", "2026-12-15T04:30:00Z", "planned") == {"slot_id": 7}
    assert reg.record_slot("CL-0001", "2026-12-15T04:30:00Z", "planned") is None      # another run wrote it
    assert reg.set_slot_plan(7, "tp_0123456789") is True
    assert reg.set_slot_plan(7, "tp_aaaaaaaaaa") is False                              # topic in another slot
    assert reg.claim_planned_slot(7, "tp_0123456789", worker="w") is False             # team changed it / taken
    assert reg.set_slot_plan(7, None, current="tp_0123456789") is True
    assert reg.miss_slot(7, "late") is True
    calls = [c for c in reg._session.calls if c.method == "PATCH"]
    assert calls[0].params == {"slot_id": "eq.7", "status": "eq.planned", "plan_id": "is.null"}
    assert calls[2].params == {"slot_id": "eq.7", "status": "eq.planned", "plan_id": "eq.tp_0123456789"}
    assert calls[2].json["status"] == "claimed"
    assert calls[3].json == {"plan_id": None, "blog_id": ""} and calls[3].params["plan_id"] == "eq.tp_0123456789"
    assert calls[4].json["status"] == "missed" and calls[4].json["plan_id"] is None
    with pytest.raises(cr.RegistryError):
        reg.record_slot("CL-0001", "2026-12-15T04:30:00Z", "claimed")
    with pytest.raises(cr.RegistryError):
        reg.set_slot_plan(7, "tp_bad")


# ---------------------------------------------------------------------------
# SEO audits (GitHub #41, #42)
# ---------------------------------------------------------------------------
def test_an_audit_result_lands_only_on_the_running_audit_this_worker_claimed():
    reg = registry({("PATCH", "/rest/v1/seo_audits"): [Resp(200, [{"audit_id": 7}]), Resp(200, [])]})
    assert reg.update_seo_audit(7, {"status": "completed"}, while_running_by="vps-1") is True
    assert reg.update_seo_audit(7, {"status": "completed"}, while_running_by="vps-1") is False   # closed meanwhile
    call = reg._session.calls[0]
    assert call.params == {"audit_id": "eq.7", "status": "eq.running", "worker": "eq.vps-1", "select": "audit_id"}
    assert call.headers["Prefer"] == "return=representation"


def test_pdf_fields_are_written_whatever_the_audit_status():
    reg = registry({("PATCH", "/rest/v1/seo_audits"): Resp(204)})
    assert reg.update_seo_audit(7, {"pdf_status": "ready"}) is True
    assert reg._session.calls[0].params == {"audit_id": "eq.7"}


def test_a_busy_worker_puts_the_audit_back_with_requeue():
    reg = registry({("POST", "/rest/v1/rpc/requeue_seo_audit"): Resp(200, True)})
    assert reg.requeue_seo_audit(7, "vps-1") is True
    assert reg._session.calls[0].json == {"p_audit_id": 7, "p_worker": "vps-1"}


def test_the_daily_budget_goes_with_the_claim():
    reg = registry({("POST", "/rest/v1/rpc/claim_seo_audit"): [Resp(200, []), Resp(200, [])]})
    assert reg.claim_seo_audit("vps-1", 7.5) is None
    reg.claim_seo_audit("vps-1")
    assert reg._session.calls[0].json == {"p_worker": "vps-1", "p_daily_budget": 7.5}
    assert reg._session.calls[1].json == {"p_worker": "vps-1"}
