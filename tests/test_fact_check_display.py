"""Grounded research, step 8: the sources and the fact check where a reviewer sees them.

The Discord approval card, the attached markdown report, and the blog's page in the admin
panel (blogs.fact_check). No network.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import blog_library
import client_registry
import discord_approval_bot as bot
from content_evaluator import QualityReport, SectionResult, report_to_markdown
from fact_check import Claim, FactCheckReport, SourceRef, source_refs

PACK = {
    "sources": [
        {"id": "S1", "url": "https://www.labour.gov.in/posh?id=7", "title": "POSH  Handbook", "domain": "labour.gov.in",
         "official": True, "trusted": False, "published_date": "2026-11-02", "updated_date": "",
         "fetched_at": "2026-12-21T10:00:00+00:00"},
        {"id": "S2", "url": "https://livelaw.in/x", "title": "Ruling", "domain": "livelaw.in",
         "official": False, "trusted": True, "published_date": "", "updated_date": "2026-12-01", "fetched_at": ""},
        {"id": "S3", "url": "https://blog.example/y", "title": "", "domain": "blog.example",
         "official": False, "trusted": False, "published_date": "", "updated_date": "", "fetched_at": ""},
    ],
}
HTML = '<p>See <a href="https://labour.gov.in/posh?id=7">the handbook</a> and <a href="https://labour.gov.in/posh?id=8">another</a>.</p>'

CLAIMS = [
    Claim(claim="IC needed at 10 employees", kind="law", verdict="supported", source_id="S1", evidence="10 or more"),
    Claim(claim="Most firms skip training", kind="statistic", verdict="unsupported"),
    Claim(claim="Members serve 5 years", kind="law", verdict="contradicted", source_id="S1",
          evidence="not exceeding 3 years", note="3 years"),
    Claim(claim="Fine of Rs 50,000", kind="amount", verdict="unsupported"),
]


def _fc(**kw) -> FactCheckReport:
    base = {"checked": True, "model": "m", "sensitive": True, "categories": ["legal"],
            "sources": source_refs(PACK, HTML), "claims": CLAIMS, "checked_at": "2026-12-21T10:05:00+00:00"}
    base.update(kw)
    return FactCheckReport(**base)


def _report(fc=None, passed=False) -> QualityReport:
    sec = SectionResult(name="Blog", score=70)
    return QualityReport(overall_score=70, threshold=75, criterion_floor=50, passed=passed,
                         status="PASSED" if passed else "NEEDS_REVIEW", blog=sec, social=SectionResult(name="Social"),
                         social_platforms={}, fact_check=fc,
                         failure_reasons=[] if passed else ["Fact check: 1 claim(s) contradict the research sources."])


# -- the source list -------------------------------------------------------------------
def test_sources_carry_their_dates_kind_and_whether_the_article_cites_them():
    refs = source_refs(PACK, HTML)
    assert [(r.id, r.kind, r.cited) for r in refs] == [("S1", "official", True), ("S2", "trusted", False), ("S3", "web", False)]
    assert refs[0].title == "POSH Handbook" and refs[0].published == "2026-11-02" and refs[0].fetched == "2026-12-21"
    assert refs[1].date == "2026-12-01" and refs[2].date == ""


def test_the_panel_summary_lists_flagged_claims_worst_first_and_counts_the_rest():
    data = _fc().panel_summary()
    assert (data["supported"], data["unsupported"], data["contradicted"]) == (1, 2, 1)
    assert [c["claim"] for c in data["flagged"]] == ["Members serve 5 years", "Fine of Rs 50,000", "Most firms skip training"]
    assert data["flagged"][1]["legal"] is True and data["flagged"][2]["legal"] is False
    assert [s["id"] for s in data["sources"]] == ["S1", "S2", "S3"]
    json.dumps(data)                                                     # plain JSON for the column


# -- Discord -----------------------------------------------------------------------------
def _card(report):
    embed = bot.build_approval_embed(approval_id="apr_x", blog_title="T", source_url="", preview_url="https://p.example/",
                                     seo_title="S", meta_description="M", ai_cost="$0", quality_report=report)
    return embed, {f.name: f.value for f in embed.fields}


def test_the_card_shows_sources_with_dates_and_the_flagged_claims():
    embed, fields = _card(_report(_fc()))
    sources = fields["📚 Sources (3 · 1 official · 1 cited)"]
    assert sources.splitlines()[0] == "`S1` [labour.gov.in](https://www.labour.gov.in/posh?id=7) · 2 November 2026 · official, cited"
    assert "updated 1 December 2026 · trusted" in sources and "no date shown" in sources
    facts = fields["🔎 Fact Check"]
    lines = facts.splitlines()
    assert lines[0] == "**1 supported · 2 unsupported · 1 contradicted**"
    assert lines[1].startswith("❌ Contradicted (legal): “Members serve 5 years” — S1 says “3 years”")
    assert lines[2].startswith("❓ Unsupported (legal): “Fine of Rs 50,000”")
    assert len(embed) <= bot.EMBED_BUDGET


def test_a_check_that_did_not_run_says_why_on_the_card():
    _, fields = _card(_report(_fc(checked=False, error="timed out", claims=[])))
    assert fields["🔎 Fact Check"] == "⚠️ Did not run: timed out"


def test_no_research_no_fact_fields():
    _, fields = _card(_report(None, passed=True))
    assert not any(name.startswith(("📚", "🔎")) for name in fields)


def test_a_long_fact_check_still_fits_the_card():
    many = [Claim(claim=f"Claim number {i} " + "x" * 150, kind="law", verdict="unsupported") for i in range(60)]
    refs = [SourceRef(id=f"S{i}", url=f"https://gov.example/{i}" + "/a" * 40, domain="gov.example", kind="official",
                      published="2026-01-01") for i in range(20)]
    embed, fields = _card(_report(_fc(claims=many, sources=refs)))
    assert len(embed) <= bot.EMBED_BUDGET
    assert all(len(v) <= 1024 for v in fields.values())
    assert "more claims (see attached report)" in fields["🔎 Fact Check"]


def test_markdown_injection_in_claims_is_escaped():
    bad = Claim(claim="**bold** [link](https://evil.test)", kind="other", verdict="unsupported")
    _, fields = _card(_report(_fc(claims=[bad])))
    assert "**bold**" not in fields["🔎 Fact Check"].split("\n", 1)[1]
    assert "\\[link](" in fields["🔎 Fact Check"]          # an escaped [ is not a link


# -- the attached report --------------------------------------------------------------------
def test_the_markdown_report_lists_every_source_and_claim():
    md = report_to_markdown(_report(_fc()), title="POSH")
    assert "## Fact check" in md and "- Topic: legal (sensitive)" in md
    assert "| S1 | [POSH Handbook](https://www.labour.gov.in/posh?id=7) | 2 November 2026 | official | yes | 21 December 2026 |" in md
    claims = md.split("### Claims", 1)[1]
    assert claims.index("Members serve 5 years") < claims.index("Fine of Rs 50,000") < claims.index("IC needed at 10")


def test_the_audit_cell_keeps_the_flagged_claims_when_the_report_is_long():
    many = [Claim(claim="ok " + "y" * 400, kind="other", verdict="supported", source_id="S1", evidence="z" * 300)
            for _ in range(120)]
    rep = _report(_fc(claims=many + CLAIMS))
    data = json.loads(rep.compact_json())
    assert {c["verdict"] for c in data["fact_check"]["claims"]} == {"unsupported", "contradicted"}


# -- the admin panel -------------------------------------------------------------------------
def test_the_blog_record_carries_the_fact_check_summary():
    from content_generator import ContentPackage

    pkg = ContentPackage(blog_title="T", seo_title="S", meta_description="M", estimated_ai_cost="",
                         blog_html="<p>Text</p>", linkedin_post="", x_post="", instagram_caption="")
    state = {"request_id": "req_abcdef123456", "content": {"package": pkg.model_dump(mode="json"),
                                                          "report": json.loads(_report(_fc()).model_dump_json())}}
    rec = blog_library.blog_record(state, client_id="CL-0001", plan_id="", request_id="req_abcdef123456", status="X")
    assert rec["fact_check"]["contradicted"] == 1 and rec["fact_check"]["sources"][0]["kind"] == "official"
    row = client_registry._blog_row(rec)
    assert row["fact_check"] == rec["fact_check"]
    # without research: no fact_check key, so an older summary is not wiped by accident
    state["content"]["report"] = {"stats": {}}
    assert "fact_check" not in blog_library.blog_record(state, client_id="CL-0001", plan_id="",
                                                        request_id="req_abcdef123456", status="X")


def test_an_oversized_summary_is_cut_to_fit_the_column():
    data = _fc().panel_summary()
    data["flagged"] = [dict(data["flagged"][0], claim="c" * 400, evidence="e" * 300, note="n" * 300)] * 400
    out = client_registry._fact_check_summary(data)
    assert len(json.dumps(out, ensure_ascii=False)) <= client_registry.FACT_CHECK_MAX_CHARS
    assert out["flagged_cut"] is True and out["flagged"] and out["sources"]


# -- a warning when the sources are old --------------------------------------------------------
def _dated(*dates, limit=6):
    refs = [SourceRef(id=f"S{i}", url=f"https://a.gov.in/{i}", published=d) for i, d in enumerate(dates, 1)]
    return _fc(sources=refs, max_age_months=limit, as_of="2026-12-21")


def test_old_sources_are_flagged_with_the_newest_date():
    warn = _dated("2025-01-10", "2026-03-01").stale_warning()
    assert warn.startswith("The newest dated source is from 2026-03-01 (9 months old; the limit for this topic is 6)")
    assert _dated("2025-01-10", "2026-11-01").stale_warning() == ""
    assert _dated("", "").stale_warning().startswith("No source shows a date")
    assert _fc(sources=[]).stale_warning() == ""


def test_the_warning_reaches_the_card_the_report_and_the_panel():
    fc = _dated("2025-06-01")
    _, fields = _card(_report(fc))
    assert "🕰️ The newest dated source is from 2025-06-01" in fields["🔎 Fact Check"]
    assert "**Source dates:** The newest dated source" in report_to_markdown(_report(fc))
    assert fc.panel_summary()["stale"].startswith("The newest dated source")


def test_an_outdated_claim_on_the_card():
    old = Claim(claim="File under the Income-tax Act, 1961", kind="law", verdict="outdated", source_id="S1",
                evidence="x", note="the 2025 Act applies from 1 April 2026")
    _, fields = _card(_report(_fc(claims=[old])))
    assert "🕰️ Outdated (legal): “File under the Income-tax Act, 1961” — S1 says “the 2025 Act applies" in fields["🔎 Fact Check"]
