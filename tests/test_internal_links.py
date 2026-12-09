"""Internal links need real topical overlap: one incidental shared word is not enough."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import topic_planner as tp  # noqa: E402
import wp_publisher as wp  # noqa: E402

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
