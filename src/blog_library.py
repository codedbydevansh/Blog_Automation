"""The blog library (TK-1524): every generated blog's record in Supabase `blogs`.

Supabase `blogs` is the single source of truth. After a request runs, the pipeline
writes the blog there by blog ID (a retry updates the same record): title, slug, SEO
fields, keywords, the cleaned article HTML, featured image, internal links and word count.
The team finds, edits and copies blogs in the admin panel.

The Google Sheet copy of it (the Blog_Library tab) was removed on 2026-12-17: nothing
writes that tab any more.

Which blogs: articles of a registry client. A planned topic's blog ID is
client ID + plan ID; a row typed into Sheet1 whose Website is a client's site gets
client ID + request ID. Rows for a site that is not a client are left out, and the
row's Error / Note cell says so.

Settings (.env), optional:
  BLOG_LIBRARY_ENABLED       on/off (default on when the client registry is configured)
"""
from __future__ import annotations

import logging
import re
from html import unescape
from typing import Any
from urllib.parse import urlsplit

from reliability import env_flag

logger = logging.getLogger("blog-library")

_HREF_RE = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)


def enabled() -> bool:
    import client_registry

    return env_flag("BLOG_LIBRARY_ENABLED", True) and client_registry.configured()


# ---------------------------------------------------------------------------
# Request state -> blogs record
# ---------------------------------------------------------------------------
def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def internal_links(html: str, hosts: set[str]) -> list[dict]:
    """Links in the article to the given sites (the client's and the publishing site), in order."""
    own = {h.lower().removeprefix("www.") for h in hosts if h}
    out: list[dict] = []
    seen: set[str] = set()
    for href, inner in _HREF_RE.findall(html or ""):
        url = unescape(href).strip()
        if _host(url) not in own or url in seen:
            continue
        seen.add(url)
        out.append({"text": " ".join(unescape(re.sub(r"<[^>]+>", " ", inner)).split())[:300], "url": url})
    return out


def secondary_keywords(focus: str, typed: list[str], lsi: list[str]) -> list[str]:
    """The request's other keywords, then the related (LSI) keywords; no repeats, never the focus."""
    out: list[str] = []
    seen = {focus.strip().lower()}
    for k in [*typed, *lsi]:
        k = " ".join(str(k).split())
        if k and k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out[:30]


_IMG_SRC_RE = re.compile(r'<img\b[^>]*\bsrc="(https?://[^"]+)"', re.IGNORECASE)


def lost_images(raw: str, clean: str) -> list[str]:
    """Hosts of images that had an address in `raw` but not in the cleaned `clean` HTML."""
    kept = set(_IMG_SRC_RE.findall(clean))
    return [_host(unescape(src)) or "?" for src in _IMG_SRC_RE.findall(raw) if src not in kept]


def blog_record(state: dict | None, *, client_id: str, plan_id: str, request_id: str, status: str,
                publish_host: str = "", client_host: str = "") -> dict:
    """The `blogs` fields for one request: always status and request ID, plus the library
    fields once content exists. Built from the request's saved state (RequestStore)."""
    rec: dict[str, Any] = {"client_id": client_id, "request_id": request_id, "status": status}
    if plan_id:
        rec["plan_id"] = plan_id
    state = state or {}
    content = state.get("content") or {}
    pkg = content.get("package") if isinstance(content, dict) else None
    if not isinstance(pkg, dict) or not pkg.get("blog_html"):
        return rec

    from content_generator import count_words
    from wp_publisher import sanitize_post_html
    import visuals as vis

    raw = state.get("article_html") or vis.strip_placeholders(pkg["blog_html"])
    # Internal links are links to the client's own site (TK-1526): they stay followed in
    # the HTML the team pastes there. Without a client: the publishing site, as before.
    link_host = client_host or publish_host
    html = sanitize_post_html(raw, site_host=link_host)
    lost = lost_images(raw, html)
    if lost:
        # Never again silently: a graphic whose address the filter refused shows as a broken image
        # on every site the article goes to. Say which hosts, so the allow-list can be checked.
        logger.error("Blog %s: %d image(s) lost their address when the article was cleaned (hosts: %s). "
                     "They would show broken; check wp_publisher._href_filter.",
                     request_id, len(lost), ", ".join(sorted(set(lost))))
    report = content.get("report")
    stats = report.get("stats") if isinstance(report, dict) else None
    words = stats.get("word_count") if isinstance(stats, dict) else None
    inputs = state.get("inputs") or {}
    focus = str(pkg.get("focus_keyword") or "")
    media = state.get("media") or {}
    wp = state.get("wp") or {}
    rec.update({
        "title": pkg.get("blog_title") or "",
        "slug": pkg.get("slug") or "",
        "seo_title": pkg.get("seo_title") or "",
        "meta_description": pkg.get("meta_description") or "",
        "focus_keyword": focus,
        "secondary_keywords": secondary_keywords(focus, list(inputs.get("keywords") or []), list(pkg.get("lsi_keywords") or [])),
        "content_html": html,
        "word_count": int(words) if isinstance(words, int) else count_words(html),
        "featured_image_url": str(media.get("source_url") or ""),
        # Kept so the image keeps its alt text when the post is sent to the client's site (TK-1527).
        "featured_image_alt": str((state.get("image") or {}).get("alt_text") or "") if media.get("source_url") else "",
        "internal_links": internal_links(html, {link_host}),
    })
    image = state.get("image") or {}
    if media.get("source_url") and str(image.get("base_url") or "").startswith("https://"):
        # The clean copy and how the logo and headline were drawn: edited on the blog's page.
        rec["image_base_url"] = str(image["base_url"])
        rec["image_settings"] = dict(image.get("settings") or {})
    if wp.get("preview_url"):
        # Only a draft made by the run: one sent later from the admin panel is not wiped.
        rec["draft_url"] = str(wp["preview_url"])
    if content.get("generated_at"):
        rec["generated_at"] = str(content["generated_at"])
    if isinstance(wp.get("post_id"), int):
        rec["wp_post_id"] = wp["post_id"]
    fc = report.get("fact_check") if isinstance(report, dict) else None
    if isinstance(fc, dict):
        # Sources with dates, the counts and the flagged claims, for the blog's page.
        from fact_check import FactCheckReport

        try:
            rec["fact_check"] = FactCheckReport.model_validate(fc).panel_summary()
        except ValueError as exc:
            logger.warning("Blog %s: the saved fact check could not be read: %s", request_id, exc)
    return rec
