"""SEO audits from the admin panel (TK-1563 to TK-1566): the pipeline's watch, the SEO
worker's HTTP service and the PDF report. No API calls: the CLI and the worker are fakes."""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
import requests

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent / "src"))

import client_registry  # noqa: E402
import seo_audit  # noqa: E402
import seo_audits  # noqa: E402
import seo_report  # noqa: E402
import seo_worker_server  # noqa: E402

REPORT = {
    "schema_version": "1.0", "type": "audit", "url": "https://bakshi.example", "client_id": None,
    "score_label": "SEO Health Score", "overall_score": 64, "summary": "Mostly fine.",
    "category_scores": [{"name": "Technical", "score": 70, "weight": 25}],
    "findings": [
        {"severity": "Critical", "category": "Technical", "title": "Noindex on home", "evidence": "<meta robots=noindex>",
         "affected_url": "https://bakshi.example/", "recommended_fix": "Remove it", "effort": "Low"},
        {"severity": "Low", "category": "Content", "title": "Thin page", "evidence": "120 words", "affected_url": None,
         "recommended_fix": "Expand", "effort": None},
    ],
    "action_plan": [{"priority": 1, "title": "Remove noindex", "why": "Indexing", "severity": "Critical", "effort": "Low",
                     "timeframe": "Week 1"}],
    "limitations": ["No Search Console data"],
    "details": {"business_type": "Accounting", "pages_crawled": 40, "crawl_complete": True},
    "run": {"started_at": "2026-12-18T10:00:00+00:00", "duration_s": 300.0, "cost_usd": 2.5, "num_turns": 30,
            "model": "sonnet", "cli_version": "x", "skill_version": "y", "providers": [], "source": "structured_output"},
}


class FakeRegistry:
    def __init__(self, audits=(), pdfs=()):
        self.audits = list(audits)
        self.pdfs = list(pdfs)
        self.updates: list[tuple[int, dict]] = []
        self.uploads: list[tuple[str, bytes]] = []
        self.released = 0

    def release_seo_audits(self, worker):
        self.released += 1
        return 0

    def claim_seo_audit(self, worker, daily_budget=None):
        self.budgets = getattr(self, "budgets", []) + [daily_budget]
        return self.audits.pop(0) if self.audits else None

    def claim_seo_audit_pdf(self, worker):
        return self.pdfs.pop(0) if self.pdfs else None

    closed: set = set()          # audits closed meanwhile: a write while_running_by does not land
    requeued: list = []

    def update_seo_audit(self, audit_id, fields, *, while_running_by=None):
        if while_running_by is not None and audit_id in self.closed:
            self.late = getattr(self, "late", []) + [(audit_id, fields)]
            return False
        self.updates.append((audit_id, fields))
        return True

    def requeue_seo_audit(self, audit_id, worker):
        self.requeued = [*self.requeued, (audit_id, worker)]
        return True

    def upload_seo_report(self, path, data):
        self.uploads.append((path, data))

    def get_client(self, client_id):
        return client_registry.Client.from_row({"client_id": client_id, "name": "Bakshi & Associates",
                                                "website_url": "https://bakshi.example", "status": "active",
                                                "logo_path": "CL-0001/logo.png"})

    def get_site_profile(self, client_id):
        return {}

    def download_logo(self, path):
        return b"\x89PNG..."


class FakeExecutor:
    def __init__(self, answer=None, error=None, pdf=b"%PDF-1.7 fake"):
        self.answer, self.error, self.pdf_bytes = answer, error, pdf
        self.calls: list[tuple] = []
        self.htmls: list[str] = []

    def audit(self, kind, url, client_id):
        self.calls.append((kind, url, client_id))
        if self.error:
            raise seo_audits.ExecutorError(self.error)
        return self.answer

    def pdf(self, html, footer, header=""):
        self.htmls.append(html)
        self.headers = getattr(self, "headers", []) + [header]
        if isinstance(self.pdf_bytes, Exception):
            raise self.pdf_bytes
        return self.pdf_bytes


def _audit(**kw):
    row = {"audit_id": 7, "client_id": "CL-0001", "type": "full", "target_url": "https://bakshi.example",
           "status": "running", "created_at": "2026-12-18T10:00:00Z"}
    row.update(kw)
    return row


