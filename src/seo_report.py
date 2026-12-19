"""The branded PDF report of an SEO audit (TK-1566): the HTML it is printed from.

Built from the same normalised report the admin panel's audit page shows (seo_audits.report,
docs/seo-audit/report.schema.json), so page and PDF always say the same thing. Headless
Chromium prints it (src/html_to_pdf.py, in the SEO worker); page numbers and the branded
footer come from footer_html().

Everything from the report is escaped: it is text from audited websites and from the model.
The HTML loads nothing from the network: logos are embedded as data: URIs and the printer
blocks every request.

Branding (SEO_REPORT_BRANDING): both (default: our agency mark and name, the client's logo on
the cover), agency (ours only) or client (the client's logo and name only, no agency).
SEO_REPORT_AGENCY_NAME names the agency (default Synapse Tech Solutions).
"""
from __future__ import annotations

import base64
import os
import re
from datetime import UTC, datetime
from html import escape
from typing import Any

TYPE_LABEL = {"full": "Full site audit", "page": "Single page audit", "geo": "GEO (AI search) audit",
              "schema": "Structured data audit", "local": "Local SEO audit"}
# The AuditType part of the file name: Client_AuditType_YYYY-MM-DD.pdf (admin_panel/audits.js agrees).
TYPE_FILE = {"full": "FullSite", "page": "Page", "geo": "GEO", "schema": "Schema", "local": "LocalSEO"}
SEVERITIES = ("Critical", "High", "Medium", "Low")
SEV_CLASS = {"Critical": "crit", "High": "high", "Medium": "med", "Low": "low"}

BRAND_BLUE = "#2f6fec"
BRAND_VIOLET = "#7b4fd8"
BRAND_INK = "#0e1a36"

# The Synapse mark (as in the admin panel): a blue core, an arc of dots, a violet planet.
_ARC = [(60.5, 60.4, 3.2), (58, 46, 4.4), (60.5, 31.6, 5), (67.8, 19, 5), (79, 9.6, 4.6), (92.7, 4.6, 4.1),
        (107.3, 4.6, 3.6), (121, 9.6, 3), (132.2, 19, 2.4), (139.5, 31.6, 1.8)]
_TRAIL = [(9, 42, 1.7), (8, 56, 2), (15, 68, 2.4), (28, 73, 2.9), (41, 67, 3.2), (12, 30, 1.3)]


def agency_mark(height: int = 40) -> str:
    dots = "".join(f'<circle cx="{x}" cy="{y}" r="{r}"/>' for x, y, r in _ARC)
    trail = "".join(f'<circle cx="{x}" cy="{y}" r="{r}"/>' for x, y, r in _TRAIL)
    return (f'<svg class="mark" viewBox="0 0 150 80" height="{height}" aria-hidden="true">'
            '<defs><linearGradient id="bd" x1="0" x2="1" y1="1" y2="0"><stop offset="0" stop-color="#7b4fd8"/>'
            '<stop offset="1" stop-color="#3a74f2"/></linearGradient><radialGradient id="bc" cx=".38" cy=".32" r=".8">'
            '<stop offset="0" stop-color="#2f86ff"/><stop offset="1" stop-color="#0f55e6"/></radialGradient></defs>'
            f'<circle cx="100" cy="46" r="29" fill="url(#bc)"/><g fill="url(#bd)">{dots}</g>'
            f'<circle cx="26" cy="50" r="12" fill="#7b4fd8"/><g fill="#6d52dc">{trail}</g></svg>')


def branding() -> str:
    value = os.environ.get("SEO_REPORT_BRANDING", "").strip().lower()
    return value if value in ("both", "agency", "client") else "both"


def agency_name() -> str:
    return (os.environ.get("SEO_REPORT_AGENCY_NAME", "").strip() or "Synapse Tech Solutions")[:80]


