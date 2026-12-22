"""Suggest up to three human-written posts that should link to a post the agent just published.

The agent never edits those posts: a person adds the link. (interlinker.py links the agent's own
posts by itself.) A post is suggested only when it is related to the new one, does not link to it yet,
and already has a sentence with words that work as the link text. Suggestions go to Discord and to the
Link_Suggestions tab, and each pair of posts is suggested once, whatever was decided.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import timedelta
from html import escape, unescape
from typing import Any

import content_index
import embeddings
import interlinker
import search_console
import search_signals
import seo_config
import seo_store
from content_index import Item
from reliability import one_line, redact

logger = logging.getLogger("link-suggestions")

STATES = ("pending", "done", "dismissed")
HEADERS = ["ID", "Site", "New Post", "New Post URL", "Link From (Post)", "Edit Link", "Sentence", "Anchor Text", "Reason",
           "Status", "Suggested At", "Decided By"]
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'“‘(\u0001]*[A-Z0-9₹])")
_BLOCK_AROUND = r"<(p|li)\b[^>]*>(?:(?!</\1>).)*?{link}.*?</\1>"


def page_strength(host: str) -> dict[str, tuple[float, str]]:
    """url key -> (0-1, words): Search Console clicks and impressions in the current window, compared
    with the strongest page of the site. {} without Search Console data."""
    from cannibalization import _url_key

    if not seo_config.enabled("search_console"):
        return {}
    prop = search_console.property_for(host)
    end = search_signals._latest(prop) if prop else None
    if end is None:
        return {}
    days = int(seo_config.section("search_signals")["window_days"])
    totals = search_signals.page_totals(prop, end - timedelta(days=days - 1), end)
    raw = {u: math.log1p(t.impressions + 10 * t.clicks) for u, t in totals.items()}   # a click says more than a view
    top = max(raw.values(), default=0.0)
    return {_url_key(u): (raw[u] / top if top else 0.0, f"{t.clicks:.0f} clicks and {t.impressions:.0f} impressions in {days} days")
            for u, t in totals.items()}


def place(html: str, url: str, phrases: list[str]) -> tuple[str, str] | None:
    """(the existing sentence, the words in it to link), None when no sentence fits. interlinker's own
    rules choose the spot: body text only, never a heading, a table or an existing link."""
    linked = interlinker.insert_link(html, url, phrases)
    if linked is None:
        return None
    new_html, anchor = linked
    link = f'<a href="{escape(url, quote=True)}">'
    m = re.search(_BLOCK_AROUND.format(link=re.escape(link)), new_html, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    # Inline tags go without a space, so the sentence reads exactly as it does on the page.
    marked = re.sub(r"<br\b[^>]*>", " ", m.group(0).replace(link, "\u0001"), flags=re.IGNORECASE)
    marked = " ".join(unescape(re.sub(r"<[^>]+>", "", marked)).split())
    sentence = next((s for s in _SENTENCE_END.split(marked) if "\u0001" in s), "").replace("\u0001", "")
    return (sentence, anchor) if anchor in sentence and len(sentence.split()) >= 4 else None


def _body(base: str, post_id: int) -> str:
    resp = content_index._get(f"{base.rstrip('/')}/wp-json/wp/v2/posts/{int(post_id)}", {"_fields": "content"})
    if resp.status_code != 200:
        return ""
    content = resp.json().get("content")
    return str(content.get("rendered") or "") if isinstance(content, dict) else ""


def suggest(host: str, base_url: str, target: Item) -> list[dict]:
    """Find, store and return new suggestions for one published post, best first."""
    from cannibalization import _url_key

    cfg = seo_config.section("link_suggestions")
    with seo_store.db() as con:
        seen = {r["source_id"] for r in con.execute(
            "SELECT source_id FROM link_suggestions WHERE host=? AND target_id=?", (host, target.post_id))}
    humans = [i for i in content_index.items(host, "post")
              if i.status == "publish" and not i.own and i.post_id and i.post_id not in seen and i.post_id != target.post_id]
    if not humans:
        return []
    vectors = content_index.vectors(host, [target, *humans])
    strength = page_strength(host)
    ranked = []
    for item in humans:
        alike = embeddings.similarity(vectors[target.ref], vectors[item.ref])
        if alike >= float(cfg["min_similarity"]):
            strong, words = strength.get(_url_key(item.url), (0.0, ""))
            ranked.append((0.7 * alike + 0.3 * strong, alike, words, item))
    ranked.sort(key=lambda r: -r[0])
    phrases = interlinker.anchor_phrases(target.title, target.focus_keyword)
    out: list[dict] = []
    for score, alike, words, item in ranked[: int(cfg["max_posts_read"])]:
        html = _body(base_url, int(item.post_id or 0))
        if not html or interlinker.links_to(html, target.url):
            continue
        spot = place(html, target.url, phrases)
        if spot is None:
            continue
        reason = f"Related topic ({alike:.0%} similar). " + (f"Page strength: {words}." if words else "No Search Console data for its page strength.")
        row = {"host": host, "target_id": target.post_id, "target_url": target.url, "target_title": target.title,
               "source_id": item.post_id, "source_title": item.title,
               "edit_link": f"{base_url.rstrip('/')}/wp-admin/post.php?post={int(item.post_id or 0)}&action=edit",
               "sentence": spot[0], "anchor": spot[1], "reason": reason, "score": round(score, 4), "created_at": seo_store.now_iso()}
        with seo_store.db() as con:
            cur = con.execute(f"INSERT OR IGNORE INTO link_suggestions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
            if cur.rowcount == 1:
                out.append({**row, "id": cur.lastrowid, "status": "pending", "decided_by": ""})
        if len(out) >= int(cfg["max_suggestions"]):
            break
    return out


def pending(host: str, target_id: int, column: str) -> list[dict]:
    """Suggestions that have not reached Discord (notified) or the sheet (logged) yet."""
    if column not in ("notified", "logged"):
        raise ValueError(column)
    with seo_store.db() as con:
        return [dict(r) for r in con.execute(
            f"SELECT * FROM link_suggestions WHERE host=? AND target_id=? AND {column}=0 ORDER BY score DESC", (host, target_id))]


def mark(ids: list[int], column: str) -> None:
    if column not in ("notified", "logged"):
        raise ValueError(column)
    with seo_store.db() as con:
        con.executemany(f"UPDATE link_suggestions SET {column}=1 WHERE id=?", [(i,) for i in ids])


def decide(suggestion_id: int, status: str, actor: str) -> dict | None:
    """Mark a pending suggestion done or dismissed. None when it was decided before."""
    if status not in ("done", "dismissed"):
        raise ValueError(status)
    with seo_store.db() as con:
        cur = con.execute("UPDATE link_suggestions SET status=?, decided_by=? WHERE id=? AND status='pending'",
                          (status, actor[:200], int(suggestion_id)))
        if cur.rowcount != 1:
            return None
        row = dict(con.execute("SELECT * FROM link_suggestions WHERE id=?", (int(suggestion_id),)).fetchone())
    try:
        import sheets_client

        sheets_client.set_link_suggestion_status(int(suggestion_id), status, actor)
    except Exception as exc:  # noqa: BLE001 - our own record is already right
        logger.warning("Link suggestion %s not updated in the sheet: %s", suggestion_id, redact(one_line(exc, 200)))
    return row


def sheet_row(s: dict) -> list[str]:
    return [str(s["id"]), s["host"], s["target_title"], s["target_url"], s["source_title"], s["edit_link"], s["sentence"],
            s["anchor"], s["reason"], s["status"], s["created_at"], s["decided_by"]]


def run(row: dict, base_url: str, *, discord: bool = True, send: Any = None, log: Any = None) -> str:
    """The step for one published post (seo_jobs.after_publishing). Safe to repeat: what was already
    stored, posted or logged is not done again."""
    if send is None:
        from discord_approval_bot import send_link_suggestions as send
    if log is None:
        from sheets_client import append_link_suggestions as log
    host, post_id = row["host"], int(row["post_id"])
    target = next((i for i in content_index.items(host, "post") if i.post_id == post_id), None) or Item(
        host=host, ref=f"post:{post_id}", kind="post", title=row["title"], post_id=post_id, focus_keyword=row["focus_keyword"])
    target.url = row["url"]
    if not (pending(host, post_id, "notified") or pending(host, post_id, "logged")):
        suggest(host, base_url, target)
    unsent = pending(host, post_id, "notified")
    if unsent and discord:
        send(unsent)
    mark([s["id"] for s in unsent], "notified")
    unlogged = pending(host, post_id, "logged")
    if unlogged:
        log([sheet_row(s) for s in unlogged])
        mark([s["id"] for s in unlogged], "logged")
    return f"{len(unlogged)} internal link suggestion(s)"
