"""Repeated phrases, locked meaning, whole articles for the judge, and facts in graphics and alt text (audit Q2, Q3, A9, A12)."""
import json

import pytest

import claim_match
import content_evaluator as ce
import fact_check
import humanizer
import pipeline
import seo_autofix
import style
import visuals as vis
from content_generator import ContentPackage


# -- sentences -------------------------------------------------------------------
@pytest.mark.parametrize(("text", "count"), [
    ("In Amardeep Singh v. Harveen Kaur (2017), the Court agreed. It waived the wait.", 2),
    ("Pay Rs. 500 under Sec. 5. Keep the receipt.", 2), ("See Notification No. 36. It applies now.", 2),
    ("Can you appeal? No. The order is final.", 3), ("Mr. A. K. Rao appeared. He won.", 2),
])
def test_abbreviations_do_not_end_a_sentence(text, count):
    assert len(style._sentences(text)) == count == len(ce.sentences_of(text)) == len(claim_match.sentences(text))


# -- phrases written twice ----------------------------------------------------------
STUTTERS = ["Group the file before you meet a lawyer. Group the file before you meet a lawyer. Then call.",
            "Amardeep Singh v. In Amardeep Singh v. In Amardeep Singh v. Harveen Kaur", "Prompt versioning. Prompt versioning. Prompts live in Git."]


@pytest.mark.parametrize("text", STUTTERS)
def test_a_phrase_written_twice_in_a_row_is_found_and_collapsed(text):
    assert style.stutters(text)
    once = style.collapse_stutters(style.collapse_stutters(text))
    assert not style.stutters(once) and len(once) < len(text)


@pytest.mark.parametrize("text", ["It gets more and more and more complex.", "Go step by step by phone.", "No, no, no.", "Year after year after year, costs rise.",
                                  "File in the family court. The family court then lists it."])
def test_ordinary_repeats_are_left_alone(text):
    assert style.stutters(text) == []


def test_a_rewrite_of_half_a_sentence_cannot_repeat_the_case_name():
    html = ("<p>In Amardeep Singh v. Harveen Kaur (Supreme Court, 2017), the Court held that the six-month period is directory, not mandatory, "
            "and may be waived.</p>")
    good = ("In Amardeep Singh v. Harveen Kaur (Supreme Court, 2017), the Court held that the six-month period is directory and may be waived.")
    out, _ = humanizer.humanize_html(html, ask=lambda items, kw: json.dumps(
        {"rewrites": [{"id": i["id"], "rewrite": good} for i in json.loads(items)]}))
    assert out.count("Amardeep") == 1


def test_the_rewriter_is_told_what_a_hidden_label_says_and_may_not_repeat_it():
    html = "<li><strong>Prompt versioning.</strong> Prompts live in version control beside their scores for every release.</li>"
    seen = {}

    def ask(items, kw):
        seen["items"] = json.loads(items)
        return json.dumps({"rewrites": [{"id": i["id"], "rewrite": "[L1] Prompt versioning. Prompts live in version control right beside their "
                                         "scores for every release."} for i in seen["items"]]})

    out, changes = humanizer.voice_html(html, ask=ask)
    assert seen["items"][0]["tokens"] == {"L1": "Prompt versioning."}
    assert out == html and changes == []


def _pkg(html="<p>x</p>", **k):
    return ContentPackage(**{**{"blog_title": "Title", "seo_title": "T", "meta_description": "M", "estimated_ai_cost": "", "blog_html": html,
                                    "linkedin_post": "", "x_post": "", "instagram_caption": ""}, **k})


def test_autofix_keeps_one_copy_and_leaves_linked_repeats_to_the_gate():
    assert seo_autofix.without_stutters(f"<p>{STUTTERS[0]}</p>") == "<p>Group the file before you meet a lawyer. Then call.</p>"
    linked = '<p>For the full reasoning, read the note. For the full reasoning, <a href="https://x.example/">read the note</a>.</p>'
    assert seo_autofix.without_stutters(linked) == linked
    request = ce.ContentRequest(topic="t", audience="a", tone="t")
    line = next(x for x in ce.seo_checklist(ce.ArticleView.from_html(linked), _pkg(linked), request) if "Repeated phrases" in x)
    assert line.startswith("FAIL")


