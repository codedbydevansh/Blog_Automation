"""Clients in a sensitive trade, and judgment pages with a menu (found by the independent review of the audit fixes)."""
import pytest

import research


@pytest.mark.parametrize(("niche", "category"), [
    ("Family law and divorce litigation", "legal"), ("Criminal defence and civil litigation", "legal"), ("Tax and GST filing", "tax"),
    ("Healthcare", "medical"), ("IVF treatment", "medical")])
def test_a_client_in_a_sensitive_trade_is_strict(niche, category):
    assert category in research.classify_topic("Checklist before you sign up", research.load_config(), niche)


@pytest.mark.parametrize("niche", ["Custom software for law and healthcare startups", "SaaS for tax firms", "Website security scanner",
                                   "Digital marketing agency for clinics", "Web development and AI chatbots"])
def test_a_vendor_to_such_a_trade_is_judged_by_the_topic(niche):
    assert research.classify_topic("Checklist before you sign up", research.load_config(), niche) == []


@pytest.mark.parametrize("text", [
    "Main navigation\nSupreme Court of India\nA vs B on 1 May, 2024\nJudgment", "A vs B on 1 May, 2024\nSupreme Court of India\nJudgment",
    "Skip to content\nMenu\nSupreme Court of India\nBench: X\nJudgment"])
def test_a_judgment_page_with_a_menu_keeps_its_rank(text):
    assert research.source_authority("indiankanoon.org", text)[0] == "supreme_court"


@pytest.mark.parametrize(("niche", "category"), [
    ("Law firm for startups", "legal"), ("Technology and corporate law firm", "legal"), ("Chartered accountants for startups", "tax"),
    ("Hospital with a telemedicine app", "medical"), ("Personal finance", "financial"), ("Help for divorce cases", "legal"),
    ("Cyber law and AI law practice", "legal"), ("CA firm", "tax"), ("Digital tax filing for salaried people", "tax"),
    ("IVF and fertility centre with AI embryo selection", "medical"), ("Dental care with digital smile design", "medical"),
    ("Healthcare technology and diagnostics lab", "medical")])
def test_a_vendor_word_does_not_turn_a_real_firm_ordinary(niche, category):
    assert category in research.classify_topic("Checklist before you sign up", research.load_config(), niche)


@pytest.mark.parametrize("niche", ["Custom software for law firms", "Healthcare software", "Legal tech startup", "AI for healthcare", "Digital marketing for clinics"])
def test_a_vendor_stays_a_vendor(niche):
    assert research.classify_topic("Checklist before you sign up", research.load_config(), niche) == []


@pytest.mark.parametrize(("text", "rank"), [
    ("Menu\nSupreme Court Judgments\nDelhi District Court\nJudgment", "commentary"),
    ("Supreme Court\nHigh Court\nA vs B on 1 May, 2024\nDelhi District Court\nText", "commentary"),
    ("IN THE SUPREME COURT OF INDIA\nCriminal Appeal No. 5 of 2024", "supreme_court"),
    ("IN THE HIGH COURT OF DELHI AT NEW DELHI\nCM(M) 5/2024", "high_court"),
    ("Main menu\nA vs B on 1 May, 2024\nSupreme Court of India\nText", "supreme_court")])
def test_a_menu_never_gives_a_judgment_its_rank(text, rank):
    assert research.source_authority("indiankanoon.org", text)[0] == rank
