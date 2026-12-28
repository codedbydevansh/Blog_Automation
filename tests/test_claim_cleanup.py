"""Nothing the sources do not back reaches the reviewer (src/claim_cleanup.py), and what the fact check could not see before:
graphics, final orders, wrong case names, replaced labour laws. Cases from the articles of 21-24 December 2026. Fakes only."""
import json
from datetime import date

import pytest

import authorities
import claim_cleanup as cc
import content_reviser as cr
import fact_check as fc
import legal_checks
import research
import visuals as vis
from content_evaluator import QualityReport, QualitySettings, SectionResult
from content_generator import ContentPackage

FALSE = "The High Court gave the mother three days a week."
TRUE = "The Supreme Court gave the father visits on Tuesday, Thursday and Saturday."


def spec(id="orders", kind="cards", items=None, title="How to enforce a visitation order", caption="The usual order of steps."):
    items = items or [{"label": "File an execution petition", "detail": "In the Family Court that passed the order"},
                      {"label": "Sixty-day disposal target", "detail": "Under the Section 26 proviso"}]
    return {"id": id, "kind": kind, "title": title, "alt_text": "Steps to enforce a visitation order", "caption": caption, "items": items}


def pkg(html, visuals=(), **over):
    return ContentPackage(**{"blog_title": "Visitation rights in India", "seo_title": "Visitation rights", "estimated_ai_cost": "", "linkedin_post": "", "x_post": "",
                             "instagram_caption": "", "blog_html": html, "visuals": list(visuals), "focus_keyword": "visitation rights",
                             "meta_description": "Visitation rights in India: how courts set visits and how you enforce an order.", **over})


def claim(text, verdict="unsupported", kind="law", **k):
    return fc.Claim(claim=text, verdict=verdict, kind=kind, **k)


def rep(*claims, **k):
    return fc.FactCheckReport(checked=True, sensitive=True, claims=list(claims), **k)


REST = "".join(f"<p>{TRUE[:-1]} in case number {n}. Keep a dated log of every visit that is refused by the other parent.</p>" for n in range(4))


@pytest.mark.parametrize("verdict", ["unsupported", "contradicted", "outdated", "misattributed", "superseded"])
@pytest.mark.parametrize("kind", ["law", "other", "statistic"])
def test_every_flagged_claim_goes_and_the_rest_stays(verdict, kind):
    out = cc.clean(pkg(f"<h2>Schedules</h2><p>{TRUE} {FALSE} Ask for fixed times.</p>{REST}"), rep(claim(FALSE, verdict, kind), claim(TRUE, "supported")))
    assert out.package.blog_html.startswith(f"<h2>Schedules</h2><p>{TRUE} Ask for fixed times.</p>")
    assert out.sentences == [FALSE] and out.report.flagged() == [] and out.report.count("supported") == 1
    assert out.report.removed == [FALSE] and out.report.panel_summary()["removed"] == [FALSE]


def test_a_sentence_that_leans_on_the_removed_one_goes_with_it():
    html = f"<p>{TRUE} {FALSE} It also fixed the hours. Ask for fixed times.</p>{REST}"
    assert cc.clean(pkg(html), rep(claim(FALSE))).package.blog_html.startswith(f"<p>{TRUE} Ask for fixed times.</p>")


def test_a_shortened_or_joined_claim_is_found():
    html = f"<p>In a Goa matter, the High Court gave the mother (<a href=\"https://x.in/1\">order</a>) at least three days in every week. {TRUE}</p>{REST}"
    out = cc.clean(pkg(html), rep(claim("the High Court gave the mother at least three days in every week")))
    assert "Goa" not in out.package.blog_html and TRUE in out.package.blog_html and out.left == []


@pytest.mark.parametrize("html, gone", [
    (f"<p>These steps matter:</p><ul><li>{FALSE}</li></ul>{REST}", ["These steps", "<ul>"]),
    (f"<ul><li><strong>Schedule.</strong> {FALSE}</li><li>Keep a log.</li></ul>{REST}", ["Schedule."]),
    (f"{REST}<h2>FAQs</h2><h3>How often can a mother visit?</h3><p>{FALSE}</p><h3>Next?</h3><p>Ask the court.</p>", ["How often"]),
    (f"{REST}<h2>What courts order</h2><p>{FALSE}</p>", ["What courts order"]),
    (f"<table><thead><tr><th>Court</th><th>Order</th></tr></thead><tbody><tr><td>High Court</td><td>{FALSE}</td></tr></tbody></table>{REST}", ["<table>"]),
])
def test_nothing_is_left_hanging(html, gone):
    out = cc.clean(pkg(html), rep(claim(FALSE))).package.blog_html
    assert FALSE not in out and not [g for g in gone if g in out] and "case number 3" in out


