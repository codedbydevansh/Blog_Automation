"""Targeted revisions: only the blocks the review names change; the rest of the article is left as it was."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import content_reviser  # noqa: E402
import humanizer  # noqa: E402
from content_evaluator import CriterionResult, QualityReport, SectionResult  # noqa: E402
from content_generator import ContentPackage  # noqa: E402
from content_reviser import BlockEdit, apply_block_edits, split_blocks  # noqa: E402

ARTICLE = (
    "<p>Intro paragraph about divorce filing in Faridabad.</p>\n"
    "<h2>How does it work?</h2>\n"
    "<ul>\n<li>Step one <ul><li>nested</li></ul></li>\n<li>Step two</li>\n</ul>\n"
    "<p>[[visual:flow]]</p>\n"
    "<p>A paragraph with <a href=\"https://example.org/x\">a link</a> and<br>a break.</p>\n"
    "<table><tr><td>a</td></tr></table>"
)


def test_split_blocks_keeps_nesting_and_order():
    blocks = split_blocks(ARTICLE)
    assert blocks == [
        "<p>Intro paragraph about divorce filing in Faridabad.</p>",
        "<h2>How does it work?</h2>",
        "<ul>\n<li>Step one <ul><li>nested</li></ul></li>\n<li>Step two</li>\n</ul>",
        "<p>[[visual:flow]]</p>",
        "<p>A paragraph with <a href=\"https://example.org/x\">a link</a> and<br>a break.</p>",
        "<table><tr><td>a</td></tr></table>",
    ]
    assert "\n".join(blocks).replace("\n", "") == ARTICLE.replace("\n", "")


def test_split_blocks_keeps_loose_text_and_unclosed_tail():
    assert split_blocks("loose <p>a</p> more <p>open") == ["loose", "<p>a</p>", "more", "<p>open"]


def test_apply_edits_replace_insert_delete():
    blocks = split_blocks(ARTICLE)
    out, n = apply_block_edits(blocks, [
        BlockEdit(action="replace", block=0, html="<p>New intro.</p>"),
        BlockEdit(action="insert_after", block=1, html="<p>Inserted.</p>"),
        BlockEdit(action="insert_after", block=-1, html="<p>First.</p>"),
        BlockEdit(action="delete", block=5),
    ])
    assert n == 4
    assert out[:4] == ["<p>First.</p>", "<p>New intro.</p>", "<h2>How does it work?</h2>", "<p>Inserted.</p>"]
    assert "<table><tr><td>a</td></tr></table>" not in out


def test_apply_edits_refuses_unsafe_and_placeholder_changes():
    blocks = split_blocks(ARTICLE)
    out, n = apply_block_edits(blocks, [
        BlockEdit(action="replace", block=3, html="<p>gone graphic</p>"),     # placeholder block
        BlockEdit(action="delete", block=3),
        BlockEdit(action="replace", block=0, html="<h1>Title</h1>"),
        BlockEdit(action="replace", block=1, html="<script>x</script>"),
        BlockEdit(action="insert_after", block=0, html="<p>[[visual:new]]</p>"),
        BlockEdit(action="replace", block=99, html="<p>out of range</p>"),
        BlockEdit(action="replace", block=2, html=""),                          # empty replace is no change
    ])
    assert n == 0 and out == blocks


def _pkg(html=ARTICLE * 1):
    return ContentPackage(
        blog_title="Divorce Filing in Faridabad", seo_title="Divorce Filing", meta_description="Guide.",
        estimated_ai_cost="$0", blog_html=html, slug="divorce-filing", focus_keyword="divorce filing", lsi_keywords=["court marriage"],
        linkedin_post="x", x_post="x", instagram_caption="x",
    )


def _report(blog_score=88, floor_fail=False):
    crit = [CriterionResult(key="facts", label="Factual accuracy", weight=1, score=40 if floor_fail else 85)]
    return QualityReport(
        overall_score=blog_score, threshold=85, criterion_floor=50, passed=False, status="NEEDS_REVIEW",
        blog=SectionResult(name="blog", score=blog_score, criteria=crit), social=SectionResult(name="social", score=90),
        social_platforms={}, seo_checklist=["FAIL · Trusted sources · none"], ai_judge_available=True,
    )


class _Req:
    topic = "divorce filing"
    audience = "couples"
    tone = "plain"
    keywords = "divorce filing"
    experience = ""

    def internal_link_dicts(self):
        return []


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(content_reviser, "ollama_settings",
                        lambda: {"model": "m", "num_ctx": 8192, "blog_temperature": 0.5, "min_words": 5})
    monkeypatch.setattr(content_reviser, "blog_seo_rules", lambda *a, **k: "rules")
    monkeypatch.setattr(content_reviser, "settle_visuals", lambda html, specs: (html, specs))
    monkeypatch.setattr(content_reviser, "finalize_links", lambda html, links, **k: html)


def test_targeted_revision_changes_only_named_blocks(monkeypatch, quiet):
    sent = {}

    def ask(**kw):
        sent.update(kw)
        return json.dumps({"edits": [{"action": "replace", "block": 0, "html":
                                      "<p>Intro on divorce filing — see <a href=\"https://indiacode.nic.in\">the Act</a>.</p>"}],
                           "lsi_keywords": ["mutual consent divorce", "court marriage"]})

    monkeypatch.setattr(content_reviser, "_ask_ollama", ask)
    out = content_reviser.revise_blog_targeted(_pkg(), _report(), _Req())
    blocks = split_blocks(out.blog_html)
    assert "indiacode.nic.in" in blocks[0] and "—" not in blocks[0]          # em dash cleaned
    assert blocks[1:] == split_blocks(ARTICLE)[1:]                                 # the rest untouched
    assert out.lsi_keywords == ["mutual consent divorce", "court marriage"]
    assert out.blog_title == "Divorce Filing in Faridabad" and out.slug == "divorce-filing"
    assert "[3] <p>[[visual:flow]]</p>" in sent["user"]                            # numbered blocks sent
    assert sent["opts"]["num_predict"] == 4096


def test_targeted_revision_that_changes_nothing_raises(monkeypatch, quiet):
    monkeypatch.setattr(content_reviser, "_ask_ollama", lambda **kw: json.dumps({"edits": []}))
    with pytest.raises(RuntimeError, match="changed nothing"):
        content_reviser.revise_blog_targeted(_pkg(), _report(), _Req())


def test_auto_falls_back_to_full_rewrite(monkeypatch, quiet):
    calls = []
    monkeypatch.setattr(content_reviser, "revise_blog_targeted", lambda *a: (_ for _ in ()).throw(RuntimeError("bad")))
    monkeypatch.setattr(content_reviser, "revise_blog", lambda *a: calls.append("full") or "full")
    assert content_reviser.revise_blog_auto(_pkg(), _report(), _Req()) == "full"


def test_auto_uses_full_rewrite_when_the_article_itself_fails(monkeypatch, quiet):
    used = []
    monkeypatch.setattr(content_reviser, "revise_blog_targeted", lambda *a: used.append("targeted"))
    monkeypatch.setattr(content_reviser, "revise_blog", lambda *a: used.append("full"))
    content_reviser.revise_blog_auto(_pkg(), _report(blog_score=70), _Req())
    content_reviser.revise_blog_auto(_pkg(), _report(floor_fail=True), _Req())
    assert used == ["full", "full"]
    content_reviser.revise_blog_auto(_pkg(), _report(), _Req())
    assert used[-1] == "targeted"


def test_auto_respects_the_switch(monkeypatch, quiet):
    monkeypatch.setenv("QUALITY_TARGETED_REVISIONS", "false")
    used = []
    monkeypatch.setattr(content_reviser, "revise_blog_targeted", lambda *a: used.append("targeted"))
    monkeypatch.setattr(content_reviser, "revise_blog", lambda *a: used.append("full"))
    content_reviser.revise_blog_auto(_pkg(), _report(), _Req())
    assert used == ["full"]


def test_voice_skips_paragraphs_already_humanized():
    old = "<p>" + "Old paragraph that was already rewritten for voice and rhythm earlier on. " * 2 + "</p>"
    new_p = "<p>" + "Brand new paragraph that the revision added to fix a missing source link. " * 2 + "</p>"
    seen = []

    def ask(items_json, keyword):
        seen.extend(i["paragraph"] for i in json.loads(items_json))
        return json.dumps({"rewrites": []})

    humanizer.voice_html(old + new_p, "", ask=ask, changed_from=old)
    assert len(seen) == 1 and seen[0].startswith("Brand new")


def test_edit_that_adds_a_repeat_is_dropped():
    blocks = ["<ul><li>Which parent has physical custody, and on which days.</li></ul>", "<p>Fine.</p>"]
    padded = ("<ul><li>Spell out which parent has physical custody and on which days. Write down which parent "
              "has physical custody and on which days.</li></ul>")
    out, n = apply_block_edits(blocks, [BlockEdit(action="replace", block=0, html=padded),
                                        BlockEdit(action="insert_after", block=1, html="<p>" + padded[8:-10] + "</p>")])
    assert n == 0 and out == blocks


def test_targeted_prompt_lists_only_unmet_rules_and_missing_lsi(monkeypatch, quiet):
    sent = {}
    monkeypatch.setattr(content_reviser, "_ask_ollama",
                        lambda **kw: sent.update(kw) or json.dumps({"lsi_keywords": ["court marriage", "13b petition"]}))
    report = _report()
    report.seo_checklist.append("FAIL · LSI variations · 0 used")
    report.blog.criteria[0].suggestions.append("Add a next-steps section")
    content_reviser.revise_blog_targeted(_pkg(), report, _Req())
    assert "Not met: Trusted sources · none" in sent["user"]
    assert "LSI phrases not yet in the text word for word: court marriage" in sent["user"]
    assert "next-steps section" not in sent["user"]