# -- the watch ------------------------------------------------------------------------------

def test_a_full_audit_runs_the_audit_command_and_stores_the_normalised_report():
    reg = FakeRegistry([_audit()])
    ex = FakeExecutor({"ok": True, "report": json.loads(json.dumps(REPORT)), "cost_usd": 2.5, "raw": '{"result":"x"}'})
    watch = seo_audits.SeoAuditWatch("vps-1", ex, registry_factory=lambda: reg)
    watch.poll()
    assert ex.calls == [("audit", "https://bakshi.example", "CL-0001")]     # type full -> /seo audit
    audit_id, f = reg.updates[0]
    assert audit_id == 7 and f["status"] == "completed"
    assert f["health_score"] == 64 and f["score_label"] == "SEO Health Score"
    assert f["findings_count"] == 2 and f["critical_count"] == 1
    assert f["report"]["client_id"] == "CL-0001" and f["category_scores"][0]["name"] == "Technical"
    assert f["cost"] == 2.5 and f["raw_output"] == '{"result":"x"}'
    assert f["pdf_status"] == "queued"           # the PDF is made right after
    assert reg.released == 1


@pytest.mark.parametrize("panel_type,kind", [("page", "page"), ("geo", "geo"), ("schema", "schema"), ("local", "local")])
def test_each_panel_type_runs_its_command(panel_type, kind):
    reg = FakeRegistry([_audit(type=panel_type, target_url="https://bakshi.example/p")])
    ex = FakeExecutor({"ok": True, "report": dict(REPORT), "cost_usd": 1})
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    assert ex.calls[0][0] == kind


def test_a_failed_run_records_the_reason_and_what_it_cost():
    reg = FakeRegistry([_audit()])
    ex = FakeExecutor({"ok": False, "error": "stopped at the $15.00 spending cap before finishing", "cost_usd": 15.01,
                       "raw": "partial"})
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    _, f = reg.updates[0]
    assert f["status"] == "failed" and "spending cap" in f["error"] and f["cost"] == 15.01 and f["raw_output"] == "partial"
    assert "pdf_status" not in f


def test_an_unreachable_worker_fails_the_audit_with_a_clear_message():
    reg = FakeRegistry([_audit()])
    seo_audits.SeoAuditWatch("w", FakeExecutor(error="Could not reach the SEO worker"), registry_factory=lambda: reg).poll()
    _, f = reg.updates[0]
    assert f["status"] == "failed" and "Could not reach" in f["error"] and "cost" not in f


def test_a_late_result_does_not_reopen_a_closed_audit_but_its_cost_is_kept():
    reg = FakeRegistry([_audit()])
    reg.closed = {7}        # cancelled / failed by the database while the worker was still running it
    ex = FakeExecutor({"ok": True, "report": json.loads(json.dumps(REPORT)), "cost_usd": 2.5})
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    assert reg.late[0][1]["status"] == "completed"           # GitHub #42: not written
    assert reg.updates == [(7, {"cost": 2.5})]


class BusyExecutor(FakeExecutor):
    def __init__(self, busy_now=False, **kw):
        super().__init__(**kw)
        self.busy_now = busy_now

    def busy(self):
        return self.busy_now


def test_a_busy_worker_puts_the_audit_back_in_the_queue_instead_of_failing_it():
    reg = FakeRegistry([_audit()])
    ex = FakeExecutor()
    ex.audit = lambda *a: (_ for _ in ()).throw(seo_audits.WorkerBusy("The SEO worker was busy with another audit."))
    seo_audits.SeoAuditWatch("vps-1", ex, registry_factory=lambda: reg).poll()
    assert reg.requeued == [(7, "vps-1")] and reg.updates == []       # GitHub #41


def test_nothing_is_claimed_while_the_worker_says_it_is_busy():
    reg = FakeRegistry([_audit()])
    ex = BusyExecutor(busy_now=True, answer={"ok": True, "report": dict(REPORT)})
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    assert ex.calls == [] and len(reg.audits) == 1
    ex.busy_now = False
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    assert len(ex.calls) == 1


