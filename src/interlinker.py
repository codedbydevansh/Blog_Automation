"""Automatic internal linking between published posts: older related posts link to new ones.

Each article already links out to related posts when it is drafted (the writer
gets them as allowed internal links). This module adds the other direction:
when a post goes live, the agent's own related published posts get one
contextual link to it, so new articles are not orphans and related posts link
to each other.

SEO rules followed (docs/seo-standard.md, section on links):

* Relevance first: a source post qualifies only if its title shares 2+
  meaningful words with the new post, or a word of its focus keyword (the
  same rule used when drafting).
* Contextual, descriptive anchors: the link wraps words that are already in
  the source paragraph: the new post's focus keyword, long-tail keyword, LSI
  keywords, or a 2-6 word phrase from its title. Never generic text ("click
  here"), never a sentence written for the link. No natural anchor = no link.
* Anchor variety: anchors already used for the same target are avoided while
  another phrase fits, so not every link uses the exact-match keyword.
* Placement: body paragraphs and list items only; never headings, tables,
  captions, code or inside an existing link. At most MAX_LINKS_PER_BLOCK
  links per paragraph.
* Limits: one link per source -> target pair, no self-links, at most
  INTERLINK_MAX_SOURCES new links into a post, sources already holding
  INTERLINK_MAX_INTERNAL_LINKS internal links are left alone, and a backfill
  adds at most INTERLINK_MAX_NEW_PER_POST links to any one post per run.
* Followed links: internal links carry no rel="nofollow".

Safety: only posts written by the agent's own WordPress user are edited, only
by wrapping existing words in a link. WordPress keeps the previous version of
every edited post as a revision, and every link added is recorded in
INTERLINK_LOG_PATH (default logs/interlinks.jsonl).

Concurrency: one interlinking run at a time, across threads (approvals run in
worker threads) and processes (the bot and a CLI backfill), via a lock file
next to the log. Each source post is also re-read just before it is written
and the planned links are re-applied to that fresh copy, so a link added by
another run or an edit made in WordPress since the plan is kept, not
overwritten from a stale snapshot.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape, unescape
from pathlib import Path

import seo
from reliability import env_flag

logger = logging.getLogger("interlinker")

_MARKER_RE = re.compile(r"<!-- content-agent:request=(req_[A-Za-z0-9]{6,40}) -->")
_BLOCK_RE = re.compile(r"<(p|li)\b[^>]*>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
_SKIP_SPAN_RE = re.compile(
    r"<(figure|table|blockquote|pre|code|h[1-6])\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL
)
_NESTED_RE = re.compile(r"<(?:p|li|ul|ol)\b", re.IGNORECASE)
_TAG_SPLIT_RE = re.compile(r"(<[^>]+>)")
_A_COUNT_RE = re.compile(r"<a\b", re.IGNORECASE)
MIN_ANCHOR_WORDS = 2
MAX_ANCHOR_WORDS = 6


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(lo, min(int(raw), hi)) if raw else default
    except ValueError:
        return default


def enabled() -> bool:
    return env_flag("INTERLINK_ENABLED", True)


def max_sources() -> int:
    """Older posts that get a link to each new post."""
    return _env_int("INTERLINK_MAX_SOURCES", 3, 0, 10)


def max_internal_links() -> int:
    """A source post already holding this many internal links gets no more."""
    return _env_int("INTERLINK_MAX_INTERNAL_LINKS", 10, 1, 50)


def max_new_per_post() -> int:
    """Links one backfill run may add to any one post."""
    return _env_int("INTERLINK_MAX_NEW_PER_POST", 2, 1, 10)


def log_path() -> Path:
    raw = os.environ.get("INTERLINK_LOG_PATH", "").strip() or "logs/interlinks.jsonl"
    path = Path(raw)
    return path if path.is_absolute() else Path(__file__).resolve().parent.parent / path


# ---------------------------------------------------------------------------
# Targets and anchor phrases
# ---------------------------------------------------------------------------
@dataclass
class Target:
    """A published post other posts should link to."""

    id: int
    url: str
    title: str
    focus: str = ""
    phrases: list[str] = field(default_factory=list)
    terms: set[str] = field(default_factory=set)
    focus_terms: set[str] = field(default_factory=set)


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", unescape(text or ""))


def _usable_phrase(phrase: str, terms: set[str]) -> bool:
    words = phrase.split()
    if not (MIN_ANCHOR_WORDS <= len(words) <= MAX_ANCHOR_WORDS):
        return False
    if phrase.lower() in seo.GENERIC_ANCHORS:
        return False
    return bool(seo.topic_terms(phrase) & terms)


def anchor_phrases(title: str, focus: str = "", long_tail: str = "", lsi: "list[str] | tuple" = ()) -> list[str]:
    """Candidate anchor texts for links to a post, best first.

    Keywords the post targets come first; then 4-, 3- and 2-word phrases of its
    title that start and end on a meaningful word and carry at least two topic
    words (or a focus-keyword word), so "for employees" never becomes an anchor.
    """
    terms = seo.topic_terms(" ".join([title, focus, long_tail]))
    focus_terms = seo.topic_terms(focus)
    out: list[str] = []
    seen: set[str] = set()

    def add(phrase: str) -> None:
        phrase = " ".join(phrase.split()).strip(" .,:;!?-")
        key = phrase.lower()
        if key and key not in seen and _usable_phrase(phrase, terms):
            seen.add(key)
            out.append(phrase)

    for p in (focus, long_tail, *lsi):
        add(p or "")
    words = _words(title.split(":")[0]) + ["|"] + _words(title.split(":", 1)[1] if ":" in title else "")
    for n in (4, 3, 2):
        for i in range(len(words) - n + 1):
            gram = words[i:i + n]
            if "|" in gram:
                continue
            edge = {gram[0].lower(), gram[-1].lower()}
            if edge & seo.SLUG_STOP_WORDS:
                continue
            g_terms = seo.topic_terms(" ".join(gram))
            if len(g_terms) >= 2 or g_terms & focus_terms:
                add(" ".join(gram))
    return out


def target_from_post(post: dict, store=None) -> Target:
    """Target for a published post: keywords from its request checkpoint when the agent wrote it."""
    focus = long_tail = ""
    lsi: list[str] = []
    m = _MARKER_RE.search(post.get("content") or "")
    if m:
        pkg = _package(m.group(1), store)
        focus = pkg.get("focus_keyword", "")
        long_tail = (pkg.get("plan") or {}).get("long_tail_keyword", "")
        lsi = list(pkg.get("lsi_keywords") or [])
    return make_target(post["id"], post["url"], post.get("title", ""), focus, long_tail, lsi)


def make_target(post_id: int, url: str, title: str, focus: str = "", long_tail: str = "", lsi=()) -> Target:
    return Target(
        id=int(post_id),
        url=url,
        title=title,
        focus=focus,
        phrases=anchor_phrases(title, focus, long_tail, lsi),
        terms=seo.topic_terms(" ".join([title, focus, long_tail])),
        focus_terms=seo.topic_terms(focus),
    )


def _package(request_id: str, store=None) -> dict:
    try:
        if store is None:
            from request_store import RequestStore

            store = RequestStore()
        state = store.load(request_id) or {}
    except (ValueError, OSError):
        return {}
    return ((state.get("content") or {}).get("package")) or {}


def relevance(target: Target, source_title: str) -> int:
    """Shared topic words; 0 when the posts are not related enough to link."""
    shared = target.terms & seo.topic_terms(source_title)
    return len(shared) if len(shared) >= 2 or shared & target.focus_terms else 0


# ---------------------------------------------------------------------------
# HTML editing
# ---------------------------------------------------------------------------
def _hrefs(html: str) -> list[str]:
    return [unescape(link["href"]) for link in seo.extract_links(html)]


def links_to(html: str, url: str) -> bool:
    want = seo.normalize_url(url)
    return any(seo.normalize_url(h) == want for h in _hrefs(html))


def internal_link_count(html: str, host: str) -> int:
    return sum(1 for h in _hrefs(html) if seo.host_of(h) == host)


def _phrase_re(phrase: str) -> re.Pattern:
    body = r"\s+".join(re.escape(w) for w in phrase.split())
    return re.compile(rf"(?<![\w&#-]){body}(?![\w-])", re.IGNORECASE)


def insert_link(html: str, url: str, phrases: list[str], avoid: "set[str] | None" = None) -> "tuple[str, str] | None":
    """Wrap the first natural occurrence of a phrase in a link to url.

    Phrases not in `avoid` (anchors already used for this target) are tried
    first, in priority order. Returns (new html, anchor text) or None.
    """
    avoid_l = {a.lower() for a in avoid or ()}
    ordered = [p for p in phrases if p.lower() not in avoid_l] + [p for p in phrases if p.lower() in avoid_l]
    skip = [(m.start(), m.end()) for m in _SKIP_SPAN_RE.finditer(html)]
    blocks = []
    for m in _BLOCK_RE.finditer(html):
        inner = m.group(2)
        if any(s <= m.start() < e for s, e in skip) or _NESTED_RE.search(inner):
            continue
        if len(_A_COUNT_RE.findall(inner)) >= seo.MAX_LINKS_PER_BLOCK:
            continue
        blocks.append(m)
    href = escape(url, quote=True)
    for phrase in ordered:
        pat = _phrase_re(phrase)
        for m in blocks:
            parts = _TAG_SPLIT_RE.split(m.group(2))
            depth = 0  # inside <a> or <code>
            for i, part in enumerate(parts):
                if part.startswith("<"):
                    tag = part[1:].lstrip("/").split(None, 1)[0].rstrip(">").lower() if len(part) > 2 else ""
                    if tag in ("a", "code"):
                        depth += -1 if part.startswith("</") else 1
                    continue
                if depth > 0:
                    continue
                hit = pat.search(part)
                if not hit:
                    continue
                anchor = hit.group(0)
                parts[i] = f'{part[:hit.start()]}<a href="{href}">{anchor}</a>{part[hit.end():]}'
                new_inner = "".join(parts)
                return html[:m.start(2)] + new_inner + html[m.end(2):], " ".join(unescape(anchor).split())
    return None


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------
def used_anchors(target_url: str) -> set[str]:
    path = log_path()
    want = seo.normalize_url(target_url)
    out: set[str] = set()
    if not path.exists():
        return out
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if seo.normalize_url(rec.get("target_url", "")) == want and rec.get("anchor"):
                out.add(str(rec["anchor"]).lower())
    except OSError:
        pass
    return out


def _record(edit: dict) -> None:
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **edit}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("Could not write the interlink log %s", path, exc_info=True)


# ---------------------------------------------------------------------------
# Planning and applying links
# ---------------------------------------------------------------------------
def plan_links(
    posts: list[dict],
    targets: list[Target],
    host: str,
    sources_per_target: int | None = None,
    new_per_source: int | None = None,
) -> list[dict]:
    """Links to add, worked out in memory: [{"source_id", ..., "anchor", "html"}].

    `posts` are the agent's own published posts (id, url, title, content);
    each edit's "html" is the source post's full content with the link added
    (and any earlier link planned for the same source).
    """
    sources_per_target = max_sources() if sources_per_target is None else sources_per_target
    new_per_source = new_per_source if new_per_source is not None else len(targets) or 1
    cap = max_internal_links()
    content = {p["id"]: p["content"] for p in posts}
    added: dict[int, int] = {}
    edits: list[dict] = []
    for target in targets:
        if not target.phrases or sources_per_target <= 0:
            continue
        avoid = used_anchors(target.url)
        ranked = sorted(
            ((relevance(target, p.get("title", "")), i, p) for i, p in enumerate(posts)),
            key=lambda r: (-r[0], r[1]),  # most related first, then newest
        )
        linked = 0
        for score, _, src in ranked:
            if linked >= sources_per_target or score <= 0:
                break
            sid = src["id"]
            if sid == target.id or seo.normalize_url(src["url"]) == seo.normalize_url(target.url):
                continue
            if added.get(sid, 0) >= new_per_source:
                continue
            html = content[sid]
            if links_to(html, target.url) or internal_link_count(html, host) >= cap:
                continue
            result = insert_link(html, target.url, target.phrases, avoid)
            if not result:
                logger.info("No natural anchor for %s in post %s; skipped", target.url, sid)
                continue
            content[sid], anchor = result
            avoid.add(anchor.lower())
            added[sid] = added.get(sid, 0) + 1
            linked += 1
            edits.append({
                "source_id": sid,
                "source_title": src.get("title", ""),
                "source_url": src["url"],
                "target_id": target.id,
                "target_title": target.title,
                "target_url": target.url,
                "anchor": anchor,
                "phrases": list(target.phrases),
                "source_modified": src.get("modified", ""),
            })
    for e in edits:
        e["html"] = content[e["source_id"]]
    return edits


# Planning details kept on an edit for apply_links, never logged or returned.
_PRIVATE_KEYS = ("html", "phrases", "source_modified")


def _public(edit: dict) -> dict:
    return {k: v for k, v in edit.items() if k not in _PRIVATE_KEYS}


def _reapply(html: str, edit: dict) -> "tuple[str, str] | None":
    """Add one planned link to a fresh copy of its source post: (new html, anchor) or None."""
    url = edit["target_url"]
    if links_to(html, url):
        return None  # another run (or a person) already linked it
    if internal_link_count(html, seo.host_of(url)) >= max_internal_links():
        return None
    # Same anchor as planned when its words are still there, else any other natural phrase.
    return insert_link(html, url, [edit["anchor"]]) or insert_link(
        html, url, list(edit.get("phrases") or []), used_anchors(url)
    )


def apply_links(edits: list[dict]) -> list[dict]:
    """Write planned edits to WordPress, one update per source post. Returns the links written.

    Each source post is fetched fresh right before its write and the planned
    links are re-applied to that copy, so nothing written since the plan was
    made (another run's link, a person's edit) is overwritten.
    """
    from wp_publisher import WordPressError, get_own_post, update_post_content

    by_source: dict[int, list[dict]] = {}
    for e in edits:
        by_source.setdefault(e["source_id"], []).append(e)
    done = []
    for sid, planned in by_source.items():
        try:
            fresh = get_own_post(sid)
        except WordPressError as exc:
            logger.warning("Could not re-read post %s before adding internal links: %s", sid, exc)
            continue
        if not fresh:
            logger.info("Post %s is no longer an own published post; internal links skipped", sid)
            continue
        if planned[0].get("source_modified") and fresh.get("modified") != planned[0]["source_modified"]:
            logger.info("Post %s changed since it was read; links re-applied to the latest version", sid)
        html = fresh["content"]
        written = []
        for e in planned:
            result = _reapply(html, e)
            if not result:
                logger.info("Link to %s no longer needed or fits in post %s; skipped", e["target_url"], sid)
                continue
            html, anchor = result
            written.append({**_public(e), "anchor": anchor})
        if not written:
            continue
        try:
            update_post_content(sid, html)
        except WordPressError as exc:
            logger.warning("Could not add internal links to post %s: %s", sid, exc)
            continue
        for rec in written:
            _record(rec)
            done.append(rec)
    return done


# A run takes this lock for its whole read-plan-write cycle. The thread lock
# covers approvals running in worker threads; the file lock covers another
# process (the approval bot and a CLI backfill at the same time).
_RUN_LOCK = threading.Lock()
LOCK_WAIT_SECONDS = 600.0
_WIN_LOCK_OFFSET = 1 << 20


class InterlinkBusy(RuntimeError):
    """Another interlinking run held the lock for longer than LOCK_WAIT_SECONDS."""


def _try_file_lock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _file_unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def _run_lock(wait: float | None = None):
    """Hold the interlinking lock (thread + lock file); raise InterlinkBusy after `wait` seconds."""
    wait = LOCK_WAIT_SECONDS if wait is None else wait
    deadline = time.monotonic() + wait
    if not _RUN_LOCK.acquire(timeout=wait):
        raise InterlinkBusy(f"another interlinking run is still going after {wait:.0f}s")
    fd = None
    try:
        path = log_path().with_suffix(".lock")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            logger.warning("Could not open the interlink lock file %s; locking this process only", path)
        while fd is not None:
            try:
                _try_file_lock(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    fd = None
                    raise InterlinkBusy(f"another process is interlinking (lock {path} held for {wait:.0f}s)")
                time.sleep(0.5)
        try:
            yield
        finally:
            if fd is not None:
                try:
                    _file_unlock(fd)
                except OSError:
                    pass
                os.close(fd)
    finally:
        _RUN_LOCK.release()


def link_new_post(post_id: int, url: str, title: str = "", request_id: str = "", dry_run: bool = False) -> list[dict]:
    """After a post is published: add links to it from up to INTERLINK_MAX_SOURCES related older posts.

    Never raises for WordPress or checkpoint problems; returns the links added
    (or planned, with dry_run).
    """
    if not enabled():
        return []
    try:
        with _run_lock():
            return _link_new_post(post_id, url, title, request_id, dry_run)
    except InterlinkBusy as exc:
        logger.warning("Interlinking skipped for %s: %s", url, exc)
        return []


def _link_new_post(post_id: int, url: str, title: str, request_id: str, dry_run: bool) -> list[dict]:
    from wp_publisher import WordPressError, own_published_posts

    try:
        posts = own_published_posts()
    except WordPressError as exc:
        logger.warning("Interlinking skipped for %s: %s", url, exc)
        return []
    me = next((p for p in posts if p["id"] == int(post_id)), None)
    if request_id:
        pkg = _package(request_id)
        target = make_target(
            post_id, url, title or (me or {}).get("title", ""), pkg.get("focus_keyword", ""),
            (pkg.get("plan") or {}).get("long_tail_keyword", ""), list(pkg.get("lsi_keywords") or []),
        )
    elif me:
        target = target_from_post({**me, "url": url or me["url"]})
    else:
        target = make_target(post_id, url, title)
    edits = plan_links(posts, [target], seo.host_of(url) or seo.site_host())
    if dry_run:
        return [_public(e) for e in edits]
    return apply_links(edits)


def interlink_all(dry_run: bool = False) -> list[dict]:
    """Backfill: link the agent's existing published posts to each other.

    Every post is a target (newest first); its most related posts link to it.
    Each post gains at most INTERLINK_MAX_NEW_PER_POST links per run, so a run
    never rewrites much of any one article. Safe to repeat: pairs that already
    link are skipped.
    """
    from wp_publisher import own_published_posts

    with _run_lock():
        posts = own_published_posts()
        targets = [target_from_post(p) for p in posts]
        edits = plan_links(posts, targets, seo.site_host(), new_per_source=max_new_per_post())
        if dry_run:
            return [_public(e) for e in edits]
        return apply_links(edits)
