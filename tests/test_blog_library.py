"""TK-1524: social captions off by default, the blog library in Supabase, and its sheet mirror."""
from __future__ import annotations

import sys
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import blog_library as bl  # noqa: E402
import client_registry as cr  # noqa: E402
import content_generator as cg  # noqa: E402
from content_evaluator import ContentRequest, evaluate_content  # noqa: E402
from content_generator import ContentPackage  # noqa: E402
from test_client_registry import Resp, registry, row  # noqa: E402

ARTICLE = (
    "<h2>Why logs matter</h2><p>Read <a href=\"https://client.example/guide/\">our guide</a> and "
    "<a href=\"https://pub.example/post/\">this post</a>, plus <a href=\"https://other.example/x\">a source</a>.</p>"
    "<script>alert(1)</script><ul><li>One</li><li>Two</li></ul>"
)


def _pkg(**kw) -> ContentPackage:
    base = dict(blog_title="=Logs that help", seo_title="Logs that help | Acme", meta_description="How logs help.",
                estimated_ai_cost="", blog_html=ARTICLE, linkedin_post="", x_post="", instagram_caption="",
                slug="logs-that-help", lsi_keywords=["log retention", "Error Logs"], focus_keyword="error logs")
    base.update(kw)
    return ContentPackage(**base)


def _state(**kw) -> dict:
    state = {
        "request_id": "req_abcdef123456",
        "inputs": {"keywords": ["error logs", "log alerts"]},
        "content": {"generated_at": "2026-12-13T10:00:00+00:00", "package": _pkg().model_dump(mode="json"),
                    "report": {"stats": {"word_count": 812}}},
        "media": {"media_id": 7, "source_url": "https://pub.example/wp-content/uploads/featured.webp"},
        "wp": {"post_id": 225, "preview_url": "https://pub.example/?p=225&preview=true"},
    }
    state.update(kw)
    return state


# ---------------------------------------------------------------------------
# Social captions switched off
# ---------------------------------------------------------------------------
def test_social_posts_are_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("GENERATE_SOCIAL_POSTS", raising=False)
    assert cg.social_posts_enabled() is False
    monkeypatch.setenv("GENERATE_SOCIAL_POSTS", "true")
    assert cg.social_posts_enabled() is True


def test_quality_gate_scores_the_blog_alone_without_captions():
    request = ContentRequest(topic="Logs", audience="ops", tone="plain", keywords="error logs")
    report = evaluate_content(_pkg(), request, judge=None)
    assert report.social_platforms == {} and report.social.score is None
    assert report.overall_score == report.blog.score
    assert "social" not in report.revision_targets()
    assert not any("Social" in r or "LinkedIn" in r for r in report.failure_reasons)


def test_quality_gate_still_scores_captions_when_present():
    request = ContentRequest(topic="Logs", audience="ops", tone="plain", keywords="error logs")
    report = evaluate_content(_pkg(linkedin_post="🚀 Logs\n\nRead more 👇 #ops", x_post="Logs? 🧵",
                                   instagram_caption="✍️ Logs 👇 #ops"), request, judge=None)
    assert set(report.social_platforms) == {"linkedin", "x", "instagram"}


def test_pipeline_writes_no_caption_cells_and_keeps_the_final_html(tmp_path):
    from reliability_harness import Env, FakeLLM, make_row

    class NoCaptions(FakeLLM):
        def generate(self, req):
            gen = super().generate(req)
            gen.package = gen.package.model_copy(update={"linkedin_post": "", "x_post": "", "instagram_caption": ""})
            return gen

    env = Env(tmp_path, [make_row()])
    env.llm = NoCaptions()
    [r] = env.run()
    assert r.status == "COMPLETED"
    assert env.sheet.get(2, "linkedin") == env.sheet.get(2, "x") == env.sheet.get(2, "instagram") == ""
    state = env.store.load(r.request_id)
    assert "<h2" in state["article_html"] and "[[visual:" not in state["article_html"]
    assert state["content"]["generated_at"]