# -- the judge ----------------------------------------------------------------------
def test_the_judge_reads_the_whole_article():
    html = "".join(f"<p>Paragraph {i} explains one more step of the process in plain words.</p>" for i in range(400)) + "<h2>Next steps</h2><p>THE END.</p>"
    asked = {}
    ce.judge_blog(ce.ArticleView.from_html(html), _pkg(html), ce.ContentRequest(topic="t", audience="a", tone="t"), ce.QualitySettings(),
                  lambda system, user, schema, settings: asked.setdefault("user", user) and None)
    assert "THE END." in asked["user"] and "truncated" not in asked["user"]


# -- locked meaning -------------------------------------------------------------------
@pytest.mark.parametrize(("original", "rewrite"), [
    ("In Amardeep Singh v. Harveen Kaur the Supreme Court held this.", "In Rajesh Sharma v. Union the Supreme Court held this."),
    ("The Supreme Court held this in 2017.", "The High Court held this in 2017."),
    ("The court may grant bail in such a case.", "The court must grant bail in such a case."),
    ("You cannot appeal the order after that.", "You can appeal the order after that."),
    ("The husband pays maintenance until the decree.", "The wife pays maintenance until the decree."),
    ("This is a ground for annulment, not divorce.", "This is a ground for annulment and divorce."),
    ("The landlord must give notice.", "You must give notice."),
])
def test_a_rewrite_that_changes_the_meaning_is_refused(original, rewrite):
    assert not fact_check.same_facts(original, rewrite) or claim_match.meaning_changed(original, rewrite)
    assert not humanizer._acceptable(original, rewrite, "")


@pytest.mark.parametrize(("original", "rewrite"), [
    ("Growth came from deleting pages, not publishing them.", "Deleting weak pages is what brought the growth."),
    ("The court may grant bail in such a case.", "In such a case, the court can grant bail."),
    ("The Supreme Court held this in 2017.", "Back in 2017, the Supreme Court said so."),
    ("You do not need a lawyer for this step.", "You don't need a lawyer for this step."),
    ("The husband pays maintenance until the decree.", "Until the decree, the husband keeps paying maintenance."),
])
def test_an_honest_rewrite_is_accepted(original, rewrite):
    assert fact_check.same_facts(original, rewrite) and claim_match.meaning_changed(original, rewrite) == ""


# -- graphics and alt text ----------------------------------------------------------
def _timeline(*items, title="Steps"):
    return vis.VisualSpec(id="t", kind="timeline", title=title, alt_text="x", items=[{"label": a, "detail": b} for a, b in items])


def test_a_text_graphic_may_only_show_the_articles_own_periods_and_amounts():
    article = "<p>The charge sheet follows within ninety days, and the fee is Rs 500.</p>"
    assert vis.data_backed(_timeline(("Week 1", "Collect papers"), ("Within 90 days", "Charge sheet"), ("Step 3", "Pay ₹500")), article)
    assert not vis.data_backed(_timeline(("Within 60 days", "Charge sheet")), article)
    assert not vis.data_backed(_timeline(("Day 60-90", "Charge sheet")), article)
    assert not vis.data_backed(_timeline(("Pay", "Fee of Rs 700")), article)


def test_alt_text_written_after_the_check_may_not_state_new_facts():
    pkg = _pkg("<p>Section 13B sets a wait of six months.</p>", blog_title="Mutual divorce")
    assert pipeline._checked_alt("A couple at a family court desk", pkg) == "A couple at a family court desk"
    for alt in ("Poster: file within 30 days", "The Supreme Court building", "A copy of the Indian Contract Act, 1872"):
        assert pipeline._checked_alt(alt, pkg) == "Illustration for the article: Mutual divorce"
