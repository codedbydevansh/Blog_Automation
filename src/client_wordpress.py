"""Optional WordPress publishing for WordPress clients (TK-1527).

A client whose platform is WordPress, and whose WordPress login the team saved in the
admin panel, gets its approved blogs on its own site; every other client stays
copy-paste from the blog's page in the admin panel.

  * The login (site URL, user name, application password) is in Supabase: the password
    in Vault, readable by the pipeline only (migration 20261217000000_client_wordpress).
    It never goes to the sheet, logs, decision logs or Discord: error texts are scrubbed
    of it, and wp_publisher.WPSite keeps it out of every repr.
  * Once that login passes "Test connection" (test_ok), the client's review drafts are
    made on its own site too (draft_site, WP_CLIENT_DRAFTS): images, graphics and the
    draft, never published. Without a tested login they stay on the test site.
  * Approving a blog (Discord, or the admin panel) queues it in `wordpress_deliveries`
    (a database trigger). deliver() sends it as a draft, or as a scheduled post
    (status=future) when the blog is Scheduled: never published. A re-send updates the
    post sent before (or the agent's post carrying the request's marker) instead of
    making a second one. Images on the test site are uploaded to the client's site.
  * sync() keeps both sides in step, on a timer (the Discord bot, every
    WP_SYNC_MINUTES) and with `python src/runner.py --sync-wordpress`:
      - changed in WordPress (published, scheduled or rescheduled, back to draft, deleted)
        -> the blog's status follows (TK-1525 status flow), with the live URL;
      - changed in the panel (scheduled, rescheduled, unscheduled, approval withdrawn)
        -> the post follows (scheduled / back to draft). Never published from here.
  * test_connection(): the URL, login and permissions; also the admin panel's "Test
    connection" button (Supabase Edge Function wp-connection-test, same checks).

Settings (.env), all optional:
  WP_CLIENT_PUBLISHING   on/off (default on; needs the client registry)
  WP_SYNC_MINUTES        how often the Discord bot syncs (default 15, 5-1440)
"""
from __future__ import annotations

import logging
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import escape, unescape
from typing import Any
from urllib.parse import urlsplit

import wp_publisher as wp
from reliability import env_flag

logger = logging.getLogger("client-wordpress")

MAX_ATTEMPTS = 5             # automatic retries of a failed send; approving again starts over
MAX_IMAGES = 12
MAX_IMAGE_BYTES = 10 * 1024 * 1024
_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_SRC_RE = re.compile(r'\bsrc="([^"]+)"', re.IGNORECASE)
_ALT_RE = re.compile(r'\balt="([^"]*)"', re.IGNORECASE)


def enabled() -> bool:
    import client_registry

    return env_flag("WP_CLIENT_PUBLISHING", True) and client_registry.configured()


def drafts_enabled() -> bool:
    """WP_CLIENT_DRAFTS (default on): a client whose login passed its connection test gets
    its review drafts on its own site instead of the test site (WP_SITE_URL)."""
    return enabled() and env_flag("WP_CLIENT_DRAFTS", True)


def draft_site(registry, client) -> wp.WPSite | None:
    """The client's own WordPress site for its review drafts, or None (the test site).

    Only a WordPress client whose saved login passed "Test connection" in the admin panel
    (test_ok; a changed login clears it until it is tested again). Drafts only: nothing is
    published from here, and approval still sends the post as a draft (see deliver()).
    Any lookup problem means the test site, as before: the approval step decides again.
    """
    if registry is None or client is None or not drafts_enabled():
        return None
    if getattr(client, "platform", "") != "wordpress":
        return None
    try:
        status = registry.wordpress_login_status(client.client_id)
        if not status or status.get("test_ok") is not True:
            return None
        login = registry.wordpress_login(client.client_id)
    except Exception as exc:  # noqa: BLE001 - fall back to the test site, never fail the row
        logger.warning("Could not read the WordPress login of %s; drafting on the test site: %s",
                       client.client_id, type(exc).__name__)
        return None
    if not login:
        return None
    site = _site(login)
    if site.host != _host(str(status.get("site_url") or "")):
        return None   # the login changed between the two reads: not the one that was tested
    return site


@contextmanager
def drafts_on_client_site(registry, client):
    """Inside it, the pipeline's WordPress calls (images, graphics, the draft) go to the
    client's own site when draft_site() gives one; otherwise to the test site."""
    site = draft_site(registry, client)
    if site is None:
        yield None
        return
    logger.info("Drafting for %s on its own WordPress site %s", client.client_id, site.host)
    with wp.using_site(site):
        yield site