# ---------------------------------------------------------------------------
# Request state -> blogs record
# ---------------------------------------------------------------------------
def test_blog_record_carries_every_library_field():
    rec = bl.blog_record(_state(), client_id="CL-0001", plan_id="tp_0123456789", request_id="req_abcdef123456",
                         status="COMPLETED", publish_host="pub.example", client_host="client.example")
    assert rec["plan_id"] == "tp_0123456789" and rec["status"] == "COMPLETED"
    assert rec["title"] == "=Logs that help" and rec["slug"] == "logs-that-help"
    assert rec["seo_title"] == "Logs that help | Acme" and rec["meta_description"] == "How logs help."
    assert rec["focus_keyword"] == "error logs"
    assert rec["secondary_keywords"] == ["log alerts", "log retention"]       # never the focus; no repeats
    assert "<script" not in rec["content_html"] and "<h2>" in rec["content_html"]   # sanitised like WordPress
    # TK-1526: a client's internal links are links to its own site, and they stay followed.
    assert [link["url"] for link in rec["internal_links"]] == ["https://client.example/guide/"]
    assert '<a href="https://client.example/guide/">' in rec["content_html"]
    assert 'href="https://pub.example/post/" rel="noopener noreferrer nofollow"' in rec["content_html"]
    assert rec["internal_links"][0]["text"] == "our guide"
    assert rec["word_count"] == 812 and rec["wp_post_id"] == 225
    assert rec["featured_image_url"].endswith("featured.webp")
    assert rec["draft_url"].startswith("https://pub.example/?p=225")
    assert rec["generated_at"] == "2026-12-13T10:00:00+00:00"


def test_blog_record_prefers_the_html_with_graphics_in_place(monkeypatch):
    # Graphics are uploaded to the WordPress Media Library; like a draft, only those images are kept.
    monkeypatch.setenv("WP_SITE_URL", "https://pub.example")
    state = _state(article_html="<p>With <figure><img src=\"https://pub.example/chart.png\" alt=\"c\"></figure>"
                                "<img src=\"https://tracker.example/pixel.gif\"></p>")
    rec = bl.blog_record(state, client_id="CL-0001", plan_id="", request_id="req_abcdef123456", status="COMPLETED",
                         publish_host="pub.example")
    assert "https://pub.example/chart.png" in rec["content_html"] and "tracker.example" not in rec["content_html"]
    assert "plan_id" not in rec


def test_blog_record_keeps_graphics_from_storage_and_the_clients_site(monkeypatch, caplog):
    # Regression (2026-12-16): graphics kept in our blog-images bucket (no draft yet, TK-1572) and
    # graphics of a review draft on the client's own site (TK-1527) lost their src and showed broken.
    monkeypatch.setenv("WP_SITE_URL", "https://pub.example")
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    stored = "https://proj.supabase.co/storage/v1/object/public/blog-images/req_abcdef123456/chart.png"
    on_client = "https://client.example/wp-content/uploads/flow.png"
    state = _state(article_html=f'<figure><img src="{stored}" alt="a"></figure><figure><img src="{on_client}" alt="b"></figure>')
    with caplog.at_level("ERROR", logger="blog-library"):
        rec = bl.blog_record(state, client_id="CL-0001", plan_id="", request_id="req_abcdef123456", status="COMPLETED",
                             publish_host="pub.example", client_host="client.example")
    assert f'src="{stored}"' in rec["content_html"] and f'src="{on_client}"' in rec["content_html"]
    assert not caplog.records


def test_an_image_that_loses_its_address_is_reported(monkeypatch, caplog):
    monkeypatch.setenv("WP_SITE_URL", "https://pub.example")
    state = _state(article_html='<figure><img src="https://elsewhere.example/x.png" alt="x"></figure>')
    with caplog.at_level("ERROR", logger="blog-library"):
        bl.blog_record(state, client_id="CL-0001", plan_id="", request_id="req_abcdef123456", status="COMPLETED",
                       publish_host="pub.example")
    assert any("lost their address" in r.getMessage() and "elsewhere.example" in r.getMessage() for r in caplog.records)


def test_blog_record_without_content_is_status_only():
    rec = bl.blog_record({"content": None}, client_id="CL-0001", plan_id="tp_0123456789",
                         request_id="req_abcdef123456", status="FAILED")
    assert rec == {"client_id": "CL-0001", "request_id": "req_abcdef123456", "status": "FAILED", "plan_id": "tp_0123456789"}


