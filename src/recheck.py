"""--recheck-published: are the facts in published legal, tax and government posts still current?

    python src/runner.py --recheck-published [--client CL-0001] [--limit 10]

For each published blog on a sensitive topic (legal, tax, financial, medical, government), newest
first: research the topic again today, fact-check the article as saved in the admin panel against
the new sources, and run the outdated-law checks (src/legal_checks.py). Run it after Budget day
(1 February), at the start of the financial year (1 April) and after GST Council meetings.

Read-only: nothing is written to WordPress, the admin panel, the sheet or Discord. Each run costs
about 4 search credits and $0.01 of model calls per blog. A person decides what to update.

Writes logs/rechecks/<date>/<time>/:
    <blog_id>.md   per blog: the result, flagged claims, outdated-law findings, today's sources
    summary.json   one line per blog
Exit code: 0 nothing to update, 2 some blogs need a look, 1 could not run.
"""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("recheck")

ROOT = Path(__file__).resolve().parent.parent
BLOG_FIELDS = "blog_id,client_id,title,focus_keyword,published_url,published_at,content_html,meta_description,fact_check"


def candidates(registry, client_ids: list[str], cfg, limit: int) -> list[dict]:
    """Published blogs on a sensitive topic, newest first per client, at most `limit` in all."""
    import research

    clients = {c.client_id: c for c in registry.list_clients()}
    ids = client_ids or list(clients)
    out: list[dict] = []
    for client_id in ids:
        for row in registry.published_blogs(client_id):
            subject = f"{row.get('title') or ''} {row.get('focus_keyword') or ''}"
            niche = str(getattr(clients.get(client_id), "niche", "") or "")
            if not research.classify_topic(subject, cfg, niche):
                continue
            blog = registry.get_blog(row["blog_id"], BLOG_FIELDS)
            if blog and blog.get("content_html"):
                out.append({**blog, "_niche": niche})
            if len(out) >= limit:
                return out
    return out


def recheck_blog(blog: dict, cfg, *, research_fn=None, check_fn=None) -> dict:
    """Research the blog's topic again and check its saved article against the new sources."""
    import fact_check
    import legal_checks
    import research
    from content_evaluator import parse_blocks
    from content_generator import ContentPackage

    topic = str(blog.get("title") or "")
    keywords = [k for k in [str(blog.get("focus_keyword") or "")] if k]
    try:
        pack = (research_fn or research.research_topic)(topic, keywords, cfg=cfg,
                                                          **({"niche": blog["_niche"]} if blog.get("_niche") else {})).to_dict()
    except research.ResearchError as exc:
        return {"blog_id": blog["blog_id"], "title": topic, "url": blog.get("published_url") or "",
                "result": "research failed", "needs_look": True, "reasons": [str(exc)], "fact_check": None,
                "legal": []}
    pkg = ContentPackage(blog_title=topic, seo_title="", meta_description=str(blog.get("meta_description") or ""),
                         estimated_ai_cost="", blog_html=str(blog.get("content_html") or ""),
                         linkedin_post="", x_post="", instagram_caption="")
    fc = (check_fn or fact_check.check_article)(pkg, pack)
    blocks, _ = parse_blocks(pkg.blog_html)
    legal = legal_checks.check([b.text for b in blocks])
    reasons = []
    if not fc.checked:
        reasons.append(f"The fact check did not run: {fc.error}")
    if fc.wrong():
        reasons.append(f"{fc.wrong()} claim(s) the current sources say otherwise about")
    if fc.unsupported_legal():
        reasons.append(f"{len(fc.unsupported_legal())} legal claim(s) today's sources do not back")
    if legal:
        reasons.append(f"{len(legal)} outdated or wrong statement(s) of law")
    if fc.stale_warning():
        reasons.append(fc.stale_warning())
    return {"blog_id": blog["blog_id"], "title": topic, "url": blog.get("published_url") or "",
            "result": fc.summary_line(), "needs_look": bool(reasons), "reasons": reasons,
            "fact_check": fc, "legal": [f.line() for f in legal]}


def report_markdown(item: dict) -> str:
    from content_evaluator import _fact_check_markdown

    out = [f"# Re-check: {item['title']}", "", f"- Blog: `{item['blog_id']}`", f"- Live page: {item['url'] or '—'}",
           f"- Result: {item['result']}",
           f"- {'**Needs a look**' if item['needs_look'] else 'Nothing to update'}", ""]
    if item["reasons"]:
        out += ["## Why", ""] + [f"- {r}" for r in item["reasons"]] + [""]
    if item["legal"]:
        out += ["## Outdated or wrong statements of law", ""] + [f"- {line}" for line in item["legal"]] + [""]
    if item["fact_check"] is not None:
        out += _fact_check_markdown(item["fact_check"])
    out += ["Checked the article as saved in the admin panel; edits made directly in WordPress are not included.", ""]
    return "\n".join(out)


def run(registry, client_ids: list[str], limit: int = 10, *, base: Path | None = None,
        research_fn=None, check_fn=None) -> tuple[int, list[dict], Path]:
    import research

    cfg = replace(research.load_config(), enabled=True)
    folder = (base or ROOT / "logs" / "rechecks") / datetime.now().strftime("%Y-%m-%d") / datetime.now().strftime("%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    blogs = candidates(registry, client_ids, cfg, limit)
    results = []
    for blog in blogs:
        logger.info("Re-checking %s: %s", blog["blog_id"], str(blog.get("title") or "")[:80])
        item = recheck_blog(blog, cfg, research_fn=research_fn, check_fn=check_fn)
        (folder / f"{item['blog_id']}.md").write_text(report_markdown(item), encoding="utf-8")
        results.append(item)
    summary = [{k: v for k, v in r.items() if k != "fact_check"} for r in results]
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return (2 if any(r["needs_look"] for r in results) else 0), results, folder


def print_results(results: list[dict], folder: Path) -> None:
    if not results:
        print("No published blog on a legal, tax, financial, medical or government topic was found.")
    for r in results:
        print(f"{'NEEDS A LOOK' if r['needs_look'] else 'ok          '}  {r['blog_id']}  {r['title'][:70]}")
        print(f"              {r['result']}")
        for reason in r["reasons"]:
            print(f"              - {reason}")
    print(f"\nReports: {folder}")
