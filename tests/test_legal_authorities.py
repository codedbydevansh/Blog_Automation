"""Regressions from the "mutual consent divorce India" post (PLAN.md): legal posts must rest on the
controlling authorities. Fakes only: no network, no WordPress or Discord."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import research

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
