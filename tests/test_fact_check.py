"""Fact check (src/fact_check.py): fact tokens, the humanizer's fact lock, and the claim check.

No network: the checker's LLM call is a fake.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import content_reviser
import fact_check
import humanizer
from content_evaluator import ContentRequest, QualityReport, SectionResult
from content_generator import ContentPackage
from fact_check import (
    FactCheckReport,
    check_article,
    fact_diff,
    fact_tokens,
    same_facts,
)


@pytest.fixture(autouse=True)
def _fresh_cache():
    fact_check._cache.clear()


# -- fact tokens -------------------------------------------------------------------
@pytest.mark.parametrize("text,want", [
    ("Rs. 50,000 fine; Rs 2 lakh", {"num:50000", "num:2", "unit:lakh", "cur:inr"}),
    ("by 31 Mar 2026 or 1st May", {"num:31", "num:2026", "num:1", "month:mar", "month:may"}),
    ("Section 13(1A) of the Hindu Marriage Act, 1955", {"num:13", "num:1", "num:1955", "ref:section 13(1a)",
                                                         "act:hindu marriage act, 1955"}),
    ("Under the Bharatiya Nagarik Suraksha Sanhita, 2023", {"num:2023", "act:bharatiya nagarik suraksha sanhita, 2023"}),
])
def test_fact_tokens(text, want):
    assert set(fact_tokens(text)) == want


def test_ordinary_words_are_not_facts():
    assert fact_tokens("Readers believe you may file it. Follow the Act and the Rules.") == {}


@pytest.mark.parametrize("before,after", [
    ("File within 90 days.", "File within 60 days."),                       # changed number
    ("File within 90 days of the order.", "File quickly after the order."),  # dropped number
    ("It started in March.", "It started in April."),                        # changed month
    ("Section 13 applies.", "Section 13B applies."),                          # changed section
    ("The IPC, 1860 applied.", "The Indian Penal Code applied."),            # changed Act name
    ("A fine of 2 lakh.", "A fine of 2 crore."),                              # changed money word
])
def test_a_changed_fact_is_caught(before, after):
    assert not same_facts(before, after)
    assert fact_diff(before, after)


def test_rewording_keeps_the_facts():
    assert same_facts("Under Section 9 you must file within 30 days of 1 April 2026.",
                      "You have 30 days from 1 April 2026 to file, Section 9 says.")


# -- the humanizer's fact lock --------------------------------------------------------
def test_humanizer_rejects_a_sentence_rewrite_that_drops_a_figure():
    assert not humanizer._acceptable("You must file within 90 days of the order, which is strict.",
                                     "You must file soon after the order, which is strict.", "")
    assert not humanizer._acceptable("The rules changed in March for every employer in the state.",
                                     "The rules changed in April for every employer in the state.", "")


def _pkg(html):
    return ContentPackage(blog_title="t", seo_title="t", meta_description="m", estimated_ai_cost="",
                          blog_html=html, linkedin_post="", x_post="", instagram_caption="")


def test_a_humanizer_pass_that_changes_facts_is_undone(monkeypatch):
    original = _pkg('<p>File within 90 days at <a href="https://a.gov.in/x">the portal</a>.</p>')
    changed = _pkg('<p>File within 60 days at the portal.</p>')
    monkeypatch.setattr(humanizer, "humanize", lambda pkg, kw, changed_from="": (changed, ["rewrote"]))
    monkeypatch.setattr(content_reviser.seo_autofix, "autofix", lambda pkg, req: (pkg, []))
    req = ContentRequest(topic="t", audience="a", tone="t", keywords="filing")
    pkg, undone = content_reviser._autofixed(original, req, 0)
    assert pkg.blog_html == original.blog_html
    assert "removed num:90" in undone and "added num:60" in undone
    assert "removed link https://a.gov.in/x" in undone


def test_a_humanizer_pass_that_keeps_facts_is_kept(monkeypatch):
    original = _pkg("<p>File within 90 days. It is strict.</p>")
    changed = _pkg("<p>You get 90 days to file. That's strict.</p>")
    monkeypatch.setattr(humanizer, "humanize", lambda pkg, kw, changed_from="": (changed, ["rewrote"]))
    monkeypatch.setattr(content_reviser.seo_autofix, "autofix", lambda pkg, req: (pkg, []))
    pkg, undone = content_reviser._autofixed(original, ContentRequest(topic="t", audience="a", tone="t"), 0)
    assert pkg.blog_html == changed.blog_html and undone == []


# -- the claim check ---------------------------------------------------------------
PACK = {
    "today": "2026-12-21", "created_at": "2026-12-21T10:00:00+00:00", "sensitive": True, "categories": ["legal"],
    "sources": [
        {"id": "S1", "url": "https://labour.gov.in/posh.pdf", "updated_date": "", "published_date": "2026-12-01",
         "text": "Every employer of a workplace with 10 or more employees shall constitute an Internal Committee. "
                 "Members hold office for a period not exceeding 3 years.",
         "facts": [{"fact": "IC needed at 10+ employees", "quote": "10 or more employees"}]},
    ],
}
ARTICLE = _pkg("<h2>Rules</h2><p>Employers with 10 or more staff need an Internal Committee. Members serve up to "
               "5 years. The annual report is due by 31 January. Your team saved 12 hours a month.</p>")
ARTICLE = ARTICLE.model_copy(update={"blog_title": "POSH Act Compliance Checklist 2026"})


def _ask(claims):
    calls = []

    def ask(system, user, schema):
        calls.append(user)
        return json.dumps({"claims": claims})
    return ask, calls


def test_claims_are_labelled_and_evidence_is_checked_on_the_page():
    ask, calls = _ask([
        {"claim": "Employers with 10 or more staff need an Internal Committee", "kind": "law",
         "verdict": "supported", "source_id": "S1",
         "evidence": "Every employer of a workplace with 10 or more employees shall constitute an Internal Committee"},
        {"claim": "Members serve up to 5 years", "kind": "law", "verdict": "contradicted", "source_id": "s1",
         "evidence": "Members hold office for a period not exceeding 3 years", "note": "the source says 3 years"},
        {"claim": "The annual report is due by 31 January", "kind": "date", "verdict": "supported",
         "source_id": "S1", "evidence": "The annual report is due by 31 January"},          # not on the page
        {"claim": "Your team saved 12 hours a month", "kind": "statistic", "verdict": "supported",
         "source_id": "OWN", "evidence": "saved 12 hours a month"},
        {"claim": "Employers with 10 or more staff need an Internal Committee", "kind": "law",
         "verdict": "supported", "source_id": "S1", "evidence": "10 or more employees"},   # duplicate
    ])
    rep = check_article(ARTICLE, PACK, experience="Our client saved 12 hours a month after the audit.", ask=ask)
    assert rep.checked and rep.sensitive and rep.categories == ["legal"]
    verdicts = [(c.verdict, c.source_id) for c in rep.claims]
    assert verdicts == [("supported", "S1"), ("contradicted", "S1"), ("unsupported", ""), ("supported", "OWN")]
    assert "evidence is not on source S1" in rep.claims[2].note
    assert rep.summary_line() == "2 supported · 1 unsupported · 1 contradicted"
    assert [c.claim for c in rep.unsupported_legal()] == ["The annual report is due by 31 January"]
    # the checker saw the sources, the owner's notes and the title
    assert '<source id="S1"' in calls[0] and '<source id="OWN"' in calls[0] and "[title] POSH Act" in calls[0]


def test_the_same_article_is_checked_once():
    ask, calls = _ask([])
    check_article(ARTICLE, PACK, ask=ask)
    check_article(ARTICLE, PACK, ask=ask)
    assert len(calls) == 1


def test_a_broken_checker_reply_is_reported_not_raised():
    rep = check_article(ARTICLE, PACK, ask=lambda s, u, sc: "not json")
    assert not rep.checked and "no claims" in rep.error
    assert rep.summary_line().startswith("fact check did not run")


def test_checker_outage_is_reported(monkeypatch):
    monkeypatch.setattr("reliability._sleep", lambda s: None)

    def down(system, user, schema):
        raise TimeoutError("timed out")

    rep = check_article(ARTICLE, PACK, ask=down)
    assert not rep.checked and "timed out" in rep.error


# -- the gate attaches it ------------------------------------------------------------
def _report(score=80):
    sec = SectionResult(name="blog", score=score, passed=True)
    return QualityReport(overall_score=score, threshold=75, criterion_floor=50, passed=True, status="PASSED",
                         blog=sec, social=sec, social_platforms={})


def test_the_gate_attaches_the_fact_check_and_the_undone_rewrites(monkeypatch):
    monkeypatch.setattr(content_reviser, "_autofixed",
                        lambda pkg, request, attempt, humanize=True, changed_from="": (pkg, ["removed num:90"]))
    req = ContentRequest(topic="t", audience="a", tone="t", research_pack=PACK)
    fc = FactCheckReport(checked=True, claims=[])
    out = content_reviser.run_quality_gate(ARTICLE, req, evaluate=lambda p, r, s: _report(),
                                           fact_checker=lambda p, r: fc)
    assert out.report.fact_check is not None
    assert out.report.fact_check.rewrite_changes == ["removed num:90"]
    # the report round-trips through the request checkpoint
    again = QualityReport.model_validate(json.loads(out.report.model_dump_json()))
    assert again.fact_check.rewrite_changes == ["removed num:90"]


def test_no_pack_no_fact_check(monkeypatch):
    monkeypatch.setattr(content_reviser, "_autofixed",
                        lambda pkg, request, attempt, humanize=True, changed_from="": (pkg, []))
    out = content_reviser.run_quality_gate(ARTICLE, ContentRequest(topic="t", audience="a", tone="t"),
                                           evaluate=lambda p, r, s: _report())
    assert out.report.fact_check is None
