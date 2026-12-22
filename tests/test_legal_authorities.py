"""Regressions from the "mutual consent divorce India" post (PLAN.md): legal posts must rest on the
controlling authorities. Fakes only: no network, no WordPress or Discord."""

import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import research
from grounding import prompt_block
from research import (
    GroundingConfig,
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
            assert call["start_date"] == "2025-12-21"               # the last 12 months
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
