"""Internal links need real topical overlap: one incidental shared word is not enough."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import topic_planner as tp  # noqa: E402
import wp_publisher as wp  # noqa: E402
from site_crawler import is_key_page as wp_key  # noqa: E402

WP = "https://blog.example"
VEDIC = {"title": "The Vedic Blueprint: Why India's 1000BC History Matters to Creators Today",
         "url": f"{WP}/the-vedic-blueprint/", "kind": "post"}
POSH_ACT = {"title": "POSH Act Checklist for Employers", "url": f"{WP}/posh-act-checklist/", "kind": "post"}
IC_GUIDE = {"title": "Internal Committee Training Guide", "url": f"{WP}/internal-committee-training/", "kind": "post"}
ABOUT = {"title": "About us", "url": f"{WP}/about/", "kind": "page"}

TITLE = "POSH Training for Employees: What Every Staff Member Must Know"
FOCUS = "posh training"
SECONDARY = ["posh awareness training", "online posh training india", "internal committee training"]
WANT = tp.terms(" ".join([TITLE, FOCUS, *SECONDARY]))


def _idea(link_ids=()):
    return tp.TopicIdea(title=TITLE, focus_keyword=FOCUS, audience="HR leads", tone="plain",
                        internal_link_ids=list(link_ids))


def test_is_related_rule():
    assert not tp.is_related(WANT, FOCUS, VEDIC["title"])       # shares only "india"
    assert tp.is_related(WANT, FOCUS, POSH_ACT["title"])        # shares "posh", a focus word
    assert tp.is_related(WANT, FOCUS, IC_GUIDE["title"])        # shares "internal", "committee", "training"
    assert not tp.is_related(WANT, FOCUS, "Climate Tech for Creators")


def test_plan_links_drops_one_word_matches_both_ways():
    targets = [VEDIC, POSH_ACT, ABOUT]
    # The model picks the unrelated post and the About page; keyword matching runs too.
    links, inbound, _ = tp.plan_links(_idea([1, 3]), TITLE, FOCUS, SECONDARY, targets, targets)
    urls = [lk["url"] for lk in links]
    assert VEDIC["url"] not in urls
    assert POSH_ACT["url"] in urls and ABOUT["url"] in urls     # related post, and a key page the model chose
    assert VEDIC["url"] not in [lk["url"] for lk in inbound]


def test_saved_plans_are_refiltered_when_the_article_is_written():
    plan = tp.TopicPlan(plan_id="tp_x", website=WP, title=TITLE, audience="HR", tone="plain",
                        focus_keyword=FOCUS, secondary_keywords=SECONDARY,
                        internal_links=[{**VEDIC, "anchor": "x"}, {**POSH_ACT, "anchor": "y"}, {**ABOUT, "anchor": "z"}])
    got = [c["url"] for c in tp.plan_link_candidates(plan, "blog.example")]
    assert got == [POSH_ACT["url"], ABOUT["url"]]


def test_related_posts_needs_two_words_or_a_focus_word(monkeypatch):
    class Resp:
        status_code = 200

        def json(self):
            return [{"title": {"rendered": t["title"]}, "link": t["url"]} for t in (VEDIC, POSH_ACT, IC_GUIDE)]

    monkeypatch.setattr(wp, "_wp_auth_and_url", lambda: (WP, None, {}))
    monkeypatch.setattr(wp.requests, "get", lambda *a, **k: Resp())
    query = f"{TITLE} {FOCUS}, {', '.join(SECONDARY)}"
    urls = [p["url"] for p in wp.related_posts(query, focus=FOCUS)]
    assert VEDIC["url"] not in urls
    assert set(urls) == {POSH_ACT["url"], IC_GUIDE["url"]}
    # Without a focus keyword, only posts with 2+ shared words qualify.
    assert [p["url"] for p in wp.related_posts(query)] == [IC_GUIDE["url"]]


# Issue #16: the three topics from run_767cf1d945 (poshworkplace.com, 2026-12-09), exactly as
# planned, all linked to the Vedic post because they shared one word: "india".
REAL_VEDIC = {"title": "The Vedic Blueprint: Why India’s 1000BC History Matters to Creators Today",
              "url": f"{WP}/the-vedic-blueprint-why-indias-1000bc-history-matters-to-creators-today/",
              "kind": "post"}
RUN_767CF1D945 = [
    ("POSH Training for Employees: What Every Staff Member Must Know", "posh training for employees",
     ["posh awareness training", "posh act employee responsibilities", "what is workplace sexual harassment",
      "posh sensitisation session", "mandatory posh training india"]),
    ("How to File a POSH Complaint: Step-by-Step Process for Employees", "how to file a posh complaint",
     ["posh complaint process", "filing sexual harassment complaint india", "internal committee complaint procedure",
      "she-box complaint filing", "posh complaint timeline"]),
    ("POSH Certification Online: Is It Worth It for HR Professionals?", "posh certification online",
     ["posh certification course", "posh training certificate india", "is posh certification worth it",
      "online posh course for hr", "posh trainer certification"]),
]


@pytest.mark.parametrize("title,focus,secondary", RUN_767CF1D945)
def test_issue_16_posh_topics_do_not_link_the_vedic_post(title, focus, secondary):
    want = tp.terms(" ".join([title, focus, *secondary]))
    assert want & tp.terms(REAL_VEDIC["title"]) == {"india"}      # the one incidental shared word
    assert not tp.is_related(want, focus, REAL_VEDIC["title"])

    idea = tp.TopicIdea(title=title, focus_keyword=focus, audience="HR leads", tone="plain",
                        internal_link_ids=[1])                   # even when the model picks it
    links, inbound, _ = tp.plan_links(idea, title, focus, secondary, [REAL_VEDIC], [REAL_VEDIC])
    assert links == [] and inbound == []                         # no link beats a wrong one

    plan = tp.TopicPlan(plan_id="tp_x", website=WP, title=title, audience="HR", tone="plain",
                        focus_keyword=focus, secondary_keywords=secondary,
                        internal_links=[{**REAL_VEDIC, "anchor": "x"}])
    assert tp.plan_link_candidates(plan, "blog.example") == []   # saved before ed4cef1: dropped at write time


# The re-run of issue #16 (run_e834f59657) dropped the Vedic post, but the model then picked a
# leftover WordPress page, "MCP Testing", for all three topics: pages skipped the relevance check.
MCP_TESTING = {"title": "MCP Testing", "url": f"{WP}/mcp-testing/", "kind": "page"}
SAMPLE_PAGE = {"title": "Sample Page", "url": f"{WP}/sample-page/", "kind": "page"}
SERVICES = {"title": "Our Services", "url": f"{WP}/services/", "kind": "page"}
POSH_COURSE = {"title": "POSH Training Course", "url": f"{WP}/courses/posh-training/", "kind": "page"}


def test_is_key_page():
    assert wp_key("https://x.com/about/", "About us") and wp_key("https://x.com/services/", "Services")
    assert wp_key("https://x.com/what-we-do/", "What we do")
    assert not wp_key(MCP_TESTING["url"], MCP_TESTING["title"])
    assert not wp_key(SAMPLE_PAGE["url"], SAMPLE_PAGE["title"])
    assert not wp_key("https://x.com/contact/", "Contact us")         # a skip page, not a business page
    assert not wp_key("https://x.com/blog/about-us-story/", "About")   # a blog post path


def test_model_picked_pages_must_be_related_or_key_pages():
    targets = [MCP_TESTING, SAMPLE_PAGE, SERVICES, POSH_COURSE, ABOUT]
    links, _, _ = tp.plan_links(_idea([1, 2, 3, 4, 5]), TITLE, FOCUS, SECONDARY, targets, targets)
    urls = [lk["url"] for lk in links]
    assert MCP_TESTING["url"] not in urls and SAMPLE_PAGE["url"] not in urls
    assert {SERVICES["url"], POSH_COURSE["url"], ABOUT["url"]} <= set(urls)


def test_researched_site_pages_stay_business_links():
    # With a separate publishing site, the researched business's pages are cited, not linked.
    biz = {"title": "Corporate Offerings", "url": "https://www.poshworkplace.com/offerings", "kind": "page"}
    targets = [MCP_TESTING, biz]
    links, _, business = tp.plan_links(_idea([1, 2]), TITLE, FOCUS, SECONDARY, targets, targets,
                                       publish_host="blog.example")
    assert links == [] and business == [{"title": biz["title"], "url": biz["url"]}]


def test_saved_plans_drop_leftover_pages():
    plan = tp.TopicPlan(plan_id="tp_x", website=WP, title=TITLE, audience="HR", tone="plain",
                        focus_keyword=FOCUS, secondary_keywords=SECONDARY,
                        internal_links=[{**MCP_TESTING, "anchor": "x"}, {**ABOUT, "anchor": "y"}])
    assert [c["url"] for c in tp.plan_link_candidates(plan, "blog.example")] == [ABOUT["url"]]
