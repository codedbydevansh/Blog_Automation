"""Regressions from the "mutual consent divorce India" post (PLAN.md): legal posts must rest on the
controlling authorities. Fakes only: no network, no WordPress or Discord."""

import json
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import authorities
import content_generator as cg
import fact_check
import humanizer
import research
import seo
import seo_autofix
import style
from content_evaluator import (
    AUTHORITIES_RULE,
    FIRST_PERSON_RULE,
    KEYWORD_CASE_RULE,
    LABELS_RULE,
    LINKS_RULE,
    REPEATS_RULE,
    SCOPE_RULE,
    ArticleView,
    ContentRequest,
    CriterionResult,
    QualityReport,
    QualitySettings,
    SectionResult,
    apply_fact_check,
    repeated_sentences,
    seo_checklist,
)
from content_generator import ContentPackage, finalize_links, unverified_links
from content_reviser import BlockEdit, apply_block_edits
from fact_check import Claim, FactCheckReport, apply_hierarchy, check_article
from grounding import link_label_problems, prompt_block
from research import (
    GroundingConfig,
    ResearchError,
    SearchHit,
    case_from_title,
    load_config,
    research_topic,
)

# -- 1. source quality ---------------------------------------------------------------------


@pytest.mark.parametrize("url,title", [
    ("https://www.livelaw.in/tags/divorce-by-mutual-consent", "Divorce By Mutual Consent"),
    ("https://example.com/category/family-law/", "Family law"),
    ("https://indiankanoon.org/search/?formInput=13B%20hindu%20marriage", "Search"),
    ("https://example.com/blog/page/3", "Blog"),
    ("https://example.com/?s=divorce", "Results"),
    ("https://www.livelaw.in/x", "Read all Latest Updates on and about Divorce By Mutual consent"),
])
def test_listing_pages_are_not_sources(url, title):
    assert research.listing_page(url, title)


@pytest.mark.parametrize("url", [
    "https://indiankanoon.org/doc/1234567/",
    "https://www.livelaw.in/top-stories/supreme-court-mutual-consent-divorce-waiting-period-301234",
    "https://www.sci.gov.in/sci-get-pdf/?diary_no=342062024&type=o&order_date=2026-01-09",
])
def test_judgments_and_articles_are_sources(url):
    assert not research.listing_page(url, "Amardeep Singh vs Harveen Kaur on 12 September, 2017")


def test_titles_lose_html_tags_and_never_show_a_bare_url():
    assert research.clean_title("<u>TRANSFER PETITION (CIVIL) NO. 1344 OF 2025</u>") == \
        "TRANSFER PETITION (CIVIL) NO. 1344 OF 2025"
    url = "https://www.sci.gov.in/sci-get-pdf/?diary_no=342062024&type=o"
    assert research.clean_title(url, html="<title>Shilpa Sailesh v. Varun Sreenivasan</title>") == \
        "Shilpa Sailesh v. Varun Sreenivasan"
    pdf = "REPORTABLE\nIN THE SUPREME COURT OF INDIA\nShilpa Sailesh v. Varun Sreenivasan\nJUDGMENT"
    assert research.clean_title(url, text=pdf) == "Shilpa Sailesh v. Varun Sreenivasan"
    assert research.clean_title(url, host="sci.gov.in") == "sci.gov.in"


@pytest.mark.parametrize("host,text,want", [
    ("sci.gov.in", "", ("supreme_court", "Supreme Court of India")),
    ("indiankanoon.org", "Supreme Court of India\nAmardeep Singh vs Harveen Kaur on 12 September, 2017",
     ("supreme_court", "Supreme Court of India")),
    ("indiankanoon.org", "Delhi High Court\nX vs Y on 4 May, 2024", ("high_court", "Delhi High Court")),
    ("delhihighcourt.nic.in", "", ("high_court", "High Court")),
    ("indiacode.gov.in", "", ("statute", "India Code")),
    ("livelaw.in", "The Supreme Court of India held ...", ("commentary", "LiveLaw")),
])
def test_who_issued_a_source(host, text, want):
    assert research.source_authority(host, text, official=host.endswith((".gov.in", ".nic.in"))) == want


# -- 2. legal research: leading authorities, current status, overruling checks -----------------------

TODAY = date(2026, 12, 21)
JUDGMENT = ("Supreme Court of India\nSureshta Devi vs Om Prakash on 19 February, 1991\n"
            "The mere fact that the husband and wife continue to live separately is not enough. "
            "The consent must continue till the decree is passed. ") * 4
NEWS = ("The Supreme Court said the six-month cooling-off period under Section 13B(2) can be waived. "
        "Parties may move an application for waiver. ") * 4


def _h(url, title, raw=NEWS, published="", score=0.5):
    return {"url": url, "title": title, "content": "snippet", "raw_content": raw, "score": score,
            "published": published}