def test_one_table_row_goes_the_others_stay():
    html = f"<table><tr><th>Court</th><th>Order</th></tr><tr><td>Goa</td><td>{FALSE}</td></tr><tr><td>Delhi</td><td>Two Saturdays a month</td></tr></table>{REST}"
    out = cc.clean(pkg(html), rep(claim(FALSE))).package.blog_html
    assert "Goa" not in out and "Two Saturdays" in out and "<th>Order</th>" in out


@pytest.mark.parametrize("c", [claim("Sixty-day disposal target: Under the Section 26 proviso"), claim("60-day target applies to visits", where="graphic orders")])
def test_a_graphic_with_a_flagged_line_is_not_drawn(c):
    out = cc.clean(pkg(f"{REST}<p>[[visual:orders]]</p><p>Ask the court.</p>", [spec()]), rep(c))
    assert out.graphics == ["orders"] and out.package.visuals == [] and "[[visual" not in out.package.blog_html and out.report.flagged() == []


def test_a_graphic_that_shows_a_removed_figure_goes_too():
    bar = spec("days", "stats", [{"label": "45 days", "detail": "To answer"}, {"label": "3 days", "detail": "A week"}], title="Figures", caption="")
    html = f"{REST}<p>The answer is due in 45 days from service on every party. The father visits 3 days a week.</p><p>[[visual:days]]</p>"
    out = cc.clean(pkg(html, [bar]), rep(claim("The answer is due in 45 days from service on every party")))
    assert out.graphics == ["days"] and "[[visual" not in out.package.blog_html


def test_the_meta_description_is_rebuilt_from_checked_text():
    p = pkg(f"<p>Visitation rights let a parent meet a child who lives with the other parent, on the days the court fixes.</p>{REST}", meta_description=FALSE)
    meta = cc.clean(p, rep(claim(FALSE))).package.meta_description
    assert "three days a week" not in meta and meta.startswith("Visitation rights let a parent meet") and len(meta) <= 160


def test_an_article_without_sources_is_not_trimmed_to_a_stub():
    claims = [claim(f"Rule number {n} says the parent must register the visit at the police station") for n in range(9)]
    p = pkg("".join(f"<p>{c.claim}.</p>" for c in claims) + "<p>Ask the court.</p>")
    out = cc.clean(p, rep(*claims))
    assert out.too_much and out.package is p


def test_scope_date_and_notice_are_no_claims():
    for t in ("Last updated: 24 December 2026", "It doesn't cover the Special Marriage Act, 1954.", "This article is general information, not legal advice.",
              "The guide covers the Hindu Marriage Act, 1955."):
        assert fc.not_a_claim(t)
    assert not fc.not_a_claim(FALSE) and not fc.not_a_claim("Section 26 covers custody orders.")


def quality_report():
    return QualityReport(overall_score=85, threshold=75, criterion_floor=50, passed=True, status="PASSED", blog=SectionResult(name="Blog", score=85),
                         social=SectionResult(name="Social"), social_platforms={}, failure_reasons=[])


# -- the gate ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("passes", [True, False])
def test_the_gate_always_cleans_passed_or_not(monkeypatch, passes):
    monkeypatch.setattr(cr, "_autofixed", lambda p, *a, **k: (p, []))
    checks = []

    def check(p, request):
        checks.append(p.blog_html)
        return rep(claim(FALSE, kind="other" if passes else "law"), claim(TRUE, "supported"))
    html = f"<p>{TRUE} {FALSE}</p>{REST}<p>[[visual:orders]]</p>"
    out = cr.run_quality_gate(pkg(html, [spec()]), cr.ContentRequest(topic="Visitation rights", audience="Parents", tone="Plain", research_pack={"sources": [{"id": "S1", "url": "https://api.sci.gov.in/9.pdf"}]}), QualitySettings(max_revisions=0),
                              evaluate=lambda p, *a: quality_report(), fact_checker=check)
    assert FALSE not in out.package.blog_html and TRUE in out.package.blog_html and out.report.passed
    assert out.report.fact_check.flagged() == [] and len(checks) == 1          # no second (paid) check: removing text adds no claim