def _when(audit: dict) -> datetime:
    for key in ("finished_at", "created_at"):
        raw = str(audit.get(key) or "")
        if raw:
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)
            except ValueError:
                continue
    return datetime.now(UTC)


def _file_part(text: str) -> str:
    part = re.sub(r"[^A-Za-z0-9]+", "_", text or "").strip("_")
    return part[:60] or "Client"


def report_filename(client_name: str, audit_type: str, audit: dict) -> str:
    """Client_AuditType_YYYY-MM-DD.pdf, e.g. Bakshi_Associates_FullSite_2026-12-18.pdf."""
    return f"{_file_part(client_name)}_{TYPE_FILE.get(audit_type, 'Audit')}_{_when(audit):%Y-%m-%d}.pdf"


def storage_path(client_id: str, audit_id: int, now: datetime | None = None) -> str:
    """Where the PDF lives in the seo-reports bucket: a new name per render, never cached stale."""
    return f"{client_id}/{int(audit_id)}-{(now or datetime.now(UTC)):%Y%m%dT%H%M%SZ}.pdf"


def logo_data_uri(data: bytes | None) -> str:
    """A small image as a data: URI, or '' when it is not PNG, JPEG, WebP, GIF or SVG."""
    if not data or len(data) > 3 * 1024 * 1024:
        return ""
    head = data[:16]
    if head.startswith(b"\x89PNG"):
        mime = "image/png"
    elif head.startswith(b"\xff\xd8"):
        mime = "image/jpeg"
    elif head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    elif head.startswith(b"GIF8"):
        mime = "image/gif"
    elif b"<svg" in data[:500].lower():
        # An SVG logo is shown as an image (no scripts run in <img>); it may not load anything.
        mime = "image/svg+xml"
    else:
        return ""
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


# -- pieces ------------------------------------------------------------------------------

def _t(value: Any) -> str:
    return escape(str(value if value is not None else ""))


def _score_class(score: Any) -> str:
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        return "none"
    return "good" if score >= 80 else "ok" if score >= 60 else "poor" if score >= 40 else "bad"


def _ring(score: Any, size: int = 150) -> str:
    r = 42
    circ = 2 * 3.14159 * r
    has = isinstance(score, (int, float)) and not isinstance(score, bool)
    dash = circ * (max(0, min(100, score)) / 100 if has else 0)
    label = str(int(score)) if has else "–"
    return (f'<svg class="ring {_score_class(score)}" viewBox="0 0 100 100" width="{size}" height="{size}" role="img" '
            f'aria-label="Score {label} out of 100"><circle class="track" cx="50" cy="50" r="{r}"/>'
            f'<circle class="value" cx="50" cy="50" r="{r}" stroke-dasharray="{dash:.1f} {circ:.1f}" '
            'transform="rotate(-90 50 50)"/>'
            f'<text x="50" y="54" class="num">{label}</text><text x="50" y="68" class="of">/ 100</text></svg>')


def _url_cell(url: Any) -> str:
    return f'<span class="url">{_t(url)}</span>' if url else '<span class="muted">Site-wide</span>'


def _counts(findings: list[dict]) -> dict[str, int]:
    out = {s: 0 for s in SEVERITIES}
    for f in findings:
        if f.get("severity") in out:
            out[f["severity"]] += 1
    return out


def _section(title: str, body: str, cls: str = "") -> str:
    return f'<section class="block {cls}"><h2>{_t(title)}</h2>{body}</section>' if body else ""


