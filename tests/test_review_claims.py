"""Wrong figures, dates and sub-sections that passed, and right ones that were refused (found by the independent review of the audit fixes)."""
import pytest

import claim_match as cm
import fact_check as fc
import style
from content_generator import ContentPackage


def _pkg(html="<p>x</p>", title="Title"):
    return ContentPackage(blog_title=title, seo_title="T", meta_description="M", estimated_ai_cost="", blog_html=html,
                          linkedin_post="", x_post="", instagram_caption="")


@pytest.mark.parametrize(("claim", "quote"), [
    ("Every office with 20 or more employees needs a committee.", "every office with 10 or more employees shall constitute a committee"),
    ("File it by 31 March 2026.", "the return shall be filed by 31 july 2026"),
    ("File it by March 31, 2026.", "the last date is 30.06.2026"),
    ("The new rule applies from March 2026.", "the rule applies from july 2026"),
    ("The filing fee is 500.", "the filing fee is 300"),
    ("Section 13B(2) sets the first motion.", "under section 13b(1) a petition may be presented"),
    ("Reply within 80 days.", "within one hundred and eighty days of the notice"),
])
def test_a_wrong_figure_date_or_subsection_is_refused(claim, quote):
    assert cm.mismatch(claim, quote, quote, quote)


@pytest.mark.parametrize(("claim", "quote"), [
    ("Reply within 180 days.", "within a period of one hundred and eighty days from the date"),
    ("The limit is 120 days.", "not later than one hundred and twenty days"),
    ("Pay Rs 250 to file.", "a fee of two hundred and fifty rupees shall be paid"),
    ("An office with 10 or more employees needs a committee.", "a workplace having ten or more employees"),
    ("File it by 31 July 2026.", "last date: 31st july, 2026"), ("File it by July 31, 2026.", "due on 31.07.2026"),
    ("Section 13B(2) sets a wait of six months.", "section 13b (2) on the motion made not earlier than six months"),
    ("Section 13B(2) sets a wait of six months.", "13b. divorce by mutual consent. (2) not earlier than six months"),
    ("The jurisdictional High Court decides.", "an appeal lies to the high court"), ("Your High Court decides.", "the high court shall decide"),
    ("The Supreme Court allowed it.", "the apex court allowed the appeal"),
    ("Next.js vs Remix: both render on the server.", "both frameworks render on the server"),
])
def test_a_right_figure_in_other_words_is_accepted(claim, quote):
    assert cm.mismatch(claim, quote, quote, quote) == ""


def test_a_figure_elsewhere_on_the_page_counts_only_where_the_page_talks_about_the_claim():
    far = "x y z. " * 600
    page = f"a fine is payable for late filing. {far} the registration charge for trusts is rs 50,000 in all."
    assert cm.mismatch("The fine for late filing is Rs 50,000.", "a fine is payable", page, page)
    page = f"a fine is payable for late filing. {far} the fine for late filing is rs 50,000 in all."
    assert cm.mismatch("The fine for late filing is Rs 50,000.", "a fine is payable", page, page) == ""


@pytest.mark.parametrize("text", ["a" + " " * 60000 + "b", "A." * 30000, "word " * 12000, "1 " * 30000, "one hundred and " * 4000])
def test_long_odd_text_is_read_quickly(text):
    import time

    t0 = time.perf_counter()
    cm.quantities(text), cm.cases(text), cm.dates(text), cm.counts(text), cm.references(text), style.stutters(text)
    assert time.perf_counter() - t0 < 5


@pytest.mark.parametrize("title", ["Next.js vs Remix: Which to Pick", "Mutual vs Contested Divorce in India", "Notion vs. Trello", "Myth vs Fact"])
def test_a_comparison_is_not_a_court_case(title):
    assert fc.uncovered(_pkg(title=title), []) == []


@pytest.mark.parametrize("sentence", ["In Rajesh Sharma vs State of UP, bail was refused.", "In Rakesh Raman vs Kavita the Supreme Court allowed it.",
                                      "Amardeep Singh v. Harveen Kaur settled this."])
def test_a_court_case_nobody_checked_is_still_reported(sentence):
    assert fc.uncovered(_pkg(f"<p>{sentence}</p>"), []) == [sentence]


def test_dates_and_counts_nobody_checked_are_reported():
    html = "<h2>15 Questions to Ask</h2><p>The new rule started on 5 March 2025. Over 12,000 firms were fined. Pick 3 pillars first.</p>"
    assert fc.uncovered(_pkg(html), []) == ["The new rule started on 5 March 2025.", "Over 12,000 firms were fined."]
    claims = [fc.Claim(claim="The rule started on 5 March 2025", kind="date"), fc.Claim(claim="12,000 firms were fined", kind="statistic")]
    assert fc.uncovered(_pkg(html), claims) == []


def test_the_date_line_and_source_list_the_code_writes_are_not_claims():
    html = ('<p><em>Last updated: 21 December 2026</em></p><p>Text.</p><h2>Sources</h2><ul><li>A vs B on 9 February, 2026 '
            '(indiankanoon.org)</li></ul>')
    assert fc.uncovered(_pkg(html), []) == []


def test_the_second_ask_lets_the_checker_answer_for_plain_advice():
    asked = []

    def ask(system, user, schema):
        asked.append(user)
        if len(asked) == 1:
            return '{"claims": []}'
        return '{"claims": [{"claim": "Block 30 minutes every Friday to review tickets.", "kind": "other", "verdict": "unsupported"}]}'

    html = "<p>Block 30 minutes every Friday to review tickets.</p>"
    rep = fc.check_article(_pkg(html), {"today": "2026-12-23", "created_at": "advice", "sources": []}, ask=ask)
    assert "one claim for every sentence" in asked[1] and 'kind "other"' in asked[1]
    assert rep.checked and rep.unchecked == []