class SetSearch:
    """Answers by query set: judgments for authority searches, news for the others."""
    name = "fake"

    def __init__(self, authority, current, overruling=()):
        self.by_set = {"authority": authority, "current": current, "overruling": list(overruling)}
        self.calls, self.credits = [], 0

    def search(self, query, *, include_domains, max_results, start_date=None):
        self.calls.append({"query": query, "include": include_domains, "start_date": start_date})
        self.credits += 1
        if "overruled" in query:
            hits = self.by_set["overruling"]
        elif start_date:
            hits = self.by_set["current"]
        else:
            hits = self.by_set["authority"]
        return [SearchHit(**{**h, "query": query}) for h in hits]


PLAN = {"statutes": [{"act": "Hindu Marriage Act, 1955", "section": "13B"}],
        "cases": [{"name": "Amardeep Singh v. Harveen Kaur", "year": "2017", "court": "Supreme Court"},
                  {"name": "Shilpa Sailesh v. Varun Sreenivasan", "year": "2023", "court": "Supreme Court"}]}


def divorce_ask(system, user, schema):
    if system == research.LEGAL_PLAN_SYSTEM:
        return json.dumps(PLAN)
    if "consent must continue" in user:
        return json.dumps({"facts": [{"fact": "Consent must continue until the decree", "kind": "holding",
                                      "quote": "The consent must continue till the decree is passed",
                                      "case": "Sureshta Devi v. Om Prakash", "court": "Supreme Court",
                                      "year": "1991"}]})
    return json.dumps({"facts": [{"fact": "The six-month period can be waived", "kind": "holding",
                                  "quote": "cooling-off period under Section 13B(2) can be waived"}]})


def _cfg(**over):
    return GroundingConfig(**{**load_config().__dict__, "reader": "none", **over})


def _divorce(provider, **over):
    return research_topic("Mutual consent divorce in India", ["mutual consent divorce india", "section 13b"],
                          cfg=_cfg(**over), provider=provider, ask=divorce_ask, fetch=lambda url: None, today=TODAY)


AUTHORITIES = [
    _h("https://indiankanoon.org/doc/1234567/", "Sureshta Devi vs Om Prakash on 19 February, 1991", raw=JUDGMENT,
       published="1991-02-19"),
    _h("https://www.sci.gov.in/judgment/amardeep-2017.pdf", "Amardeep Singh v. Harveen Kaur (2017)", raw=JUDGMENT,
       published="2017-09-12"),
    _h("https://indiacode.nic.in/handle/123456789/1650", "Hindu Marriage Act", raw=JUDGMENT),
    _h("https://www.livelaw.in/tags/divorce-by-mutual-consent", "Divorce By Mutual Consent"),
]
CURRENT = [_h("https://www.livelaw.in/top-stories/sc-13b-waiver-2026", "SC on 13B waiver", published="2026-10-01"),
           _h("https://www.barandbench.com/news/old-13b", "Old 13B news", published="2022-01-01")]


def test_a_legal_topic_runs_both_query_sets_and_checks_each_leading_case_for_overruling():
    provider = SetSearch(AUTHORITIES, CURRENT)
    pack = _divorce(provider)
    sets = pack.query_sets
    assert "Mutual consent divorce in India Supreme Court landmark judgment" in sets["authority"]
    assert "Section 13B Hindu Marriage Act, 1955 leading case" in sets["authority"]
    assert "Mutual consent divorce in India Constitution Bench" in sets["authority"]
    for call in provider.calls:
        if call["query"] in sets["authority"]:
            assert call["start_date"] is None                       # no date filter on authorities
            assert "sci.gov.in" in call["include"] and "digiscr.sci.gov.in" in call["include"]
            assert "indiankanoon.org" in call["include"] and "livelaw.in" not in call["include"]
        elif call["query"] in sets["current"]:
            # the last 12 months; an Act may have been replaced earlier than that, so its own check has no date
            assert call["start_date"] == (None if "repealed" in call["query"] else "2025-12-21")
    checked = pack.legal_plan["checked_for_overruling"]
    assert checked[:2] == ["Amardeep Singh v. Harveen Kaur (2017)", "Shilpa Sailesh v. Varun Sreenivasan (2023)"]
    assert "Sureshta Devi v. Om Prakash (1991)" in checked          # found by the authority search
    assert len(checked) == len(sets["overruling"]) <= 5
    assert all("overruled OR modified OR referred to larger bench" in q for q in sets["overruling"])


def test_an_old_supreme_court_judgment_is_kept_as_an_authority_but_old_news_is_not():
    pack = _divorce(SetSearch(AUTHORITIES, CURRENT))
    by_url = {s.url: s for s in pack.sources}
    sureshta = by_url["https://indiankanoon.org/doc/1234567/"]
    assert sureshta.query_set == "authority" and sureshta.authority == "supreme_court"
    assert sureshta.facts[0]["kind"] == "holding" and sureshta.facts[0]["case"] == "Sureshta Devi v. Om Prakash"
    assert "https://www.sci.gov.in/judgment/amardeep-2017.pdf" in by_url
    reasons = {d["url"]: d["reason"] for d in pack.dropped}
    assert reasons["https://www.barandbench.com/news/old-13b"].startswith("too old")
    assert "India Code moved" in reasons["https://indiacode.nic.in/handle/123456789/1650"]
    assert reasons["https://www.livelaw.in/tags/divorce-by-mutual-consent"].startswith("listing page")
    assert pack.sources[0].query_set == "authority"                  # judgments come first in the pack


