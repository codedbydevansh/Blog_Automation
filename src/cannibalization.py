"""Keyword cannibalization check: would this topic compete with a page the site already has?

decide() returns ALLOW, REVIEW or BLOCK from three signals:
  (a) the focus keyword is the same as, or overlaps, an existing page's (word stems, order ignored);
  (b) the meaning of title + keyword + intent is close to an existing page (vectors);
  (c) a page already gets Search Console impressions for the keyword, once that data is synced.

ALLOW is only given when (a) and (b) really ran. No vectors, or a model the thresholds were not
calibrated for, means REVIEW at best. Thresholds are in config/seo.json; docs/seo-features.md shows
the real post pairs they were set from.

A REVIEW topic is held in the local store and posted to Discord with "Queue it" / "Drop it"
buttons. The next planning run takes the approved ones first.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

import content_index
import embeddings
import seo_config
import seo_store
from content_index import Item
from reliability import one_line, redact

logger = logging.getLogger("cannibalization")

ALLOW, REVIEW, BLOCK = "ALLOW", "REVIEW", "BLOCK"


@dataclass
class Conflict:
    title: str
    url: str = ""                  # blank for a planned topic
    ref: str = ""
    focus_keyword: str = ""
    status: str = ""
    own: bool = False
    keyword_score: float = 0.0     # 1.0 = the same keyword
    similarity: float | None = None
    impressions: int = 0
    why: str = ""

    def line(self) -> str:
        bits = [f"keyword {self.keyword_score:.2f}"]
        if self.similarity is not None:
            bits.append(f"similarity {self.similarity:.2f}")
        if self.impressions:
            bits.append(f"{self.impressions} impressions")
        return f"{self.title} ({self.url or self.status or 'planned topic'}): {self.why}; {', '.join(bits)}"


@dataclass
class Decision:
    action: str
    reason: str
    conflicts: list[Conflict] = field(default_factory=list)
    degraded: bool = False         # a check could not run: decided again once it can

    @property
    def update_url(self) -> str:
        """For BLOCK: the existing page to improve instead."""
        return next((c.url for c in self.conflicts if c.url), "")


def topic_key(focus_keyword: str) -> str:
    from topic_planner import terms

    return " ".join(sorted(terms(focus_keyword))) or " ".join(focus_keyword.lower().split())


def decide(title: str, focus_keyword: str, intent: str, rows: list[Item],
           ranking: dict[str, int] | None = None, *, exclude: Iterable[str] = ()) -> Decision:
    """The decision for one topic against the site's items. ranking: page URL -> impressions for
    this exact keyword (Search Console)."""
    from topic_planner import _jaccard, terms

    cfg = seo_config.section("cannibalization")
    skip = set(exclude)
    rows = [r for r in rows if r.ref not in skip]
    problem = ""
    vectors: dict[str, Any] = {}
    mine = plain = None
    if embeddings.model_name() != cfg["calibrated_for"]:
        problem = f"the similarity thresholds were set for {cfg['calibrated_for']}, not {embeddings.model_name()}"
    else:
        try:
            if rows:
                vectors = content_index.vectors(rows[0].host, rows)
                # A planned topic is stored as title and keyword only, so it is compared with title and keyword only:
                # a sentence about the reader put a repeat at 0.73, just under the limit, that scores 0.77 without it.
                mine, plain = embeddings.embed([content_index.embedding_text(title, focus_keyword, intent),
                                                content_index.embedding_text(title, focus_keyword, "")])
        except embeddings.EmbeddingsUnavailable as exc:
            problem = f"similarity could not be checked ({one_line(exc, 150)})"
            logger.warning("Topic %r: %s", title[:80], problem)

    wanted = terms(focus_keyword)
    ranking = {_url_key(u): n for u, n in (ranking or {}).items()}
    found: list[tuple[int, Conflict]] = []
    for row in rows:
        theirs = terms(row.focus_keyword)
        overlap = _jaccard(wanted, theirs)
        score = embeddings.similarity(mine if row.summary else plain, vectors[row.ref]) if mine is not None else None
        impressions = ranking.get(_url_key(row.url), 0) if row.url else 0
        level, why = 0, ""
        if overlap == 1.0:
            level, why = 2, "same focus keyword"
        elif score is not None and score >= cfg["similarity_block"]:
            level, why = 2, "nearly the same topic"
        elif score is not None and score >= cfg["similarity_review"]:
            level, why = 1, "close topic"
        elif overlap >= cfg["keyword_overlap_review"]:
            level, why = 1, "overlapping focus keyword"
        if impressions >= cfg["ranking_min_impressions"]:
            level, why = max(level, 1), (f"{why}, and " if why else "") + "already shown in Google for this keyword"
        if level:
            found.append((level, Conflict(row.title, row.url, row.ref, row.focus_keyword, row.status, row.own,
                                          round(overlap, 2), None if score is None else round(score, 3), impressions, why)))
    found.sort(key=lambda f: (-f[0], -(f[1].similarity or 0), -f[1].keyword_score))
    conflicts = [c for _, c in found[: int(cfg["max_conflicts_shown"])]]
    if found and found[0][0] == 2:
        top = conflicts[0]
        where = (f"update {top.url} instead" if top.url else "that topic waits for a person's decision" if top.status == "held"
                 else "that topic is already planned")
        return Decision(BLOCK, f"{top.why} as '{top.title}': {where}", conflicts, bool(problem))
    if found:
        return Decision(REVIEW, f"{conflicts[0].why}: '{conflicts[0].title}'" + (f"; {problem}" if problem else ""),
                        conflicts, bool(problem))
    if problem:
        return Decision(REVIEW, problem, [], True)
    return Decision(ALLOW, f"no overlap with {len(rows)} page(s) and planned topics")


def _url_key(url: str) -> str:
    return url.split("#")[0].split("?")[0].rstrip("/").lower().replace("://www.", "://")


# ---------------------------------------------------------------------------
# Topics held for a person
# ---------------------------------------------------------------------------
def get_review(review_id: int) -> dict | None:
    with seo_store.db() as con:
        row = con.execute("SELECT * FROM topic_reviews WHERE id=?", (int(review_id),)).fetchone()
    return _review(row) if row else None


def _review(row: Any) -> dict:
    return {**dict(row), "conflicts": json.loads(row["conflicts"]), "entry": json.loads(row["entry"])}


def decide_review(review_id: int, state: str, actor: str) -> tuple[bool, dict | None]:
    """Record a person's choice once: (changed, the review). state: approved | dropped."""
    if state not in ("approved", "dropped"):
        raise ValueError(f"unknown review state {state!r}")
    with seo_store.db() as con:
        cur = con.execute("UPDATE topic_reviews SET state=?, decided_by=?, decided_at=? WHERE id=? AND state='held'",
                          (state, actor[:200], seo_store.now_iso(), int(review_id)))
        changed = cur.rowcount == 1
    return changed, get_review(review_id)


