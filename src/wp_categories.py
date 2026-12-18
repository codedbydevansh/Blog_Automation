"""WordPress categories for a client's drafts: chosen from the client's own categories.

Before, the pipeline never set a category, so WordPress filed every draft under its default
("Uncategorized"), which the client's team then had to fix by hand (2026-12-18: Bakshi's
drafts 1227 and 1280).

Now, when a blog goes to the client's WordPress site (the "Send to WordPress as draft" button,
or the draft sent on approval), its categories are set as well:

  * only categories that already exist on the client's site: never a new one, never the
    site's default category ("Uncategorized");
  * chosen the way the client files similar posts: the published posts whose titles share the
    most words with the article vote with their categories; 1 to MAX_CATEGORIES categories
    with at least half the top vote are kept. With no similar post, the categories whose names
    share the most words with the article, else the client's most used category;
  * saved on the blog (blogs.wp_categories, with the site's list in wp_category_options), so
    the blog's page in the admin panel shows them and the team can change them; the team's
    choice (wp_categories_set_by = 'team') is used as it is on every later send.

Setting categories never publishes anything: the post keeps its status (a draft stays a
draft). A problem reading the categories never stops the send: the post goes without them.
"""
from __future__ import annotations

import logging
from html import unescape
from typing import Any

import requests

import wp_publisher as wp

logger = logging.getLogger("wp-categories")

MAX_CATEGORIES = 3
SIMILAR_POSTS = 8
_MAX_PAGES = 3


def _get(path: str, params: dict) -> Any:
    site_url, auth, headers = wp._wp_auth_and_url()
    try:
        resp = wp._http().get(f"{site_url}/wp-json/wp/v2/{path}", auth=auth, headers=headers, params=params, timeout=30)
    except requests.RequestException as exc:
        raise wp.WordPressError(f"WordPress {path} listing failed: {exc}") from exc
    if resp.status_code != 200:
        raise wp.WordPressError(f"WordPress {path} listing HTTP {resp.status_code}", resp.status_code)
    try:
        return resp.json()
    except ValueError as exc:
        raise wp.WordPressError(f"WordPress {path} listing returned invalid JSON") from exc


def _default_category() -> int | None:
    """The site's default category (Settings > Writing), when this login may read it."""
    try:
        value = (_get("settings", {"_fields": "default_category"}) or {}).get("default_category")
        return int(value) if value else None
    except (wp.WordPressError, TypeError, ValueError, AttributeError):
        return None


def site_categories() -> list[dict]:
    """The categories of the active site a post may go in: [{id, name, count}], most used first."""
    out: list[dict] = []
    for page in range(1, _MAX_PAGES + 1):
        items = _get("categories", {"per_page": 100, "page": page, "_fields": "id,name,slug,count"})
        if not isinstance(items, list):
            break
        out += [i for i in items if isinstance(i, dict) and isinstance(i.get("id"), int)]
        if len(items) < 100:
            break
    default = _default_category()
    usable = [{"id": int(c["id"]), "name": unescape(str(c.get("name") or "")).strip()[:100], "count": int(c.get("count") or 0)}
              for c in out if c["id"] != default and str(c.get("slug") or "") != "uncategorized"]
    return sorted([c for c in usable if c["name"]], key=lambda c: -c["count"])


def filed_posts(limit: int = 100) -> list[dict]:
    """Published posts with their categories: [{title, categories}], newest first."""
    items = _get("posts", {"status": "publish", "per_page": min(limit, 100), "orderby": "date", "order": "desc",
                           "_fields": "id,title,categories"})
    out = []
    for i in items if isinstance(items, list) else []:
        title = unescape(str(((i or {}).get("title") or {}).get("rendered") or ""))
        cats = [int(c) for c in (i.get("categories") or []) if isinstance(c, int)]
        if title and cats:
            out.append({"title": title, "categories": cats})
    return out


def choose(title: str, keywords: list[str], options: list[dict], posts: list[dict]) -> list[int]:
    """1 to MAX_CATEGORIES category IDs from `options` for an article, the way `posts` are filed."""
    from topic_planner import terms

    allowed = {int(o["id"]) for o in options}
    if not allowed:
        return []
    article = terms(" ".join([title, *keywords]))
    similar = sorted(((len(article & terms(p["title"])), p) for p in posts), key=lambda x: -x[0])
    votes: dict[int, int] = {}
    for overlap, post in similar[:SIMILAR_POSTS]:
        if overlap <= 0:
            break
        for cat in post["categories"]:
            if cat in allowed:
                votes[cat] = votes.get(cat, 0) + overlap
    if votes:
        top = max(votes.values())
        ranked = sorted(votes, key=lambda c: -votes[c])
        return [c for c in ranked if votes[c] * 2 >= top][:MAX_CATEGORIES]
    shared = {int(o["id"]): len(article & terms(str(o.get("name") or ""))) for o in options}
    best = max(shared.values(), default=0)
    if best:
        return [c for c, n in shared.items() if n == best][:MAX_CATEGORIES]
    return [int(max(options, key=lambda o: int(o.get("count") or 0))["id"])]


def for_blog(reg, blog: dict) -> list[int] | None:
    """The category IDs for `blog` on the active site (inside wp.using_site), saved on the blog.

    The team's choice from the admin panel wins (those still on the site); otherwise they are
    chosen now. None when the site's categories cannot be read: the post is sent without them.
    Never raises.
    """
    blog_id = str(blog.get("blog_id") or "")
    try:
        options = site_categories()
    except Exception as exc:  # noqa: BLE001 - the post still goes, without categories
        logger.warning("Categories of %s not read (%s); the post keeps the ones WordPress gives it",
                       blog_id, str(exc)[:200])
        return None
    if not options:
        return None
    names = {int(o["id"]): o["name"] for o in options}
    saved = [int(c["id"]) for c in (blog.get("wp_categories") or []) if isinstance(c, dict) and isinstance(c.get("id"), int)]
    if blog.get("wp_categories_set_by") == "team" and [c for c in saved if c in names]:
        ids, by = [c for c in saved if c in names], "team"
    else:
        try:
            posts = filed_posts()
        except Exception as exc:  # noqa: BLE001 - the category names still choose
            logger.info("Published posts of the site not read for categories (%s)", str(exc)[:200])
            posts = []
        keywords = [str(blog.get("focus_keyword") or ""), *[str(k) for k in blog.get("secondary_keywords") or []]]
        ids, by = choose(str(blog.get("title") or ""), [k for k in keywords if k], options, posts), "auto"
    fields = {"wp_categories": [{"id": c, "name": names[c]} for c in ids],
              "wp_category_options": [{"id": o["id"], "name": o["name"]} for o in options],
              "wp_categories_set_by": by}
    try:
        reg.update_blog(blog_id, fields)
    except Exception as exc:  # noqa: BLE001 - the post still gets them; the page shows them next time
        logger.warning("Categories of %s chosen but not saved on the blog: %s", blog_id, str(exc)[:200])
    logger.info("Categories for %s: %s (%s)", blog_id, ", ".join(names[c] for c in ids),
                "the team's choice" if by == "team" else "chosen from how the site files similar posts")
    return ids