def sync_minutes() -> int:
    raw = os.environ.get("WP_SYNC_MINUTES", "").strip()
    try:
        return max(5, min(1440, int(raw))) if raw else 15
    except ValueError:
        return 15


def _site(login: dict) -> wp.WPSite:
    return wp.WPSite(site_url=str(login.get("site_url") or ""), username=str(login.get("username") or ""),
                     app_password=str(login.get("app_password") or ""), client_id=str(login.get("client_id") or ""))


def _redact(message: str, login: dict | None) -> str:
    """The message without the application password, however it is spaced."""
    text = str(message)
    pw = str((login or {}).get("app_password") or "")
    for variant in {pw, pw.replace(" ", "")}:
        if len(variant) >= 8:
            text = text.replace(variant, "[password removed]")
    return text


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _same_site(row: dict, site: wp.WPSite) -> bool:
    """Was this delivery's post sent to the site the login now points at? (No site recorded: yes.)"""
    sent_to = str(row.get("site_url") or "")
    return not sent_to or _host(sent_to) == site.host


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


# ---------------------------------------------------------------------------
# Which blogs go to a client's site
# ---------------------------------------------------------------------------
@dataclass
class Target:
    blog: dict
    client: Any
    login: dict = field(repr=False)

    @property
    def host(self) -> str:
        return _host(str(self.login.get("site_url") or ""))


class TargetLookupError(RuntimeError):
    """The client registry could not say where a blog goes. Not the same as "no client
    site" (None): the caller must not fall back to the test site (#31)."""


def target_for_request(request_id: str, registry=None) -> Target | None:
    """The client's WordPress site this request's blog goes to, or None (copy-paste / the
    test site, as before): no client registry in use, not a library blog, the client not
    on WordPress, or no login.

    Raises TargetLookupError when the registry is in use but the lookup fails (Supabase
    down, a timeout, a bad answer): then nobody knows whether the blog has a client site.
    """
    if not request_id or not enabled():
        return None
    import client_registry

    if registry is None and not client_registry.configured():
        return None
    try:
        reg = registry or client_registry.ClientRegistry()
        blog = reg.blog_by_request(request_id)
        if not blog:
            return None
        client = reg.get_client(str(blog.get("client_id") or ""))
        if client is None:
            # A library blog always has its client (foreign key): missing means a bad answer.
            raise client_registry.RegistryError(f"client {blog.get('client_id')!r} of the blog not found")
        if client.platform != "wordpress":
            return None
        login = reg.wordpress_login(client.client_id)
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", never "no client site"
        logger.warning("Could not check the WordPress login for %s: %s", request_id, exc)
        raise TargetLookupError(f"client registry lookup failed: {type(exc).__name__}") from exc
    return Target(blog=blog, client=client, login=login) if login else None


# ---------------------------------------------------------------------------
# Sending a blog
# ---------------------------------------------------------------------------
@dataclass
class Result:
    blog_id: str
    state: str                 # sent | failed | cancelled | sending (another sender has it)
    host: str = ""
    status: str = ""           # draft | future (what the post is now)
    link: str = ""
    publish_at: datetime | None = None
    error: str = ""
    note: str = ""

    def summary(self) -> str:
        if self.state == "sent" and self.status == "future" and self.publish_at:
            return f"scheduled on {self.host} for {self.publish_at:%Y-%m-%d %H:%M} UTC"
        if self.state == "sent":
            what = "as a draft" if self.status in ("", "draft") else f"(now {self.status})"
            return f"sent to {self.host} {what}" + (f" ({self.note})" if self.note else "")
        if self.state == "cancelled":
            return f"not sent: {self.error}"
        if self.state == "sending":
            return f"already being sent to {self.host or 'the client site'}"
        return f"sending to {self.host or 'the client site'} failed: {self.error}"


def _download_image(url: str, fetch=None) -> tuple[bytes, str]:
    """(bytes, mime) of an image the pipeline uploaded (public address only, size-capped)."""
    if fetch is not None:
        return fetch(url)
    import safe_http

    # A named User-Agent: some image hosts (Wikimedia, CDNs) refuse the library default.
    resp = safe_http.get(url, timeout=30, stream=True, allow_redirects=False,
                         headers={"User-Agent": "ContentAgent/1.0 (image copy to client site)",
                                  "Accept": "image/jpeg,image/png,image/webp"})
    try:
        if resp.status_code != 200:
            raise wp.WordPressError(f"image {url[:120]} answered HTTP {resp.status_code}")
        mime = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            raise wp.WordPressError(f"image {url[:120]} is {mime or 'of no type'}, not JPEG/PNG/WebP", retryable=False)
        data = bytearray()
        for chunk in resp.iter_content(65536):
            data.extend(chunk)
            if len(data) > MAX_IMAGE_BYTES:
                raise wp.WordPressError(f"image {url[:120]} is larger than 10 MB", retryable=False)
        return bytes(data), mime
    finally:
        resp.close()


