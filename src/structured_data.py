"""Check a page's structured data (JSON-LD). The agent never writes schema: Rank Math already prints
the article, author, publisher and breadcrumbs, and a second copy would do harm.

  before approval  article_problems(): what the draft gives Rank Math to work with, plus what is wrong
                   on the site's newest live post, since both use the same template
  after publishing check_page(): the rendered page, with an alert in Discord when something is wrong
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime
from html import unescape
from typing import Any

from content_index import _ARTICLE_TYPES, _LD_RE, text_of, types_of

# Google's article guidance: an image of at least 50,000 pixels (width x height).
MIN_IMAGE_PIXELS = 50_000

_DEAD_HOSTS = re.compile(r"^https?://(localhost|127\.0\.0\.1|[^/]*\.(?:local|test))(?=[:/]|$)", re.IGNORECASE)


def _norm(text: Any) -> str:
    # Rank Math escapes some names twice: compare what a reader would see.
    return re.sub(r"[^\w]+", " ", unescape(unescape(str(text or "")))).strip().lower()


def _list(value: Any) -> list:
    return value if isinstance(value, list) else [] if value in (None, "") else [value]


def blocks(html: str) -> tuple[list[dict], int]:
    """(every entity on the page, number of blocks that are not valid JSON)."""
    nodes: list[dict] = []
    broken = 0
    for raw in _LD_RE.findall(html or ""):
        try:
            data = json.loads(raw)
        except ValueError:
            broken += 1
            continue
        for item in _list(data):
            if isinstance(item, dict):
                nodes += [n for n in _list(item.get("@graph") or item) if isinstance(n, dict)]
    return nodes, broken


def _resolve(value: Any, by_id: dict[str, dict]) -> dict:
    """A property's entity, following an @id reference to the full one on the page."""
    first = next(iter(_list(value)), None)
    if isinstance(first, str):
        return by_id.get(first) or {"url": first}
    if not isinstance(first, dict):
        return {}
    return {**by_id.get(str(first.get("@id") or ""), {}), **first}


def _date(value: Any) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.astimezone()


def _visible(html: str) -> str:
    body = re.sub(r"<(script|style|noscript|template)\b.*?</\1\s*>", " ", html, flags=re.IGNORECASE | re.DOTALL)
    return _norm(text_of(body))


def validate(html: str, reachable: Callable[[str], bool] | None = None) -> list[str]:
    """Everything wrong with the page's structured data, in plain words. reachable(url) -> bool checks
    that the image and author addresses open; None skips that."""
    nodes, broken = blocks(html)
    out = [f"{broken} JSON-LD block(s) are not valid JSON"] if broken else []
    by_id: dict[str, dict] = {}
    for n in nodes:
        if n.get("@id") and len(n) > len(by_id.get(str(n["@id"]), {})):
            by_id[str(n["@id"])] = n

    articles = [n for n in nodes if types_of(n) & _ARTICLE_TYPES]
    if not articles:
        out.append("no article markup (BlogPosting or Article)")
    elif len(articles) > 1:
        out.append(f"{len(articles)} article entities; there must be one")
    for a in articles[:1]:
        out += _article(a, by_id, html, reachable)

    crumbs = [n for n in nodes if "BreadcrumbList" in types_of(n)]
    if not crumbs:
        out.append("no BreadcrumbList (switch on Rank Math > General Settings > Breadcrumbs)")
    elif len(crumbs) > 1:
        out.append(f"{len(crumbs)} BreadcrumbList entities; there must be one")
    else:
        out += _breadcrumbs(crumbs[0])

    faqs = [n for n in nodes if "FAQPage" in types_of(n)]
    if len(faqs) > 1:
        out.append(f"{len(faqs)} FAQPage entities; there must be one")
    seen = _visible(html) if faqs else ""
    for faq in faqs[:1]:
        for q in _list(faq.get("mainEntity")):
            name = _norm(text_of(str((q or {}).get("name") or "")))
            answer = _norm(text_of(str(_resolve((q or {}).get("acceptedAnswer"), by_id).get("text") or "")))
            if not name or name not in seen:
                out.append(f"FAQ question not visible on the page: {name[:80] or '(blank)'}")
            elif not answer or answer not in seen:
                out.append(f"FAQ answer differs from the page: {name[:80]}")
    return out