def test_news_cannot_crowd_out_the_leading_authorities():
    news = [_h(f"https://news{i}.gov.in/13b-{i}", f"News {i}", published="2026-11-01", score=0.99)
            for i in range(14)]
    pack = _divorce(SetSearch(AUTHORITIES[:2], news))
    assert len(pack.sources) == 12
    assert {s.url for s in pack.sources} >= {"https://indiankanoon.org/doc/1234567/",
                                            "https://www.sci.gov.in/judgment/amardeep-2017.pdf"}


def test_a_failed_search_plan_still_searches_the_topic():
    def ask(system, user, schema):
        return "not json" if system == research.LEGAL_PLAN_SYSTEM else divorce_ask(system, user, schema)
    provider = SetSearch(AUTHORITIES, CURRENT)
    pack = research_topic("Mutual consent divorce in India", ["mutual consent divorce india"], cfg=_cfg(),
                          provider=provider, ask=ask, fetch=lambda url: None, today=TODAY)
    assert "mutual consent divorce india leading case" in pack.query_sets["authority"]
    assert pack.legal_plan["checked_for_overruling"] == ["Sureshta Devi v. Om Prakash (1991)",
                                                         "Amardeep Singh v. Harveen Kaur (2017)"]


def test_an_ordinary_topic_keeps_its_four_searches_and_no_plan():
    provider = SetSearch([_h(f"https://site{i}.com/p", f"P{i}", published="2026-11-01") for i in range(4)], [])
    calls = []

    def ask(system, user, schema):
        calls.append(system)
        return divorce_ask(system, user, schema)
    pack = research_topic("Remote team productivity tips", cfg=_cfg(), provider=provider, ask=ask,
                          fetch=lambda url: None, today=TODAY)
    assert len(provider.calls) == 4 and all(c["start_date"] is None for c in provider.calls)
    assert research.LEGAL_PLAN_SYSTEM not in calls
    assert pack.query_sets == {} and pack.legal_plan == {}


@pytest.mark.parametrize("title,want", [
    ("Sureshta Devi vs Om Prakash on 19 February, 1991", "Sureshta Devi v. Om Prakash (1991)"),
    ("Amardeep Singh v. Harveen Kaur (2017)", "Amardeep Singh v. Harveen Kaur (2017)"),
    ("Shilpa Sailesh versus Varun Sreenivasan", "Shilpa Sailesh v. Varun Sreenivasan"),
    ("Hindu Marriage Act, 1955", ""),
])
def test_case_names_from_judgment_titles(title, want):
    assert case_from_title(title) == want


def test_the_writer_sees_who_a_rule_comes_from():
    pack = _divorce(SetSearch(AUTHORITIES, CURRENT)).to_dict()
    block = prompt_block(pack)
    assert "Held in Sureshta Devi v. Om Prakash (Supreme Court, 1991): Consent must continue" in block
    assert 'issuer="Supreme Court of India" authority="supreme_court"' in block


# -- 3. brief: authorities checklist and scope, and the coverage gate ---------------------------------

LEGAL_PACK = {
    "categories": ["legal"],
    "sources": [
        {"id": "S1", "url": "https://indiankanoon.org/doc/1/", "title": "Sureshta Devi vs Om Prakash on 19 February, 1991",
         "authority": "supreme_court", "text": JUDGMENT,
         "facts": [{"fact": "Consent must continue until the decree", "kind": "holding",
                    "case": "Sureshta Devi v. Om Prakash", "year": "1991"}]},
        {"id": "S2", "url": "https://www.sci.gov.in/amardeep.pdf", "title": "Amardeep Singh v. Harveen Kaur (2017)",
         "authority": "supreme_court", "text": "Amardeep Singh v. Harveen Kaur. The period under Section 13B(2) is "
                                               "directory and may be waived.",
         "facts": [{"fact": "The six-month period is directory", "kind": "holding"}]},
        {"id": "S3", "url": "https://indiacode.gov.in/hma", "title": "Hindu Marriage Act, 1955", "authority": "statute",
         "text": "The Hindu Marriage Act, 1955. 13B. Divorce by mutual consent.", "facts": []},
    ],
}

OUTLINE = {
    "search_intent": "informational", "focus_keyword": "mutual consent divorce india",
    "sections": [{"h2": "What is mutual consent divorce?"}],
    "authorities": [
        {"kind": "statute", "name": "Hindu Marriage Act, 1955", "cite": "13B", "point": "divorce by mutual consent",
         "source_id": "S3"},
        {"kind": "case", "name": "Amardeep Singh v. Harveen Kaur", "cite": "2017", "point": "waiver", "source_id": "S9"},
        {"kind": "case", "name": "Invented Person v. Nobody", "cite": "2020", "point": "made up", "source_id": "S1"},
    ],
    "scope": {"covers": ["Hindu Marriage Act, 1955"], "communities": ["Hindus, Sikhs, Jains, Buddhists"],
              "states": ["all of India"], "not_covered": ["Special Marriage Act", "Muslim personal law"],
              "statement": "This guide covers divorce by mutual consent under the Hindu Marriage Act only."},
}


