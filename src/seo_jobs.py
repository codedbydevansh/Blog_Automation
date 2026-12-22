"""The SEO features' background work, once a few hours: index sync, Search Console sync and rewrites.

Runs in its own thread in scheduler mode, or once by hand:  python src/runner.py --seo-jobs
Each job of each site stands alone: one that fails is logged and posted to Discord (once a day per
problem), and the rest go on.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import content_index
import seo_config
import seo_store
from reliability import env_float, one_line, redact

logger = logging.getLogger("seo-jobs")


@dataclass
class Site:
    host: str
    url: str
    login: Any = None          # wp_publisher.WPSite, None = public pages only
    client: Any = None

    @property
    def client_id(self) -> str:
        return getattr(self.client, "client_id", "") or ""


def sites() -> list[Site]:
    """Every active WordPress client, plus the site in .env (WP_SITE_URL) when one is set."""
    import client_registry
    import client_wordpress
    import wp_publisher

    out: list[Site] = []
    if client_registry.configured():
        reg = client_registry.ClientRegistry()
        for client in reg.active_clients():
            if getattr(client, "platform", "") == "wordpress":
                login = client_wordpress.draft_site(reg, client)
                url = login.site_url if login else client.website_url
                out.append(Site(content_index.host_of(url), url, login, client))
    if os.environ.get("WP_SITE_URL", "").strip():
        try:
            url, (user, password), _ = wp_publisher._wp_auth_and_url()
        except wp_publisher.WordPressError as exc:
            logger.warning("The site in .env is left out: %s", exc)
        else:
            if content_index.host_of(url) not in {s.host for s in out}:
                out.append(Site(content_index.host_of(url), url, wp_publisher.WPSite(url, user, password)))
    return out


def site_for(host: str, client_id: str = "") -> Site | None:
    return next((s for s in sites() if s.host == host and (not client_id or s.client_id == client_id)), None)


# ---------------------------------------------------------------------------
# Jobs: (site, notifier) -> one line for the log, '' = nothing to say
# ---------------------------------------------------------------------------
def _index(site: Site, notifier: Any) -> str:
    if not seo_config.enabled("content_index"):
        return ""
    r = content_index.sync_site(site.url, site.login)
    return "" if r["fresh"] else f"index: {r['changed']} changed, {r['removed']} removed, {r['total']} posts"


def _search_console(site: Site, notifier: Any) -> str:
    import search_console

    if not seo_config.enabled("search_console"):
        return ""
    prop = search_console.property_for(site.host)
    if not prop:
        return ""
    return f"Search Console: {search_console.sync(prop)} day(s)"


def _rewrites(site: Site, notifier: Any) -> str:
    import rewrites

    if not (seo_config.enabled("rewrites") and seo_config.enabled("search_console")) or site.login is None:
        return ""
    made = []
    for item, why in rewrites.candidates(site.host)[: int(seo_config.section("rewrites")["max_per_run"])]:
        try:
            row = rewrites.propose(item, why, site.login, client_id=site.client_id)
            made.append(f"#{row['id']} {row['state']}")
        except Exception as exc:
            if getattr(exc, "retryable", False):
                raise                    # an outage: the next pass tries again
            why_not = redact(one_line(exc, 300))
            logger.warning("No rewrite of %s: %s", item.url, why_not)
            rewrites.record_failure(item, site.client_id, why_not)
            made.append(f"{item.url} not made ({why_not[:120]})")
    sent = rewrites.send_pending(site.host)
    return f"rewrites: {', '.join(made) or 'none new'}, {sent} sent for approval" if made or sent else ""


def _site_schema(site: Site, notifier: Any) -> str:
    import structured_data

    if not seo_config.enabled("structured_data"):
        return ""
    problems = structured_data.check_site(site.host)
    return f"structured data of the newest live post: {'; '.join(problems)}" if problems else ""


def _check_schema(row: dict, notifier: Any) -> str:
    """A post just published: is the markup on its real page right?"""
    import structured_data

    problems = structured_data.check_page(row["url"])
    if problems and notifier is not None:
        sent = notifier.client_alert("Structured data problem on a published post",
                                     f"{row['title']}\n{row['url']}\n" + "\n".join(f"• {p}" for p in problems[:10]),
                                     client=row["client_id"] or row["host"],
                                     next_step="Fix it in Rank Math or WordPress; see docs/seo-features.md. The post stays live.")
        if not sent:
            raise structured_data.PageNotReady("the Discord alert was not delivered")
    return f"structured data: {'; '.join(problems) or 'correct'}"


def after_publishing(notifier: Any = None) -> list[str]:
    """The steps for posts that went live since the last pass, each tried until it works or max_tries."""
    out = []
    for step, feature, work in AFTER_PUBLISHING:
        if not seo_config.enabled(feature):
            continue
        with seo_store.db() as con:
            rows = [dict(r) for r in con.execute(f"SELECT * FROM published_posts WHERE {step}_state='waiting' ORDER BY noted_at")]
        limit = int(seo_config.section("structured_data")["max_tries"])
        for row in rows:
            tries, state = row[f"{step}_tries"] + 1, "done"
            try:
                line = work(row, notifier)
            except Exception as exc:  # noqa: BLE001 - the post is live either way
                line = f"{feature} not done (try {tries}): {redact(one_line(exc, 200))}"
                state = "failed" if tries >= limit else "waiting"
                logger.warning("%s: %s", row["url"], line)
                if state == "failed":
                    _alert(notifier, Site(row["host"], row["url"]), feature, exc)
            with seo_store.db() as con:
                con.execute(f"UPDATE published_posts SET {step}_state=?, {step}_tries=? WHERE host=? AND post_id=?",
                            (state, tries, row["host"], row["post_id"]))
            if line:
                out.append(f"{row['url']}: {line}")
    return out


def _suggest_links(row: dict, notifier: Any) -> str:
    import link_suggestions
    from notifier import discord_for_client, discord_on

    site = site_for(row["host"], row["client_id"])
    if site is None:
        raise RuntimeError("the site is not among the active clients")
    content_index.sync_site(site.url, site.login)
    with discord_for_client(site.client):
        return link_suggestions.run(row, site.url, discord=discord_on())


# (column prefix in published_posts, settings section, step)
AFTER_PUBLISHING: list[tuple[str, str, Callable[[dict, Any], str]]] = [
    ("schema", "structured_data", _check_schema), ("links", "link_suggestions", _suggest_links)]

JOBS: list[tuple[str, Callable[[Site, Any], str]]] = [
    ("content index", _index), ("Search Console", _search_console), ("rewrites", _rewrites),
    ("structured data", _site_schema)]


def _alert(notifier: Any, site: Site, job: str, exc: Exception) -> None:
    """One Discord alert per site, job and day."""
    key = f"alert:{site.host}:{job}"
    today = datetime.now(UTC).date().isoformat()
    with seo_store.db() as con:
        row = con.execute("SELECT value FROM notes WHERE key=?", (key,)).fetchone()
        if row and row["value"] == today:
            return
    if notifier is not None and notifier.client_alert(
            f"SEO step failed: {job}", f"{site.host}: {redact(one_line(exc, 400))}", client=site.client_id or site.host,
            next_step="The pipeline goes on without it. See docs/seo-features.md, or switch the step off in config/seo.json."):
        with seo_store.db() as con:
            con.execute("INSERT OR REPLACE INTO notes (key, value) VALUES (?,?)", (key, today))


_running = threading.Lock()


def run(notifier: Any = None, only: list[Site] | None = None) -> list[str]:
    """One pass over every site. Lines for the log. A pass already running in this process wins."""
    if not _running.acquire(blocking=False):
        return ["another pass is running"]
    try:
        out: list[str] = []
        for site in sites() if only is None else only:
            for name, job in JOBS:
                try:
                    line = job(site, notifier)
                except Exception as exc:
                    logger.error("%s, %s: %s", site.host, name, redact(one_line(exc, 300)), exc_info=not hasattr(exc, "retryable"))
                    _alert(notifier, site, name, exc)
                    line = f"{name} failed: {redact(one_line(exc, 200))}"
                if line:
                    out.append(f"{site.host}: {line}")
        import rewrites

        rewrites.record_results()
        return out
    finally:
        _running.release()


def start_thread(notifier: Any = None) -> threading.Thread | None:
    """Every SEO_JOBS_HOURS (6; 0 = off) in scheduler mode."""
    hours = env_float("SEO_JOBS_HOURS", 6, 0, 168)
    if not hours:
        return None

    def loop() -> None:
        next_full = time.monotonic()
        while True:
            try:
                lines = after_publishing(notifier)
                if time.monotonic() >= next_full:
                    next_full = time.monotonic() + hours * 3600
                    lines += run(notifier)
                for line in lines:
                    logger.info("%s", line)
            except Exception:
                logger.exception("SEO jobs pass failed")
            time.sleep(300)

    thread = threading.Thread(target=loop, name="seo-jobs", daemon=True)
    thread.start()
    logger.info("SEO jobs: every %g hours (SEO_JOBS_HOURS).", hours)
    return thread