def _categories(report: dict) -> str:
    cats = [c for c in report.get("category_scores") or [] if isinstance(c, dict)]
    if not cats:
        return ""
    rows = []
    for c in cats:
        s = c.get("score")
        has = isinstance(s, (int, float)) and not isinstance(s, bool)
        weight = c.get("weight")
        rows.append(
            f'<tr><td>{_t(c.get("name"))}</td>'
            f'<td class="bar-cell"><div class="bar"><span class="{_score_class(s)}" style="width:{max(0, min(100, s)) if has else 0}%"></span></div></td>'
            f'<td class="num">{int(s) if has else "–"}</td>'
            f'<td class="num muted">{f"{weight:g}%" if isinstance(weight, (int, float)) and not isinstance(weight, bool) else ""}</td></tr>')
    return ('<table class="cats"><thead><tr><th>Category</th><th>Score</th><th class="num">/100</th><th class="num">Weight</th>'
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table>')


def _plan(report: dict) -> str:
    plan = [p for p in report.get("action_plan") or [] if isinstance(p, dict)]
    if not plan:
        return ""
    out = []
    for sev in SEVERITIES:
        items = [p for p in plan if p.get("severity") == sev]
        if not items:
            continue
        lis = "".join(
            f'<li><div class="step"><span class="prio">{_t(p.get("priority"))}</span><div><strong>{_t(p.get("title"))}</strong>'
            f'{f"<p>{_t(p.get("why"))}</p>" if p.get("why") else ""}'
            f'<div class="meta">{f"Effort: {_t(p.get("effort"))}" if p.get("effort") else ""}'
            f'{" · " if p.get("effort") and p.get("timeframe") else ""}{_t(p.get("timeframe") or "")}</div></div></div></li>'
            for p in items)
        out.append(f'<div class="plan-group"><h3><span class="sev {SEV_CLASS[sev]}">{sev}</span> {len(items)} '
                   f'action{"s" if len(items) != 1 else ""}</h3><ol class="plan">{lis}</ol></div>')
    return "".join(out)


def _findings(report: dict) -> str:
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    if not findings:
        return '<p class="muted">No issues were found.</p>'
    order = {s: i for i, s in enumerate(SEVERITIES)}
    findings.sort(key=lambda f: order.get(f.get("severity"), 9))
    rows = "".join(
        f'<tr><td><span class="sev {SEV_CLASS.get(f.get("severity"), "low")}">{_t(f.get("severity"))}</span></td>'
        f'<td><strong>{_t(f.get("title"))}</strong>{f"<div class=meta>{_t(f.get("category"))}</div>" if f.get("category") else ""}</td>'
        f'<td>{_t(f.get("evidence"))}</td><td>{_url_cell(f.get("affected_url"))}</td><td>{_t(f.get("recommended_fix"))}</td></tr>'
        for f in findings)
    return ('<table class="findings"><thead><tr><th>Severity</th><th>Issue</th><th>Evidence</th><th>Affected URL</th>'
            f'<th>Recommended fix</th></tr></thead><tbody>{rows}</tbody></table>')


def _kv(rows: list[tuple[str, Any]]) -> str:
    items = "".join(f"<div><dt>{_t(k)}</dt><dd>{_t(v) if v not in (None, '') else '<span class=muted>Not found</span>'}</dd></div>"
                    for k, v in rows)
    return f'<dl class="kv">{items}</dl>'


def _yes_no(v: Any) -> str | None:
    return None if v is None else ("Yes" if v else "No")


def _details(audit_type: str, report: dict) -> tuple[str, str]:
    d = report.get("details") if isinstance(report.get("details"), dict) else {}
    if audit_type == "schema":
        detected = ", ".join(str(x) for x in d.get("detected_types") or []) or "None"
        blocks = []
        for g in d.get("generated_jsonld") or []:
            if not isinstance(g, dict):
                continue
            confirm = "".join(f"<li>{_t(x)}</li>" for x in g.get("to_confirm") or [])
            blocks.append(f'<div class="jsonld"><h3>{_t(g.get("schema_type"))}</h3><p>{_t(g.get("purpose"))}</p>'
                          f'<pre>{_t(g.get("jsonld"))}</pre>'
                          f'{f"<p class=meta>Confirm before publishing:</p><ul class=confirm>{confirm}</ul>" if confirm else ""}</div>')
        return "Structured data", f'<p><strong>Schema types found:</strong> {_t(detected)}</p>' + (
            "<h3>Generated JSON-LD</h3>" + "".join(blocks) if blocks else '<p class="muted">No JSON-LD was generated.</p>')
    if audit_type == "geo":
        crawlers = "".join(f'<tr><td>{_t(c.get("name"))}</td><td><span class="tag {_t(c.get("status"))}">{_t(c.get("status"))}</span></td>'
                           f'<td>{_t(c.get("note") or "")}</td></tr>' for c in d.get("crawlers") or [] if isinstance(c, dict))
        platforms = "".join(f'<tr><td>{_t(p.get("platform"))}</td><td>{_t(p.get("readiness"))}</td>'
                            f'<td>{"Measured" if p.get("measured") else "Estimated"}</td></tr>'
                            for p in d.get("platforms") or [] if isinstance(p, dict))
        body = _kv([("AI-readiness score", d.get("ai_readiness_score")), ("Citability score", d.get("citability_score")),
                    ("llms.txt", d.get("llms_txt"))])
        if crawlers:
            body += f'<h3>AI crawler access</h3><table><thead><tr><th>Crawler</th><th>Access</th><th>Note</th></tr></thead><tbody>{crawlers}</tbody></table>'
        if platforms:
            body += f'<h3>Readiness by platform</h3><table><thead><tr><th>Platform</th><th>Readiness</th><th>Basis</th></tr></thead><tbody>{platforms}</tbody></table>'
        return "AI-readiness", body
    if audit_type == "local":
        gbp, nap, rev = (d.get(k) if isinstance(d.get(k), dict) else {} for k in ("gbp", "nap", "reviews"))
        issues = "".join(f"<li>{_t(x)}</li>" for x in nap.get("issues") or [])
        body = ("<h3>Google Business Profile</h3>" + _kv([("Found", _yes_no(gbp.get("found"))), ("Profile", gbp.get("url")),
                                                          ("Primary category", gbp.get("primary_category")), ("Notes", gbp.get("notes"))])
                + "<h3>Name, address, phone (NAP)</h3>" + _kv([("Name", nap.get("name")), ("Address", nap.get("address")),
                                                                ("Phone", nap.get("phone")), ("Consistent", _yes_no(nap.get("consistent")))])
                + (f"<ul>{issues}</ul>" if issues else "")
                + "<h3>Reviews</h3>" + _kv([("Reviews", rev.get("count")), ("Rating", rev.get("rating")), ("Source", rev.get("source")),
                                            ("Notes", rev.get("notes"))]))
        return "Google Business Profile, NAP and reviews", body
    if audit_type == "page":
        return "The page", _kv([("Title", d.get("title")), ("Meta description", d.get("meta_description")),
                                ("Words", d.get("word_count")), ("H1 headings", d.get("h1_count"))])
    return "About the crawl", _kv([("Business type", d.get("business_type")), ("Pages crawled", d.get("pages_crawled")),
                                   ("Crawl complete", _yes_no(d.get("crawl_complete")))])


# The brand font (the admin panel's), installed in the SEO worker image (seo_worker/fonts) so
# the offline printer finds it (GitHub #45). The rest are fallbacks for a developer machine.
FONT = '"Urbanist", "Segoe UI", "Helvetica Neue", Arial, "DejaVu Sans", sans-serif'
FONT_ATTR = FONT.replace('"', "'")   # inside a style="..." attribute (the header and footer templates)

CSS = f"""
@page {{ size: A4; margin: 20mm 16mm 20mm 16mm; }}
@page cover {{ margin: 0; }}
* {{ box-sizing: border-box; }}
html {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
body {{ margin: 0; font: 10pt/1.5 {FONT}; color: #1d2433; }}
h1, h2, h3 {{ color: {BRAND_INK}; line-height: 1.25; margin: 0 0 6pt; }}
h2 {{ font-size: 15pt; padding-bottom: 4pt; border-bottom: 2pt solid {BRAND_BLUE}; margin-top: 4pt; break-after: avoid; }}
h3 {{ font-size: 11pt; margin-top: 10pt; break-after: avoid; }}
p {{ margin: 0 0 6pt; }}
.muted {{ color: #6b7385; }}
.meta {{ color: #6b7385; font-size: 8.5pt; }}
.url {{ overflow-wrap: anywhere; word-break: break-word; font-size: 8.5pt; color: #2b4f9e; }}
.cover {{ page: cover; height: 297mm; padding: 26mm 22mm; display: flex; flex-direction: column; color: #fff;
  background: radial-gradient(120% 90% at 100% 0%, #3a74f2 0%, #22357a 45%, {BRAND_INK} 100%); break-after: page; position: relative; }}
.cover .brand {{ display: flex; align-items: center; gap: 10pt; font-weight: 600; letter-spacing: .04em; }}
.cover .brand .mark {{ height: 34pt; }}
.cover .eyebrow {{ margin-top: 48mm; text-transform: uppercase; letter-spacing: .18em; font-size: 9pt; opacity: .8; }}
.cover h1 {{ color: #fff; font-size: 30pt; margin: 6pt 0 4pt; }}
.cover .type {{ font-size: 14pt; opacity: .9; }}
.cover .client {{ display: flex; align-items: center; gap: 14pt; margin-top: 18mm; }}
.cover .client img {{ max-height: 56pt; max-width: 160pt; background: #fff; border-radius: 8pt; padding: 6pt; }}
.cover .client .name {{ font-size: 18pt; font-weight: 600; }}
.cover .client .url {{ color: #cfe0ff; font-size: 10pt; }}
.cover .score {{ position: absolute; right: 22mm; bottom: 30mm; text-align: center; }}
.cover .score .label {{ font-size: 9pt; letter-spacing: .08em; text-transform: uppercase; opacity: .85; margin-top: 4pt; }}
.cover .foot {{ margin-top: auto; font-size: 9pt; opacity: .8; }}
.cover .ring .track {{ stroke: rgba(255,255,255,.2); }}
.cover .ring .num, .cover .ring .of {{ fill: #fff; }}
.ring circle {{ fill: none; stroke-width: 9; }}
.ring .track {{ stroke: #e6e9f0; }}
.ring.good .value {{ stroke: #1f9d55; }} .ring.ok .value {{ stroke: #c99a06; }}
.ring.poor .value {{ stroke: #e06a1b; }} .ring.bad .value {{ stroke: #d33a3a; }} .ring.none .value {{ stroke: transparent; }}
.ring .num {{ font-size: 26px; font-weight: 700; text-anchor: middle; fill: {BRAND_INK}; }}
.ring .of {{ font-size: 8px; text-anchor: middle; fill: #6b7385; }}
.block {{ margin-bottom: 14pt; }}
.summary {{ display: flex; gap: 18pt; align-items: center; break-inside: avoid; }}
.summary .text {{ flex: 1; }}
.counts {{ display: flex; gap: 8pt; margin-top: 8pt; }}
.counts div {{ flex: 1; border: 1pt solid #e1e5ee; border-radius: 6pt; padding: 6pt 8pt; }}
.counts b {{ display: block; font-size: 16pt; color: {BRAND_INK}; }}
table {{ width: 100%; border-collapse: collapse; font-size: 9pt; margin: 4pt 0 8pt; }}
thead {{ display: table-header-group; }}
tr {{ break-inside: avoid; page-break-inside: avoid; }}
th {{ text-align: left; background: #eef2fb; color: {BRAND_INK}; font-weight: 600; padding: 5pt 6pt; }}
td {{ padding: 5pt 6pt; border-bottom: .6pt solid #e4e7ee; vertical-align: top; overflow-wrap: anywhere; }}
td.num, th.num {{ text-align: right; white-space: nowrap; }}
.findings td:nth-child(1) {{ width: 13%; }} .findings td:nth-child(2) {{ width: 20%; }}
.findings td:nth-child(3) {{ width: 25%; }} .findings td:nth-child(4) {{ width: 16%; }}
.bar-cell {{ width: 50%; }}
.bar {{ height: 7pt; background: #edf0f6; border-radius: 4pt; overflow: hidden; }}
.bar span {{ display: block; height: 100%; }}
.bar .good {{ background: #1f9d55; }} .bar .ok {{ background: #c99a06; }} .bar .poor {{ background: #e06a1b; }} .bar .bad {{ background: #d33a3a; }}
.sev {{ display: inline-block; font-size: 8pt; font-weight: 700; border-radius: 10pt; padding: 1pt 7pt; color: #fff; }}
.sev.crit {{ background: #c62828; }} .sev.high {{ background: #e06a1b; }} .sev.med {{ background: #c99a06; }} .sev.low {{ background: #5b6b8c; }}
.plan-group {{ break-inside: auto; }}
.plan-group h3 {{ display: flex; gap: 6pt; align-items: center; }}
ol.plan {{ list-style: none; margin: 0; padding: 0; }}
ol.plan li {{ break-inside: avoid; border: .8pt solid #e1e5ee; border-radius: 6pt; padding: 6pt 8pt; margin-bottom: 5pt; }}
.step {{ display: flex; gap: 8pt; }}
.prio {{ flex: none; width: 18pt; height: 18pt; border-radius: 50%; background: {BRAND_BLUE}; color: #fff; font-weight: 700;
  font-size: 8.5pt; display: flex; align-items: center; justify-content: center; }}
.kv {{ display: grid; grid-template-columns: 1fr 1fr; gap: 4pt 16pt; margin: 0 0 6pt; }}
.kv div {{ break-inside: avoid; }}
.kv dt {{ font-size: 8.5pt; color: #6b7385; }} .kv dd {{ margin: 0; overflow-wrap: anywhere; }}
.jsonld {{ break-inside: auto; margin-bottom: 8pt; }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere; font: 8pt/1.4 "DejaVu Sans Mono", Consolas, monospace; background: #f4f6fb;
  border: .6pt solid #e1e5ee; border-radius: 4pt; padding: 6pt; }}
.tag {{ font-size: 8pt; border-radius: 4pt; padding: 0 5pt; background: #edf0f6; }}
.tag.allowed {{ background: #e3f5ea; color: #17663b; }} .tag.blocked {{ background: #fbe5e5; color: #9c2121; }}
"""


def report_html(audit: dict, client: dict, *, client_logo: str = "", now: datetime | None = None) -> str:
    """The whole report as one HTML document. audit: the seo_audits row (report included);
    client: {name, website_url}; client_logo: a data: URI or ''."""
    report = audit.get("report") if isinstance(audit.get("report"), dict) else {}
    audit_type = str(audit.get("type") or "full")
    brand = branding()
    agency = agency_name()
    show_agency = brand in ("both", "agency")
    show_client_logo = brand in ("both", "client") and client_logo.startswith("data:image/")
    name = str(client.get("name") or audit.get("client_id") or "Client")
    when = _when(audit)
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    counts = _counts(findings)
    score = report.get("overall_score", audit.get("health_score"))
    label = report.get("score_label") or audit.get("score_label") or "Score"
    limitations = "".join(f"<li>{_t(x)}</li>" for x in report.get("limitations") or [])
    run = report.get("run") if isinstance(report.get("run"), dict) else {}
    detail_title, detail_body = _details(audit_type, report)

    brand_html = (f'<div class="brand">{agency_mark()}<span>{_t(agency)}</span></div>' if show_agency
                  else f'<div class="brand"><span>{_t(name)}</span></div>')
    client_html = (f'<div class="client">{f"<img src=\"{client_logo}\" alt=\"\">" if show_client_logo else ""}'
                   f'<div><div class="name">{_t(name)}</div><div class="url">{_t(audit.get("target_url"))}</div></div></div>')
    cover = (f'<section class="cover">{brand_html}<div class="eyebrow">SEO audit report</div>'
             f'<h1>{_t(name)}</h1><div class="type">{_t(TYPE_LABEL.get(audit_type, "SEO audit"))}</div>{client_html}'
             f'<div class="score">{_ring(score, 170)}<div class="label">{_t(label)}</div></div>'
             f'<div class="foot">{when:%d %B %Y}{f" · Prepared by {_t(agency)}" if show_agency else ""}</div></section>')
    summary = (f'<div class="summary">{_ring(score, 120)}<div class="text"><p><strong>{_t(label)}:</strong> '
               f'{_t(score if score is not None else "not scored")}{" / 100" if score is not None else ""}</p>'
               f'<p>{_t(report.get("summary") or "")}</p>'
               f'<div class="counts">{"".join(f"<div><b>{counts[s]}</b>{s}</div>" for s in SEVERITIES)}</div></div></div>')
    about = _kv([("Audited", audit.get("target_url")), ("Audit type", TYPE_LABEL.get(audit_type, audit_type)),
                 ("Date", f"{when:%d %B %Y}"), ("Run by", audit.get("run_by_email") or None),
                 ("Data sources", "The public website and web search (no paid data providers)"
                  if not run.get("providers") else ", ".join(str(p) for p in run.get("providers")))])
    body = (_section("Executive summary", summary + about)
            + _section("Scores by category", _categories(report))
            + _section("Prioritised action plan", _plan(report))
            + _section(f"Findings ({len(findings)})", _findings(report))
            + _section(detail_title, detail_body)
            + _section("What could not be checked", f"<ul>{limitations}</ul>" if limitations else ""))
    title = f"{name} – {TYPE_LABEL.get(audit_type, 'SEO audit')} – {when:%Y-%m-%d}"
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_t(title)}</title>'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">'
            f'<style>{CSS}</style></head><body>{cover}{body}</body></html>')