def test_the_checklist_keeps_only_pack_authorities_and_adds_every_supreme_court_judgment():
    items = authorities.complete_checklist(OUTLINE["authorities"], LEGAL_PACK)
    names = [i["name"] for i in items]
    assert "Invented Person v. Nobody" not in names                    # not in the pack
    assert names[:2] == ["Hindu Marriage Act, 1955", "Amardeep Singh v. Harveen Kaur"]
    assert items[1]["source_id"] == "S2"                                # wrong id corrected
    assert {"kind": "case", "name": "Sureshta Devi v. Om Prakash", "cite": "1991",
            "point": "Consent must continue until the decree", "source_id": "S1"} in items


def _outline_with(monkeypatch, *replies):
    calls = []

    def ask(**k):
        calls.append(k)
        return json.dumps(replies[min(len(calls), len(replies)) - 1])
    monkeypatch.setattr(cg, "_ask_ollama", ask)
    return calls


def test_a_legal_outline_carries_the_checklist_and_scope(monkeypatch):
    calls = _outline_with(monkeypatch, OUTLINE)
    plan = cg.plan_article("Mutual consent divorce in India", "", "", "mutual consent divorce india", "m", {},
                           research="pack", pack=LEGAL_PACK)
    assert "LEGAL topic" in calls[0]["system"]
    assert [a.name for a in plan.authorities] == ["Hindu Marriage Act, 1955", "Amardeep Singh v. Harveen Kaur",
                                                 "Sureshta Devi v. Om Prakash"]
    block = cg.outline_block(plan)
    assert "AUTHORITIES CHECKLIST" in block and "- Case: Sureshta Devi v. Om Prakash, 1991 [S1]" in block
    assert "Not covered: Special Marriage Act, Muslim personal law" in block
    assert "Say this plainly near the start: This guide covers" in block


def test_a_legal_outline_without_scope_is_asked_again_then_needs_research(monkeypatch):
    no_scope = {**OUTLINE, "scope": None}
    calls = _outline_with(monkeypatch, no_scope, OUTLINE)
    plan = cg.plan_article("Mutual consent divorce in India", "", "", "", "m", {}, pack=LEGAL_PACK)
    assert len(calls) == 2 and "had no scope" in calls[1]["user"] and plan.scope.covers
    _outline_with(monkeypatch, no_scope)
    with pytest.raises(ResearchError) as err:
        cg.plan_article("Mutual consent divorce in India", "", "", "", "m", {}, pack=LEGAL_PACK)
    assert "needs research" in str(err.value).lower() and "scope" in str(err.value)


def test_an_ordinary_outline_has_no_checklist(monkeypatch):
    calls = _outline_with(monkeypatch, {**OUTLINE, "authorities": [], "scope": None})
    plan = cg.plan_article("Remote work tips", "", "", "", "m", {}, pack={"categories": [], "sources": []})
    assert "LEGAL topic" not in calls[0]["system"] and plan.authorities == [] and plan.scope is None
    assert "AUTHORITIES" not in cg.outline_block(plan)


def _rules(html, plan):
    pkg = ContentPackage(blog_title="t", seo_title="s", meta_description="m", estimated_ai_cost="",
                         linkedin_post="", x_post="", instagram_caption="", blog_html=html, plan=plan)
    lines = seo_checklist(ArticleView.from_html(html), pkg, ContentRequest("t", "a", "t", keywords="k"))
    return {line.split(" · ")[1]: line for line in lines if line.split(" · ")[1] in (AUTHORITIES_RULE, SCOPE_RULE)}


PLAN_DICT = {"authorities": authorities.complete_checklist(OUTLINE["authorities"], LEGAL_PACK),
             "scope": OUTLINE["scope"]}
FULL = ("<p>This guide covers divorce by mutual consent under the Hindu Marriage Act only; Muslim personal law "
        "is not covered.</p><p>Section 13B of the Hindu Marriage Act allows it. In Amardeep Singh v. Harveen Kaur "
        "(2017) the Supreme Court held the wait can be waived. Sureshta Devi v. Om Prakash (1991) says consent "
        "must last until the decree.</p>")


def test_an_article_naming_every_authority_and_its_scope_passes():
    rules = _rules(FULL, PLAN_DICT)
    assert rules[AUTHORITIES_RULE].startswith("PASS") and rules[SCOPE_RULE].startswith("PASS")


def test_a_draft_missing_amardeep_singh_fails_authorities_covered():
    html = FULL.replace("In Amardeep Singh v. Harveen Kaur (2017) the Supreme Court held the wait can be waived. ", "")
    line = _rules(html, PLAN_DICT)[AUTHORITIES_RULE]
    assert line.startswith("FAIL") and "Amardeep Singh v. Harveen Kaur (2017)" in line and "Sureshta" not in line


