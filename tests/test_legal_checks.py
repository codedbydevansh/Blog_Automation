"""Reviewer findings on Bakshi post 1280 ("Contested Divorce in India", 2026-12-18) must never pass again."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import legal_checks
from content_evaluator import (
    ArticleView,
    AutoResult,
    weak_external_links,
    with_legal_findings,
)
from content_generator import blog_seo_rules, cut_meta

CONTEXT = "A contested divorce in India under the Hindu Marriage Act and the Special Marriage Act in a family court."

# The sentences the reviewer flagged, as the generator wrote them.
WRONG = {
    "leprosy_ground": ["Leprosy: the older statutory wording, rarely used now and read alongside medical evidence."],
    "sma_consummation": [("The Special Marriage Act adds a couple of its own provisions, such as non-consummation and "
                         "wilful refusal to consummate, and it applies to registered marriages across communities.")],
    "no_fault_separation": [("You can also take the no-fault route by living apart for a continuous period and "
                            "showing a failed reconciliation attempt.")],
    "jurisdiction_residence": [("It's filed in the family court that has jurisdiction, usually where you or your "
                               "spouse lives, where the marriage took place, or where you last lived together.")],
    "mediation_compulsory": ["Is mediation compulsory in a contested divorce?",
                             "Usually yes, at least at the initial stage. Attending the process is expected."],
    "mental_disorder_test": ["Mental disorder: a condition with no cure that makes living together reasonably impossible."],
    "maintenance_hma": [("Maintenance for a wife and children is governed by Section 125 of the CrPC (now Section 144 "
                        "of the BNSS) and personal law provisions.")],
    "desertion_intention": [("Desertion: your spouse left without reasonable cause and stayed away for at least two "
                            "years before filing.")],
    "evidence_always_rejected": [("Courts reject material obtained through illegal snooping, hacking or coercion, "
                                 "and it can hurt your credibility.")],
    "conversion_automatic": ["Can a contested divorce be converted to mutual consent later?",
                             "Yes, if you both agree on terms, you can move to mutual consent and the case resolves faster."],
    "timeline_as_fact": ["Budget 2 to 5 years for a contested case that goes to trial."],
}

# The corrected wording now on the post.
RIGHT = {
    "leprosy_ground": [],
    "sma_consummation": [("Non-consummation because of the respondent's wilful refusal is treated differently: under "
                         "Section 25 of that Act it makes the marriage voidable, so the remedy is annulment.")],
    "no_fault_separation": [("Section 13(1A) adds two grounds: no resumption of cohabitation for one year or more after "
                            "a decree of judicial separation. Living apart on its own is not a ground for divorce.")],
    "jurisdiction_residence": [("Under Section 19 of the Hindu Marriage Act, file where the marriage was solemnised, "
                               "where your spouse lives, or where you last lived together; a wife can file where she lives.")],
    "mediation_compulsory": ["Is mediation compulsory in a contested divorce?",
                             "Not in every case. The Family Court may refer the matter to mediation where appropriate."],
    "mental_disorder_test": [("Mental disorder of such a kind and extent that you cannot reasonably be expected to live "
                             "with them.")],
    "maintenance_hma": [("Section 24 covers maintenance pending the case and Section 25 permanent alimony; Section 144 "
                        "of the BNSS covers maintenance for a wife, children and parents.")],
    "desertion_intention": [("Desertion: your spouse left without reasonable cause, intending to end the marriage, and "
                            "stayed away for at least two years before you filed.")],
    "evidence_always_rejected": [("Whether such material is admissible, and its weight, depends on the law and the "
                                 "circumstances, and courts may reject recordings obtained unlawfully.")],
    "conversion_automatic": ["Can a contested divorce be converted to mutual consent later?",
                             "Both spouses must agree, and the requirements of Section 13B still apply."],
    "timeline_as_fact": ["As a practical estimate, many contested cases take 2 to 5 years."],
}


@pytest.mark.parametrize("key", sorted(WRONG))
def test_each_reported_misstatement_is_caught(key):
    found = legal_checks.check([CONTEXT, *WRONG[key]])
    assert key in [f.key for f in found]


@pytest.mark.parametrize("key", sorted(RIGHT))
def test_the_corrected_wording_passes(key):
    found = legal_checks.check([CONTEXT, *RIGHT[key]])
    assert key not in [f.key for f in found]


def test_rules_stay_out_of_articles_on_other_subjects():
    blocks = ["Leprosy treatment has improved a lot.", "Budget 2 to 5 years to pay off the loan."]
    assert legal_checks.check(blocks) == []


def test_a_correct_table_cell_is_not_read_as_a_no_fault_claim():
    assert legal_checks.check([CONTEXT, "Grounds", "No fault needs proving"]) == []


def test_legal_findings_put_factual_accuracy_below_the_defect_line():
    view = ArticleView.from_html(f"<p>{CONTEXT}</p><ul><li>{WRONG['leprosy_ground'][0]}</li></ul>"
                                 f"<p>{WRONG['timeline_as_fact'][0]}</p>")
    res = with_legal_findings(AutoResult(100, [], []), view)
    assert res.score == 50 and res.issues[0].startswith("misstatement of law:")


def test_legal_topics_get_the_writing_rules_and_verified_india_code_pages():
    rules = blog_seo_rules("contested divorce in india", "Contested Divorce in India")
    assert "LEGAL ACCURACY" in rules
    assert "https://indiacode.gov.in/handle/123456789/496388" in rules   # Hindu Marriage Act, 1955
    assert "indiacode.nic.in" not in rules
    assert "LEGAL ACCURACY" not in blog_seo_rules("ai code review", "AI Code Review Checklist")


def test_home_pages_and_moved_hosts_are_weak_sources():
    links = [{"href": "https://www.indiacode.nic.in/"}, {"href": "https://indiacode.nic.in/handle/123456789/1560"},
             {"href": "https://owasp.org/"}, {"href": "https://indiacode.gov.in/handle/123456789/496388"}]
    weak = weak_external_links(links)
    assert len(weak) == 3 and not any("496388" in w for w in weak)


def test_a_long_meta_description_ends_as_a_sentence():
    long_meta = ("Learn how to file a contested divorce in India when spouse refuses mutual consent: valid grounds, "
                 "step-by-step court procedure, evidence and realistic timelines for 2026.")
    out = cut_meta(long_meta)
    assert len(out) <= 155 and out.endswith(".") and not out.endswith("realistic.")
    assert cut_meta("Short and complete.") == "Short and complete."
