"""The fact check's own comparisons: claim against quote, what was never checked, what is shown (audit A1-A4, A6, A9)."""
import json

import pytest

import claim_match as cm
import fact_check as fc
from content_evaluator import (
    BLOG_CRITERIA,
    CriterionResult,
    QualityReport,
    QualitySettings,
    SectionResult,
    apply_fact_check,
)
from content_generator import ContentPackage

PAGE = ("supreme court of india. amardeep singh v. harveen kaur. under section 13b of the hindu marriage act, 1955 the second motion is "
        "made not earlier than six months and not later than eighteen months after the first. the appeal must be filed within 30 days of the "
        "order. the court may grant bail in such a case. the fee is rs. 5,000. the rate is 12 per cent.")


@pytest.mark.parametrize(("text", "want"), [
    ("within 30 days", {(30, "day")}), ("a 30-day notice", {(30, "day")}), ("six to eighteen months", {(6, "month"), (18, "month")}),
    ("six-month wait", {(6, "month")}), ("twenty-one days", {(21, "day")}), ("60 calendar days", {(60, "day")}),
    ("Rs. 50,00,000", {(5e6, "money")}), ("₹50 lakh", {(5e6, "money")}), ("Rs 6 to 10 lakh", {(6e5, "money"), (1e6, "money")}),
    ("12%", {(12, "percent")}), ("12 per cent", {(12, "percent")}), ("five misconceptions", set()), ("Section 13", set()), ("", set()),
])
def test_quantities(text, want):
    assert {(q.value, q.unit) for q in cm.quantities(text)} == want


@pytest.mark.parametrize(("claim", "quote"), [
    ("File the appeal within 60 days.", "the appeal must be filed within 30 days of the order"),
    ("The fee is Rs 50,000.", "the fee is rs. 5,000"),
    ("The rate is 18%.", "the rate is 12 per cent"),
    ("Section 319 sets a six-month wait.", "not earlier than six months"),
    ("The 1937 Act sets a six-month wait.", "not earlier than six months"),
    ("The Madras High Court held that the wait is six months.", "not earlier than six months"),
    ("In Ramanathan v. Kaur the wait was six months.", "not earlier than six months"),
    ("The court may not grant bail in such a case.", "the court may grant bail in such a case"),
    ("The court must grant bail in such a case.", "the court may grant bail in such a case"),
    ("The appeal may be filed within 30 days of the order.", "the appeal must be filed within 30 days of the order"),
])
def test_a_claim_its_quote_does_not_back_is_found(claim, quote):
    assert quote in PAGE and cm.mismatch(claim, quote, PAGE, PAGE)


@pytest.mark.parametrize(("claim", "quote"), [
    ("You have a month: file within 30 days.", "the appeal must be filed within 30 days of the order"),
    ("The second motion comes six to eighteen months after the first.", "not earlier than six months"),       # half a quote
    ("Section 13B of the Hindu Marriage Act, 1955 sets the wait.", "the second motion is made not earlier than six months"),
    ("In Amardeep Singh v. Harveen Kaur the Supreme Court spoke of six months.", "not earlier than six months"),
    ("The 2026 fee is Rs 5,000.", "the fee is rs. 5,000"),
    ("Bail isn't automatic, though the court may grant it.", "the court may grant bail in such a case"),
])
def test_an_honest_claim_is_left_alone(claim, quote):
    assert cm.mismatch(claim, quote, PAGE, PAGE, frozenset({"2026"})) == ""


def test_number_words_and_no_are_not_negations():
    assert cm.mismatch("It is in notification 3606 of the Gazette dated December.", "it is in notification no. 3606 of the gazette dated december") == ""


# -- the check -----------------------------------------------------------------
def _pkg(html, **k):
    return ContentPackage(**{"blog_title": "T", "seo_title": "T", "meta_description": "M", "estimated_ai_cost": "", "blog_html": html,
                                    "linkedin_post": "", "x_post": "", "instagram_caption": "", **k})


_n = iter(range(10**6))


def _pack(*texts, facts=()):
    return {"today": "2026-12-23", "created_at": f"cm{next(_n)}", "sensitive": True, "categories": ["legal"], "sources": [
        {"id": f"S{i}", "url": "https://a.gov.in/x", "text": t, "facts": list(facts)} for i, t in enumerate(texts, 1)]}


def _run(html, pack, *replies, **k):
    asked = []

    def ask(system, user, schema):
        asked.append(user)
        return json.dumps({"claims": replies[min(len(asked), len(replies)) - 1]})
    return fc.check_article(_pkg(html, **k), pack, ask=ask), asked


THIRTY = "The appeal must be filed within 30 days of the order."


def _claim(text, evidence, verdict="supported", kind="law", source="S1", **k):
    return {"claim": text, "evidence": evidence, "verdict": verdict, "kind": kind, "source_id": source, **k}


def test_supported_on_a_quote_with_another_number_is_unsupported():
    rep, _ = _run("<p>File within 60 days.</p>", _pack(THIRTY), [_claim("File within 60 days.", THIRTY)])
    assert [c.verdict for c in rep.claims] == ["unsupported"]
    assert "the claim says 60 days, the quoted source says 30 days" in rep.claims[0].note


def test_a_quote_that_drops_not_is_not_on_the_page():
    page = "The court shall not grant bail in such a case without hearing the public prosecutor."
    claim = "The court shall grant bail in such a case without hearing the public prosecutor."
    rep, _ = _run(f"<p>{claim}</p>", _pack(page), [_claim(claim, claim)])
    assert rep.claims[0].verdict == "unsupported"