# -- what the checker sees ------------------------------------------------------------------------------------------------
def test_the_checker_reads_every_graphic():
    block = fc._article_block(pkg(f"{REST}<p>[[visual:orders]]</p>", [spec(), spec("unplaced")]))
    assert "[graphic orders] a cards" in block and "Sixty-day disposal target: Under the Section 26 proviso" in block and "unplaced" not in block
    assert "[graphic ...]" in fc.SYSTEM and "final order" in fc.SYSTEM


def test_a_judgment_is_read_to_its_end():
    text = "Roxann Sharma v. Arun Sharma. " + "The High Court gave the mother three days in a week. " * 900 + "We transfer the custody to the mother; the father visits on Tuesday."
    assert research.with_ending(text, 20000).endswith("the father visits on Tuesday.") and len(research.with_ending(text, 20000)) < 20100
    assert fc.passages(text, FALSE, 4000, ending=True).endswith("the father visits on Tuesday.") and len(fc.passages(text, FALSE, 4000, ending=True)) <= 4100
    source = {"id": "S1", "url": "https://sci.gov.in/1", "authority": "supreme_court", "text": text, "facts": []}
    assert "father visits on Tuesday" in fc._sources_block({"sources": [source] * 1}, "", 4000)[0]


KORWATE = {"id": "S1", "url": "https://api.sci.gov.in/jonew/judis/36841.pdf", "title": "Shyamrao Maroti Korwate v. Deepak Kisanrao Tekam", "text": "Shyamrao Maroti Korwate versus Deepak Kisanrao Tekam", "facts": []}


@pytest.mark.parametrize("html, verdicts", [
    ('<a href="https://api.sci.gov.in/jonew/judis/36841.pdf">Gaurav Nagpal v. Sumedha Nagpal</a>', ["misattributed"]),
    ('<a href="https://api.sci.gov.in/jonew/judis/36841.pdf"><em>Shyamrao Korwate v. Deepak Tekam</em></a>', []),
    ("<em>Gaurav Nagpal v. Sumedha Nagpal</em>", ["unsupported"]), ("<em>Korwate v. Tekam</em>", []),
    ('<a href="https://bakshiandassociates.com/a">Court v. tribunal</a>', ["unsupported"]), ("<em>State of Haryana v. Kumar</em>", [])])
def test_a_case_is_named_as_its_own_page_names_it(html, verdicts):
    found = fc.wrong_case_names(f"<p>In {html} the court decided.</p>", {"sources": [KORWATE]})
    assert [c.verdict for c in found] == verdicts and all(c.is_legal for c in found)


# -- graphics --------------------------------------------------------------------------------------------------------------
def test_a_chart_compares_one_period():
    items = [{"label": "Once a month (Allahabad HC)", "value": 1}, {"label": "Three days a week (Goa)", "value": 3}]
    assert vis.usable_specs([spec("f", "bar", items)]) == []
    same = [{"label": "Two visits a month", "value": 2}, {"label": "Three visits a month", "value": 3}]
    assert len(vis.usable_specs([spec("f", "bar", same), spec("g", "bar", [{"label": "Court fee", "value": 200}, {"label": "Annual fee", "value": 500}])])) == 2


# -- current law -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, code", [
    ("Section 10 of the Industrial Disputes Act, 1947 lets the government refer the dispute.", "Industrial Relations Code"),
    ("The Minimum Wages Act, 1948 fixes the rate.", "Code on Wages"), ("Gratuity is due under the Payment of Gratuity Act, 1972.", "Social Security"),
    ("The Contract Labour (Regulation and Abolition) Act, 1970 applies.", "Occupational Safety"), ("The Factories Act, 1948 sets the hours.", "Occupational Safety")])
def test_a_replaced_labour_law_is_not_the_law_of_today(text, code):
    assert code in legal_checks.replaced_law(text)
    assert [f for f in legal_checks.check([text]) if f.key.startswith("labour_")]
    assert fc.apply_replaced_law([claim(text, "supported", source_id="S1", evidence="x")], text)[0].verdict == "outdated"


@pytest.mark.parametrize("text", [
    "The Industrial Relations Code, 2020 replaced the Industrial Disputes Act, 1947.", "Under Section 53 of the Industrial Relations Code, 2020 a worker may apply.",
    "The Employees' Provident Funds Act, 1952 still applies.", "For a dispute before 21 November 2025, the Industrial Disputes Act, 1947 applies."])
def test_the_current_law_and_the_history_pass(text):
    assert not legal_checks.replaced_law(text)


