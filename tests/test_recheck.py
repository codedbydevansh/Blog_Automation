"""--recheck-published (src/recheck.py): published legal/tax blogs checked against today's sources.

No network: the registry, research and checker are fakes. Nothing may be written anywhere.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import recheck
import research
from fact_check import Claim, FactCheckReport, SourceRef

OLD_LAW = ("<h2>Filing</h2><p>Deductions are claimed under the Income-tax Act, 1961 when you file your income "
           "tax return.</p>")


class FakeRegistry:
    def __init__(self):
        self.published = {"CL-0001": [
            {"blog_id": "CL-0001-tp_aaaaaaaaaa", "title": "How to file your income tax return", "focus_keyword": "itr filing"},
            {"blog_id": "CL-0001-tp_bbbbbbbbbb", "title": "Ten office party ideas", "focus_keyword": "office party"},
            {"blog_id": "CL-0001-tp_cccccccccc", "title": "POSH Act compliance checklist", "focus_keyword": "posh act"},
        ]}
        self.blogs = {
            "CL-0001-tp_aaaaaaaaaa": {"blog_id": "CL-0001-tp_aaaaaaaaaa", "title": "How to file your income tax return",
                                      "focus_keyword": "itr filing", "published_url": "https://site.example/itr/",
                                      "content_html": OLD_LAW, "meta_description": "File on time."},
            "CL-0001-tp_cccccccccc": {"blog_id": "CL-0001-tp_cccccccccc", "title": "POSH Act compliance checklist",
                                      "focus_keyword": "posh act", "published_url": "https://site.example/posh/",
                                      "content_html": "<p>Set up an Internal Committee.</p>", "meta_description": ""},
        }
        self.fetched = []

    def list_clients(self):
        return [type("C", (), {"client_id": "CL-0001"})()]

    def published_blogs(self, client_id):
        return self.published.get(client_id, [])

    def get_blog(self, blog_id, select="*"):
        self.fetched.append(blog_id)
        return self.blogs.get(blog_id)

    def __getattr__(self, name):          # any write would land here
        raise AssertionError(f"the re-check must not call {name}")


class _Pack:
    def to_dict(self):
        return {"sources": [], "today": "2026-12-21", "max_age_months": 6, "sensitive": True, "categories": ["tax"]}


def _check(pkg, pack):
    if "1961" in pkg.blog_html:
        return FactCheckReport(checked=True, sensitive=True, as_of="2026-12-21", max_age_months=6,
                               sources=[SourceRef(id="S1", url="https://incometaxindia.gov.in/a", published="2026-11-01")],
                               claims=[Claim(claim="Deductions are claimed under the Income-tax Act, 1961", kind="law",
                                             verdict="outdated", source_id="S1", evidence="x",
                                             note="the Income-tax Act, 2025 applies from 1 April 2026")])
    return FactCheckReport(checked=True, sensitive=True, as_of="2026-12-21", max_age_months=6,
                           sources=[SourceRef(id="S1", url="https://wcd.gov.in/a", published="2026-12-01")],
                           claims=[Claim(claim="Set up an Internal Committee", kind="law", verdict="supported",
                                         source_id="S1", evidence="x")])


def test_only_sensitive_published_blogs_are_checked_and_nothing_is_written(tmp_path):
    reg = FakeRegistry()
    seen = []

    def research_fn(topic, keywords, cfg):
        seen.append((topic, keywords, cfg.enabled))
        return _Pack()

    code, results, folder = recheck.run(reg, [], 10, base=tmp_path, research_fn=research_fn, check_fn=_check)
    assert reg.fetched == ["CL-0001-tp_aaaaaaaaaa", "CL-0001-tp_cccccccccc"]      # the party post is not checked
    assert seen[0] == ("How to file your income tax return", ["itr filing"], True)
    assert code == 2
    itr, posh = results
    assert itr["needs_look"] and not posh["needs_look"]
    assert "1 claim(s) the current sources say otherwise about" in itr["reasons"]
    assert any("Income-tax Act, 1961" in line for line in itr["legal"])           # the outdated-law check too
    md = (folder / "CL-0001-tp_aaaaaaaaaa.md").read_text(encoding="utf-8")
    assert "**Needs a look**" in md and "## Fact check" in md and "outdated" in md
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert [s["needs_look"] for s in summary] == [True, False]


def test_the_limit_and_a_failed_research_are_reported(tmp_path):
    def no_sources(topic, keywords, cfg):
        raise research.ResearchError("Needs research: only 1 usable source(s), 3 needed", kind="research")

    code, results, _ = recheck.run(FakeRegistry(), ["CL-0001"], 1, base=tmp_path, research_fn=no_sources,
                                   check_fn=_check)
    assert len(results) == 1 and results[0]["result"] == "research failed" and code == 2


def test_print_results(capsys, tmp_path):
    _, results, folder = recheck.run(FakeRegistry(), [], 10, base=tmp_path, research_fn=lambda t, k, cfg: _Pack(),
                                     check_fn=_check)
    recheck.print_results(results, folder)
    out = capsys.readouterr().out
    assert "NEEDS A LOOK  CL-0001-tp_aaaaaaaaaa" in out and "ok            CL-0001-tp_cccccccccc" in out
