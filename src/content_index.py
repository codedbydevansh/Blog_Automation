"""Local index of everything on a site: published posts, drafts and scheduled posts (people's posts
included, read only) plus topics that are planned or queued.

Synced incrementally: only posts modified since the last sync are read, then a light list of IDs
finds the ones that were deleted. A focus keyword is not exposed by the WordPress REST API, so it
is read from the page itself: Rank Math prints it as `keywords` of the article in its JSON-LD.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any
from urllib.parse import urlsplit

import requests

import embeddings
import safe_http
import seo_config
import seo_store
from reliability import redact, retry_call

logger = logging.getLogger("content-index")

_UA = {"User-Agent": "ContentAgent/1.0", "Accept": "application/json"}
_H2_RE = re.compile(r"<h2\b[^>]*>(.*?)</h2>", re.IGNORECASE | re.DOTALL)
_LD_RE = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle"}
_PAGE_SIZE = 50
# WordPress lists posts by local site time in some versions: re-reading a day costs little, missing a post does not.
_OVERLAP = timedelta(days=1)


class IndexUnavailable(RuntimeError):
    """The site's posts could not be read."""

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Item:
    host: str
    ref: str                      # "post:123", "plan:tp_...", "sheet:12"
    kind: str                     # post | plan
    title: str
    url: str = ""
    post_id: int | None = None
    focus_keyword: str = ""
    h2s: list[str] = field(default_factory=list)
    summary: str = ""
    author_id: int | None = None
    own: bool = False             # written by the agent's own WordPress user
    status: str = ""
    modified: str = ""
    published: str = ""           # date_gmt


def host_of(url: str) -> str:
    return (urlsplit(url if "://" in url else f"https://{url}").hostname or "").lower().removeprefix("www.")


def text_of(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def embedding_text(title: str, focus_keyword: str, summary: str) -> str:
    return "\n".join(t for t in (title.strip(), focus_keyword.strip(), summary.strip()[:400]) if t)


def json_ld_nodes(html: str) -> list[dict]:
    """Every JSON-LD entity on a page, @graph flattened; broken blocks are skipped."""
    out: list[dict] = []
    for block in _LD_RE.findall(html or ""):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data]:
            graph = node.get("@graph") if isinstance(node, dict) else None
            out += [n for n in (graph if isinstance(graph, list) else [node]) if isinstance(n, dict)]
    return out


def types_of(node: dict) -> set[str]:
    t = node.get("@type")
    return {str(x) for x in t} if isinstance(t, list) else {str(t)} if t else set()


# ---------------------------------------------------------------------------
# Reading WordPress
# ---------------------------------------------------------------------------
def _get(url: str, params: dict | None = None, auth: Any = None, timeout: float = 45) -> requests.Response:
    def call() -> requests.Response:
        try:
            resp = safe_http.get(url, params=params, auth=auth, headers=_UA, timeout=timeout)
        except requests.RequestException as exc:
            raise IndexUnavailable(f"{host_of(url)} did not answer: {type(exc).__name__}", retryable=True) from exc
        except ValueError as exc:   # safe_http: not a public address
            raise IndexUnavailable(f"{host_of(url)} refused: {exc}") from exc
        if resp.status_code == 429 or resp.status_code >= 500:
            raise IndexUnavailable(f"{host_of(url)} HTTP {resp.status_code}", retryable=True)
        return resp

    return retry_call(call, attempts=3, label="Content index read", is_retryable=lambda e: getattr(e, "retryable", False))


def _pages(base: str, params: dict, auth: Any, limit: int) -> list[dict]:
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        resp = _get(f"{base}/wp-json/wp/v2/posts", {**params, "page": page}, auth)
        if resp.status_code == 400 and page > 1:
            break                       # past the last page
        if resp.status_code != 200:
            raise IndexUnavailable(f"{host_of(base)} post list HTTP {resp.status_code}: {redact(resp.text[:150])}")
        try:
            rows = resp.json()
        except ValueError as exc:
            raise IndexUnavailable(f"{host_of(base)} has no readable WordPress post list") from exc
        if not isinstance(rows, list):
            raise IndexUnavailable(f"{host_of(base)} post list is not a list")
        out += [r for r in rows if isinstance(r, dict)]
        if len(rows) < int(params["per_page"]):
            break
        page += 1
    return out[:limit]


def _rendered(value: Any) -> str:
    return str(value.get("raw") or value.get("rendered") or "") if isinstance(value, dict) else str(value or "")


