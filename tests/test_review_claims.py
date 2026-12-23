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


# -- the second review ---------------------------------------------------------------------
@pytest.mark.parametrize(("claim", "quote"), [
    ("The committee has at least 4 members.", "the committee shall have at least four members"),
    ("File 3 copies.", "three copies of the plaint are filed"), ("There are 2 motions.", "the act requires two motions"),
    ("A court under Section 24 may order interim support.", "the court may order interim support under section 24"),
    ("The fine is Rs 1,500.", "a fine of one thousand five hundred rupees"), ("The limit is Rs 1.5 lakh.", "one lakh fifty thousand rupees"),
    ("Live apart for one year.", "living separately for twelve months"), ("Report within 24 hours.", "it is reported within one day"),
    ("The fee is five to ten lakh rupees.", "between rs 5 lakh and rs 10 lakh"),
    ("Section 13(1)(ib) covers desertion.", "section 13(1)(ia) and (ib) of the act"), ("Section 13(1) lists the grounds.", "under section 13(1)(ia)"),
    ("The Punjab and Haryana High Court allowed it.", "the high court of punjab & haryana allowed the plea"),
    ("The Concerned High Court decides.", "an appeal lies to the high court"),
    ("It ends on 5 May.", "it ends on 5 may"),
    ("There are two motions.", "one motion comes six months after the other"), ("The Act of 1996 read with the rules applies.", "the act, 19961 read with the rules"),
])
def test_right_claims_in_other_words(claim, quote):
    assert cm.mismatch(claim, quote, quote, quote) == ""


@pytest.mark.parametrize(("claim", "quote"), [
    ("Section 13(1)(ib) covers cruelty.", "section 13(1)(ia) deals with cruelty"),
    ("The committee has four members.", "the committee shall have seven members"),
    ("It covers offices with 20 or more employees.", "rule 20: offices with 10 or more employees"),
    ("The Madhya Pradesh High Court held so.", "the andhra pradesh high court held so"),
    ("The Faridabad High Court held so.", "the delhi high court held so"),
    ("The fee is $500.", "the fee is rs 500"), ("File by the end of March.", "file by the end of july"),
    ("The fine is Rs 500.", "a fine of one thousand five hundred rupees"), ("Live apart for two years.", "living separately for twelve months"),
])
def test_wrong_claims_the_second_review_found(claim, quote):
    assert cm.mismatch(claim, quote, quote, quote)


def test_an_invented_case_in_a_legal_article_is_seen():
    text = "Meera Nair vs Arjun Menon lets couples skip the wait."
    pack = {"today": "2026-12-23", "created_at": "invented", "categories": ["legal"], "sensitive": True,
            "sources": [{"id": "S1", "url": "https://a.gov.in/x", "title": "t", "text": "Couples may ask to skip the wait.", "facts": []}]}
    claim = '{"claims": [{"claim": "%s", "kind": "authority", "verdict": "supported", "source_id": "S1", "evidence": "ask to skip the wait"}]}'
    [c] = fc.check_article(_pkg(f"<p>{text}</p>"), {**pack, "created_at": "i2"}, ask=lambda *a: claim % text).claims
    assert c.verdict == "unsupported" and "names the case" in c.note


# -- the third review ----------------------------------------------------------------------
@pytest.mark.parametrize(("claim", "quote"), [
    ("Pay the first TDS instalment by 7 May.", "due date 7 may"), ("The last date is 7 May.", "due by 7 may each year"),
    ("After High Court approval, the merger takes effect.", "the merger takes effect once the high court approves it"),
    ("Approach High Court benches for bail.", "bail lies before the high court"), ("Next.js 15 needs React.", "next.js needs react"),
    ("Alimony vs Maintenance: both are support.", "alimony and maintenance are both support"),
])
def test_right_claims_the_third_review_found_refused(claim, quote):
    assert cm.mismatch(claim, quote, quote, quote) == ""


@pytest.mark.parametrize(("claim", "quote"), [
    ("The deadline is 15 May.", "the deadline is 15 june"), ("The last date is 7 May.", "the last date is 7 june"),
    ("In Commissioner of Police vs Acharya Jagadishwarananda the Supreme Court allowed the ban.", "the supreme court allowed the ban"),
])
def test_wrong_claims_the_third_review_found_accepted(claim, quote):
    assert cm.mismatch(claim, quote, quote, quote)


@pytest.mark.parametrize("title", ["Gift Deed vs Sale Deed", "GST vs VAT Explained", "Resignation vs Termination", "Joint Custody vs Sole Custody"])
def test_a_comparison_title_on_a_legal_topic_is_no_case(title):
    pack = {"today": "2026-12-23", "created_at": title, "categories": ["legal"], "sensitive": True, "sources": []}
    rep = fc.check_article(_pkg(title=title), pack, ask=lambda *a: '{"claims": []}')
    assert rep.checked and rep.unchecked == []


@pytest.mark.parametrize("title", ["Redux vs Zustand: Which State Library to Pick", "MacBook Air vs Surface Pro", "Private Limited vs LLP in India"])
def test_more_comparisons_that_are_no_case(title):
    assert fc.uncovered(_pkg(title=title), []) == []


def test_a_count_in_a_list_item_is_seen():
    assert fc.uncovered(_pkg("<ul><li>Over 12,000 firms fined</li></ul><h2>25 Things to Know</h2>"), []) == ["Over 12,000 firms fined"]


def test_only_the_date_line_itself_is_left_out():
    html = "<p><em>Last updated:</em> December 2026</p><p>The fine is Rs 5,000.</p><p>See <em>this</em></p>"
    assert "The fine is Rs 5,000." in fc.uncovered(_pkg(html), [])


@pytest.mark.parametrize(("claim", "figure"), [("Over 12,000 firms were fined.", True), ("The court must decide within 60 days.", True), ("Over 90 firms were fined.", True), ("66% of cases are settled.", True),
                                               ("Block 30 minutes every Friday.", False), ("Start with 3 pillars.", False)])
def test_a_statistic_labelled_as_advice_still_counts(claim, figure):
    from content_evaluator import states_a_figure

    assert states_a_figure(fc.Claim(claim=claim, kind="other", verdict="unsupported")) is figure