def test_the_extractors_wrong_wording_does_not_prove_itself():
    wrong = "The appeal must be filed within 60 days of the order."
    rep, _ = _run(f"<p>{wrong}</p>", _pack(THIRTY, facts=[{"fact": wrong, "quote": THIRTY}]), [_claim(wrong, wrong)])
    assert rep.claims[0].verdict == "unsupported"


FACTS = "<p>Section 138 sets a 30 day notice.</p><p>The fine is Rs 5,000.</p>"


def test_no_claims_for_an_article_full_of_facts_is_a_check_that_did_not_run():
    rep, asked = _run(FACTS, _pack(THIRTY), [])
    assert not rep.checked and "listed no claims" in rep.error and len(asked) == 2


def test_no_claims_for_an_article_without_facts_is_fine():
    rep, asked = _run("<p>Write down what you need before you call.</p>", _pack(THIRTY), [])
    assert rep.checked and rep.unchecked == [] and len(asked) == 1


def test_a_skipped_fact_is_asked_about_once_more():
    a, b = _claim("Section 138 sets a 30 day notice.", "", "unsupported"), _claim("The fine is Rs 5,000.", "", "unsupported")
    rep, asked = _run(FACTS, _pack(THIRTY), [a], [b])
    assert len(rep.claims) == 2 and rep.unchecked == []
    assert "- The fine is Rs 5,000." in asked[1] and "- Section 138" not in asked[1].split("left out these sentences")[1]


def test_a_fact_nobody_checked_is_named_and_fails_the_article():
    rep, _ = _run(FACTS, _pack("Section 138 sets a 30 day notice."), [_claim("Section 138 sets a 30 day notice.", "Section 138 sets a 30 day notice.")])
    assert rep.unchecked == ["The fine is Rs 5,000."] and "1 sentence(s) not checked" in rep.summary_line()
    assert rep.panel_summary()["unchecked"] == ["The fine is Rs 5,000."]
    assert not _gate(rep).passed


@pytest.mark.parametrize("claim", [
    _claim("Reply deadline is 60 days, not 30 days", "The reply is due in 30 days.", "contradicted"),        # reworded
    _claim("File the reply in 60 days.", "The reply is due in 30 days.", "contradicted", kind="deadline"),    # unknown kind
    _claim("File the reply in 60 days.", "The reply is due in 30 days.", "Contradicted "),
])
def test_an_error_the_checker_found_is_never_dropped(claim):
    rep, _ = _run("<p>File the reply in 60 days.</p>", _pack("The reply is due in 30 days."), [claim])
    assert rep.wrong() == 1 and not _gate(rep).passed


def test_captions_and_graphics_are_checked_like_the_text():
    graphic = {"id": "g", "kind": "timeline", "title": "Appeal", "caption": "", "alt_text": "", "items": [{"label": "Day 90", "detail": "Appeal in 90 days"}]}
    rep, asked = _run("<p>Text.</p>", _pack(THIRTY), [], [_claim("Appeal in 90 days", "", "unsupported")], image_caption="Fine up to Rs 9,999",
                      visuals=[graphic])
    assert "[image caption] Fine up to Rs 9,999" in asked[0] and "[graphic 1] Appeal. Day 90 Appeal in 90 days" in asked[0]
    assert [c.claim for c in rep.claims] == ["Appeal in 90 days"]


def test_the_checker_sees_the_part_of_a_long_page_the_article_is_about():
    page = "Intro. " * 3000 + "Section 187 applies. PROVISO: provided that a minor is exempt. " + "Other. " * 3000
    pack = _pack(*[page] * 12)
    _, asked = _run("<p>Section 187 applies to everyone.</p>", pack, [_claim("Section 187 applies to everyone", "", "unsupported")])
    assert asked[0].count("PROVISO") == 12 and "part of the page left out" in asked[0] and len(asked[0]) < 95_000


def test_a_quote_from_anywhere_on_the_page_counts():
    rep, _ = _run("<p>A minor is exempt.</p>", _pack("x " * 60_000 + "A minor is exempt."), [_claim("A minor is exempt.", "A minor is exempt.")])
    assert rep.claims[0].verdict == "supported"


# -- the gate --------------------------------------------------------------------
def _gate(fact_report, score=90):
    crit = [CriterionResult(key=c.key, label=c.label, weight=c.weight, score=score, auto_score=score, ai_score=score) for c in BLOG_CRITERIA]
    rep = QualityReport(overall_score=score, threshold=75, criterion_floor=50, passed=True, status="PASSED", social_platforms={},
                        blog=SectionResult(name="Blog", score=score, criteria=crit), social=SectionResult(name="Social"))
    return apply_fact_check(rep, fact_report, QualitySettings())


@pytest.mark.parametrize("sensitive", [True, False])
@pytest.mark.parametrize(("claim", "kind", "passes"), [
    ("66% of cases are about property", "statistic", False), ("The fee is Rs 500", "amount", False), ("It takes six months", "date", False),
    ("Many firms skip training", "statistic", True), ("Start with 3 pillars", "other", True),
])
def test_a_number_no_source_gives_fails_every_topic(sensitive, claim, kind, passes):
    rep = fc.FactCheckReport(checked=True, sensitive=sensitive, claims=[fc.Claim(claim=claim, kind=kind, verdict="unsupported")])
    assert _gate(rep).passed is passes
