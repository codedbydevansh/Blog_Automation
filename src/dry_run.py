"""--dry-run-topic: research, write and quality-check one topic, and keep the result on this machine.

    python src/runner.py --dry-run-topic "POSH Act compliance checklist for employers in India" \
        --keywords "posh compliance, internal committee"

The same research, generation, humanizer, fact check and quality gate as a real run, with
research on even while config/grounding.json has it off. Nothing outside this machine is read
or written apart from the search and model APIs: no Google Sheet, WordPress, Supabase or Discord.
The featured image is the one our own code draws (no image model call). The article has no internal
links (those come from the client's site).

Writes logs/dry_runs/<date>/<slug>-<time>/:
    article.html   the article as it would go to WordPress, in a plain page to open in a browser
    report.md      the quality report: scores, the fact check, every source and claim
    research.json  the research pack
    plan.json      the outline: sections, authorities checklist and scope
    approval.json  the Discord approval message a real run would post
    summary.json   the outcome in short, with the AI cost
    *.webp         the featured image and the in-article graphics
"""
from __future__ import annotations

import html as html_lib
import json
import logging
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger("dry-run")

ROOT = Path(__file__).resolve().parent.parent


def out_dir(topic: str, now: datetime | None = None, base: Path | None = None) -> Path:
    now = now or datetime.now()
    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:60] or "topic"
    return (base or ROOT / "logs" / "dry_runs") / now.strftime("%Y-%m-%d") / f"{slug}-{now.strftime('%H%M%S')}"


def article_page(pkg) -> str:
    """A plain page with the title, meta description and article, to open in a browser."""
    esc = html_lib.escape
    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{esc(pkg.seo_title or pkg.blog_title)}</title>"
        f"<meta name=\"description\" content=\"{esc(pkg.meta_description, quote=True)}\">"
        "<style>body{max-width:760px;margin:2rem auto;padding:0 1rem;font:17px/1.6 system-ui,sans-serif}"
        ".dry{padding:.75rem 1rem;background:#fff4d6;border:1px solid #e0c060;border-radius:6px;font-size:14px}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:4px 8px}</style></head><body>"
        "<p class=\"dry\">Dry run: not sent to WordPress, the sheet, the admin panel or Discord.<br>"
        f"<b>SEO title:</b> {esc(pkg.seo_title)}<br><b>Meta description:</b> {esc(pkg.meta_description)}<br>"
        f"<b>Slug:</b> {esc(pkg.slug)} · <b>Focus keyword:</b> {esc(pkg.focus_keyword)}</p>"
        f"<h1>{esc(pkg.blog_title)}</h1>\n{pkg.blog_html}\n</body></html>\n"
    )


def summary(topic: str, *, report=None, pack: dict | None = None, error: str = "", usage: dict | None = None,
            files: dict[str, str] | None = None) -> dict:
    fc = report.fact_check if report is not None else None
    usage = usage or {}
    return {
        "topic": topic,
        "outcome": ("NEEDS_RESEARCH" if error else report.status if report is not None else "FAILED"),
        "error": error,
        "quality_score": report.overall_score if report is not None else None,
        "passed": report.passed if report is not None else False,
        "failure_reasons": list(report.failure_reasons) if report is not None else [],
        "research": {
            "categories": list((pack or {}).get("categories") or []), "sensitive": bool((pack or {}).get("sensitive")),
            "sources": len((pack or {}).get("sources") or []),
            "official": sum(1 for s in (pack or {}).get("sources") or [] if s.get("official")),
            "facts": sum(len(s.get("facts") or []) for s in (pack or {}).get("sources") or []),
        },
        "fact_check": fc.panel_summary() if fc is not None else None,
        "ai_cost_usd": round(float(usage.get("cost_usd") or 0.0), 4),
        "ai_calls": int(usage.get("calls") or 0),
        "models": list(usage.get("models") or []),
        "files": files or {},
    }


def pictures(folder: Path, pkg) -> tuple[Any, dict]:
    """(package with its graphics placed, the featured image for the approval message), saved in folder."""
    import image_fallback
    import visuals as vis

    figures = {}
    for spec in vis.usable_specs(pkg.visuals):
        spec = vis.styled(spec, pkg.design)
        data, _, width, height = vis.render(spec)
        name = f"{vis.file_slug(spec, pkg.focus_keyword)}.webp"
        (folder / name).write_bytes(data)
        figures[spec.id] = vis.figure_html(name, vis.alt_text(spec), spec.caption, width, height)
    image = image_fallback.template(pkg.blog_title)
    path = folder / f"featured.{image.extension}"
    path.write_bytes(image.data)
    return (pkg.model_copy(update={"blog_html": vis.insert_figures(pkg.blog_html, figures)}),
            {"path": str(path), "alt_text": image.alt_text, "model": image.model, "note": "dry run: no image model is called"})