def _rehost(url: str, alt: str, blog: dict, fetch=None) -> dict:
    data, mime = _download_image(url, fetch)
    return wp.upload_featured_image(data, mime, alt or str(blog.get("title") or ""), str(blog.get("title") or ""),
                                    str(blog.get("request_id") or "") or None, str(blog.get("slug") or ""))


def prepare(blog: dict, host: str, fetch=None) -> tuple[str, int | None]:
    """The article HTML with its images on the active WordPress site (`host`), and the featured
    image's media ID. Images kept elsewhere (Supabase Storage, the test site) are uploaded there."""
    html = str(blog.get("content_html") or "")
    if not html.strip():
        raise wp.WordPressError("the blog has no article content in Supabase", retryable=False, kind="content")
    moved: dict[str, dict] = {}
    tags = _IMG_RE.findall(html)
    if len(tags) > MAX_IMAGES:
        raise wp.WordPressError(f"the article has {len(tags)} images (at most {MAX_IMAGES})", retryable=False)
    blank = sum(1 for tag in tags if not _SRC_RE.search(tag))
    if blank:
        # An <img> without an address shows as a broken picture on the site: never send one.
        raise wp.WordPressError(
            f"{blank} image(s) in the article have no address and would show broken. Nothing was sent; "
            "the article needs its images restored first", retryable=False, kind="content")
    for tag in tags:
        m = _SRC_RE.search(tag)
        src = unescape(m.group(1))
        if _host(src) == host or src in moved:
            continue
        alt = unescape(_ALT_RE.search(tag).group(1)) if _ALT_RE.search(tag) else ""
        moved[src] = _rehost(src, alt, blog, fetch)

    def on_this_site(m: re.Match) -> str:
        tag, src = m.group(0), _SRC_RE.search(m.group(0))
        media = moved.get(unescape(src.group(1))) if src else None
        if not media or not media.get("source_url"):
            return tag
        # The old media id means another file here.
        tag = re.sub(r'\sclass="wp-image-\d+"', "", tag)
        known = f'class="wp-image-{int(media["media_id"])}" ' if media.get("media_id") else ""
        return tag.replace(src.group(0), f'{known}src="{escape(str(media["source_url"]))}"')

    html = _IMG_RE.sub(on_this_site, html)
    featured = None
    image = str(blog.get("featured_image_url") or "")
    # Already on this site (the review draft was made here): the post keeps its featured image.
    if image and _host(image) != host:
        featured = int(_rehost(image, str(blog.get("featured_image_alt") or ""), blog, fetch)["media_id"])
    return html, featured


def _wanted(blog: dict, now: datetime) -> tuple[str, datetime | None, str]:
    """(status, publish time, note): scheduled -> future at its time; otherwise a draft."""
    when = _when(blog.get("scheduled_for"))
    if blog.get("status") == "scheduled" and when:
        if when - now >= wp.MIN_SCHEDULE_LEAD:
            return "future", when, ""
        return "draft", None, "its scheduled time has passed: sent as a draft, schedule it again"
    return "draft", None, ""


def _sheet(request_id: str, approval: str, url: str = "") -> None:
    """Sheet1's Approval Status (S) / WP URL for this request, so its Blog Status (X) follows. Best effort."""
    if not request_id:
        return
    try:
        from sheets_client import (
            find_row_by_request_id,
            get_worksheet,
            update_row_fields,
        )

        ws = get_worksheet()
        found = find_row_by_request_id(ws, request_id)
        if found:
            fields = {"approval_status": approval}
            if url:
                fields["wp_url"] = url
            update_row_fields(ws, found[0], fields)
    except Exception as exc:  # noqa: BLE001 - Supabase is the record; the sheet catches up on the next run
        logger.warning("Could not update Sheet1 for %s (%s): %s", request_id, approval, exc)