def test_the_acts_are_checked_for_repeal_in_place_of_the_amendment_search():
    plan = research.LegalSearchPlan(statutes=[{"act": "Industrial Disputes Act, 1947", "section": "10"}, {"act": "Industrial Disputes Act, 1947", "section": "2A"}])
    cfg, today = research.load_config(), date(2026, 12, 29)
    found = research.legal_searches("Industrial dispute", [], plan, cfg, today)
    assert [(p.query, p.start_date) for p in found if "repealed" in p.query] == [("Industrial Disputes Act, 1947 repealed replaced amended in force 2026", None)]
    assert len([p for p in found if p.query_set == "current"]) == len([p for p in research.legal_searches("x", [], research.LegalSearchPlan(), cfg, today) if p.query_set == "current"]) == 2


# -- left over from the official-sources work ------------------------------------------------------------------------------
def test_an_office_plan_cut_short_is_asked_again_and_the_city_gives_the_state():
    replies = ['{"states": ["Hary', json.dumps({"states": [], "searches": ["Haryana revenue department certified copy"]})]
    searches, states = research.practice_searches("Property papers", [], "Buyers in Faridabad and Noida", lambda *a: replies.pop(0), research.GroundingConfig(**{**research.load_config().__dict__, "official_page_searches": 5}))
    assert states == {"haryana", "uttar pradesh"} and [s.query for s in searches] == ["Haryana revenue department certified copy"]


@pytest.mark.parametrize("text, section, ok", [("section 17(1)(b) of the act", "17(1)(b)", True), ("section 13(1) of the act", "13(1)", True), ("sections 9 and 10 of the act", "9 and 10", True),
                                               ("section 9 of the act", "9 and 10", False), ("section 170 of the act", "17", False), ("section 17 of the act", "17", True)])
def test_a_section_is_found_as_articles_write_it(text, section, ok):
    assert authorities._section_ok(text, section) is ok


# -- what the AI checker marked "supported" (the saved checks of December 2026) ---------------------------------------------
GOA = ("Roxann Sharma appellant versus Arun Sharma respondent. The learned Civil Judge heard the parties. " + "Facts of the case follow here in detail. " * 60
       + "The learned Single Judge directed that the custody would continue with the father and the mother would have visitation rights for at least 3 days in a week. "
       + "Reasons on the law of guardianship are given at length. " * 120
       + "We set aside the impugned order and transfer the custody to the mother. The father shall have visitation rights on every Tuesday. The appeals are allowed. New Delhi. J.")
GOA_PACK = {"sources": [{"id": "S1", "url": "https://api.sci.gov.in/1.pdf", "authority": "supreme_court", "title": "", "text": GOA, "facts": []}]}
UNDER_APPEAL = "the mother would have visitation rights for at least 3 days in a week"


@pytest.mark.parametrize("text, evidence, verdict", [
    ("In a Goa matter the father kept custody and the mother got three days a week.", UNDER_APPEAL, "superseded"),
    ("The Supreme Court set aside an order that gave the mother three days a week.", UNDER_APPEAL, "supported"),
    ("The father shall have visitation rights on every Tuesday.", "The father shall have visitation rights on every Tuesday", "supported"),
    ("The Supreme Court held that custody follows welfare.", UNDER_APPEAL, "supported")])
def test_an_order_the_same_judgment_changed_is_not_the_result(text, evidence, verdict):
    c = fc.apply_final_order([claim(text, "supported", source_id="S1", evidence=evidence)], GOA_PACK)[0]
    assert c.verdict == verdict and ("changed at the end" in c.note) is (verdict == "superseded")


def test_a_case_quoted_in_a_later_judgment_may_be_linked_there():
    page = "Hitesh Bhatnagar appellant versus Deepa Bhatnagar respondent. " + "Facts. " * 400 + "In Sureshta Devi v. Om Prakash this Court held that consent must continue until the decree is passed. " + "More. " * 900
    pack = {"sources": [{"id": "S1", "url": "https://api.sci.gov.in/1.pdf", "authority": "supreme_court", "title": "CIVIL APPEAL", "text": page, "facts": []}]}
    html = '<p>In <a href="https://api.sci.gov.in/1.pdf">Sureshta Devi v. Om Prakash</a>, consent must continue until the decree.</p>'
    rests = claim("In Sureshta Devi v. Om Prakash, consent must continue until the decree", "supported", source_id="S1", evidence="consent must continue until the decree is passed")
    assert fc.wrong_case_names(html, pack, [rests]) == []
    assert [c.verdict for c in fc.wrong_case_names(html, pack, [])] == ["misattributed"]