def test_the_worker_client_reads_busy_from_health_and_409_as_busy():
    class Resp:
        def __init__(self, status, body):
            self.status_code, self._body = status, body

        def json(self):
            return self._body

    class Session:
        def get(self, url, **kw):
            assert url.endswith("/health")
            return Resp(200, {"ok": True, "busy": True})

        def post(self, url, **kw):
            return Resp(409, {"ok": False})

    client = seo_audits.WorkerClient("http://seo:8790", "t", session=Session())
    assert client.busy() is True
    with pytest.raises(seo_audits.WorkerBusy):
        client.audit("page", "https://x.example", "CL-0001")


def test_each_claim_carries_the_daily_budget(monkeypatch):
    reg = FakeRegistry()
    monkeypatch.delenv("SEO_AUDIT_DAILY_BUDGET_USD", raising=False)
    seo_audits.SeoAuditWatch("w", FakeExecutor(), registry_factory=lambda: reg).poll()
    monkeypatch.setenv("SEO_AUDIT_DAILY_BUDGET_USD", "12.5")
    seo_audits.SeoAuditWatch("w", FakeExecutor(), registry_factory=lambda: reg).poll()
    monkeypatch.setenv("SEO_AUDIT_DAILY_BUDGET_USD", "0")
    seo_audits.SeoAuditWatch("w", FakeExecutor(), registry_factory=lambda: reg).poll()
    assert reg.budgets == [5.0, 12.5, None]                   # GitHub #40: default $5, 0 = no limit


def test_an_unknown_type_is_failed_without_running_anything():
    reg = FakeRegistry([_audit(type="speed")])
    ex = FakeExecutor({"ok": True})
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    assert ex.calls == [] and reg.updates[0][1]["status"] == "failed"