def _page_facts(url: str) -> tuple[str, str]:
    """(focus keyword, meta description) printed by Rank Math on the public page; blanks when absent."""
    try:
        resp = _get(url, timeout=30)
    except IndexUnavailable as exc:
        logger.info("Focus keyword of %s not read: %s", url, exc)
        return "", ""
    if resp.status_code != 200 or "rank-math-schema" not in resp.text:
        return "", ""        # another plugin's `keywords` are tags, not a focus keyword
    for node in json_ld_nodes(resp.text):
        if types_of(node) & _ARTICLE_TYPES:
            keywords = node.get("keywords")
            first = str(keywords or "").split(",")[0] if not isinstance(keywords, list) else str((keywords or [""])[0])
            return text_of(first)[:120], text_of(str(node.get("description") or ""))[:400]
    return "", ""


def _item(host: str, row: dict, own_id: int | None) -> Item | None:
    try:
        post_id = int(row["id"])
    except (KeyError, TypeError, ValueError):
        return None
    title = text_of(_rendered(row.get("title")))
    if not title:
        return None
    content = _rendered(row.get("content"))
    author = row.get("author") if isinstance(row.get("author"), int) else None
    return Item(host=host, ref=f"post:{post_id}", kind="post", post_id=post_id, title=title,
                url=str(row.get("link") or ""), h2s=[t for t in (text_of(h) for h in _H2_RE.findall(content)) if t][:30],
                summary=(text_of(_rendered(row.get("excerpt"))) or text_of(content))[:400], author_id=author,
                own=own_id is not None and author == own_id, status=str(row.get("status") or "publish"),
                modified=str(row.get("modified_gmt") or ""), published=str(row.get("date_gmt") or ""))


def sync_site(base_url: str, site: Any = None, *, force: bool = False) -> dict:
    """Bring one site's posts up to date. site: a wp_publisher.WPSite to read drafts too;
    None reads what the public API shows. Raises IndexUnavailable; the old index is then kept."""
    cfg = seo_config.section("content_index")
    base = (site.site_url if site is not None else base_url).strip().rstrip("/")
    base = base if "://" in base else f"https://{base}"
    host = host_of(base)
    signed_in = site is not None
    with seo_store.db() as con:
        state = con.execute("SELECT * FROM index_sync WHERE host=?", (host,)).fetchone()
        known = {r["ref"]: r["modified"] for r in con.execute(
            "SELECT ref, modified FROM content_items WHERE host=? AND kind='post'", (host,))}
    if state and bool(state["signed_in"]) != signed_in:
        state = None                    # drafts became visible (or stopped being): read everything again
    if state and not force and datetime.fromisoformat(state["synced_at"]) > datetime.now(UTC) - timedelta(
            hours=float(cfg["max_age_hours"])):
        return {"host": host, "fresh": True, "changed": 0, "removed": 0, "total": len(known)}

    auth = (site.username, site.app_password.replace(" ", "")) if site is not None else None
    own_id = None
    if site is not None:
        import wp_publisher

        with wp_publisher.using_site(site):
            own_id = wp_publisher.current_user_id()
    params: dict[str, Any] = {"per_page": _PAGE_SIZE, "orderby": "modified", "order": "desc",
                              "status": "publish,future,draft,pending,private" if signed_in else "publish",
                              "_fields": "id,link,title,content,excerpt,author,status,modified_gmt,date_gmt"}
    if signed_in:
        params["context"] = "edit"
    limit = int(cfg["max_posts"])
    listing = dict(params)
    if state and state["last_modified"]:
        since = datetime.fromisoformat(state["last_modified"]).replace(tzinfo=UTC) - _OVERLAP
        listing["modified_after"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    items = [i for i in (_item(host, r, own_id) for r in _pages(base, listing, auth, limit)) if i]
    changed = [i for i in items if known.get(i.ref) != i.modified or force]
    if cfg["read_focus_keywords"]:
        live = [i for i in changed if i.status == "publish" and i.url.startswith("https://")]
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="index") as pool:
            for item, (keyword, description) in zip(live, pool.map(lambda i: _page_facts(i.url), live), strict=True):
                item.focus_keyword, item.summary = keyword, description or item.summary

    if state:                           # an incremental read cannot see deletions
        ids = _pages(base, {**params, "per_page": 100, "_fields": "id"}, auth, limit)
        present = {f"post:{r['id']}" for r in ids if "id" in r}
    else:
        present = {i.ref for i in items}
    # At the limit the list is cut off: a post missing from it may still exist.
    gone = [r for r in known if r not in present] if len(present) < limit else []
    newest = max([i.modified for i in items if i.modified] + [state["last_modified"] if state else ""])
    with seo_store.db() as con:
        _write(con, changed)
        for ref in gone:
            con.execute("DELETE FROM content_items WHERE host=? AND ref=?", (host, ref))
            con.execute("DELETE FROM embeddings WHERE host=? AND ref=?", (host, ref))
        con.execute("INSERT OR REPLACE INTO index_sync (host, last_modified, synced_at, signed_in) VALUES (?,?,?,?)",
                    (host, newest, seo_store.now_iso(), int(signed_in)))
        total = con.execute("SELECT COUNT(*) FROM content_items WHERE host=? AND kind='post'", (host,)).fetchone()[0]
    logger.info("Content index of %s: %d changed, %d removed, %d posts", host, len(changed), len(gone), total)
    return {"host": host, "fresh": False, "changed": len(changed), "removed": len(gone), "total": total}