def approval_message(pkg, report, featured: dict, cost: float) -> dict:
    """The embed of the approval card, built by the bot's own code and posted nowhere."""
    from PIL import Image

    import structured_data
    from discord_approval_bot import build_approval_embed
    from wp_publisher import external_link_domains

    with Image.open(featured["path"]) as img:
        problems = structured_data.article_problems("", pkg.blog_title, pkg.meta_description, pkg.blog_html, img.size)
    notes = [{"name": "Structured data", "value": "\n".join(f"• {p}" for p in problems)}] if problems else []
    return build_approval_embed(
        approval_id="dry-run", blog_title=pkg.blog_title, source_url="", preview_url="", seo_title=pkg.seo_title,
        meta_description=pkg.meta_description, ai_cost=f"${cost:.4f}", link_domains=external_link_domains(pkg.blog_html),
        quality_report=report, featured_image=featured, image_attachment_name=Path(featured["path"]).name, has_draft=False,
        notes=notes).to_dict()


def print_summary(data: dict) -> None:
    from grounding import long_date

    print(f"\nTopic:    {data['topic']}")
    r = data["research"]
    kind = f"sensitive ({', '.join(r['categories'])})" if r["sensitive"] else "general"
    print(f"Research: {r['sources']} sources, {r['official']} official, {r['facts']} facts; {kind} topic")
    print(f"Outcome:  {data['outcome']}" + (f" (score {data['quality_score']}/100)" if data["quality_score"] is not None else ""))
    if data["error"]:
        print(f"          {data['error']}")
    for reason in data["failure_reasons"]:
        print(f"  - {reason}")
    fc = data["fact_check"]
    if fc:
        print("\nSources:")
        for s in fc["sources"]:
            when = f"updated {long_date(s['updated'])}" if s["updated"] else long_date(s["published"]) or "no date shown"
            print(f"  {s['id']:<4} {s['kind']:<8} {when:<26} {'cited' if s['cited'] else '     '}  {s['url']}")
        if fc.get("stale"):
            print(f"  Warning: {fc['stale']}")
        if fc["checked"]:
            print(f"\nFact check: {fc['supported']} supported · {fc['unsupported']} unsupported · {fc['contradicted']} contradicted"
                  + "".join(f" · {fc[v]} {v}" for v in ("outdated", "misattributed", "superseded") if fc.get(v)))
        else:
            print(f"\nFact check did not run: {fc['error']}")
        for c in fc["flagged"]:
            line = f"  [{c['verdict']}{', legal' if c['legal'] else ''}] {c['claim'][:150]}"
            if c["verdict"] in ("contradicted", "outdated", "misattributed", "superseded"):
                line += f"\n      {c['source_id']} says: {(c['note'] or c['evidence'])[:150]}"
            print(line)
    print(f"\nAI cost:  ${data['ai_cost_usd']:.4f} over {data['ai_calls']} call(s)")
    for name, path in data["files"].items():
        print(f"{name + ':':<15}{path}")


def run(topic: str, keywords: list[str] | None = None, *, generate, audience: str = "", tone: str = "",
        base: Path | None = None, research_fn=None) -> tuple[int, dict]:
    """Research, write and check one topic with generate (runner._generate). Returns (exit code,
    summary): 0 passed, 2 needs review, 3 needs research."""
    import research
    from content_evaluator import report_to_markdown
    from llm_client import reset_usage, usage_snapshot

    keywords = [k.strip() for k in (keywords or []) if k and k.strip()]
    folder = out_dir(topic, base=base)
    folder.mkdir(parents=True, exist_ok=True)
    reset_usage()
    cfg = replace(research.load_config(), enabled=True)
    req = SimpleNamespace(row=0, title=topic, keywords=keywords, plan_id="", experience="", audience=audience, tone=tone)
    files: dict[str, str] = {}
    try:
        pack_obj = (research_fn or research.research_topic)(topic, keywords, cfg=cfg, **({"audience": audience} if audience else {}))
    except research.ResearchError as exc:
        data = summary(topic, error=str(exc), usage=usage_snapshot(settle=30.0))
        (folder / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        data["files"] = {"summary": str(folder / "summary.json")}
        return 3, data
    pack = pack_obj.to_dict()
    (folder / "research.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    files["research"] = str(folder / "research.json")

    try:
        gen = generate(req, research=pack, internal_links=[])
    except research.ResearchError as exc:
        # A legal outline with no authorities checklist or scope from the pack: not written.
        data = summary(topic, error=str(exc), pack=pack, usage=usage_snapshot(settle=30.0), files=files)
        (folder / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        data["files"] = {**files, "summary": str(folder / "summary.json")}
        return 3, data
    package, featured = pictures(folder, gen.package)
    (folder / "article.html").write_text(article_page(package), encoding="utf-8")
    (folder / "report.md").write_text(report_to_markdown(gen.report, title=gen.package.blog_title), encoding="utf-8")
    (folder / "plan.json").write_text(json.dumps(gen.package.plan or {}, ensure_ascii=False, indent=2), encoding="utf-8")
    files["article"] = str(folder / "article.html")
    files["report"] = str(folder / "report.md")
    used = usage_snapshot(settle=30.0)
    card = approval_message(package, gen.report, featured, float(used.get("cost_usd") or 0.0))
    (folder / "approval.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    files["approval"] = str(folder / "approval.json")
    data = summary(topic, report=gen.report, pack=pack, usage=used, files=files)
    (folder / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    data["files"]["summary"] = str(folder / "summary.json")
    return (0 if gen.report.passed else 2), data