def test_secrets_in_an_error_are_redacted():
    f = seo_audits.failed_fields("boom key=sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
    assert "ABCDEFGHIJKLMNOP" not in f["error"]


def test_the_watch_survives_a_registry_outage():
    class Down(FakeRegistry):
        def claim_seo_audit(self, worker):
            raise client_registry.RegistryError("unreachable")
    reg = Down()
    watch = seo_audits.SeoAuditWatch("w", FakeExecutor(), registry_factory=lambda: reg)
    watch.poll()
    watch.poll()      # no exception escapes; tried again
    assert reg.released == 1


def test_the_pdf_is_printed_from_the_report_and_uploaded():
    done = _audit(status="completed", report=REPORT, finished_at="2026-12-18T11:00:00Z", health_score=64)
    reg = FakeRegistry(pdfs=[done])
    ex = FakeExecutor()
    seo_audits.SeoAuditWatch("w", ex, registry_factory=lambda: reg).poll()
    path, data = reg.uploads[0]
    assert path.startswith("CL-0001/7-") and path.endswith(".pdf") and data.startswith(b"%PDF-")
    assert client_registry._SEO_REPORT_PATH_RE.match(path)
    _, f = reg.updates[-1]
    assert f["pdf_status"] == "ready" and f["pdf_path"] == path
    html = ex.htmls[0]
    assert "Bakshi &amp; Associates" in html and "Noindex on home" in html and "data:image/png;base64," in html
    # GitHub #45: the running head is Chromium's header template (on every page), not page content.
    assert "Synapse Tech Solutions" in ex.headers[0] and "data:image/png;base64," in ex.headers[0]
    assert "running-head" not in html


def test_a_pdf_that_fails_is_marked_failed_with_the_reason():
    done = _audit(status="completed", report=REPORT)
    reg = FakeRegistry(pdfs=[done])
    seo_audits.SeoAuditWatch("w", FakeExecutor(pdf=seo_audits.ExecutorError("printer down")), registry_factory=lambda: reg).poll()
    _, f = reg.updates[-1]
    assert f["pdf_status"] == "failed" and "printer down" in f["pdf_error"] and not reg.uploads


def test_no_worker_set_means_no_thread(monkeypatch):
    monkeypatch.delenv("SEO_WORKER_URL", raising=False)
    monkeypatch.delenv("SEO_AUDIT_LOCAL", raising=False)
    assert seo_audits.executor_from_env() is None
    assert seo_audits.start_thread("w", 5) is None
    monkeypatch.setenv("SEO_WORKER_URL", "http://seo:8790")
    monkeypatch.setenv("SEO_WORKER_TOKEN", "t")
    assert isinstance(seo_audits.executor_from_env(), seo_audits.WorkerClient)


# -- the client of the worker ---------------------------------------------------------------

class FakeResp:
    def __init__(self, status, body=None, content=b""):
        self.status_code, self._body, self.content = status, body, content

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        return self.resp


def test_the_worker_client_sends_the_token_and_waits_longer_than_the_run():
    s = FakeSession(FakeResp(200, {"ok": True, "report": {}}))
    body = seo_audits.WorkerClient("http://seo:8790/", "tok", s).audit("page", "https://x.example", "CL-0001")
    url, kw = s.calls[0]
    assert body["ok"] and url == "http://seo:8790/audit"
    assert kw["headers"]["Authorization"] == "Bearer tok"
    assert kw["timeout"][1] > seo_audit.timeout_s("page")


@pytest.mark.parametrize("resp,exc,words", [
    (None, requests.ConnectionError("x"), "Could not reach"),
    (FakeResp(401, {"ok": False}), None, "SEO_WORKER_TOKEN"),
    (FakeResp(409, {"ok": False}), None, "busy"),
    (FakeResp(502, None), None, "without JSON"),
])
def test_worker_client_problems_become_readable_errors(resp, exc, words):
    with pytest.raises(seo_audits.ExecutorError, match=words):
        seo_audits.WorkerClient("http://seo:8790", "t", FakeSession(resp, exc)).audit("page", "https://x.example", "CL-1")


def test_the_worker_client_refuses_something_that_is_not_a_pdf():
    with pytest.raises(seo_audits.ExecutorError):
        seo_audits.WorkerClient("http://seo", "t", FakeSession(FakeResp(200, None, b"<html>"))).pdf("<p>", "")


# -- the worker's HTTP service --------------------------------------------------------------

@pytest.fixture()
def worker(monkeypatch):
    monkeypatch.setenv("SEO_WORKER_TOKEN", "secret-token")
    server = ThreadingHTTPServer(("127.0.0.1", 0), seo_worker_server.Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _post(base, path, body, token="secret-token"):
    data = json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_the_worker_refuses_a_missing_or_wrong_token(worker):
    status, body = _post(worker, "/audit", {"kind": "page"}, token="nope")
    assert status == 401 and b"SEO_WORKER_TOKEN" in body


def test_the_worker_health_says_whether_the_key_is_set(worker, monkeypatch):
    monkeypatch.delenv("SEO_AUDIT_PROVIDER", raising=False)   # the real .env may set openrouter
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with urllib.request.urlopen(worker + "/health", timeout=5) as r:
        h = json.loads(r.read())
    assert h == {"ok": True, "api_key": False, "busy": False}


def test_the_worker_runs_an_audit_and_returns_report_cost_and_raw(worker, monkeypatch):
    def fake_run(kind, url, client_id=None, details=None):
        details["raw"] = '{"total_cost_usd": 2.5}'
        details["entry"] = {"cost_usd": 2.5}
        return json.loads(json.dumps(REPORT))
    monkeypatch.setattr(seo_audit, "run", fake_run)
    status, body = _post(worker, "/audit", {"kind": "audit", "url": "https://bakshi.example", "client_id": "CL-0001"})
    out = json.loads(body)
    assert status == 200 and out["ok"] and out["cost_usd"] == 2.5 and out["report"]["overall_score"] == 64
    assert out["raw"] == '{"total_cost_usd": 2.5}'


def test_the_worker_reports_a_failed_audit_with_its_cost(worker, monkeypatch):
    def fake_run(kind, url, client_id=None, details=None):
        details["entry"] = {"cost_usd": 3.01, "duration_s": 60}
        details["raw"] = "x"
        raise seo_audit.SeoAuditError("stopped at the $3.00 spending cap before finishing")
    monkeypatch.setattr(seo_audit, "run", fake_run)
    out = json.loads(_post(worker, "/audit", {"kind": "page", "url": "https://x.example"})[1])
    assert out == {"ok": False, "error": "stopped at the $3.00 spending cap before finishing", "cost_usd": 3.01,
                   "duration_s": 60, "raw": "x"}


def test_the_worker_runs_one_audit_at_a_time(worker, monkeypatch):
    assert seo_worker_server._audit_lock.acquire(blocking=False)
    try:
        status, body = _post(worker, "/audit", {"kind": "page", "url": "https://x.example"})
    finally:
        seo_worker_server._audit_lock.release()
    assert status == 409


def test_the_worker_refuses_a_body_that_is_not_an_object(worker):
    assert _post(worker, "/audit", ["x"])[0] == 400


# -- the PDF report -------------------------------------------------------------------------

def _done(type_="full", details=None, **kw):
    rep = json.loads(json.dumps(REPORT))
    if details is not None:
        rep["details"] = details
    row = {"audit_id": 9, "client_id": "CL-0001", "type": type_, "target_url": "https://bakshi.example",
           "finished_at": "2026-12-18T11:00:00Z", "run_by_email": "a@team.test", "report": rep}
    row.update(kw)
    return row


def test_the_report_escapes_everything_from_the_site_and_the_model():
    a = _done()
    a["report"]["summary"] = "<script>alert(1)</script>"
    a["report"]["findings"][0]["title"] = '<img src=x onerror="alert(1)">'
    html = seo_report.report_html(a, {"name": "<b>Evil</b>"})
    assert "<script>alert" not in html and "<img src=x" not in html and "<b>Evil</b>" not in html
    assert "&lt;script&gt;" in html and "default-src 'none'" in html


def test_the_report_has_every_section_and_findings_most_severe_first():
    html = seo_report.report_html(_done(), {"name": "Bakshi"})
    for part in ("Executive summary", "Scores by category", "Prioritised action plan", "Findings (2)",
                 "About the crawl", "What could not be checked", "SEO Health Score"):
        assert part in html, part
    assert html.index("Noindex on home") < html.index("Thin page")


@pytest.mark.parametrize("type_,details,words", [
    ("schema", {"detected_types": ["WebPage"], "generated_jsonld": [
        {"schema_type": "Organization", "purpose": "Brand", "jsonld": '{"@type": "Organization"}', "to_confirm": ["Phone"]}]},
     ["Generated JSON-LD", "Organization", "&quot;@type&quot;", "Confirm before publishing"]),
    ("geo", {"ai_readiness_score": 55, "citability_score": 40, "llms_txt": "Missing",
             "crawlers": [{"name": "GPTBot", "status": "blocked", "note": None}],
             "platforms": [{"platform": "ChatGPT", "readiness": "Low", "measured": False}]},
     ["AI-readiness", "GPTBot", "blocked", "ChatGPT", "Estimated"]),
    ("local", {"business_type": "CA", "gbp": {"found": True, "url": None, "primary_category": "Accountant", "notes": None},
               "nap": {"name": "Bakshi", "address": "Delhi", "phone": None, "consistent": False, "issues": ["Phone differs"]},
               "reviews": {"count": 12, "rating": 4.6, "source": "Google", "notes": None}},
     ["Google Business Profile", "Accountant", "Phone differs", "4.6"]),
    ("page", {"title": "Home", "meta_description": None, "word_count": 900, "h1_count": 1}, ["The page", "900"]),
])
def test_each_type_has_its_own_section(type_, details, words):
    html = seo_report.report_html(_done(type_, details), {"name": "Bakshi"})
    for w in words:
        assert w in html, w


def test_long_tables_break_cleanly_across_pages():
    css = seo_report.CSS
    assert "thead { display: table-header-group; }" in css and "break-inside: avoid" in css and "overflow-wrap: anywhere" in css


def test_the_report_prints_in_the_brand_font_and_the_cover_is_its_own_page():
    css = seo_report.CSS
    assert css.count('"Urbanist"') >= 1 and '"Inter"' not in css            # GitHub #45
    assert "@page cover { margin: 0; }" in css and ".cover { page: cover;" in css and "@page :first" not in css
    # In the templates the font sits inside style="...": a double quote there would end the attribute.
    for template in (seo_report.footer_html("Bakshi"), seo_report.header_html(_done(), "Bakshi")):
        assert "'Urbanist'" in template and '"Urbanist"' not in template
        for style in __import__("re").findall(r'style="([^"]*)"', template):
            assert "font" not in style or "Urbanist" in style or "max-height" in style or "margin-left" in style


def test_the_cover_is_printed_apart_so_page_numbers_start_after_it():
    import html_to_pdf

    html = seo_report.report_html(_done(), {"name": "Bakshi"})
    assert html_to_pdf.COVER_MARK in html
    only, rest = html_to_pdf._with_style(html, html_to_pdf.ONLY_COVER), html_to_pdf._with_style(html, html_to_pdf.NO_COVER)
    assert only.index(html_to_pdf.ONLY_COVER) < only.index("</head>") and html_to_pdf.NO_COVER in rest
    pypdf = pytest.importorskip("pypdf")
    def pdf(n):
        w = pypdf.PdfWriter()
        for _ in range(n):
            w.add_blank_page(width=595, height=842)
        out = __import__("io").BytesIO()
        w.write(out)
        return out.getvalue()
    joined = pypdf.PdfReader(__import__("io").BytesIO(html_to_pdf._join(pdf(2), pdf(5))))
    assert len(joined.pages) == 6           # the cover's first page, then every numbered page


def test_header_branding_modes(monkeypatch):
    logo = seo_report.logo_data_uri(b"\x89PNG\r\n\x1a\nxx")
    monkeypatch.setenv("SEO_REPORT_BRANDING", "agency")
    assert "Synapse" in seo_report.header_html(_done(), "Bakshi", client_logo=logo) and logo not in seo_report.header_html(_done(), "Bakshi", client_logo=logo)
    monkeypatch.setenv("SEO_REPORT_BRANDING", "client")
    head = seo_report.header_html(_done(), "<b>Bakshi</b>", client_logo=logo)
    assert "Synapse" not in head and logo in head and "<b>Bakshi" not in head


def test_branding_modes(monkeypatch):
    logo = seo_report.logo_data_uri(b"\x89PNG\r\n\x1a\nxx")
    monkeypatch.setenv("SEO_REPORT_BRANDING", "both")
    both = seo_report.report_html(_done(), {"name": "Bakshi"}, client_logo=logo)
    assert "Synapse Tech Solutions" in both and logo in both
    monkeypatch.setenv("SEO_REPORT_BRANDING", "agency")
    agency = seo_report.report_html(_done(), {"name": "Bakshi"}, client_logo=logo)
    assert "Synapse Tech Solutions" in agency and logo not in agency
    monkeypatch.setenv("SEO_REPORT_BRANDING", "client")
    client = seo_report.report_html(_done(), {"name": "Bakshi"}, client_logo=logo)
    assert "Synapse" not in client and logo in client
    assert "Synapse" not in seo_report.footer_html("Bakshi")


def test_file_name_and_storage_path():
    assert seo_report.report_filename("Bakshi & Associates", "full", _done()) == "Bakshi_Associates_FullSite_2026-12-18.pdf"
    assert seo_report.report_filename("POSH", "local", {"created_at": "2026-01-02T00:00:00Z"}) == "POSH_LocalSEO_2026-01-02.pdf"
    path = seo_report.storage_path("CL-0001", 12)
    assert client_registry._SEO_REPORT_PATH_RE.match(path)


def test_only_real_images_become_logos():
    assert seo_report.logo_data_uri(b"\xff\xd8\xff\xe0jpeg").startswith("data:image/jpeg;base64,")
    assert seo_report.logo_data_uri(b"<html>not a logo") == ""
    assert seo_report.logo_data_uri(b"") == ""


def test_the_registry_only_uploads_pdfs_to_report_paths():
    reg = client_registry.ClientRegistry("https://x.supabase.co", "sb_secret_x")
    with pytest.raises(client_registry.RegistryError):
        reg.upload_seo_report("../../etc/passwd", b"%PDF-1")
    with pytest.raises(client_registry.RegistryError):
        reg.upload_seo_report("CL-0001/1-20261218T100000Z.pdf", b"<html>")


def test_panel_types_map_to_the_skill_commands():
    assert seo_audit.TYPE_TO_KIND == {"full": "audit", "page": "page", "geo": "geo", "schema": "schema", "local": "local"}
    assert set(seo_report.TYPE_FILE) == set(seo_audit.TYPE_TO_KIND)