def _wordpress_site(client: Any, registry: Any, host: str) -> Any:
    """The login to read drafts with, when there is one for this very site; else None (public posts only)."""
    import os

    import client_wordpress
    import wp_publisher

    site = client_wordpress.draft_site(registry, client)
    if site is None and os.environ.get("WP_SITE_URL", "").strip():
        try:
            url, (user, password), _ = wp_publisher._wp_auth_and_url()
            site = wp_publisher.WPSite(url, user, password)
        except wp_publisher.WordPressError:
            site = None
    return site if site is not None and content_index.host_of(site.site_url) == host else None


class Guard:
    """The check for one planning run on one publishing site. Never raises: a failure means REVIEW."""

    def __init__(self, publish_url: str, known: Iterable[Any], *, client: Any = None, registry: Any = None,
                 dry_run: bool = False):
        self.host = content_index.host_of(publish_url)
        self.dry_run = dry_run
        self.note = ""
        self.failure = ""
        self.rows: list[Item] = []
        known = list(known)
        try:
            try:
                content_index.sync_site(publish_url, _wordpress_site(client, registry, self.host))
            except Exception as exc:  # noqa: BLE001 - the last sync, or the crawl's list, is used instead
                self.note = f"posts not re-read ({one_line(redact(str(exc)), 150)})"
                logger.warning("Content index of %s: %s", self.host, self.note)
            content_index.set_planned(self.host, [
                Item(self.host, f"{k.source}:{k.ref}", "plan", k.title, focus_keyword=k.focus_keyword, status="planned")
                for k in known if k.source not in ("site_post", "published_post") and k.title.strip()])
            self.rows = content_index.items(self.host)
            if not any(r.kind == "post" for r in self.rows):
                # Not WordPress, or its API is closed: the crawl still knows titles and addresses.
                self.rows += [Item(self.host, f"crawl:{k.ref}", "post", k.title, url=k.ref, status="publish") for k in known
                              if k.source in ("site_post", "published_post") and content_index.host_of(k.ref) == self.host]
            self.rows += self._on_hold()
        except Exception as exc:
            logger.exception("Cannibalization check of %s could not start", self.host)
            self.failure = f"the content index could not be read ({type(exc).__name__})"

    def _on_hold(self) -> list[Item]:
        """The topics that wait for a person: a new idea close to one of them is a repeat too."""
        with seo_store.db() as con:
            rows = con.execute("SELECT id, title, focus_keyword FROM topic_reviews WHERE host=? AND state='held'", (self.host,)).fetchall()
        return [Item(self.host, f"held:{r['id']}", "plan", r["title"], focus_keyword=r["focus_keyword"], status="held") for r in rows]

    def add(self, title: str, focus_keyword: str, ref: str) -> None:
        """A topic accepted in this run: the next ideas are checked against it too."""
        self.rows.append(Item(self.host, f"batch:{ref}", "plan", title, focus_keyword=focus_keyword, status="planned"))

    def check(self, title: str, focus_keyword: str, intent: str, entry: dict) -> Decision:
        """The decision, with a person's earlier answer applied. A new REVIEW topic is held
        with `entry` (the backlog entry that lets a later run plan it)."""
        earlier = None
        try:
            earlier = self._earlier(focus_keyword)
        except Exception:
            logger.exception("The earlier decision on %r could not be read", title[:80])
            self.failure = self.failure or "the earlier decisions on topics could not be read"
        if self.failure:
            decision = Decision(REVIEW, self.failure, [], True)
        else:
            try:
                decision = decide(title, focus_keyword, intent, self.rows, self._ranking(focus_keyword),
                                  exclude=[f"held:{earlier['id']}"] if earlier else ())
            except Exception as exc:
                logger.exception("Cannibalization check failed for %r", title[:80])
                decision = Decision(REVIEW, f"the check failed ({type(exc).__name__})", [], True)
        if decision.action == ALLOW and not earlier:
            return decision
        try:
            # The same keyword was held, or decided, before: that stands, whatever this wording scores.
            if decision.action == ALLOW and earlier["state"] == "held":
                return Decision(REVIEW, f"it waits for a decision since {earlier['created_at'][:10]}, as '{earlier['title']}' "
                                f"({earlier['reason']})", decision.conflicts)
            if earlier and earlier["state"] == "approved":
                return Decision(ALLOW, f"approved by {earlier['decided_by']}", decision.conflicts)
            if earlier and earlier["state"] == "dropped":
                return Decision(BLOCK, f"dropped by {earlier['decided_by']} on {earlier['decided_at'][:10]}", decision.conflicts)
            if decision.action == REVIEW and not self.dry_run:
                self._hold(title, focus_keyword, decision, entry)
        except Exception:
            logger.exception("Topic %r could not be held for review", title[:80])
        return decision

    def _ranking(self, focus_keyword: str) -> dict[str, int]:
        try:
            import search_signals
        except ImportError:
            return {}
        return search_signals.pages_for_query(self.host, focus_keyword)

    def _earlier(self, focus_keyword: str) -> dict | None:
        with seo_store.db() as con:
            row = con.execute("SELECT * FROM topic_reviews WHERE host=? AND topic_key=?",
                              (self.host, topic_key(focus_keyword))).fetchone()
        return _review(row) if row else None

    def _hold(self, title: str, focus_keyword: str, decision: Decision, entry: dict) -> None:
        with seo_store.db() as con:
            con.execute(
                "INSERT INTO topic_reviews (host, topic_key, title, focus_keyword, reason, conflicts, entry, created_at) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (host, topic_key) DO NOTHING",
                (self.host, topic_key(focus_keyword), title, focus_keyword, decision.reason,
                 json.dumps([asdict(c) for c in decision.conflicts], ensure_ascii=False),
                 json.dumps(entry, ensure_ascii=False), seo_store.now_iso()))

    def approved_entries(self) -> list[dict]:
        """Backlog entries of the topics a person approved and no run has used yet."""
        try:
            with seo_store.db() as con:
                rows = con.execute("SELECT * FROM topic_reviews WHERE host=? AND state='approved' ORDER BY id",
                                   (self.host,)).fetchall()
            # Dated from the approval, so a long wait for an answer does not expire the idea.
            return [{**r["entry"], "saved_at": r["decided_at"]} for r in map(_review, rows) if r["entry"].get("idea")]
        except Exception:
            logger.exception("Approved topics of %s could not be read", self.host)
            return []

    def mark_queued(self, focus_keywords: Iterable[str]) -> None:
        with seo_store.db() as con:
            con.executemany("UPDATE topic_reviews SET state='queued' WHERE host=? AND topic_key=? AND state='approved'",
                            [(self.host, topic_key(k)) for k in focus_keywords])

    def send_reviews(self, send: Callable[[dict], Any] | None = None) -> int:
        """Post every held topic that has not reached Discord yet. One that fails is sent next time."""
        if send is None:
            from discord_approval_bot import send_topic_review as send
        with seo_store.db() as con:
            rows = [_review(r) for r in con.execute(
                "SELECT * FROM topic_reviews WHERE host=? AND state='held' AND notified=0 ORDER BY id", (self.host,))]
        sent = 0
        for review in rows:
            try:
                send(review)
            except Exception as exc:  # noqa: BLE001
                logger.error("Topic review %s not posted to Discord: %s", review["id"], redact(str(exc))[:200])
                break               # Discord is down: the rest would fail too
            with seo_store.db() as con:
                con.execute("UPDATE topic_reviews SET notified=1 WHERE id=?", (review["id"],))
            sent += 1
        return sent


def guard_for(publish_url: str, known: Iterable[Any], **kwargs: Any) -> Guard | None:
    """None when the check is switched off (SEO_CANNIBALIZATION_ENABLED=false)."""
    if not (seo_config.enabled("cannibalization") and seo_config.enabled("content_index")):
        return None
    return Guard(publish_url, known, **kwargs)


def overlap_note(site_url: str, title: str, focus_keyword: str, *, exclude: Iterable[str] = ()) -> str:
    """For a topic a person typed into the sheet: the pages it competes with, for the approval card.
    '' when there is none. Uses the index as it is; never blocks."""
    rows = content_index.items(content_index.host_of(site_url))
    if not rows:
        return ""
    d = decide(title, focus_keyword, "", rows, exclude=exclude)
    if d.action == ALLOW:
        return ""
    return "\n".join([f"{d.action}: {d.reason}"] + [f"• {c.line()}" for c in d.conflicts[:3]])