def deliver(blog_id: str, registry=None, *, now: datetime | None = None, fetch=None) -> Result:
    """Send one queued blog to its client's WordPress site (draft, or scheduled when the blog
    is Scheduled). Records the outcome in wordpress_deliveries; never raises for a WordPress
    problem (it is recorded as failed and retried)."""
    import client_registry

    reg = registry or client_registry.ClientRegistry()
    now = now or datetime.now(UTC)
    # Claim the row first (#32): only one sender (the approve path, the bot's loop or
    # --sync-wordpress) gets a pending or failed row, so a blog is never posted twice.
    row = reg.claim_wordpress_delivery(blog_id)
    if row is None:
        return _not_claimed(reg, blog_id)
    attempts = int(row.get("attempts") or 0) + 1
    settled = False

    def settle(fields: dict) -> None:
        nonlocal settled
        reg.update_wordpress_delivery(blog_id, fields)
        settled = True

    try:
        return _send_claimed(reg, blog_id, row, attempts, settle, now, fetch)
    except Exception as exc:
        if not settled:
            # Never leave the claim behind: failed is retried by the next pass.
            try:
                reg.update_wordpress_delivery(blog_id, {"state": "failed", "attempts": attempts,
                                                        "last_error": f"interrupted: {type(exc).__name__}"})
            except Exception:  # noqa: BLE001 - the claim expires after 15 minutes anyway
                logger.warning("Could not release the WordPress delivery claim on %s", blog_id)
        raise


def _not_claimed(reg, blog_id: str) -> Result:
    """What another sender, or an earlier one, did with a row this one could not claim."""
    rows = reg.wordpress_deliveries(("sending", "sent", "cancelled"), blog_id)
    if not rows:
        return Result(blog_id, "cancelled", error="not queued for WordPress")
    row = rows[0]
    host = _host(str(row.get("site_url") or ""))
    if row.get("state") == "sending":
        return Result(blog_id, "sending", host=host)
    if row.get("state") == "sent":
        return Result(blog_id, "sent", host=host, status=str(row.get("wp_status") or ""),
                      link=str(row.get("wp_link") or ""), publish_at=_when(row.get("wp_date")),
                      note="already on the client's site")
    return Result(blog_id, "cancelled", error=str(row.get("last_error") or "cancelled"))


def _send_claimed(reg, blog_id: str, row: dict, attempts: int, settle, now: datetime, fetch) -> Result:
    def cancel(why: str) -> Result:
        settle({"state": "cancelled", "last_error": why})
        return Result(blog_id, "cancelled", error=why)

    blog = reg.get_blog(blog_id)
    if not blog:
        return cancel("the blog no longer exists")
    if blog.get("status") not in ("approved", "scheduled"):
        return cancel(f"the blog is {blog.get('status')}, not approved")
    client = reg.get_client(str(blog.get("client_id") or ""))
    if client is None or client.platform != "wordpress":
        return cancel("the client is no longer on WordPress")
    login = reg.wordpress_login(client.client_id)
    if not login:
        return cancel("no WordPress login saved for the client")
    site = _site(login)
    request_id = str(blog.get("request_id") or "")
    if not wp._REQUEST_ID_RE.match(request_id):
        return cancel("the blog has no request ID to mark its post with")
    status, when, note = _wanted(blog, now)
    # The post sent before, unless it was deleted (then a new one is made) or it is on the
    # client's old site: a post ID means nothing on another host (#29).
    previous = int(row["post_id"]) if (row.get("post_id") and row.get("wp_status") not in ("trash", "deleted")
                                       and _same_site(row, site)) else None
    try:
        import wp_blocks

        # The client's layout holds on a re-send too: no contents box when it is switched off.
        with wp.using_site(site), wp_blocks.toc_for(getattr(client, "show_toc", True)):
            html, featured = prepare(blog, site.host, fetch)
            import wp_categories

            sent = wp.send_post(
                str(blog.get("title") or ""), html, request_id=request_id, status=status, publish_at=when,
                post_id=previous, featured_media=featured, slug=str(blog.get("slug") or ""),
                excerpt=str(blog.get("meta_description") or ""), categories=wp_categories.for_blog(reg, blog),
                seo_title=str(blog.get("seo_title") or ""), focus_keyword=str(blog.get("focus_keyword") or ""),
            )
    except Exception as exc:  # noqa: BLE001 - recorded and retried; the approval stands
        error = _redact(f"{type(exc).__name__}: {exc}" if not isinstance(exc, wp.WordPressError) else str(exc), login)
        logger.warning("Sending %s to %s failed (attempt %d): %s", blog_id, site.host, attempts, error)
        settle({"state": "failed", "attempts": attempts, "last_error": error, "site_url": site.site_url})
        return Result(blog_id, "failed", host=site.host, error=error[:300])
    date = _when(sent.get("date_gmt")) if status == "future" else None
    settle({
        "state": "sent", "attempts": attempts, "last_error": note, "site_url": site.site_url,
        "post_id": sent["post_id"], "wp_status": sent["status"], "wp_date": _iso(date or when),
        "wp_link": sent.get("link") or "", "sent_at": _iso(now), "synced_at": _iso(now)})
    _sheet(request_id, "SCHEDULED" if status == "future" else "SENT_TO_SITE")
    logger.info("Sent %s to %s as %s (post %s)", blog_id, site.host, sent["status"], sent["post_id"])
    return Result(blog_id, "sent", host=site.host, status=sent["status"], link=sent.get("link") or "",
                  publish_at=when if status == "future" else None, note=note)