def test_a_case_named_without_its_year_or_a_section_without_its_act_fails():
    html = FULL.replace("(1991)", "").replace("Section 13B of the Hindu Marriage Act", "The law")
    line = _rules(html, PLAN_DICT)[AUTHORITIES_RULE]
    assert "Sureshta Devi v. Om Prakash (1991)" in line and "Hindu Marriage Act, 1955, Section 13B" in line


def test_in_india_with_only_the_hindu_marriage_act_and_no_scope_statement_fails():
    html = ("<p>Mutual consent divorce in India is simple.</p><p>Section 13B of the Hindu Marriage Act allows it. "
            "Amardeep Singh v. Harveen Kaur (2017). Sureshta Devi v. Om Prakash (1991).</p>")
    line = _rules(html, PLAN_DICT)[SCOPE_RULE]
    assert line.startswith("FAIL") and "does not say what it leaves out" in line
    assert "This guide covers divorce by mutual consent under the Hindu Marriage Act only." in line


def test_posts_without_a_checklist_get_neither_rule():
    assert _rules("<p>Remote work tips.</p>", {}) == {}


# -- 4. fact check: misattributed, superseded, procedure, court hierarchy ------------------------------

AMARDEEP = ("Supreme Court of India. Amardeep Singh v. Harveen Kaur. The period mentioned in Section 13B(2) is not "
            "mandatory but directory. The application for waiver can be filed one week after the first motion.")
LIVELAW = ("LiveLaw. Under Section 13B(2) couples can ask for the six-month period to be waived when they file the "
           "first motion.")
FC_PACK = {
    "categories": ["legal"], "sensitive": True, "today": "2026-12-21", "created_at": "x",
    "sources": [
        {"id": "S1", "url": "https://indiankanoon.org/doc/1/", "title": "Sureshta Devi vs Om Prakash on 19 February, 1991",
         "authority": "supreme_court", "issuer": "Supreme Court of India", "text": JUDGMENT, "facts": []},
        {"id": "S2", "url": "https://www.sci.gov.in/amardeep.pdf", "title": "Amardeep Singh v. Harveen Kaur",
         "authority": "supreme_court", "issuer": "Supreme Court of India", "text": AMARDEEP, "facts": []},
        {"id": "S3", "url": "https://www.livelaw.in/top-stories/13b", "title": "13B waiver", "domain": "livelaw.in",
         "authority": "commentary", "issuer": "LiveLaw", "text": LIVELAW, "facts": []},
    ],
}
ARTICLE = ("<p>Section 13B gives an unqualified right to withdraw consent. Under Section 13B(2), file the waiver "
           "application with the first motion.</p>")


def _pkg_for(html):
    return ContentPackage(blog_title="Mutual consent divorce in India", seo_title="s", meta_description="m",
                          estimated_ai_cost="", linkedin_post="", x_post="", instagram_caption="", blog_html=html)


def test_the_checker_is_told_to_check_procedure_and_the_court_hierarchy():
    assert "Skip advice" not in fact_check.SYSTEM
    for words in ("procedural instruction", "misattributed", "superseded", "supreme_court > high_court"):
        assert words in fact_check.SYSTEM
    block, _ = fact_check._sources_block(FC_PACK, "", 80000)
    assert 'issuer="Supreme Court of India" authority="supreme_court"' in block


def test_misattributed_and_superseded_claims_keep_their_evidence_and_fail_the_post():
    def ask(system, user, schema):
        return json.dumps({"claims": [
            {"claim": "Section 13B gives an unqualified right to withdraw consent", "kind": "law",
             "verdict": "misattributed", "source_id": "S1", "evidence": "The consent must continue till the decree is passed",
             "note": "a rule from Sureshta Devi v. Om Prakash (1991), not from the Act"},
            {"claim": "Under Section 13B(2), file the waiver application with the first motion", "kind": "procedure",
             "verdict": "superseded", "source_id": "S2",
             "evidence": "The application for waiver can be filed one week after the first motion",
             "note": "one week after the first motion"},
        ]})
    fc = check_article(_pkg_for(ARTICLE), FC_PACK, ask=ask)
    assert [c.verdict for c in fc.claims] == ["misattributed", "superseded"]
    assert fc.wrong() == 2 and fc.claims[1].is_legal
    assert fc.summary_line().endswith("· 1 misattributed · 1 superseded")
    blog = SectionResult(name="Blog", score=95, criteria=[CriterionResult(key="relevance", label="R", weight=85, score=95)])
    rep = apply_fact_check(QualityReport(overall_score=95, threshold=75, criterion_floor=50, passed=True,
                                         status="PASSED", blog=blog, social=SectionResult(name="Social"),
                                         social_platforms={}), fc, QualitySettings())
    assert not rep.passed
    assert any("credit a rule to the wrong authority" in r for r in rep.failure_reasons)
    assert any("a higher court or a later ruling says otherwise" in r for r in rep.failure_reasons)
    fixes = " ".join(rep.fact_problems())
    assert "do not say the Act gives it when only a court does" in fixes and "naming that case" in fixes