def header_html(audit: dict, client_name: str, *, client_logo: str = "") -> str:
    """Chromium's header template: the running head on every page but the cover (GitHub #45).
    The agency's mark and name (or the client's name) on the left, the client's logo (or the
    audit type) on the right. Inline styles only: a template does not see the report's CSS."""
    brand = branding()
    show_client_logo = brand in ("both", "client") and client_logo.startswith("data:image/")
    left = (agency_mark(16) + f'<span style="margin-left:5pt">{_t(agency_name())}</span>' if brand in ("both", "agency")
            else f"<span>{_t(client_name)}</span>")
    right = (f'<img src="{client_logo}" alt="" style="max-height:16pt;max-width:90pt">' if show_client_logo
             else f"<span>{_t(TYPE_LABEL.get(str(audit.get('type') or ''), ''))}</span>")
    return (f'<div style="width:100%;margin:0 16mm;padding-bottom:4pt;border-bottom:.6pt solid #e4e7ee;'
            f'font:8pt {FONT_ATTR};color:#6b7385;display:flex;justify-content:space-between;align-items:center">'
            f'<span style="display:flex;align-items:center">{left}</span>{right}</div>')


def footer_html(client_name: str) -> str:
    """Chromium's footer template: the branded line and page X of Y. The cover is printed on
    its own (html_to_pdf.py), so the first page after it is page 1."""
    who = agency_name() if branding() in ("both", "agency") else client_name
    return (f'<div style="width:100%;font:7.5pt {FONT_ATTR};color:#6b7385;padding:0 16mm;display:flex;'
            'justify-content:space-between"><span>'
            f'{_t(who)} · SEO audit report · {_t(client_name)}</span>'
            '<span>Page <span class="pageNumber"></span> of <span class="totalPages"></span></span></div>')
