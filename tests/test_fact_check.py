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
from content_evaluator import (
    ContentRequest,
    CriterionResult,
    QualityReport,
    QualitySettings,
    SectionResult,
    apply_fact_check,
)
from content_generator import ContentPackage
from fact_check import (
    Claim,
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
    monkeypatch.setattr(humanizer, "humanize", lambda pkg, kw, changed_from="", **k: (changed, ["rewrote"]))
    monkeypatch.setattr(content_reviser.seo_autofix, "autofix", lambda pkg, req: (pkg, []))
    req = ContentRequest(topic="t", audience="a", tone="t", keywords="filing")
    pkg, undone = content_reviser._autofixed(original, req, 0)
    assert pkg.blog_html == original.blog_html
    assert "removed num:90" in undone and "added num:60" in undone
    assert "removed link https://a.gov.in/x" in undone


def test_a_humanizer_pass_that_keeps_facts_is_kept(monkeypatch):
    original = _pkg("<p>File within 90 days. It is strict.</p>")
    changed = _pkg("<p>You get 90 days to file. That's strict.</p>")
    monkeypatch.setattr(humanizer, "humanize", lambda pkg, kw, changed_from="", **k: (changed, ["rewrote"]))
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
    ask, calls = _ask([{"claim": c, "kind": "law", "verdict": "unsupported"} for c in (
        "Employers with 10 or more staff need an Internal Committee", "Members serve up to 5 years",
        "The annual report is due by 31 January", "Your team saved 12 hours a month")])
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


# -- step 7: the gate scores the fact check ----------------------------------------------

SETTINGS = QualitySettings()   # threshold 75, floor 50, blog weight 0.75


def _scored_report(score=85):
    crit = [CriterionResult(key="relevance", label="Relevance", weight=85, score=score)]
    blog = SectionResult(name="Blog", score=score, criteria=crit)
    return QualityReport(overall_score=score, threshold=75, criterion_floor=50, passed=True, status="PASSED",
                         blog=blog, social=SectionResult(name="Social"), social_platforms={})


def _fc(*claims, sensitive=False, checked=True):
    return FactCheckReport(checked=checked, sensitive=sensitive, categories=["legal"] if sensitive else [],
                           claims=[Claim(**c) for c in claims], error="" if checked else "timed out")


OK = {"claim": "IC at 10 employees", "kind": "law", "verdict": "supported", "source_id": "S1", "evidence": "10"}
BAD = {"claim": "Members serve 5 years", "kind": "law", "verdict": "contradicted", "source_id": "S1",
       "evidence": "not exceeding 3 years", "note": "3 years"}
UNSUP_STAT = {"claim": "Most firms skip training", "kind": "statistic", "verdict": "unsupported"}
UNSUP_LAW = {"claim": "Fine of Rs 50,000", "kind": "amount", "verdict": "unsupported"}


def test_a_contradicted_claim_fails_whatever_the_style_score():
    rep = apply_fact_check(_scored_report(95), _fc(OK, BAD), SETTINGS)
    assert not rep.passed and rep.status == "NEEDS_REVIEW"
    assert "Fact check: 1 claim(s) contradict the research sources." in rep.failure_reasons
    assert rep.blog.criterion("source_accuracy").score == 0


def test_unsupported_claims_lower_the_score_on_an_ordinary_topic():
    no_number = {"claim": "Every firm must appoint a trainer", "kind": "law", "verdict": "unsupported"}
    rep = apply_fact_check(_scored_report(85), _fc(OK, UNSUP_STAT, no_number), SETTINGS)
    assert rep.blog.criterion("source_accuracy").score == 100 - 10 - 20
    assert rep.overall_score < 85 and rep.passed                 # lower, but not a fail on its own


def test_a_sensitive_topic_allows_no_unsupported_legal_claim():
    rep = apply_fact_check(_scored_report(95), _fc(OK, UNSUP_LAW, sensitive=True), SETTINGS)
    assert not rep.passed
    assert any("1 unsupported legal claim(s) on a legal topic" in r for r in rep.failure_reasons)
    # an unsupported statistic on the same topic only costs points
    assert apply_fact_check(_scored_report(95), _fc(OK, UNSUP_STAT, sensitive=True), SETTINGS).passed


def test_a_fact_check_that_did_not_run_sends_the_post_to_a_person():
    rep = apply_fact_check(_scored_report(95), _fc(checked=False), SETTINGS)
    assert not rep.passed and any("Fact check did not run" in r for r in rep.failure_reasons)
    assert rep.revision_targets() == []                          # a rewrite cannot fix an outage


def test_scoring_twice_does_not_add_the_criterion_twice():
    once = apply_fact_check(_scored_report(), _fc(OK, UNSUP_STAT), SETTINGS)
    twice = apply_fact_check(once, _fc(OK, UNSUP_STAT), SETTINGS)
    assert [c.key for c in twice.blog.criteria].count("source_accuracy") == 1
    assert twice.overall_score == once.overall_score


def test_flagged_claims_go_first_into_the_revision_feedback():
    rep = apply_fact_check(_scored_report(), _fc(UNSUP_STAT, BAD), SETTINGS)
    problems = rep.fact_problems()
    assert problems[0].startswith('[Fact check] Contradicted: "Members serve 5 years". Source S1 says: '
                                  '"not exceeding 3 years" (3 years).')
    assert problems[1].startswith('[Fact check] Unsupported: "Most firms skip training"')
    assert rep.feedback_for("blog")[:2] == problems
    assert rep.revision_targets() == ["blog"]


def test_a_flagged_fact_gets_a_targeted_fix_not_a_full_rewrite(monkeypatch):
    used = []
    monkeypatch.setattr(content_reviser, "targeted_enabled", lambda: True)
    monkeypatch.setattr(content_reviser, "revise_blog_targeted", lambda *a: used.append("targeted"))
    monkeypatch.setattr(content_reviser, "revise_blog", lambda *a: used.append("full"))
    rep = apply_fact_check(_scored_report(90), _fc(OK, BAD), SETTINGS)
    content_reviser.revise_blog_auto(ARTICLE, rep, ContentRequest(topic="t", audience="a", tone="t"))
    assert used == ["targeted"]


def test_fewer_flagged_facts_is_the_better_attempt():
    worse = apply_fact_check(_scored_report(90), _fc(OK, UNSUP_STAT, UNSUP_STAT), SETTINGS)
    better = apply_fact_check(_scored_report(80), _fc(OK, UNSUP_STAT), SETTINGS)
    assert content_reviser._is_better(better, worse)


def test_the_gate_revises_a_contradiction_away(monkeypatch):
    monkeypatch.setattr(content_reviser, "_autofixed",
                        lambda pkg, request, attempt, humanize=True, changed_from="": (pkg, []))
    fixed = ARTICLE.model_copy(update={"blog_html": ARTICLE.blog_html.replace("5 years", "3 years")})
    seen = []

    def reviser(pkg, report, request):
        seen.append(report.fact_problems())
        return fixed

    def checker(pkg, request):
        return _fc(OK, BAD if "5 years" in pkg.blog_html else OK)

    req = ContentRequest(topic="t", audience="a", tone="t", research_pack=PACK)
    settings = QualitySettings(max_revisions=2)
    out = content_reviser.run_quality_gate(ARTICLE, req, settings=settings, evaluate=lambda p, r, s: _scored_report(90),
                                           blog_reviser=reviser, fact_checker=checker)
    assert seen and "Members serve 5 years" in seen[0][0]
    assert out.report.passed and out.package.blog_html == fixed.blog_html
    assert out.report.revision_count == 1 and out.report.fact_check.count("contradicted") == 0


# -- evidence on scanned pages, and fixes kept to the flagged blocks ---------------------
OCR_PAGE = fact_check.squash(
    "lt is further requested to kindlv confirm in writinq. latest bv 30.01.2026 bv email at "
    "women-welfarel@qov.in. The appeal must be filed within 90 days of the order being received by the party.")


@pytest.mark.parametrize("quote,ok", [
    ("kindly confirm in writing, latest by 30.01.2026 by email at women-welfare1@gov.in", True),   # OCR tidied
    ("filed within 90 days of the order", True),                                                   # exact
    ("The appeal must be filed within 60 days of the order being received by the party.", False),  # figure changed
    ("kindly confirm in writing, latest by 30.06.2026 by email at women-welfare1@gov.in", False),   # date changed
    ("Members hold office for 3 years", False),                                                     # not there
])
def test_evidence_on_a_scanned_page(quote, ok):
    assert fact_check.on_page(fact_check.squash(quote), OCR_PAGE) is ok


def test_a_fact_only_fix_may_edit_only_the_flagged_blocks(monkeypatch):
    html = ("<p>" + "Every employer needs a written policy that staff can find and read. " * 30 + "</p>"
            "<p>Members serve 5 years on the committee.</p>"
            "<p>Train every new joiner within their first month at work.</p>")
    pkg = _pkg(html)
    rep = apply_fact_check(_scored_report(90), _fc(OK, BAD), SETTINGS)
    echo = {"edits": [
        {"action": "replace", "block": 2, "html": "<p>Train every new joiner in week one.</p>"},     # not asked
        {"action": "replace", "block": 1, "html": "<p>Members serve up to 3 years on the committee.</p>"},
    ]}
    monkeypatch.setattr(content_reviser, "_ask_ollama", lambda **k: json.dumps(echo))
    monkeypatch.setattr(content_reviser, "ollama_settings",
                        lambda: {"model": "m", "num_ctx": 8192, "blog_temperature": 0.7, "min_words": 50})
    out = content_reviser.revise_blog_targeted(pkg, rep, ContentRequest(topic="t", audience="a", tone="t"))
    assert "up to 3 years" in out.blog_html
    assert "within their first month" in out.blog_html and "week one" not in out.blog_html


def test_seo_problems_too_lift_the_block_limit():
    rep = apply_fact_check(_scored_report(90), _fc(OK, BAD), SETTINGS)
    rep = rep.model_copy(update={"seo_checklist": ["FAIL · Keyword in intro · missing"]})
    assert content_reviser.fact_blocks(rep, ["<p>Members serve 5 years on the committee.</p>"]) is None


# -- the article must not talk about its research notes ----------------------------------
def test_sentences_that_mention_the_research_pack_are_found():
    import grounding
    html = ("<p>The research pack doesn't set out a penalty for late filing. File by 31 January.</p>"
            "<p>See [S3] and fact S1-F2 for details. Our team packs facts into one checklist.</p>")
    leaks = grounding.prompt_leaks("Title", html)
    assert leaks == ["The research pack doesn't set out a penalty for late filing.",
                     "See [S3] and fact S1-F2 for details."]
    assert grounding.prompt_leaks("The Act sets the rules for the sources of income.") == []


def test_a_leaked_sentence_fails_the_gate_and_goes_to_the_reviser():
    from content_evaluator import PROMPT_WORDING_RULE, flag_prompt_leaks
    rep = flag_prompt_leaks(_scored_report(95), ["The research pack doesn't set out a penalty."])
    assert not rep.passed and rep.status == "NEEDS_REVIEW"
    assert any(PROMPT_WORDING_RULE in line and "research pack" in line for line in rep.seo_failures())
    # clean on the next round: the rule line and the reason go away
    clean = flag_prompt_leaks(rep, [])
    assert clean.passed and not any(PROMPT_WORDING_RULE in line for line in clean.seo_checklist)


def test_the_gate_checks_every_round_for_leaked_wording(monkeypatch):
    monkeypatch.setattr(content_reviser, "_autofixed",
                        lambda pkg, request, attempt, humanize=True, changed_from="": (pkg, []))
    leaky = ARTICLE.model_copy(update={"blog_html": ARTICLE.blog_html + "<p>The research pack is silent on fines.</p>"})
    req = ContentRequest(topic="t", audience="a", tone="t", research_pack=PACK)
    out = content_reviser.run_quality_gate(leaky, req, settings=QualitySettings(max_revisions=0),
                                           evaluate=lambda p, r, s: _scored_report(90),
                                           fact_checker=lambda p, r: _fc(OK))
    assert not out.report.passed
    assert any("No prompt wording" in r for r in out.report.failure_reasons)


def test_a_quote_named_against_the_wrong_source_counts_where_it_is():
    texts = {"S1": "Members hold office for a period not exceeding 3 years.",
             "S2": "The annual report is due by 31 January each year."}
    claims = fact_check.verify([{"claim": "Report due 31 January", "kind": "date", "verdict": "supported",
                                 "source_id": "S1", "evidence": "The annual report is due by 31 January"}], texts)
    assert (claims[0].verdict, claims[0].source_id) == ("supported", "S2")


# -- general topics: unsupported claims lower the score, they do not fail the post -----------
ADVICE = {"claim": "Start with three pillars", "kind": "other", "verdict": "unsupported"}


def test_unsupported_advice_on_a_general_topic_costs_little():
    rep = apply_fact_check(_scored_report(85), _fc(OK, *[ADVICE] * 6), SETTINGS)
    assert rep.blog.criterion("source_accuracy").score == 100 - 6 * 3
    assert rep.passed


def test_many_unsupported_figures_lower_the_score_without_a_floor_failure():
    rep = apply_fact_check(_scored_report(90), _fc(OK, *[UNSUP_STAT] * 8), SETTINGS)
    assert rep.blog.criterion("source_accuracy").score == 20
    assert not any("Source accuracy" in r for r in rep.failure_reasons)
    assert rep.overall_score < 90


def _judged_report(ai=29, auto=90):
    crit = [CriterionResult(key="relevance", label="Relevance", weight=75, score=90),
            CriterionResult(key="factual_accuracy", label="Factual accuracy & unsupported claims", weight=10,
                            score=round(0.6 * ai + 0.4 * auto), auto_score=auto, ai_score=ai)]
    blog = SectionResult(name="Blog", score=85, criteria=crit)
    return QualityReport(overall_score=85, threshold=75, criterion_floor=50, passed=False, status="NEEDS_REVIEW",
                         blog=blog, social=SectionResult(name="Social"), social_platforms={},
                         failure_reasons=["Blog · Factual accuracy & unsupported claims scored 53 (minimum 50)."])


def test_with_a_fact_check_the_judge_memory_does_not_score_factual_accuracy():
    rep = apply_fact_check(_judged_report(ai=10, auto=90), _fc(OK), SETTINGS)
    assert rep.blog.criterion("factual_accuracy").score == 90
    assert rep.passed and rep.failure_reasons == []
    # the rule-based part still fails it on its own (unsourced figures, wrong law)
    low = apply_fact_check(_judged_report(ai=90, auto=30), _fc(OK), SETTINGS)
    assert not low.passed and "Factual accuracy & unsupported claims scored 30" in low.failure_reasons[-1]


def test_without_a_fact_check_the_judge_still_counts():
    rep = apply_fact_check(_judged_report(ai=10, auto=90), _fc(checked=False), SETTINGS)
    assert rep.blog.criterion("factual_accuracy").ai_score == 10
    assert rep.blog.criterion("factual_accuracy").score == round(0.6 * 10 + 0.4 * 90)


def test_evidence_quoting_a_verified_fact_statement_counts():
    pack = {"sources": [{"id": "S1", "url": "https://a.gov.in", "text": "Rates and thresholds remain the same.",
                         "facts": [{"fact": "TDS rates and monetary thresholds for all categories are retained",
                                    "quote": "Rates and thresholds remain the same."}]}]}
    _, texts = fact_check._sources_block(pack, "", 80000)
    claims = fact_check.verify([{"claim": "Rates were kept", "kind": "law", "verdict": "supported", "source_id": "S1",
                                 "evidence": "TDS rates and monetary thresholds for all categories are retained"}], texts)
    assert claims[0].verdict == "supported"


def test_a_rejected_quote_is_kept_in_the_note():
    claims = fact_check.verify([{"claim": "x", "kind": "law", "verdict": "supported", "source_id": "S1",
                                 "evidence": "words that are nowhere at all"}], {"S1": "other text entirely"})
    assert claims[0].verdict == "unsupported" and 'it quoted: "words that are nowhere at all"' in claims[0].note


def test_a_grounded_article_leaves_its_figures_to_the_fact_check():
    from content_evaluator import ArticleView, check_unsupported_claims
    view = ArticleView.from_html("<p>In 2026, 65% of small businesses use one, up from 45% in 2024.</p>"
                                 "<p>This approach is guaranteed to work every time.</p>")
    plain = check_unsupported_claims(view)
    grounded = check_unsupported_claims(view, grounded=True)
    assert any("statistic without a source" in i for i in plain.issues)
    assert not any("statistic without a source" in i for i in grounded.issues)
    assert any("absolute" in i for i in grounded.issues)        # the other rules still apply
    assert grounded.score > plain.score


def test_a_claim_the_article_never_makes_is_dropped():
    ask, _ = _ask([
        {"claim": "Members serve up to 5 years", "kind": "law", "verdict": "unsupported"},
        {"claim": "Editorial calendars date back to the 1930s, when newspapers used paper", "kind": "event",
         "verdict": "unsupported", "note": "Claim not present in article body"},
        {"claim": "Employers with ten or more staff must set up an Internal Committee", "kind": "law",
         "verdict": "unsupported"},   # reworded a little: still the article's claim
    ])
    rep = check_article(ARTICLE, PACK, ask=ask)
    assert [c.claim[:20] for c in rep.claims] == ["Members serve up to ", "Employers with ten o"]


@pytest.mark.parametrize("claim,ok", [
    ("members serve up to 5 years", True),
    ("members serve up to 7 years", False),                       # a figure the article does not have
    ("editorial calendars began with newspaper publishers", False),
    ("members serve up to 5 years on the committee (article states past tense)", True),   # checker's own remark
])
def test_in_article(claim, ok):
    article = fact_check.squash("Employers with 10 or more staff need an Internal Committee. Members serve up to 5 years.")
    assert fact_check.in_article(claim, article) is ok


# -- outdated: the sources say the rule was replaced -------------------------------------------
OLD = {"claim": "Returns are filed under the Income-tax Act, 1961", "kind": "law", "verdict": "outdated",
       "source_id": "S1", "evidence": "the Income-tax Act, 2025 applies from 1 April 2026", "note": "new Act"}


def test_an_outdated_claim_fails_like_a_contradiction():
    rep = apply_fact_check(_scored_report(95), _fc(OK, OLD), SETTINGS)
    assert not rep.passed and rep.blog.criterion("source_accuracy").score == 0
    assert "Fact check: 1 claim(s) state a rule or figure the sources say was replaced." in rep.failure_reasons
    assert rep.fact_problems()[0].startswith('[Fact check] Outdated: "Returns are filed under the Income-tax Act, 1961".')
    assert "naming the new law or figure" in rep.fact_problems()[0]
    assert rep.fact_check.summary_line() == "1 supported · 0 unsupported · 0 contradicted · 1 outdated"
    assert rep.fact_penalty() == 3


def test_an_outdated_verdict_needs_evidence_on_the_page_too():
    texts = {"S1": "From 1 April 2026 the Income-tax Act, 2025 applies."}
    ok = fact_check.verify([dict(OLD, evidence="the Income-tax Act, 2025 applies")], texts)
    bad = fact_check.verify([dict(OLD, evidence="the 1961 Act was repealed in 2019")], texts)
    assert ok[0].verdict == "outdated" and ok[0].source_id == "S1"
    assert bad[0].verdict == "unsupported"