def test_a_legal_claim_backed_only_by_news_is_checked_against_the_judgment():
    news = Claim(claim="Under Section 13B(2), file the waiver application with the first motion", kind="procedure",
                 verdict="supported", source_id="S3", evidence="six-month period to be waived")
    plain = Claim(claim="Mutual consent divorce needs both spouses to agree", kind="law", verdict="supported",
                  source_id="S3", evidence="x")
    judged = Claim(claim="Section 13B(2) is directory", kind="law", verdict="supported", source_id="S2", evidence="y")
    out = apply_hierarchy([news, plain, judged], FC_PACK)
    assert out[0].verdict == "unsupported" and "S1" not in out[0].note and "S2 (Supreme Court of India)" in out[0].note
    assert "backed only by LiveLaw (news/commentary)" in out[0].note
    assert out[1].verdict == "supported"            # no section or figure: no judgment to compare with
    assert out[2].verdict == "supported"            # already backed by the judgment


def test_old_reports_without_the_new_counts_still_load():
    fc = FactCheckReport.model_validate({"checked": True, "claims": [{"claim": "x", "verdict": "outdated"}]})
    assert fc.panel_summary()["misattributed"] == 0 and fc.wrong() == 1


def test_the_discord_card_names_the_new_verdicts():
    import discord_approval_bot as bot
    assert bot._VERDICT_MARK["misattributed"] == "🔀 Wrong authority"
    assert bot._VERDICT_MARK["superseded"] == "⚖️ Overruled by a higher court"


# -- 5. links: research sources and real site pages only; anchors match their page ------------------------

SITE_POSTS = [{"title": "Contested divorce", "url": "https://lawfirm.example/contested-divorce/"}]
LINK_PACK = {**FC_PACK, "sources": [*FC_PACK["sources"],
    {"id": "S4", "url": "https://indiacode.gov.in/handle/123456789/496388", "title": "Hindu Marriage Act, 1955",
     "issuer": "India Code", "authority": "statute", "text": "x", "facts": []}]}