# ---------------------------------------------------------------------------
# Supabase writes
# ---------------------------------------------------------------------------
def _posts(reg):
    return [c for c in reg._session.calls if c.method == "POST" and c.url.endswith("/rest/v1/blogs")]


def test_typed_in_rows_get_a_client_plus_request_blog_id():
    reg = registry({("POST", "/rest/v1/blogs"): Resp(201)})
    reg.upsert_blogs([{"client_id": "CL-0001", "request_id": "req_abcdef123456", "status": "COMPLETED"},
                      {"client_id": "CL-0001", "plan_id": "tp_0123456789", "status": "COMPLETED"}])
    sent = [r for p in _posts(reg) for r in p.json]
    assert {r["blog_id"] for r in sent} == {"CL-0001-req_abcdef123456", "CL-0001-tp_0123456789"}
    assert "plan_id" not in next(r for r in sent if r["blog_id"].endswith("req_abcdef123456"))


def test_blog_without_plan_or_request_id_is_refused():
    reg = registry({("POST", "/rest/v1/blogs"): Resp(201)})
    with pytest.raises(cr.RegistryError):
        reg.upsert_blogs([{"client_id": "CL-0001", "request_id": "row 12"}])
    assert not _posts(reg)


def test_records_with_different_fields_go_in_separate_requests():
    """A key missing from one object would be written as its default (wiping content) by PostgREST."""
    reg = registry({("POST", "/rest/v1/blogs"): Resp(201)})
    rec = bl.blog_record(_state(), client_id="CL-0001", plan_id="tp_0123456789", request_id="req_abcdef123456",
                         status="COMPLETED")
    reg.upsert_blogs([rec, {"client_id": "CL-0002", "plan_id": "tp_aaaaaaaaaa", "status": "FAILED"}])
    posts = _posts(reg)
    assert len(posts) == 2 and all(len({tuple(sorted(r)) for r in p.json}) == 1 for p in posts)


