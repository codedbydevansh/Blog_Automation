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


def test_section_19_must_name_the_wife_and_not_invent_a_moved_away_venue():
    # From the 2026-12-18 test article "Grounds for Divorce in India".
    wrong = ("Section 19 of the Hindu Marriage Act allows a petition where the marriage was solemnised, where the "
             "spouses last lived together, where the respondent lives, or where the petitioner lives if the "
             "respondent is outside India or has moved away.")
    keys = [f.key for f in legal_checks.check([CONTEXT, wrong])]
    assert "section19_wife" in keys and "section19_moved_away" in keys
    right = ("Under Section 19 you can file where the marriage was solemnised, where the respondent lives or where "
             "you last lived together; a wife who files can also file where she resides.")
    assert legal_checks.check([CONTEXT, right]) == []


def test_a_guessed_india_code_page_is_a_weak_source():
    weak = weak_external_links([{"href": "https://indiacode.gov.in/handle/123456789/20323"},
                                {"href": "https://indiacode.gov.in/handle/123456789/496550"}])
    assert len(weak) == 1 and "20323" in weak[0]


def test_every_checked_act_page_is_offered_for_any_family_law_topic():
    rules = blog_seo_rules("grounds for divorce in india", "Grounds for Divorce in India")
    for _, _, url in legal_checks.OFFICIAL_SOURCES:
        assert url in rules


def test_the_wifes_venue_is_not_extended_to_every_petitioner():
    # From the second 2026-12-18 test article.
    wrong = ("You can file where the marriage took place, where your spouse lives, or, if you're the wife or the "
             "petitioner under Section 19 of the Hindu Marriage Act, where you live.")
    assert "section19_any_petitioner" in [f.key for f in legal_checks.check([CONTEXT, wrong])]
    right = ("Under Section 19 you can file where the marriage took place or where your spouse lives; a wife who "
             "files can also file where she lives.")
    assert legal_checks.check([CONTEXT, right]) == []


# Reviewer findings on Bakshi post 1340 ("What Happens After FIR Is Filed", 2026-12-21).
FIR_CONTEXT = "What happens after an FIR is filed under the BNSS: police investigation, arrest and bail."

FIR_WRONG = {
    "investigation_deadline": [("The police must complete investigation within 60 days for most offences and 90 days "
                                "for offences punishable with death, life imprisonment, or imprisonment of 10 years "
                                "or more."),
                               ("Section 193 of the BNSS sets the clock at 60 days from the date the FIR is "
                                "registered, or 90 days for serious offences.")],
    "adultery_offence": [("Compounding covers certain offences listed in Section 359 of the BNSS, like adultery and "
                          "defamation, along with criminal trespass.")],
    "fir_copy_accused": ["Accused gets it only after arrest or when summoned by court."],
    "section230_supply": [("As an accused, you'll get a copy of the charge sheet once it's filed in court.")],
    "police_statement_use": [("Witness statements get recorded under Section 180 of the BNSS. Witnesses don't sign "
                              "them; they're used to verify facts at trial.")],
    "witness_statement_copy": [("As a witness you can ask for a copy of your statement, though nobody hands it over "
                                "automatically.")],
    "magistrate_site_visit": [("The IO may visit the scene of the crime, collect physical evidence, and send it for "
                               "forensic examination. For serious offences, a magistrate may visit the site.")],
    "fir_refusal_order": [("If the police refuse to register your FIR, you can approach the Superintendent of Police "
                           "under Section 173(4) of the BNSS, or file a complaint before the Magistrate under "
                           "Section 175(3).")],
    "section35_seven_years": [("For offences punishable with less than 7 years, the police must follow the procedure "
                               "under Section 35 of the BNSS.")],
    "lawyer_present_throughout": ["Say clearly that you won't answer until your lawyer is present.",
                                  "Beyond your name and address, say nothing to the police without your lawyer present."],
    "grounds_of_arrest_writing": ["Right to be informed of grounds of arrest: police must tell you why you're being arrested."],
    "template_example_leak": [("Take a 200-page local business site owner in Palwal who receives a notice under "
                               "Section 35 of the BNSS.")],
}

FIR_RIGHT = {
    "investigation_deadline": [("Section 193 of the BNSS says the investigation must be completed without unnecessary "
                                "delay. The 60- and 90-day periods in Section 187(3) count from the first remand."),
                               ("The police must tell the informant how the investigation is progressing within 90 "
                                "days (Section 193(3)).")],
    "adultery_offence": [("Compounding covers only the offences listed in Section 359 of the BNSS, such as defamation "
                          "and criminal trespass.")],
    "fir_copy_accused": [("The accused can apply to the court for a certified copy; FIRs are generally uploaded online "
                          "within 24 hours.")],
    "section230_supply": [("Under Section 230 of the BNSS, the Magistrate must give the accused free copies of the "
                           "charge sheet and the FIR, within 14 days of the accused's production or appearance. A "
                           "victim represented by an advocate is entitled to the same copies.")],
    "police_statement_use": [("The police record witness statements under Section 180 of the BNSS; under Section 181 "
                              "they can only be used to contradict a witness.")],
    "witness_statement_copy": ["The accused receives copies of these statements with the police report."],
    "magistrate_site_visit": [("For offences punishable with seven years or more, a forensic expert must visit the "
                               "scene (Section 176(3)).")],
    "fir_refusal_order": [("First send your complaint to the Superintendent of Police under Section 173(4); then you "
                           "can apply to the Magistrate under Section 175(3), with an affidavit.")],
    "section35_seven_years": [("For offences punishable with imprisonment of up to seven years, Section 35 requires "
                               "the police to record reasons.")],
    "lawyer_present_throughout": [("Under Section 38 you can meet your lawyer during interrogation, though not "
                                   "throughout it.")],
    "grounds_of_arrest_writing": [("Police must give you the grounds of arrest in writing for every offence "
                                   "(Mihir Rajesh Shah, 2025).")],
    "template_example_leak": [("Someone in Palwal receives a notice under Section 35(3) of the BNSS to appear in a "
                               "cheating complaint.")],
}


@pytest.mark.parametrize("key", sorted(FIR_WRONG))
def test_each_fir_misstatement_is_caught(key):
    for line in FIR_WRONG[key]:
        found = legal_checks.check([FIR_CONTEXT, line])
        assert key in [f.key for f in found], line


@pytest.mark.parametrize("key", sorted(FIR_RIGHT))
def test_the_corrected_fir_wording_passes(key):
    found = legal_checks.check([FIR_CONTEXT, *FIR_RIGHT[key]])
    assert key not in [f.key for f in found]


def test_adultery_as_a_divorce_ground_is_not_flagged():
    assert "adultery_offence" not in [f.key for f in legal_checks.check(
        [CONTEXT, "Adultery: your spouse had voluntary sexual intercourse with another person."])]


def test_criminal_procedure_rules_reach_the_writer():
    assert "Section 187(3)" in legal_checks.writing_rules("what happens after fir is filed")