# ---------------------------------------------------------------------------
# Keeping the blog and the post in step
# ---------------------------------------------------------------------------
def _same_time(a: datetime | None, b: datetime | None) -> bool:
    if a is None or b is None:
        return a is b
    return abs((a - b).total_seconds()) < 60


def _move(reg, blog: dict, status: str, note: str, by: str, **extra) -> bool:
    import blog_status

    return blog_status.move(reg, str(blog["blog_id"]), status, by=by, note=note, **extra)


def _apply_wordpress(reg, blog: dict, row: dict, st: dict | None, by: str) -> str:
    """The post changed in WordPress: the blog's status follows. Returns what happened."""
    status = st["status"] if st else "deleted"
    current = str(blog.get("status") or "")
    link = (st or {}).get("link") or ""
    date = _when((st or {}).get("date_gmt"))
    rid = str(blog.get("request_id") or "")
    if status == "publish":
        if current == "published":
            if link and link != blog.get("published_url"):
                _move(reg, blog, "published", "live URL changed in WordPress", by, live_url=link)
                return "live URL updated"
            return ""
        if current in ("approved", "scheduled"):
            _move(reg, blog, "published", "Published in WordPress", by, live_url=link)
            _sheet(rid, "PUBLISHED", link)
            return "published"
        return f"published in WordPress while the blog is {current}: left as it is"
    if status == "future" and date:
        if current in ("approved", "scheduled"):
            if current == "scheduled" and _same_time(date, _when(blog.get("scheduled_for"))):
                return ""
            _move(reg, blog, "scheduled", "Scheduled in WordPress", by, scheduled_for=_iso(date))
            _sheet(rid, "SCHEDULED")
            return "scheduled"
        return ""
    if status in ("draft", "pending", "private"):
        if current == "scheduled":
            _move(reg, blog, "approved", "Unscheduled in WordPress (back to draft)", by)
            _sheet(rid, "SENT_TO_SITE")
            return "unscheduled"
        return ""
    if status in ("trash", "deleted"):
        if current == "scheduled":
            _move(reg, blog, "approved", "Deleted in WordPress", by)
            current = "approved"
        if current == "approved":
            _move(reg, blog, "in_review", "Deleted in WordPress: approve it again to send it again", by)
            return "deleted in WordPress: back in review"
        if current == "published":
            logger.warning("Published blog %s was %s in WordPress (%s)", blog["blog_id"], status, row.get("wp_link"))
            return f"{status} in WordPress (the blog stays Published)"
    return ""


def _push_panel(blog: dict, row: dict, now: datetime) -> dict | None:
    """The blog changed in the panel: the post follows. Returns the post's new state, or None."""
    current = str(blog.get("status") or "")
    post_id = int(row["post_id"])
    wp_status = str(row.get("wp_status") or "")
    when = _when(blog.get("scheduled_for"))
    if current == "scheduled" and when and when - now >= wp.MIN_SCHEDULE_LEAD:
        if wp_status != "future" or not _same_time(when, _when(row.get("wp_date"))):
            return wp.schedule_post(post_id, "future", when)
    elif wp_status == "future" and current in ("approved", "in_review", "rejected"):
        # Unscheduled, or the approval withdrawn: it must not go live by itself.
        return wp.schedule_post(post_id, "draft")
    return None