def _article(a: dict, by_id: dict[str, dict], html: str, reachable: Callable[[str], bool] | None) -> list[str]:
    out = []
    headline = _norm(a.get("headline"))
    if not headline:
        out.append("article: no headline")
    else:
        shown = [_norm(text_of(t)) for t in re.findall(r"<(?:title|h1)\b[^>]*>(.*?)</(?:title|h1)>", html, re.IGNORECASE | re.DOTALL)]
        if shown and not any(headline in s or (s and s in headline) for s in shown):
            out.append("article: the headline matches neither the page title nor the H1")
    published, modified = _date(a.get("datePublished")), _date(a.get("dateModified"))
    if published is None:
        out.append("article: datePublished missing or not a date")
    if modified is None:
        out.append("article: dateModified missing or not a date")
    if published and modified and modified < published:
        out.append("article: dateModified is before datePublished")

    image = _resolve(a.get("image"), by_id)
    src = str(image.get("url") or image.get("contentUrl") or image.get("@id") or "")
    if not src.startswith("http"):
        out.append("article: no image")
    else:
        try:
            pixels = int(image["width"]) * int(image["height"])
        except (KeyError, TypeError, ValueError):
            pixels = MIN_IMAGE_PIXELS
        if pixels < MIN_IMAGE_PIXELS:
            out.append(f"article: the image is too small ({image['width']}x{image['height']})")
        if reachable is not None and not reachable(src):
            out.append(f"article: the image does not open: {src}")

    author = _resolve(a.get("author"), by_id)
    link = str(author.get("url") or "")
    if not str(author.get("name") or "").strip():
        out.append("article: no author name")
    if not link.startswith("http"):
        out.append("article: the author has no URL")
    elif reachable is not None and not reachable(link):
        out.append(f"article: the author page does not open: {link}")
    for same in _list(author.get("sameAs")):
        if _DEAD_HOSTS.match(str(same)):
            out.append(f"author: sameAs points to {same}; fix Website in the author's WordPress profile")
    if not str(_resolve(a.get("publisher"), by_id).get("name") or "").strip():
        out.append("article: no publisher name")
    return out


def _breadcrumbs(node: dict) -> list[str]:
    items = _list(node.get("itemListElement"))
    if len(items) < 2:
        return ["breadcrumbs: fewer than two entries"]
    for i, item in enumerate(items):
        target = item.get("item") if isinstance(item, dict) else None
        inner = target if isinstance(target, dict) else {}
        name = (item.get("name") if isinstance(item, dict) else "") or inner.get("name")
        address = inner.get("@id") or inner.get("url") or (target if isinstance(target, str) else "")
        if not name or (not address and i < len(items) - 1):
            return [f"breadcrumbs: entry {i + 1} has no name or address"]
        if str(item.get("position")) != str(i + 1):
            return [f"breadcrumbs: entry {i + 1} has position {item.get('position')!r}"]
    return []


# ---------------------------------------------------------------------------
# Live pages
# ---------------------------------------------------------------------------
class PageNotReady(RuntimeError):
    """The page could not be read; checked again later."""

    retryable = True


def _opens(url: str) -> bool:
    import content_index

    try:
        return content_index._get(url, timeout=20).status_code < 400
    except content_index.IndexUnavailable:
        return False


def check_page(url: str) -> list[str]:
    """validate() on the rendered live page."""
    import content_index

    try:
        resp = content_index._get(url, timeout=30)
    except content_index.IndexUnavailable as exc:
        raise PageNotReady(str(exc)) from exc
    if resp.status_code != 200:
        raise PageNotReady(f"{url} answered HTTP {resp.status_code}")
    return validate(resp.text, _opens)


def check_site(host: str) -> list[str]:
    """What is wrong on the site's newest live post, remembered for the approval cards of its drafts."""
    import content_index
    import seo_store

    live = [i for i in content_index.items(host, "post") if i.status == "publish" and i.url.startswith("https://")]
    if not live:
        return []
    problems = check_page(max(live, key=lambda i: i.published).url)
    with seo_store.db() as con:
        con.execute("INSERT OR REPLACE INTO notes (key, value) VALUES (?,?)", (f"schema:{host}", json.dumps(problems)))
    return problems


def article_problems(host: str, title: str, description: str, content_html: str, image_size: tuple[int, int] | None) -> list[str]:
    """Before approval: what can be known without the rendered page."""
    import seo_store

    out = []
    if not title.strip():
        out.append("no title for the headline")
    if not description.strip():
        out.append("no meta description")
    if image_size is None:
        out.append("no featured image for the article markup")
    elif image_size[0] * image_size[1] < MIN_IMAGE_PIXELS:
        out.append(f"the featured image is too small ({image_size[0]}x{image_size[1]})")
    if "application/ld+json" in content_html:
        out.append("the article text holds its own JSON-LD; Rank Math already adds it")
    with seo_store.db() as con:
        row = con.execute("SELECT value FROM notes WHERE key=?", (f"schema:{host}",)).fetchone()
    return out + [f"on the site's live posts: {p}" for p in (json.loads(row["value"]) if row else [])]
