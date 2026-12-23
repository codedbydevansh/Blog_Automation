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