def test_library_query_reads_every_blog_planned_ones_included():
    blog = {"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "revision": 3, "clients": {"name": "Acme"}}
    reg = registry({("GET", "/rest/v1/blogs"): Resp(200, [blog])})
    [got] = reg.library_blogs()
    assert got["client_name"] == "Acme" and "clients" not in got
    params = reg._session.calls[-1].params
    # TK-1525: planned blogs (no content yet) are listed too, so their Created status shows.
    assert "sheet_dirty" not in params and "content_html" not in params


def test_the_google_sheet_blog_library_is_gone():
    # Removed 2026-12-17: nothing writes a Blog_Library tab any more.
    assert not any(hasattr(bl, name) for name in ("sync", "LibrarySheet", "sheet_row", "tab_name", "LIBRARY_COLUMNS"))
    assert not hasattr(cr.ClientRegistry, "mark_blog_mirrored") and not hasattr(cr.ClientRegistry, "set_library_views")


# ---------------------------------------------------------------------------
# Runner: which rows become blogs
# ---------------------------------------------------------------------------
class SpySheet:
    def __init__(self):
        self.updates = []

    def update(self, row_, fields):
        self.updates.append((row_, fields))


def _client():
    return cr.Client.from_row(row("CL-0001", website_url="https://client.example"))


def _blog_posts(reg):
    return [r for p in _posts(reg) for r in p.json]


def test_typed_in_row_of_a_client_site_is_filed_with_its_blog_id(tmp_path):
    import runner
    from request_store import RequestStore

    store = RequestStore(tmp_path)
    store.save(_state())
    reg = registry({("POST", "/rest/v1/blogs"): Resp(201),
                    ("POST", "/rest/v1/rpc/move_blog_status"): Resp(200, {"steps": ["generating", "draft", "in_review"]})})
    sheet = SpySheet()
    req = SimpleNamespace(row=7, website="https://client.example")
    runner._record_blog(reg, None, _client(), req, SimpleNamespace(status="COMPLETED", request_id="req_abcdef123456"),
                        store, sheet)
    [blog] = _blog_posts(reg)
    assert blog["blog_id"] == "CL-0001-req_abcdef123456" and blog["content_html"] and "status" not in blog
    [move] = [c.json for c in reg._session.calls if c.url.endswith("/rpc/move_blog_status")]
    assert move["p_blog_id"] == "CL-0001-req_abcdef123456" and move["p_status"] == "in_review"
    assert move["p_flag"] == "" and move["p_by"] == "pipeline"     # passed the quality gate: no flag
    assert sheet.updates == [(7, {"blog_id": "CL-0001-req_abcdef123456"})]


def test_typed_in_row_without_content_or_client_is_not_filed(tmp_path):
    import runner
    from request_store import RequestStore

    reg = registry({("POST", "/rest/v1/blogs"): Resp(201)})
    req = SimpleNamespace(row=7, website="https://client.example")
    failed = SimpleNamespace(status="FAILED", request_id="req_abcdef123456")
    runner._record_blog(reg, None, _client(), req, failed, RequestStore(tmp_path), SpySheet())   # no article yet
    runner._record_blog(reg, None, None, req, failed, RequestStore(tmp_path), SpySheet())        # not a client
    assert _blog_posts(reg) == []


def test_rows_for_a_site_that_is_not_a_client_get_a_note(monkeypatch):
    import runner

    monkeypatch.setattr(cr, "configured", lambda: True)
    req = SimpleNamespace(website="https://www.test-site.example/")
    note = runner._library_note(object(), None, req, None)
    assert "test-site.example" in note and "admin panel" in note
    assert runner._library_note(object(), _client(), req, None) == ""     # a client: filed
    assert runner._library_note(None, None, req, None) == ""              # no registry: library off
    monkeypatch.setenv("BLOG_LIBRARY_ENABLED", "false")
    assert runner._library_note(object(), None, req, None) == ""


def test_completion_note_is_added_to_the_error_cell(tmp_path, monkeypatch):
    import pipeline
    from reliability_harness import Env, make_row

    original = pipeline.RequestProcessor.process
    monkeypatch.setattr(pipeline.RequestProcessor, "process",
                        lambda self, req, trigger, index, note="": original(self, req, trigger, index, note="Not filed: test."))
    env = Env(tmp_path, [make_row()])
    [r] = env.run()
    assert r.status == "COMPLETED" and env.sheet.get(2, "error").endswith("Not filed: test.")


def _fake_generation(monkeypatch, social_calls):
    long_html = "<h2>Section</h2>" + "<p>" + "Error logs show what broke and why it broke. " * 80 + "</p>"
    draft = {"blog_title": "Error logs that help", "seo_title": "Error logs that help", "meta_description": "How error logs help teams fix things faster.",
             "blog_html": long_html, "lsi_keywords": [], "focus_keyword": "error logs", "image_alt": "", "image_caption": "", "visuals": []}
    monkeypatch.setattr(cg, "plan_article", lambda *a, **k: None)
    monkeypatch.setattr(cg, "_ask_ollama", lambda **k: json.dumps(draft))
    monkeypatch.setattr(cg.design_mod, "load_history", lambda: [])
    monkeypatch.setattr(cg.design_mod, "record", lambda *a, **k: None)

    def social(**k):
        social_calls.append(k)
        return {"linkedin_post": "🚀 Logs 👇 #ops", "x_post": "Logs? 🧵", "instagram_caption": "✍️ Logs 👇 #ops"}

    monkeypatch.setattr(cg, "ask_social_fields", social)


def test_generator_makes_no_caption_call_when_off(monkeypatch):
    calls = []
    _fake_generation(monkeypatch, calls)
    monkeypatch.delenv("GENERATE_SOCIAL_POSTS", raising=False)
    pkg = cg.generate_content_package("Error logs", "ops", "plain", "error logs")
    assert calls == [] and pkg.linkedin_post == pkg.x_post == pkg.instagram_caption == ""
    assert not pkg.social_is_fallback


def test_generator_writes_captions_when_switched_back_on(monkeypatch):
    calls = []
    _fake_generation(monkeypatch, calls)
    monkeypatch.setenv("GENERATE_SOCIAL_POSTS", "true")
    pkg = cg.generate_content_package("Error logs", "ops", "plain", "error logs")
    assert len(calls) == 1 and pkg.linkedin_post.startswith("🚀") and pkg.x_post
