"""Writing from the research pack (src/grounding.py) and the pipeline's research stage.

No network and no LLM: the research and the writer are fakes.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import pytest
import reliability_harness as h
import requests

import blog_status
import grounding
from content_evaluator import ArticleView, ContentRequest, check_contextual_links
from content_generator import ContentPackage, blog_seo_rules
from reliability import Status, trigger_for_status
from research import ResearchError

PACK = {
    "topic": "POSH Act compliance", "keywords": ["posh act"], "today": "2026-12-21",
    "categories": ["legal"], "sensitive": True, "historical": False,
    "sources": [
        {"id": "S1", "url": "https://labour.gov.in/posh.pdf", "title": "POSH <handbook>", "domain": "labour.gov.in",
         "official": True, "trusted": False, "published_date": "2026-12-01", "updated_date": "",
         "facts": [{"id": "S1-F1", "fact": "An Internal Committee is needed at 10 or more employees.",
                    "quote": "10 or more employees", "applies_from": "9 December 2013"}]},
        {"id": "S2", "url": "https://www.livelaw.in/posh-ruling", "title": "Ruling", "domain": "livelaw.in",
         "official": False, "trusted": True, "published_date": "", "updated_date": "2026-10-02",
         "facts": [{"id": "S2-F1", "fact": "A court ruled on IC composition.", "quote": "ruled"}]},
        {"id": "S3", "url": "https://pib.gov.in/x?PRID=1", "title": "Press release", "domain": "pib.gov.in",
         "official": True, "trusted": False, "published_date": "", "updated_date": "", "facts": []},
    ],
}


@pytest.fixture(autouse=True)
def _site(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", "https://client.example")


# -- prompt ------------------------------------------------------------------------
def test_prompt_block_has_today_the_facts_and_the_rules():
    block = grounding.prompt_block(PACK)
    assert "TODAY: 21 December 2026" in block
    assert 'id="S1" url="https://labour.gov.in/posh.pdf"' in block
    assert 'title="POSH &lt;handbook&gt;"' in block            # page titles cannot break the markup
    assert "[S1-F1] An Internal Committee is needed at 10 or more employees. (applies from 9 December 2013)" in block
    assert 'date="updated 2 October 2026"' in block and 'date="no date shown"' in block
    assert "Use ONLY facts from the research pack" in block
    assert "Never fill a gap from memory" in block
    assert "The current year is 2026" in block


def test_prompt_block_stays_within_its_budget():
    big = {**PACK, "sources": [{**PACK["sources"][0], "id": f"S{i}"} for i in range(1, 60)]}
    assert len(grounding.prompt_block(big, max_chars=2000)) < 5000   # the rules' own text is about 3,100


def test_seo_rules_hand_external_links_to_the_pack():
    assert "research-pack sources" in blog_seo_rules("posh act", "POSH", grounded=True)
    assert "research-pack sources" not in blog_seo_rules("posh act", "POSH")


# -- links -------------------------------------------------------------------------
def test_links_outside_the_pack_are_unwrapped():
    html = ('<p>See <a href="https://labour.gov.in/posh.pdf/">the handbook</a>, '
            '<a href="https://randomblog.com/posh">a blog</a> and '
            '<a href="https://client.example/services">our services</a>.</p>')
    out = grounding.keep_pack_links(html, PACK)
    assert 'href="https://labour.gov.in/posh.pdf/"' in out          # pack source (trailing slash ignored)
    assert "randomblog.com" not in out and "a blog" in out           # words stay, link goes
    assert 'href="https://client.example/services"' in out         # the client's own site is left alone
    assert grounding.keep_pack_links(html, None) == html


def test_another_press_release_on_the_same_page_is_not_a_pack_source():
    html = ('<p><a href="https://pib.gov.in/x?PRID=1&utm_source=feed">this one</a> and '
            '<a href="https://www.pib.gov.in/x?PRID=2">another</a></p>')
    out = grounding.keep_pack_links(html, PACK)
    assert "PRID=1" in out and "PRID=2" not in out


def test_a_checked_official_page_is_linkable_only_when_research_put_it_in_the_pack():
    import legal_checks

    url = legal_checks.OFFICIAL_SOURCES[0][2]
    html = f'<p><a href="{url}">the Act</a></p>'
    assert grounding.keep_pack_links(html, PACK) == "<p>the Act</p>"      # not fetched: not a source
    with_act = {**PACK, "sources": [*PACK["sources"], {"id": "S9", "url": url, "title": "Hindu Marriage Act"}]}
    assert grounding.keep_pack_links(html, with_act) == html


# -- finishing ---------------------------------------------------------------------
BODY = ('<p>Intro.</p><h2>Rules</h2><p>Set up a committee <a href="https://labour.gov.in/posh.pdf">under the '
        'handbook</a>.</p>')


def test_sensitive_article_gets_last_updated_and_disclaimer_but_no_sources_list():
    out = grounding.finish_article(BODY, PACK)
    assert out.startswith("<p><em>Last updated: 21 December 2026</em></p>")
    assert out.endswith("qualified lawyer.</em></p>")
    assert "<h2>Sources</h2>" not in out and "<li>" not in out
    assert 'href="https://labour.gov.in/posh.pdf"' in out                       # the inline citation stays
    assert grounding.finish_article(out, PACK) == out                           # never added twice


def test_ordinary_article_is_left_as_written():
    pack = {**PACK, "sensitive": False, "categories": []}
    assert grounding.finish_article("<p>No links here.</p>", pack) == "<p>No links here.</p>"


def test_a_sources_list_from_an_earlier_finish_is_removed():
    old = (BODY + '\n<h2>Sources</h2>\n<ul>\n<li><a href="https://labour.gov.in/posh.pdf">POSH</a> '
           "(official site, 1 December 2026)</li>\n</ul>")
    out = grounding.finish_article(old, {**PACK, "sensitive": False, "categories": []})
    assert out == BODY


def test_no_pack_changes_nothing():
    assert grounding.finish_article(BODY, None) == BODY


def test_disclaimer_picks_the_strictest_category():
    assert "legal advice" in grounding.disclaimer_for(["tax", "legal"])
    assert "tax advice" in grounding.disclaimer_for(["government", "tax"])
    assert grounding.disclaimer_for([]) == ""


# -- quality gate: pack links are citations ------------------------------------------
def test_pack_citations_do_not_count_against_the_external_link_limit():
    links = "".join(f'<p>Point {i} from <a href="https://s{i}.gov.in/p">source number {i}</a>.</p>' for i in range(6))
    html = "<p>Intro.</p><h2>A</h2>" + links
    view = ArticleView.from_html(html)
    pkg = ContentPackage(blog_title="t", seo_title="t", meta_description="m", estimated_ai_cost="", blog_html=html,
                         linkedin_post="", x_post="", instagram_caption="")
    plain = ContentRequest(topic="t", audience="a", tone="t")
    cited = ContentRequest(topic="t", audience="a", tone="t",
                           citation_urls=frozenset(grounding.url_key(f"https://s{i}.gov.in/p") for i in range(6)))
    assert any("external links" in i for i in check_contextual_links(view, pkg, plain).issues)
    assert not any("external links" in i for i in check_contextual_links(view, pkg, cited).issues)


# -- statuses ----------------------------------------------------------------------
def test_needs_research_is_a_failed_blog_that_waits_for_a_person():
    assert trigger_for_status("NEEDS_RESEARCH") is None
    assert blog_status.from_sheet("NEEDS_RESEARCH") == ("failed", "")

    class Rec:
        status, error_stage, error_message = "NEEDS_RESEARCH", "research", "Needs research: only 1 usable source"
    assert blog_status.pipeline_target(Rec()) == ("failed", {"error": "research: Needs research: only 1 usable source"})


# -- the pipeline's research stage ---------------------------------------------------
def _env(tmp_path, research):
    env = h.Env(tmp_path, [h.make_row()])
    seen: list = []
    base = env.services

    def services():
        s = base()
        s.research = research

        def generate(req, research=None):
            seen.append(research)
            return env.llm.generate(req)
        s.generate = generate
        return s

    env.services = services
    return env, seen


def test_not_enough_sources_stops_before_writing(tmp_path):
    def research(req):
        raise ResearchError("Needs research: only 1 usable source(s), 3 needed")

    env, seen = _env(tmp_path, research)
    [rec] = env.run()
    assert rec.status == Status.NEEDS_RESEARCH.value == env.status(2)
    assert env.llm.calls == 0 and seen == []
    assert not env.wp.posts and not env.discord.cards
    assert "Needs research" in env.sheet.get(2, "error")
    assert len(env.alerts.sent) == 1
    [again] = env.run() or [None]                       # not picked up again until a person sets RETRY
    assert again is None


def test_search_outage_is_retried_on_the_next_run(tmp_path):
    def research(req):
        raise ResearchError("Every search failed (server)", retryable=True)

    env, _ = _env(tmp_path, research)
    [rec] = env.run()
    assert rec.status == Status.RETRY_REQUIRED.value


def test_the_pack_reaches_the_writer_and_is_kept_for_retries(tmp_path):
    calls = []

    def research(req):
        calls.append(req.row)
        return PACK

    env, seen = _env(tmp_path, research)
    env.llm.plan = [requests.Timeout("writer timed out"), requests.Timeout("writer timed out")]
    [first] = env.run()
    assert first.status == Status.RETRY_REQUIRED.value
    assert calls == [2] and seen == [PACK, PACK]
    state = json.loads(next((tmp_path / "requests").glob("req_*.json")).read_text(encoding="utf-8"))
    assert state["research"]["sources"][0]["id"] == "S1"

    [second] = env.run()
    assert second.status == Status.COMPLETED.value
    assert calls == [2]                                  # no second search
    assert "research" in second.reused_checkpoints
    assert seen[-1] == PACK


def test_research_off_writes_as_before(tmp_path):
    env, seen = _env(tmp_path, lambda req: None)
    [rec] = env.run()
    assert rec.status == Status.COMPLETED.value
    assert seen == [None]


# -- the generator gets the pack -----------------------------------------------------
def test_outline_and_draft_prompts_carry_the_pack_and_invented_links_are_left_for_the_gate(monkeypatch):
    import content_generator as cg

    body = "<p>" + "Every employer must set up a committee and train staff on it. " * 80 + "</p>"
    html = ('<h2>Rules</h2><p>Set one up <a href="https://labour.gov.in/posh.pdf">under the handbook</a> and '
            '<a href="https://madeup.example/posh">a made-up page</a>.</p>' + body)
    draft = {"blog_title": "POSH Act compliance", "seo_title": "POSH Act compliance", "meta_description": "m",
             "blog_html": html, "lsi_keywords": [], "focus_keyword": "posh act", "image_alt": "",
             "image_caption": "", "visuals": []}
    prompts = []

    def ask(**k):
        prompts.append(k)
        return json.dumps(draft)

    plans = []
    monkeypatch.setattr(cg, "plan_article", lambda *a, **k: plans.append(a) or None)
    monkeypatch.setattr(cg, "_ask_ollama", ask)
    monkeypatch.setattr(cg.design_mod, "load_history", list)
    monkeypatch.setattr(cg.design_mod, "record", lambda *a, **k: None)
    pkg = cg.generate_content_package("POSH Act compliance", "HR", "plain", "posh act", research=PACK)
    assert "TODAY: 21 December 2026" in plans[0][-1]                    # outline: the research argument
    assert "[S1-F1]" in prompts[0]["user"] and "research-pack sources" in prompts[0]["system"]
    assert 'href="https://labour.gov.in/posh.pdf"' in pkg.blog_html
    # the draft keeps the invented link for the gate to fail; the runner unwraps it after the gate
    assert cg.unverified_links(pkg.blog_html, [], PACK) == ["https://madeup.example/posh (not one of the research sources)"]
    after = grounding.keep_pack_links(pkg.blog_html, PACK)
    assert "madeup.example" not in after and "a made-up page" in after