def age_hours(host: str) -> float:
    """Hours since the site's posts were last read; infinity when they never were."""
    with seo_store.db() as con:
        row = con.execute("SELECT synced_at FROM index_sync WHERE host=?", (host,)).fetchone()
    if row is None:
        return float("inf")
    return (datetime.now(UTC) - datetime.fromisoformat(row["synced_at"])).total_seconds() / 3600


def _write(con: Any, items: list[Item]) -> None:
    now = seo_store.now_iso()
    con.executemany(
        "INSERT OR REPLACE INTO content_items (host, ref, kind, post_id, url, title, focus_keyword, h2s, summary, "
        "author_id, own, status, modified, published, synced_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(i.host, i.ref, i.kind, i.post_id, i.url, i.title, i.focus_keyword, json.dumps(i.h2s, ensure_ascii=False),
          i.summary, i.author_id, int(i.own), i.status, i.modified, i.published, now) for i in items])


def set_planned(host: str, items: list[Item]) -> None:
    """Replace the site's planned and queued topics with `items`."""
    with seo_store.db() as con:
        con.execute("DELETE FROM content_items WHERE host=? AND kind='plan'", (host,))
        _write(con, items)
        con.execute("DELETE FROM embeddings WHERE host=? AND ref NOT IN (SELECT ref FROM content_items WHERE host=?)",
                    (host, host))


def items(host: str, kind: str = "") -> list[Item]:
    with seo_store.db() as con:
        rows = con.execute("SELECT * FROM content_items WHERE host=?" + (" AND kind=?" if kind else "") + " ORDER BY ref",
                           (host, kind) if kind else (host,)).fetchall()
    return [Item(host=r["host"], ref=r["ref"], kind=r["kind"], post_id=r["post_id"], url=r["url"], title=r["title"],
                 focus_keyword=r["focus_keyword"], h2s=json.loads(r["h2s"]), summary=r["summary"],
                 author_id=r["author_id"], own=bool(r["own"]), status=r["status"], modified=r["modified"],
                 published=r["published"]) for r in rows]


# ---------------------------------------------------------------------------
# Vectors
# ---------------------------------------------------------------------------
def vectors(host: str, rows: list[Item]) -> dict[str, array]:
    """ref -> vector for every item, made with the configured model only. Missing or outdated ones
    are created and stored. Raises embeddings.EmbeddingsUnavailable."""
    model = embeddings.model_name()
    texts = {i.ref: embedding_text(i.title, i.focus_keyword, i.summary) for i in rows}
    hashes = {ref: hashlib.sha256(t.encode()).hexdigest()[:24] for ref, t in texts.items()}
    out: dict[str, array] = {}
    with seo_store.db() as con:
        for r in con.execute("SELECT ref, text_hash, vector FROM embeddings WHERE host=? AND model=?", (host, model)):
            if hashes.get(r["ref"]) == r["text_hash"]:
                out[r["ref"]] = array("f", r["vector"])
    missing = [ref for ref in texts if ref not in out]
    if missing:
        made = dict(zip(missing, embeddings.embed([texts[r] for r in missing]), strict=True))
        with seo_store.db() as con:
            con.executemany("INSERT OR REPLACE INTO embeddings (host, ref, model, text_hash, vector) VALUES (?,?,?,?,?)",
                            [(host, ref, model, hashes[ref], v.tobytes()) for ref, v in made.items()])
        out.update(made)
    return out
