"""Which topics get the strict rules (audit A5), who decided a judgment (A10), and whole judgments (A3)."""
import json
from datetime import date

import pytest

import research
from research import (
    GroundingConfig,
    classify_topic,
    load_config,
    research_topic,
    source_authority,
)

CFG = load_config()
SENSITIVE = {
    "legal": ["Cheque bounce notice reply format", "How to evict a tenant in Delhi", "How to register a will", "Probate process in India",
              "Consumer complaint against a builder", "Trademark objection reply", "Power of attorney for property sale",
              "Company winding up process", "Rent agreement format", "Property due diligence in Faridabad", "Succession certificate fees",
              "Copyright notice for photographers", "Arbitration clause examples", "How to file an RTI", "Dowry complaint process",
              "Child adoption process", "Maternity leave rules", "Divorce laws in India", "RERA complaint for delay"],
    "medical": ["Blood sugar levels chart", "Diabetes symptoms", "Side effects of paracetamol", "Vitamin D dosage", "High blood pressure diet"],
    "financial": ["Home loans for first-time buyers", "How to improve your credit score", "Fixed deposits vs mutual funds"],
    "tax": ["Capital gains on property", "Stamp duty in Haryana"],
    "government": ["Aadhaar update documents", "Passport renewal steps", "PAN card correction"],
}
ORDINARY = ["How to choose a CRM for a small business", "Next.js vs Remix", "Weekly meal prep routine", "Multi-tenant SaaS architecture",
            "Tenant isolation in PostgreSQL", "What a good landing page will do for you", "Customer pain points in SaaS onboarding",
            "Software maintenance checklist", "User adoption tips for new tools", "RAG chatbot development cost", "OTT platform development"]


@pytest.mark.parametrize(("category", "topic"), [(c, t) for c, ts in SENSITIVE.items() for t in ts])
def test_sensitive_topics_get_the_strict_rules(category, topic):
    assert category in classify_topic(topic, CFG)


@pytest.mark.parametrize("topic", ORDINARY)
def test_ordinary_topics_stay_ordinary(topic):
    assert classify_topic(topic, CFG) == []


@pytest.mark.parametrize(("niche", "category"), [
    ("Law firm in Faridabad: divorce, bail, property", "legal"), ("Chartered accountants for small firms", "tax"), ("Dental clinic", "medical")])
def test_every_article_of_such_a_client_is_sensitive(niche, category):
    assert category in classify_topic("Checklist before you sign up", CFG, niche)


@pytest.mark.parametrize("niche", ["Custom software for law and healthcare startups", "Website security scanner", ""])
def test_other_clients_are_judged_by_the_topic(niche):
    assert classify_topic("Checklist before you sign up", CFG, niche) == []


@pytest.mark.parametrize(("text", "want"), [
    ("Delhi District Court\nRam vs Shyam on 4 May, 2024\nAs held by the Supreme Court of India in X, the plaint fails.", "commentary"),
    ("Income Tax Appellate Tribunal - Delhi\nA vs B on 1 June, 2025\nReliance on Bombay High Court.", "commentary"),
    ("Supreme Court - Daily Orders\nNiyati Sinha vs Aditya Kumar on 22 July, 2026\nIN THE SUPREME COURT", "supreme_court"),
    ("Income Tax Appellate Tribunal - Delhi. Reliance on Bombay High Court in A vs B.", "commentary"),   # no line breaks
    ("[Cites 4, Cited by 20]\nCalcutta High Court (Appellete Side)\nSoumik Sen vs Sg on 19 August, 2026", "high_court"),
    ("[Cites\n0, Cited by556] \\[Entire Act]\nUnion of India - Section\nSection 17 in The Guardians And Wards Act, 1890\nthe Supreme Court of India", "commentary"),
])
def test_only_the_deciding_court_gives_a_judgment_its_rank(text, want):
    assert source_authority("indiankanoon.org", text)[0] == want


def test_a_cut_judgment_is_read_in_full():
    from test_research import LONG, FakeSearch, _hit

    head = "Supreme Court of India\nA vs B on 1 May, 2026\n" + "facts of the case. " * 500
    tail = "HOLDING: the wait of six months is directory."
    hits = [_hit("https://indiankanoon.org/doc/1/", raw=head, published="2026-05-01"), _hit("https://wcd.gov.in/a", published="2026-11-01"),
            _hit("https://ncw.nic.in/b", published="2026-11-01"), _hit("https://www.livelaw.in/c", raw=LONG * 9, published="2026-11-01")]
    read = []

    def reader(url):
        read.append(url)
        return head + "more text. " * 500 + tail

    def ask(system, user, schema):
        if system == research.LEGAL_PLAN_SYSTEM:
            return "{}"
        quote = "the wait of six months is directory" if tail in user else "set up an Internal Committee" if "Internal" in user else "facts of the case"
        return json.dumps({"facts": [{"fact": "A fact.", "quote": quote}]})

    cfg = GroundingConfig(**{**CFG.__dict__, "reader": "none"})
    pack = research_topic("Divorce waiting period", cfg=cfg, provider=FakeSearch(hits), ask=ask, fetch=lambda u: None, read=reader,
                          today=date(2026, 12, 21))
    court = next(s for s in pack.sources if "indiankanoon" in s.url)
    assert court.authority == "supreme_court" and court.text.endswith(tail)
    assert "https://indiankanoon.org/doc/1/" in read and not any("livelaw" in u for u in read), "news is not fetched again"


def test_legal_claims_that_rest_on_undated_or_old_pages_are_pointed_out():
    import fact_check as fc

    def rep(**source):
        return fc.FactCheckReport(checked=True, as_of="2026-12-21", max_age_months=12, sources=[
            fc.SourceRef(id="S1", published="2026-11-01"), fc.SourceRef(id="S2", **source)],
            claims=[fc.Claim(claim="The fee is Rs 500", kind="amount", verdict="supported", source_id="S2")])
    assert "(S2)" in rep(authority="government").dates_warning()
    assert "(S2)" in rep(authority="government", published="2021-01-01").dates_warning()
    assert rep(authority="government", published="2026-10-01").dates_warning() == ""
    assert rep(authority="statute").dates_warning() == ""


def test_a_proviso_far_down_a_long_page_is_shown_to_the_checker():
    import fact_check as fc

    page = "The court may grant bail. " * 1500 + "PROVISO: unless the accused is a minor. " + "Other text. " * 500
    assert "unless the accused is a minor" in fc.passages(page, "Bail may be granted.", 6000)