def sync(registry=None, *, now: datetime | None = None) -> list[str]:
    """One pass over every sent post: WordPress -> blog, then panel -> WordPress. Lines for the log."""
    import client_registry

    reg = registry or client_registry.ClientRegistry()
    now = now or datetime.now(UTC)
    out: list[str] = []
    logins: dict[str, dict | None] = {}
    for row in reg.wordpress_deliveries(("sent",)):
        blog_id = str(row.get("blog_id") or "")
        if not row.get("post_id") or row.get("wp_status") == "deleted":
            continue
        client_id = str(row.get("client_id") or "")
        if client_id not in logins:
            try:
                logins[client_id] = reg.wordpress_login(client_id)
            except client_registry.RegistryError as exc:
                logger.warning("Could not read the WordPress login of %s: %s", client_id, exc)
                logins[client_id] = None
        login = logins[client_id]
        if not login:
            continue   # login removed: the post stays as it is on the client's site
        blog = reg.get_blog(blog_id, "blog_id,client_id,request_id,status,scheduled_for,published_url")
        if not blog:
            continue
        site = _site(login)
        if not _same_site(row, site):
            continue   # sent to the client's old site: its post ID means nothing on the new one (#29)
        by = f"wordpress:{site.host}"[:200]
        try:
            with wp.using_site(site):
                st = wp.post_state(int(row["post_id"]))
                wp_status = st["status"] if st else "deleted"
                wp_date = _when(st.get("date_gmt")) if st and wp_status in ("future", "publish") else None
                last_date = _when(row.get("wp_date"))
                changed = wp_status != row.get("wp_status") or (
                    wp_status == "future" and not _same_time(wp_date, last_date))
                fields: dict[str, Any] = {"wp_status": wp_status, "wp_date": _iso(wp_date),
                                          "wp_link": (st or {}).get("link") or row.get("wp_link") or "",
                                          "synced_at": _iso(now), "last_error": ""}
                if changed:
                    what = _apply_wordpress(reg, blog, row, st, by)
                    if what:
                        out.append(f"{blog_id}: {what}")
                    if wp_status == "publish" and st is not None:
                        import seo_store

                        seo_store.note_published(st.get("link") or "", int(row["post_id"]), str(blog.get("title") or ""),
                                                 str(blog.get("focus_keyword") or ""), client_id)
                elif st is not None:
                    pushed = _push_panel(blog, row, now)
                    if pushed:
                        fields.update(wp_status=pushed["status"], wp_date=_iso(_when(pushed.get("date_gmt"))))
                        out.append(f"{blog_id}: post {'scheduled' if pushed['status'] == 'future' else 'set back to draft'} on {site.host}")
        except Exception as exc:  # noqa: BLE001 - one site's problem never stops the others
            error = _redact(str(exc), login)
            logger.warning("WordPress sync of %s failed: %s", blog_id, error)
            reg.update_wordpress_delivery(blog_id, {"last_error": f"sync: {error}", "synced_at": _iso(now)})
            out.append(f"{blog_id}: sync failed: {error[:200]}")
            continue
        reg.update_wordpress_delivery(blog_id, fields)
    return out


def _due(row: dict, now: datetime) -> bool:
    """Pending now; failed ones again after 15, 30, 45... minutes, up to MAX_ATTEMPTS."""
    if row.get("state") == "pending":
        return True
    attempts = int(row.get("attempts") or 0)
    if attempts >= MAX_ATTEMPTS:
        return False
    last = _when(row.get("updated_at")) or now
    return now - last >= timedelta(minutes=15 * max(1, attempts))


def run(registry=None, *, now: datetime | None = None, fetch=None) -> list[str]:
    """Send what is queued (and retry failed sends that are due), then sync. Lines for the log."""
    import client_registry

    if not enabled():
        return []
    reg = registry or client_registry.ClientRegistry()
    now = now or datetime.now(UTC)
    out: list[str] = []
    for row in reg.wordpress_deliveries(("pending", "failed")):
        if _due(row, now):
            res = deliver(str(row["blog_id"]), reg, now=now, fetch=fetch)
            out.append(f"{res.blog_id}: {res.summary()}")
    out += sync(reg, now=now)
    return out


def test_connection(client_id: str, registry=None) -> tuple[bool, str]:
    """Check the client's saved login and record the result for the admin panel."""
    import client_registry

    reg = registry or client_registry.ClientRegistry()
    login = reg.wordpress_login(client_id)
    if not login:
        return False, "No WordPress login is saved for this client"
    with wp.using_site(_site(login)):
        ok, message = wp.check_login()
    message = _redact(message, login)
    reg.record_wordpress_test(client_id, ok, message)
    return ok, message
