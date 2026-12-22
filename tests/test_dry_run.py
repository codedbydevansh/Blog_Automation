"""--dry-run-topic (src/dry_run.py): one topic researched, written and checked, kept on this machine.

No network: research and generation are fakes, and every outside write is made to fail loudly.
"""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import dry_run
import research
from content_evaluator import QualityReport, SectionResult
from content_generator import ContentPackage
from fact_check import Claim, FactCheckReport, source_refs

PACK = {"topic": "POSH", "today": "2026-12-21", "categories": ["legal"], "sensitive": True, "sources": [
    {"id": "S1", "url": "https://labour.gov.in/posh", "title": "POSH", "domain": "labour.gov.in", "official": True,
     "trusted": False, "published_date": "2026-11-02", "updated_date": "", "fetched_at": "2026-12-21",
     "facts": [{"fact": "f", "quote": "q"}, {"fact": "g", "quote": "r"}]},
    {"id": "S2", "url": "https://livelaw.in/x", "title": "x", "domain": "livelaw.in", "official": False,
     "trusted": True, "published_date": "", "updated_date": "", "fetched_at": "2026-12-21", "facts": []},
]}


class _Pack:
    def to_dict(self):
        return PACK


def _gen(passed=True):
    pkg = ContentPackage(blog_title="POSH <checklist>", seo_title="POSH checklist", meta_description="What to do.",
                         estimated_ai_cost="", blog_html='<p>Text <a href="https://labour.gov.in/posh">rules</a>.</p>',
                         linkedin_post="", x_post="", instagram_caption="", slug="posh-checklist", focus_keyword="posh")
    fc = FactCheckReport(checked=True, sensitive=True, categories=["legal"], sources=source_refs(PACK, pkg.blog_html),
                         claims=[Claim(claim="IC at 10", kind="law", verdict="supported", source_id="S1", evidence="q"),
                                 Claim(claim="Fine of Rs 50,000", kind="amount", verdict="unsupported")])
    sec = SectionResult(name="Blog", score=82)
    report = QualityReport(overall_score=82, threshold=75, criterion_floor=50, passed=passed,
                           status="PASSED" if passed else "NEEDS_REVIEW", blog=sec, social=SectionResult(name="Social"),
                           social_platforms={}, fact_check=fc,
                           failure_reasons=[] if passed else ["Fact check: 1 unsupported legal claim(s) on a legal topic."])
    return SimpleNamespace(package=pkg, report=report)


@pytest.fixture(autouse=True)
def _no_outside_writes(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a dry run must not write outside this machine")

    import discord_approval_bot
    import sheets_client
    import wp_publisher
    monkeypatch.setattr(wp_publisher, "create_wordpress_draft", refuse)
    monkeypatch.setattr(sheets_client, "create_audit_pending", refuse)
    monkeypatch.setattr(discord_approval_bot, "send_discord_approval_request", refuse)


def test_a_dry_run_keeps_the_article_report_and_research(tmp_path, capsys):
    seen = {}

    def research_fn(topic, keywords, cfg):
        seen["enabled"], seen["keywords"] = cfg.enabled, keywords
        return _Pack()

    def generate(req, research=None, internal_links=None):
        seen["req"], seen["links"], seen["pack"] = req, internal_links, research
        return _gen(passed=False)

    code, data = dry_run.run("POSH checklist", ["posh compliance", " ", "internal committee"], generate=generate,
                             base=tmp_path, research_fn=research_fn)
    assert code == 2 and data["outcome"] == "NEEDS_REVIEW"
    assert seen["enabled"] is True                              # research on even while the config has it off
    assert seen["keywords"] == ["posh compliance", "internal committee"]
    assert seen["links"] == [] and seen["pack"] is PACK and seen["req"].title == "POSH checklist"
    assert data["research"] == {"categories": ["legal"], "sensitive": True, "sources": 2, "official": 1, "facts": 2}
    assert data["fact_check"]["unsupported"] == 1 and data["fact_check"]["sources"][0]["cited"] is True

    files = {k: Path(v).read_text(encoding="utf-8") for k, v in data["files"].items()}
    card = json.loads(files["approval"])
    fields = {f["name"]: f["value"] for f in card["fields"]}
    assert "Quality Check Failed" in card["title"] and "drawn by code" in fields["🖼️ Featured Image"]
    assert (Path(data["files"]["article"]).parent / "featured.webp").stat().st_size > 1000
    assert "<h1>POSH &lt;checklist&gt;</h1>" in files["article"] and "Dry run: not sent" in files["article"]
    assert "## Fact check" in files["report"] and "Fine of Rs 50,000" in files["report"]
    assert json.loads(files["research"])["sources"][0]["id"] == "S1"
    assert json.loads(files["summary"])["passed"] is False

    dry_run.print_summary(data)
    out = capsys.readouterr().out
    assert "Research: 2 sources, 1 official, 2 facts; sensitive (legal) topic" in out
    assert "S1   official 2 November 2026" in out and "cited" in out
    assert "Fact check: 1 supported · 1 unsupported · 0 contradicted" in out
    assert "[unsupported, legal] Fine of Rs 50,000" in out


def test_too_little_research_stops_before_writing(tmp_path, capsys):
    def research_fn(topic, keywords, cfg):
        raise research.ResearchError("Needs research: 1 usable source(s), 3 needed", kind="research", retryable=False)

    def generate(*a, **k):
        raise AssertionError("nothing is written without research")

    code, data = dry_run.run("Obscure topic", [], generate=generate, base=tmp_path, research_fn=research_fn)
    assert code == 3 and data["outcome"] == "NEEDS_RESEARCH" and "3 needed" in data["error"]
    assert list(data["files"]) == ["summary"]
    dry_run.print_summary(data)
    assert "Outcome:  NEEDS_RESEARCH" in capsys.readouterr().out


def test_a_legal_outline_without_its_checklist_stops_with_the_research_kept(tmp_path):
    def generate(*a, **k):
        raise research.ResearchError("Needs research: the outline of a legal post has no scope from the research "
                                     "pack (statute sections and leading cases), so it was not written.")

    code, data = dry_run.run("Mutual consent divorce", [], generate=generate, base=tmp_path,
                             research_fn=lambda topic, keywords, cfg: _Pack())
    assert code == 3 and data["outcome"] == "NEEDS_RESEARCH" and "no scope" in data["error"]
    assert set(data["files"]) == {"research", "summary"}


def test_a_passed_dry_run_exits_0(tmp_path):
    code, _ = dry_run.run("t", [], generate=lambda req, research=None, internal_links=None: _gen(True),
                          base=tmp_path, research_fn=lambda t, k, cfg: _Pack())
    assert code == 0


def test_given_links_skip_the_link_pool_and_the_wordpress_site(monkeypatch):
    import link_pool
    import runner

    seen = {}
    monkeypatch.setattr(runner, "related_posts", lambda *a, **k: pytest.fail("WordPress posts must not be read"))
    monkeypatch.setattr(link_pool, "candidates_for_article", lambda **k: pytest.fail("the link pool must not be asked"))

    def gen(**k):
        seen["internal_links"] = k["internal_links"]
        raise RuntimeError("stop here")

    monkeypatch.setattr(runner, "generate_content_package", gen)
    req = SimpleNamespace(keywords=("posh",), title="POSH", plan_id="", row=0, audience="", tone="", experience="")
    with pytest.raises(RuntimeError, match="stop here"):
        runner._generate(req, internal_links=[])
    assert seen["internal_links"] == []
