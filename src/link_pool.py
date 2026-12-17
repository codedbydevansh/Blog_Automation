"""Internal linking that works on any client platform (TK-1526).

Each registry client has a *link pool*: the pages and posts of the client's own website
that a new blog may link to. It never depends on WordPress being the client's CMS:

  * built from the client's website with the site crawler: the WordPress REST API when
    the site has one, otherwise its sitemap.xml (and sitemap index files), otherwise a
    crawl of its key pages and blog listing. robots.txt and the private-address (SSRF)
    guard apply as for site research;
  * each entry has a URL, a title, its kind (page / post), a short summary and keywords;
  * only the client's own host is kept: never another client's site, never the shared
    WordPress test site (WP_SITE_URL), never a preview or draft URL;
  * cached in Supabase (client_link_pools) and rebuilt when older than LINK_POOL_HOURS
    (default 24), or with `python src/runner.py --refresh-link-pools`;
  * blogs the team marked Published with a live URL on the client's site are added each
    time the pool is used, so a blog posted by hand is linkable straight away.

While a client's article is written, the client's host is "this site" for links
(seo.links_on): the writer gets candidates from the pool, the quality gate counts links
to the client's site as internal, and links to other pages of it that are not in the pool
are removed. Candidates are picked with the relevance rule of TK-1503 (topic_planner.
is_related: 2+ shared meaningful words, or a word of the focus keyword; the content
pillar counts as topic words), made site-aware: words common across the client's own
titles ("lawyer", "faridabad" on a Faridabad law firm's site) do not count on their own
(site_words, _related). Plus up to two service/business pages sharing a specific title
word, or two specific keywords. Every
candidate is fetched first: only a 200 answer on the client's own host is offered.

The pipeline cannot edit a client's site, so the other direction (older posts linking to
the new blog) is a list of suggestions for the team: backlink_suggestions().

Settings (.env), all optional:
  LINK_POOL_ENABLED      on/off (default on when the client registry is configured)
  LINK_POOL_HOURS        rebuild a pool older than this (default 24, 1-720)
  LINK_POOL_VERIFY       fetch each candidate before offering it (default on)
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from reliability import env_flag

logger = logging.getLogger("link-pool")

MAX_TARGETS = 1500
MAX_CANDIDATES = 8
MAX_SERVICE_PAGES = 2
MAX_BACKLINKS = 5
# On one client's site, words in at least this share of its titles ("faridabad",
# "lawyer", "legal" on a Faridabad law firm's site) are generic there: sharing them
# says nothing about relevance.
COMMON_SHARE = 0.08
COMMON_MIN = 4
# Stems topic_planner.terms keeps that never say what a page is about.
FILLER = frozenset({"und", "befor", "between", "everyth", "important", "latest", "step",
                    "thing", "through", "within", "without"})
_DRAFT_RE = re.compile(r"[?&](p|page_id|preview|preview_id)=|/(drafts?|preview)/|/wp-admin/|/wp-login", re.IGNORECASE)
# Listing pages (tag, category, author, date-paged and feed archives) are not articles.
_ARCHIVE_RE = re.compile(r"/(tags?|category|categories|author)/|/page/\d+/?$|/feed/?$", re.IGNORECASE)


def enabled() -> bool:
    import client_registry

    return env_flag("LINK_POOL_ENABLED", True) and client_registry.configured()


def max_age() -> timedelta:
    raw = os.environ.get("LINK_POOL_HOURS", "").strip()
    try:
        hours = max(1, min(720, int(raw))) if raw else 24
    except ValueError:
        hours = 24
    return timedelta(hours=hours)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _norm(url: str) -> str:
    import seo

    return seo.normalize_url(url)


def _same_site(url: str, host: str) -> bool:
    return bool(host) and _host(url) == host and str(url).lower().startswith(("https://", "http://"))


def _linkable(url: str, host: str, home: str = "") -> bool:
    """On the client's own site, not its home page, not a draft / preview / admin URL, not
    a tag / category / author archive."""
    return (_same_site(url, host) and not _DRAFT_RE.search(url) and not _ARCHIVE_RE.search(urlsplit(url).path)
            and (not home or _norm(url) != _norm(home)))


def _keywords(*texts: str, limit: int = 12) -> list[str]:
    import seo

    seen: list[str] = []
    for t in texts:
        for w in sorted(seo.topic_terms(t or "")):
            if w not in seen:
                seen.append(w)
    return seen[:limit]


# ---------------------------------------------------------------------------
# Building the pool
# ---------------------------------------------------------------------------
@dataclass
class Pool:
    client_id: str
    host: str
    targets: list[dict] = field(default_factory=list)   # [{url, title, kind, summary, keywords, source}]
    sources: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    refreshed_at: str = ""
    last_error: str = ""

    def fresh(self, now: datetime | None = None) -> bool:
        try:
            at = datetime.fromisoformat(self.refreshed_at)
        except ValueError:
            return False
        return (now or datetime.now(UTC)) - at < max_age()

    def to_row(self) -> dict:
        return {"client_id": self.client_id, "website_host": self.host, "targets": self.targets[:MAX_TARGETS],
                "sources": self.sources[:20], "notes": [n[:500] for n in self.notes[:20]],
                "last_error": self.last_error[:1000], "refreshed_at": self.refreshed_at or None}

    @classmethod
    def from_row(cls, row: dict) -> Pool:
        targets = [t for t in row.get("targets") or [] if isinstance(t, dict) and t.get("url") and t.get("title")]
        return cls(client_id=str(row.get("client_id") or ""), host=str(row.get("website_host") or ""),
                   targets=targets, sources=list(row.get("sources") or []), notes=list(row.get("notes") or []),
                   refreshed_at=str(row.get("refreshed_at") or ""), last_error=str(row.get("last_error") or ""))


def build(client, crawl: Callable[..., Any] | None = None) -> Pool:
    """Crawl the client's website for its link pool. Raises site_crawler.CrawlError when the
    site cannot be read at all."""
    from site_crawler import _clean_title, crawl_site

    snap = (crawl or crawl_site)(client.website_url, deep=True)
    host = client.host
    home = snap.url
    summaries = {_norm(p.url): (p.description or p.text or "")[:240] for p in snap.pages}
    targets: dict[str, dict] = {}
    skipped = 0
    for t in snap.link_targets:
        url = str(t.get("url") or "")
        if not _linkable(url, host, home):
            skipped += 1
            continue
        title = _clean_title(str(t.get("title") or ""), snap.site_name)[:200]
        if not title:
            continue
        summary = " ".join(summaries.get(_norm(url), "").split())
        targets.setdefault(_norm(url), {
            "url": url, "title": title, "kind": "page" if t.get("kind") == "page" else "post",
            "summary": summary, "keywords": _keywords(title, summary), "source": "crawl"})
    notes = list(snap.notes)
    if skipped:
        notes.append(f"{skipped} link target(s) left out: another site, the home page, or a draft / preview URL.")
    pool = Pool(client_id=client.client_id, host=host, targets=list(targets.values())[:MAX_TARGETS],
                sources=list(snap.sources) or ["home page links"], notes=notes,
                refreshed_at=datetime.now(UTC).isoformat(timespec="seconds"))
    logger.info("Link pool of %s (%s): %d page(s) and post(s) via %s", client.client_id, host,
                len(pool.targets), ", ".join(pool.sources))
    return pool


def refresh(registry, client, crawl: Callable[..., Any] | None = None) -> Pool:
    """Rebuild and save one client's pool. On a crawl failure the saved pool is kept and
    the error recorded; raises only when there is no pool at all."""
    try:
        pool = build(client, crawl)
    except Exception as exc:  # noqa: BLE001 - a site that cannot be read keeps its last pool
        logger.warning("Could not refresh the link pool of %s: %s", client.client_id, exc)
        old = _load(registry, client.client_id)
        # Only these fields are written: a saved pool keeps its targets.
        registry.save_link_pool({"client_id": client.client_id, "website_host": client.host,
                                 "last_error": str(exc)[:1000], "attempted_at": _now()})
        if old is None:
            raise
        old.last_error = str(exc)[:1000]
        return old
    registry.save_link_pool({**pool.to_row(), "attempted_at": _now()})
    return pool


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _load(registry, client_id: str) -> Pool | None:
    row = registry.get_link_pool(client_id)
    return Pool.from_row(row) if row else None


# ---------------------------------------------------------------------------
# Using the pool while a client's article is written
# ---------------------------------------------------------------------------
_active: ContextVar[tuple | None] = ContextVar("link_pool_active", default=None)
_cache: dict[str, Pool] = {}   # per process: one load (or crawl) per client per run
_failed: dict[str, datetime] = {}   # client_id -> when building its pool last failed (no saved pool either)
RETRY_AFTER = timedelta(hours=1)


@contextmanager
def for_client(registry, client):
    """Inside this block, articles are written for `client`: its pool is used and its site
    is "this site" for internal links. No-op without a registry client or when disabled."""
    import seo

    if registry is None or client is None or not enabled() or not client.host:
        yield
        return
    token = _active.set((registry, client))
    try:
        with seo.links_on(client.host):
            yield
    finally:
        _active.reset(token)


def active() -> tuple | None:
    """(registry, client) of the article being written, or None."""
    return _active.get()


def known_urls() -> set[str]:
    """Every page of the active client's site known to exist (normalised): its link pool, its
    published blogs and its home page. Empty outside for_client() or when the pool is missing.

    The prompt's shortlist decides what the model is encouraged to link; this decides what is
    real, so a link to e.g. the contact page is kept rather than removed as invented."""
    current = active()
    if current is None:
        return set()
    registry, client = current
    try:
        urls = {_norm(t["url"]) for t in all_targets(registry, client)}
    except Exception as exc:  # noqa: BLE001 - best effort: the shortlist alone still applies
        logger.warning("Known pages of %s not read: %s", getattr(client, "client_id", "?"), exc)
        return set()
    home = str(getattr(client, "website_url", "") or "")
    if home:
        urls.add(_norm(home))
    return urls


def pool_for(registry, client, crawl: Callable[..., Any] | None = None) -> Pool | None:
    """The client's pool: from this run's cache, else Supabase when fresh, else rebuilt.
    None when it cannot be had (the article is then written without internal links)."""
    cached = _cache.get(client.client_id)
    if cached is not None and cached.fresh() and cached.host == client.host:
        return cached
    failed_at = _failed.get(client.client_id)
    if failed_at is not None and datetime.now(UTC) - failed_at < RETRY_AFTER:
        return None   # its site could not be read a moment ago: not crawled again for every article
    try:
        pool = _load(registry, client.client_id)
        if pool is None or not pool.fresh() or pool.host != client.host:
            pool = refresh(registry, client, crawl)
    except Exception as exc:  # noqa: BLE001 - linking is best effort; generation goes on
        logger.warning("No link pool for %s: %s", client.client_id, exc)
        _failed[client.client_id] = datetime.now(UTC)
        return None
    _failed.pop(client.client_id, None)
    _cache[client.client_id] = pool
    return pool


def published_targets(registry, client) -> list[dict]:
    """The client's blogs marked Published with a live https:// URL on its own site."""
    try:
        rows = registry.published_blogs(client.client_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not list the published blogs of %s: %s", client.client_id, exc)
        return []
    out = []
    for r in rows:
        url = str(r.get("published_url") or "")
        # A live URL is typed in by people: only https:// goes into a post (#33).
        if url.lower().startswith("https://") and _linkable(url, client.host) and r.get("title"):
            out.append({"url": url, "title": str(r["title"])[:200], "kind": "post", "summary": "",
                        "keywords": _keywords(str(r["title"]), str(r.get("focus_keyword") or "")),
                        "source": "blog library", "blog_id": r.get("blog_id")})
    return out


def all_targets(registry, client, crawl: Callable[..., Any] | None = None) -> list[dict]:
    pool = pool_for(registry, client, crawl)
    merged: dict[str, dict] = {}
    for t in published_targets(registry, client) + (pool.targets if pool else []):
        if _linkable(t["url"], client.host):
            merged.setdefault(_norm(t["url"]), t)
    return list(merged.values())


def _want(title: str, focus: str, secondary: list[str], pillar: str) -> frozenset:
    from topic_planner import terms

    return terms(" ".join([title, focus, *secondary, pillar]))


def site_words(targets: list[dict]) -> frozenset:
    """Generic words of this client's site: in at least COMMON_SHARE of its page and post
    titles (and in COMMON_MIN of them)."""
    from collections import Counter

    from topic_planner import terms

    counts = Counter(w for t in targets for w in terms(t.get("title", "")))
    floor = max(COMMON_MIN, COMMON_SHARE * len(targets))
    return FILLER | frozenset(w for w, n in counts.items() if n >= floor)


def _related(want: frozenset, focus_words: frozenset, title_words: frozenset, generic: frozenset) -> bool:
    """TK-1503's rule (2+ shared words, or a focus word) made site-aware: generic words of
    the client's site do not count. Related when the target shares 2+ specific words, or
    a specific word of the focus keyword."""
    specific = (want & title_words) - generic
    return len(specific) >= 2 or bool(specific & focus_words)


def choose(targets: list[dict], *, title: str, focus: str = "", secondary: list[str] | None = None,
           pillar: str = "", exclude: list[str] | None = None, limit: int = MAX_CANDIDATES) -> list[dict]:
    """Related pages and posts for the article, most related first: posts and pages that
    pass TK-1503's relevance rule made site-aware (_related), then up to two service/business pages sharing a topic word.
    Never the article itself (exclude: its URLs; or a target with the same title)."""
    from site_crawler import is_key_page
    from topic_planner import _norm as norm_text
    from topic_planner import terms

    generic = site_words(targets)
    want = _want(title, focus, secondary or [], pillar)
    if not want:
        return []
    focus_words = terms(focus)
    banned = {_norm(u) for u in exclude or [] if u}
    own_title = norm_text(title)
    related: list[tuple[int, dict]] = []
    service: list[tuple[int, dict]] = []
    for t in targets:
        if _norm(t["url"]) in banned or (own_title and norm_text(t["title"]) == own_title):
            continue
        words = terms(t["title"])
        shared = len((want & words) - generic)
        if _related(want, focus_words, words, generic):
            related.append((shared, t))
        elif t.get("kind") == "page" and is_key_page(t["url"], t["title"]):
            # A service page: a specific title word, or 2+ specific words of its keywords.
            by_keywords = len((want & terms(" ".join(t.get("keywords") or []))) - generic)
            if shared >= 1 or by_keywords >= 2:
                service.append((max(shared, by_keywords), t))
    related.sort(key=lambda x: -x[0])
    service.sort(key=lambda x: -x[0])
    picked = [t for _, t in related][: limit]
    room = max(0, limit - len(picked))
    picked += [t for _, t in service[: min(MAX_SERVICE_PAGES, room)]]
    return [{"title": t["title"], "url": t["url"]} for t in picked]


def verify(candidates: list[dict], host: str, fetch: Callable[[str], Any] | None = None) -> list[dict]:
    """Only candidates that answer 200 on the client's own host (after redirects)."""
    if not env_flag("LINK_POOL_VERIFY", True):
        return candidates
    from site_crawler import http_fetch

    fetch = fetch or http_fetch
    out = []
    for c in candidates:
        try:
            resp = fetch(c["url"])
        except Exception as exc:  # noqa: BLE001 - an unreachable page is simply not linked
            logger.info("Link candidate %s not checked: %s", c["url"], exc)
            continue
        if resp is not None and resp.status == 200 and _same_site(resp.url, host):
            out.append(c)
        else:
            logger.info("Link candidate %s left out: %s", c["url"],
                        "no answer" if resp is None else f"status {resp.status} at {resp.url}")
    return out


def candidates_for_article(*, title: str, focus: str = "", secondary: list[str] | None = None, pillar: str = "",
                           exclude: list[str] | None = None, crawl=None, fetch=None) -> list[dict] | None:
    """[{title, url}] for the article being written for the active client; None when no
    client is active (the caller then uses the WordPress site, as before TK-1526)."""
    current = active()
    if current is None:
        return None
    registry, client = current
    targets = all_targets(registry, client, crawl)
    picked = choose(targets, title=title, focus=focus, secondary=secondary, pillar=pillar, exclude=exclude)
    checked = verify(picked, client.host, fetch)
    logger.info("Internal link candidates for \"%s\" on %s: %d of %d related page(s) answered",
                title[:80], client.host, len(checked), len(picked))
    return checked


def backlink_suggestions(targets: list[dict], *, title: str, focus: str = "", long_tail: str = "",
                         lsi: list[str] | None = None, pillar: str = "", exclude: list[str] | None = None,
                         limit: int = MAX_BACKLINKS) -> list[dict]:
    """Older posts on the client's site that should link to the new blog, for the team to
    add by hand: [{source_url, source_title, anchors}] (anchors: phrases to look for in the
    older post and link, from the new blog's keywords and title)."""
    from interlinker import anchor_phrases
    from topic_planner import _norm as norm_text
    from topic_planner import terms

    want = _want(title, focus, [], pillar)
    if not want:
        return []
    generic = site_words(targets)
    focus_words = terms(focus)
    banned = {_norm(u) for u in exclude or [] if u}
    own_title = norm_text(title)
    anchors = anchor_phrases(title, focus, long_tail, list(lsi or []))[:3]
    scored = []
    for t in targets:
        if t.get("kind") != "post" or _norm(t["url"]) in banned or norm_text(t["title"]) == own_title:
            continue
        words = terms(t["title"])
        if _related(want, focus_words, words, generic):
            scored.append((len((want & words) - generic), t))
    scored.sort(key=lambda x: -x[0])
    return [{"source_url": t["url"], "source_title": t["title"], "anchors": anchors} for _, t in scored[:limit]]