def test_a_time_limit_is_drawn_for_what_it_is_set_for():
    article = ("<p>The proviso requires an application about maintenance and education pending the main proceeding to be disposed of within sixty days of service on the "
               "respondent. A certified copy of a registered deed takes 7 days at the Sub-Registrar.</p>")
    wrong = vis.VisualSpec(**spec("t", "timeline", [{"label": "Step 1", "detail": "Interim visitation application filed"}, {"label": "Step 2", "detail": "Sixty days disposal target"},
                                                  {"label": "Step 3", "detail": "Hearing"}], title="How an enforcement application moves"))
    right = vis.VisualSpec(**spec("s", "stats", [{"label": "7 days", "detail": "Certified copy of a registered deed at the Sub-Registrar"}, {"label": "7 days", "detail": "Certified copy of a registered deed"}],
                                  title="Time limits", caption=""))
    with vis.for_topic(sensitive=True):
        assert not vis.limits_in_context(wrong, article) and vis.limits_in_context(right, article)
    assert vis.limits_in_context(wrong, article)            # ordinary topics as before


def test_an_article_on_a_replaced_act_is_not_kept(monkeypatch):
    monkeypatch.setattr(cr, "_autofixed", lambda p, *a, **k: (p, []))
    act = "<p>The Industrial Disputes Act, 1947 applies. The Industrial Disputes Act sets the steps. See the Industrial Disputes Act.</p>"
    rules = [f"Section {n} lets the workman apply to the labour court within a fixed number of days" for n in range(2, 12)]
    html = act + "".join(f"<p>{r}.</p>" for r in rules)
    claims = fc.by_rule([claim(r, "supported", source_id="S1", evidence="x") for r in rules], html, {"sources": []})
    assert {c.verdict for c in claims} == {"outdated"} and "Industrial Relations Code" in claims[0].note
    with pytest.raises(research.ResearchError, match="Industrial Relations Code"):
        cr.run_quality_gate(pkg(html), cr.ContentRequest(topic="t", audience="a", tone="t", research_pack={"sources": [{"id": "S1", "url": "https://api.sci.gov.in/9.pdf"}]}), QualitySettings(max_revisions=0),
                            evaluate=lambda p, *a: quality_report(), fact_checker=lambda p, r: rep(*claims))


def test_a_claim_over_two_sentences_takes_both():
    html = f"<p>In a Goa matter, the father kept custody of the child. The mother still got frequent visits (<a href=\"https://x.in/1\">judgment</a>). {TRUE}</p>{REST}"
    out = cc.clean(pkg(html), rep(claim("In a Goa matter, the father kept custody of the child. The mother still got frequent visits"))).package.blog_html
    assert "Goa" not in out and "frequent visits" not in out and TRUE in out


# -- no paid call is added --------------------------------------------------------------------------------------------------
def test_the_clean_up_scores_with_the_marks_the_judge_already_gave(monkeypatch):
    import content_evaluator as ce
    monkeypatch.setattr(cr, "_autofixed", lambda p, *a, **k: (p, []))
    calls = []

    def judge(system, user, schema, settings):
        calls.append(1)
        return json.dumps({k: ({"score": 88, "issues": [], "suggestions": []}) for k in ce.BlogJudgement.model_fields})
    out = cr.run_quality_gate(pkg(f"<p>{TRUE} {FALSE}</p>{REST}"), cr.ContentRequest(topic="Visitation rights", audience="a", tone="t", research_pack={"sources": [{"id": "S1", "url": "https://api.sci.gov.in/9.pdf"}]}),
                              QualitySettings(max_revisions=0), evaluate=lambda p, r, s: ce.evaluate_content(p, r, s, judge=judge),
                              fact_checker=lambda p, r: rep(claim(FALSE, kind="other"), claim(TRUE, "supported")))
    assert FALSE not in out.package.blog_html and out.report.ai_judge_available and len(calls) == 1


def test_research_asks_the_model_nothing_more():
    cfg = research.load_config()
    assert cfg.official_page_searches == 0 and cfg.legal_max_sources == 12
    assert research.practice_searches("Property papers in Faridabad", [], "", lambda *a: pytest.fail("asked the model"), cfg) == ([], {"haryana"})


def test_a_judgment_cut_short_by_the_search_is_known():
    assert research.ends_with_order(GOA) and not research.ends_with_order(GOA[:5000])