@pytest.fixture()
def site(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", "https://lawfirm.example")
    with seo.links_on("lawfirm.example"):
        yield


def test_only_research_sources_and_real_site_pages_may_be_linked(site):
    html = ('<p><a href="https://www.sci.gov.in/amardeep.pdf">Amardeep Singh v. Harveen Kaur</a>, '
            '<a href="https://indiacode.gov.in/handle/123456789/496388">Hindu Marriage Act</a>, '
            '<a href="https://indiacode.gov.in/handle/123456789/20323">the Act</a>, '
            '<a href="https://lawfirm.example/contested-divorce/">contested divorce</a> and '
            '<a href="https://lawfirm.example/mutual-divorce-fees/">our fees</a>.</p>')
    assert unverified_links(html, SITE_POSTS, LINK_PACK) == [
        "https://indiacode.gov.in/handle/123456789/20323 (not one of the research sources)",
        "https://lawfirm.example/mutual-divorce-fees/ (not a page on this site)",
    ]
    # writing keeps them for the gate; the runner's final pass removes them, keeping the words
    assert "mutual-divorce-fees" in finalize_links(html, SITE_POSTS, unwrap_invented=False)
    assert "mutual-divorce-fees" not in finalize_links(html, SITE_POSTS) and "our fees" in finalize_links(html, SITE_POSTS)


def test_an_unverified_link_fails_the_gate_and_says_what_to_do(site):
    html = '<p>See <a href="https://indiacode.gov.in/handle/123456789/20323">Section 13B of the Act</a>.</p>'
    pkg = _pkg_for(html)
    req = ContentRequest("t", "a", "t", keywords="k", internal_links=(("Contested divorce", SITE_POSTS[0]["url"]),),
                         research_pack=LINK_PACK)
    lines = {line.split(" · ")[1]: line for line in seo_checklist(ArticleView.from_html(html), pkg, req)}
    assert lines[LINKS_RULE].startswith("FAIL") and "123456789/20323 (not one of the research sources)" in lines[LINKS_RULE]
    assert "change each href to a research-pack source" in lines[LINKS_RULE]


@pytest.mark.parametrize("anchor,url,ok", [
    ("Amardeep Singh v. Harveen Kaur", "https://www.sci.gov.in/amardeep.pdf", True),          # the title
    ("the Supreme Court held", "https://www.sci.gov.in/amardeep.pdf", True),                  # the issuer
    ("Hindu Marriage Act", "https://indiacode.gov.in/handle/123456789/496388", True),
    ("as LiveLaw reported", "https://www.livelaw.in/top-stories/13b", True),
    ("Sureshta Devi ruling", "https://www.sci.gov.in/amardeep.pdf", False),                   # another case's name
    ("Bar Council guidelines", "https://www.livelaw.in/top-stories/13b", False),
])
def test_a_link_label_must_match_its_page_title_or_issuer(anchor, url, ok):
    problems = link_label_problems(f'<p><a href="{url}">{anchor}</a></p>', LINK_PACK)
    assert (problems == []) is ok
    if not ok:
        assert f'"{anchor}" on {url}' in problems[0] and "page title" in problems[0]


def test_a_mismatched_anchor_fails_link_labels(site):
    html = '<p>Read the <a href="https://www.sci.gov.in/amardeep.pdf">Sureshta Devi ruling</a>.</p>'
    req = ContentRequest("t", "a", "t", keywords="k", research_pack=LINK_PACK)
    line = next(x for x in seo_checklist(ArticleView.from_html(html), _pkg_for(html), req) if f" · {LABELS_RULE} · " in x)
    assert line.startswith("FAIL") and "reword each anchor" in line


def test_a_grounded_legal_article_is_not_offered_unchecked_act_pages():
    import legal_checks
    assert "indiacode.gov.in/handle" in legal_checks.writing_rules("mutual consent divorce")
    assert "indiacode.gov.in/handle" not in legal_checks.writing_rules("mutual consent divorce", links=False)
    reviser = Path(__file__).resolve().parent.parent / "src" / "content_reviser.py"
    assert "certain exists" not in reviser.read_text(encoding="utf-8")


def test_legal_research_reads_the_checked_act_pages_into_the_pack():
    act_text = "THE HINDU MARRIAGE ACT, 1955. 13B. Divorce by mutual consent. " * 20
    seen = []

    def fetch(url):
        seen.append(url)
        return (f"<html><title>Hindu Marriage Act</title><body><p>{act_text}</p></body></html>", "text/html") \
            if "496388" in url else None

    def ask(system, user, schema):
        if "13B. Divorce by mutual consent" in user:
            return json.dumps({"facts": [{"fact": "Section 13B provides divorce by mutual consent", "kind": "statute",
                                          "quote": "13B. Divorce by mutual consent"}]})
        return divorce_ask(system, user, schema)
    pack = research_topic("Mutual consent divorce in India", ["mutual consent divorce india"], cfg=_cfg(),
                          provider=SetSearch(AUTHORITIES, CURRENT), ask=ask, fetch=fetch, today=TODAY)
    assert "https://indiacode.gov.in/handle/123456789/496388" in seen
    act = next(s for s in pack.sources if s.url.endswith("496388"))
    assert act.authority == "statute" and act.issuer == "India Code" and act.query_set == "authority"
    assert any(d["url"].endswith("496400") and d["reason"] == "no readable text" for d in pack.dropped)


# -- 6. repeated sentences: no appended copies, and the gate fails a repeat -----------------------------

PARA = ("<p>Both spouses must agree to end the marriage and must have lived apart for at least one year before "
        "filing.</p>")
LINKED = ('<p>Both spouses must agree to end the marriage and must have lived apart for at least one year before '
          'filing, as the <a href="https://lawfirm.example/contested-divorce/">contested divorce guide</a> explains.</p>')


def test_an_inserted_copy_of_a_paragraph_with_a_link_added_is_dropped():
    blocks = ["<h2>Who can file?</h2>", PARA, "<p>The court then records statements.</p>"]
    out, applied = apply_block_edits(blocks, [BlockEdit(action="insert_after", block=1, html=LINKED)])
    assert out == blocks and applied == 0
    new = "<p>Either spouse can withdraw consent before the decree, as the Supreme Court held in 1991.</p>"
    out, applied = apply_block_edits(blocks, [BlockEdit(action="insert_after", block=1, html=new)])
    assert out[2] == new and applied == 1                       # something new is still inserted
    out, applied = apply_block_edits(blocks, [BlockEdit(action="replace", block=1, html=LINKED)])
    assert out[1] == LINKED and applied == 1                    # the link goes on the block that holds the words


def test_two_copies_of_one_insert_in_the_same_revision_keep_only_the_first():
    blocks = ["<h2>Steps</h2>", "<p>The court then records statements.</p>"]
    new = "<p>Either spouse can withdraw consent before the decree, as the Supreme Court held in 1991.</p>"
    out, applied = apply_block_edits(blocks, [BlockEdit(action="insert_after", block=0, html=new),
                                              BlockEdit(action="insert_after", block=1, html=new)])
    assert out.count(new) == 1 and applied == 1


def test_a_sentence_written_twice_fails_the_gate_and_is_quoted(site):
    html = PARA + "<p>The court then records statements.</p>" + LINKED + PARA
    line = next(x for x in seo_checklist(ArticleView.from_html(html), _pkg_for(html),
                                         ContentRequest("t", "a", "t", keywords="k")) if f" · {REPEATS_RULE} · " in x)
    assert line.startswith("FAIL") and "Both spouses must agree to end the marriage" in line
    assert "delete or rewrite every later copy" in line


def test_short_repeats_and_distinct_sentences_pass():
    assert repeated_sentences(["Yes. It depends.", "Yes. It depends on the court and the state."]) == []
    assert repeated_sentences(["The court then records statements of both spouses.",
                               "The Family Court then hears the second motion after six months."]) == []
    assert repeated_sentences(["The court then records statements of both spouses.",
                               "The court then records statements of both spouses, as the guide explains."]) == [
        "The court then records statements of both spouses."]


# -- 7. no first-person advice on sensitive topics -------------------------------------------------------


def test_the_voice_rules_drop_first_person_opinions_for_a_sensitive_topic():
    assert "I'd start with" in style.voice_rules()
    rules = style.voice_rules(sensitive=True)
    assert "I'd start with" not in rules and "No first-person advice or opinions" in rules
    assert "No first-person advice" in humanizer.VOICE_PROMPT_SENSITIVE
    assert "At most one first-person opinion" not in humanizer.VOICE_PROMPT_SENSITIVE


@pytest.mark.parametrize("text,found", [
    ("I'd file the second motion as soon as the six months end.", True),
    ("If I were you, I would wait.", True),
    ("In my view the waiver is worth asking for.", True),
    ("You can file the second motion after six months.", False),
    ("We have handled over 200 such cases at our firm.", False),     # OUR EXPERIENCE: we/our is fine
])
def test_first_person_advice_is_spotted(text, found):
    assert bool(style.first_person_advice([text])) is found


def test_the_humanizer_may_not_add_first_person_advice_on_a_sensitive_topic():
    original = "You can ask the court to waive the six-month wait after the first motion."
    rewrite = "I'd ask the court to waive the six-month wait after the first motion."
    assert humanizer._adds_first_person(original, rewrite)
    assert not humanizer._acceptable(original, rewrite, "", sensitive=True)


def _first_person_line(html, **req):
    lines = seo_checklist(ArticleView.from_html(html), _pkg_for(html), ContentRequest("t", "a", "t", **req))
    return next((x for x in lines if f" · {FIRST_PERSON_RULE} · " in x), None)


def test_first_person_advice_fails_the_gate_on_a_legal_topic_only(site):
    html = "<p>I'd file the waiver one week after the first motion.</p><p>The court decides.</p>"
    line = _first_person_line(html, keywords="mutual consent divorce", research_pack=FC_PACK)
    assert line.startswith("FAIL") and "I'd file the waiver" in line and "second person" in line
    legal_no_pack = _first_person_line(html, keywords="mutual consent divorce")
    assert legal_no_pack.startswith("FAIL")                         # read as legal from the topic
    assert _first_person_line(html, keywords="sourdough baking tips") is None


# -- 8. keyword case --------------------------------------------------------------------------------------


@pytest.mark.parametrize("keyword,shown", [
    ("mutual consent divorce india", "mutual consent divorce India"),
    ("section 13b hindu marriage act", "Section 13B Hindu Marriage Act"),
    ("posh act compliance", "POSH Act compliance"),
    ("supreme court mutual consent divorce", "Supreme Court mutual consent divorce"),
    ("gst rates for restaurants", "GST rates for restaurants"),
    ("remote work tips", "remote work tips"),
])
def test_the_keyword_is_written_with_its_proper_nouns_capitalised(keyword, shown):
    assert seo.display_keyword(keyword) == shown


def test_a_name_the_article_only_writes_capitalised_counts_as_one():
    assert seo.display_keyword("divorce lawyer in sector 9", "<p>Our office is in Sector 9 of the city.</p>") == \
        "divorce lawyer in Sector 9"


def test_the_keyword_fixes_use_the_capitalised_form():
    asked = []

    def ask(inner, keyword, where):
        asked.append(keyword)
    html = "<h2>How it works</h2><p>Both spouses agree.</p><p>Then the court decides.</p>"
    seo_autofix.keyword_prominence(html, "mutual consent divorce india", ask)
    assert asked and all(k == "mutual consent divorce India" for k in asked)
    new_html, _ = seo_autofix.keyword_heading(html, "mutual consent divorce india")
    assert "Mutual consent divorce India: How it works" in new_html
    assert seo_autofix.keyword_title("How it works", "mutual consent divorce india") == \
        "Mutual consent divorce India: How it works"
    assert '"mutual consent divorce India"' in cg.blog_seo_rules("mutual consent divorce india", "t", [])


def test_a_lowercase_proper_noun_fails_keyword_case(site):
    html = "<p>Mutual consent divorce india takes six months under the gst rules.</p>"
    lines = seo_checklist(ArticleView.from_html(html), _pkg_for(html),
                          ContentRequest("t", "a", "t", keywords="mutual consent divorce india"))
    line = next(x for x in lines if f" · {KEYWORD_CASE_RULE} · " in x)
    assert line.startswith("FAIL") and "india -> India" in line and "gst -> GST" in line
    ok = "<p>Mutual consent divorce in India takes six months.</p>"
    line = next(x for x in seo_checklist(ArticleView.from_html(ok), _pkg_for(ok),
                                         ContentRequest("t", "a", "t", keywords="mutual consent divorce india"))
                if f" · {KEYWORD_CASE_RULE} · " in x)
    assert line.startswith("PASS")


def test_ordinary_words_that_look_like_acronyms_are_not_flagged():
    assert seo.lowercase_proper_nouns("<p>A posh restaurant near the fir trees.</p>") == []
