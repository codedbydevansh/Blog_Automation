"""The blog page's buttons in the admin panel: "Send to WordPress as draft" and "Update Google Sheet".

A blog in the blog library is written without a WordPress draft (WP_AUTO_DRAFT off, the
default). An admin or manager sends it from the blog's page when they want it there:

  * the panel cannot reach WordPress or the sheet, so a click leaves a request in Supabase
    (`blog_actions`, migration 20270101000000_manual_wordpress_drafts) and the pipeline
    (`runner.py --mode scheduler`) answers it within seconds, in its own thread so a batch
    that is writing blogs does not hold it up;
  * the draft goes to the client's own WordPress site when its login passed "Test
    connection", otherwise to the test site (WP_SITE_URL). Always a draft, never published.
    Its images are copied there from Supabase Storage. A second click updates the same post
    (found by the request's marker) with the latest text instead of making another one;
    a post that is already published or scheduled is never touched;
  * the blog's draft link, Sheet1's WP URL / Post ID and a still-pending Audit_Log row are
    updated, so Discord's Approve finds the draft as before;
  * "Update Google Sheet" writes the blog's row in the Blog_Library tab now;
  * "Preview" in the Featured image box draws the featured image again from its clean copy
    (or the team's upload) with the logo on or off, in the chosen corner and size, and the
    headline on or off. The same code as a new image, and no AI call. The result is stored in
    blog-images; "Use this image" in the panel makes it the blog's featured image
    (migration 20270102000000_featured_image_edits).

Settings (.env): BLOG_ACTION_POLL_SECONDS (default 5, 0 = off).
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Any

import wp_publisher as wp
from reliability import approval_id_for, redact

logger = logging.getLogger("blog-actions")

DRAFT_STATUSES = ("draft", "in_review", "approved")   # as blog_text_locked() in the migration
_LIVE = ("publish", "future", "private", "pending")


@dataclass
class Outcome:
    ok: bool
    message: str
    url: str = ""
    host: str = ""
    result: dict | None = None


def poll_seconds() -> int:
    raw = os.environ.get("BLOG_ACTION_POLL_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 5
    except ValueError:
        return 5
    return 0 if value <= 0 else max(2, min(value, 600))


# ---------------------------------------------------------------------------
# Send to WordPress as draft
# ---------------------------------------------------------------------------
def _refusal(reg, blog: dict) -> str:
    status = str(blog.get("status") or "")
    if status not in DRAFT_STATUSES:
        return f"The blog is {status.replace('_', ' ') or 'in no status'}: only a draft, in-review or approved blog is sent."
    if not str(blog.get("content_html") or "").strip():
        return "The blog has no article yet."
    if not wp._REQUEST_ID_RE.match(str(blog.get("request_id") or "")):
        return "The blog has no request ID to mark its WordPress post with."
    if status == "approved" and reg.wordpress_deliveries(("pending", "sending", "sent", "failed"), str(blog["blog_id"])):
        return "It was sent to the client's site when it was approved. Change it in WordPress."
    return ""


def _test_site_url() -> str:
    return os.environ.get("WP_SITE_URL", "").strip().rstrip("/")


def send_draft(reg, blog_id: str, *, fetch=None) -> Outcome:
    import client_wordpress
    import seo
    import wp_blocks

    blog = reg.get_blog(blog_id)
    if not blog:
        return Outcome(False, "The blog no longer exists.")
    why = _refusal(reg, blog)
    if why:
        return Outcome(False, why)
    client = reg.get_client(str(blog.get("client_id") or ""))
    if client is None:
        return Outcome(False, "The blog's client no longer exists.")
    site = client_wordpress.draft_site(reg, client)
    if site is None and not _test_site_url():
        return Outcome(False, "No WordPress site to send it to: the client has no tested login and WP_SITE_URL is not set.")
    request_id = str(blog["request_id"])
    host = site.host if site is not None else seo.site_host()
    base = site.site_url.rstrip("/") if site is not None else _test_site_url()
    login = reg.wordpress_login(client.client_id) if site is not None else None
    try:
        with (wp.using_site(site) if site is not None else nullcontext(),
              wp_blocks.toc_for(getattr(client, "show_toc", True))):
            existing = wp.find_post_by_request_id(request_id, wp._ANY_OWN_STATUS)
            if existing and existing.get("status") in _LIVE:
                return Outcome(False, f"Its post on {host} is already {existing['status']}: change it in WordPress. "
                                      "Nothing was sent.", host=host)
            html, featured = client_wordpress.prepare(blog, host, fetch)
            sent = wp.send_post(
                str(blog.get("title") or ""), html, request_id=request_id, status="draft",
                post_id=int(existing["post_id"]) if existing else None, featured_media=featured,
                slug=str(blog.get("slug") or ""), excerpt=str(blog.get("meta_description") or ""),
            )
            if existing and not str(blog.get("featured_image_url") or "") and existing.get("featured_media"):
                # The image was removed on the blog's page: the draft loses it too.
                wp.set_post_featured_media(int(sent["post_id"]), 0)
    except Exception as exc:  # noqa: BLE001 - shown on the blog's page; the team clicks again
        text = str(exc) if isinstance(exc, wp.WordPressError) else f"{type(exc).__name__}: {exc}"
        text = client_wordpress._redact(text, login) if login else redact(text)
        logger.warning("Draft of %s to %s failed: %s", blog_id, host, text[:300])
        return Outcome(False, f"Sending to {host} failed: {text}"[:500], host=host)
    post_id = int(sent["post_id"])
    link = str(sent.get("link") or f"{base}/?p={post_id}")
    try:
        reg.update_blog(blog_id, {"draft_url": link[:1000], "wp_post_id": post_id})
    except Exception as exc:  # noqa: BLE001 - the draft exists; the page shows the action's link
        logger.warning("Draft of %s sent, but its link could not be saved: %s", blog_id, exc)
    _record_in_sheets(request_id, post_id, link)
    verb = "created" if sent.get("created") else "updated with the latest text"
    logger.info("Draft of %s %s on %s (post %s)", blog_id, verb, host, post_id)
    return Outcome(True, f"Draft {verb} on {host} (post #{post_id}). Nothing was published.",
                   url=f"{base}/wp-admin/post.php?post={post_id}&action=edit", host=host)


def _record_in_sheets(request_id: str, post_id: int, link: str) -> None:
    """Sheet1's WP URL / Post ID and the pending Audit_Log row. Best effort."""
    try:
        from sheets_client import find_row_by_request_id, get_worksheet, set_audit_draft, update_row_fields

        ws = get_worksheet()
        found = find_row_by_request_id(ws, request_id)
        if found:
            update_row_fields(ws, found[0], {"wp_url": link, "wp_post_id": str(post_id)})
        set_audit_draft(approval_id_for(request_id), post_id, link)
    except Exception as exc:  # noqa: BLE001 - Supabase holds the draft link; the sheet is a convenience
        logger.warning("Could not record the draft of %s in the sheet: %s", request_id, exc)


# ---------------------------------------------------------------------------
# Update Google Sheet
# ---------------------------------------------------------------------------
def sync_sheet(reg, blog_id: str) -> Outcome:
    import blog_library

    if not blog_library.enabled():
        return Outcome(False, "The Blog_Library tab is switched off (BLOG_LIBRARY_ENABLED).")
    try:
        result = blog_library.sync(reg)
    except Exception as exc:  # noqa: BLE001
        return Outcome(False, f"Could not write the {blog_library.tab_name()} tab: {redact(str(exc))}"[:500])
    blog = reg.get_blog(blog_id, "blog_id,sheet_dirty,library_row_url") or {}
    if blog.get("sheet_dirty"):
        return Outcome(False, "The blog changed again while the sheet was written. Click again.")
    return Outcome(True, f"{blog_library.tab_name()} tab updated ({result}).", url=str(blog.get("library_row_url") or ""))


# ---------------------------------------------------------------------------
# Featured image preview
# ---------------------------------------------------------------------------
_CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")
_SIZES = ("small", "medium", "large")


def _settings(raw: Any) -> dict | None:
    """The settings the panel sent, as clean_image_settings() in the migration, else None."""
    if not isinstance(raw, dict):
        return None
    logo, headline = raw.get("logo"), raw.get("headline")
    position, size = raw.get("position"), raw.get("size")
    if not isinstance(logo, bool) or not isinstance(headline, bool) or position not in _CORNERS or size not in _SIZES:
        return None
    return {"logo": logo, "position": position, "size": size, "headline": headline}


def make_preview(reg, action: dict, *, look=None) -> Outcome:
    """Draw the featured image again from its clean copy or the team's upload. No AI call.

    look: (logo, style) for tests; the client's own otherwise.
    """
    import client_look
    import image_generator as ig
    import image_style

    blog_id = str(action.get("blog_id") or "")
    payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
    settings = _settings(payload.get("settings"))
    if settings is None:
        return Outcome(False, "The image settings are not valid. Choose them again.")
    blog = reg.get_blog(blog_id)
    if not blog:
        return Outcome(False, "The blog no longer exists.")
    request_id = str(blog.get("request_id") or "")
    if not wp._REQUEST_ID_RE.match(request_id):
        return Outcome(False, "The blog has no request ID to file its image under.")
    upload = str(payload.get("upload") or "")
    try:
        if upload:
            raw = reg.download_blog_image(upload)
            base, base_mime = ig.clean_copy(raw)
            digest = hashlib.sha256(base).hexdigest()[:12]
            base_url = reg.upload_blog_image(f"{request_id}/upload-{digest}.webp", base, base_mime)
        else:
            base_url = str(blog.get("image_base_url") or "")
            path = reg.blog_image_path(base_url)
            if not path:
                return Outcome(False, "This image was made before image editing, so its logo is part of the picture. "
                                      "Upload a replacement to change the logo or headline.")
            base = reg.download_blog_image(path)
        logo, style = look if look is not None else client_look.logo_and_style(reg, reg.get_client(str(blog.get("client_id") or "")))
        note = ""
        if settings["logo"] and logo is None:
            import branding

            note = (" The logo watermark is switched off (LOGO_WATERMARK), so none was added."
                    if not branding.watermark_enabled() else " No logo was found for this client, so none was added.")
            settings["logo"] = False
        headline = image_style.headline_for(str(blog.get("title") or "")) if settings["headline"] else ""
        # The look the image was made with (an image from before looks existed: the original one).
        saved = blog.get("image_settings") if isinstance(blog.get("image_settings"), dict) else {}
        look = image_style.Look.from_dict(saved.get("look")) or image_style.Look()
        settings["look"] = look.as_dict()
        data, mime = ig.render_featured(base, logo if settings["logo"] else None, headline,
                                        replace(style or image_style.ClientStyle(), look=look),
                                        where=settings["position"], size=settings["size"])
        digest = hashlib.sha256(data).hexdigest()[:12]
        ext = {"image/webp": "webp", "image/jpeg": "jpg"}[mime]
        url = reg.upload_blog_image(f"{request_id}/featured-{digest}.{ext}", data, mime)
    except ig.ImageGenerationError as exc:
        return Outcome(False, f"The image could not be read: {exc}"[:500])
    except Exception as exc:  # noqa: BLE001 - shown on the blog's page; the team tries again
        logger.warning("Image preview for %s failed: %s", blog_id, redact(str(exc))[:300])
        return Outcome(False, f"The preview could not be made: {redact(str(exc))}"[:500])
    return Outcome(True, "Preview ready. Check it, then click Use this image." + note, url=url,
                   result={"base_url": base_url, "settings": settings})


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------
HANDLERS = {"wordpress_draft": send_draft, "sheet_sync": sync_sheet}


def handle(reg, action: dict) -> Outcome:
    kind = str(action.get("kind") or "")
    if kind == "image_preview":
        try:
            return make_preview(reg, action)
        except Exception as exc:  # noqa: BLE001 - never leave a click unanswered
            logger.exception("Blog action %s failed", action.get("id"))
            return Outcome(False, f"Unexpected error: {type(exc).__name__}: {redact(str(exc))}"[:500])
    fn = HANDLERS.get(kind)
    if fn is None:
        return Outcome(False, "Unknown action.")
    try:
        return fn(reg, str(action.get("blog_id") or ""))
    except Exception as exc:  # noqa: BLE001 - never leave a click unanswered
        logger.exception("Blog action %s failed", action.get("id"))
        return Outcome(False, f"Unexpected error: {type(exc).__name__}: {redact(str(exc))}"[:500])


class BlogActionWatch:
    """Answers the blog page's buttons: one request at a time, oldest first."""

    def __init__(self, registry_factory: Any = None, worker: str = "") -> None:
        if registry_factory is None:
            from client_registry import ClientRegistry as registry_factory
        self._factory = registry_factory
        self._registry: Any = None
        self._worker = worker
        self._released = False
        self._failing = False

    def poll(self) -> int:
        """Handle every waiting click. Returns how many were handled."""
        done = 0
        try:
            if self._registry is None:
                self._registry = self._factory()
            if not self._released:
                closed = self._registry.release_blog_actions(self._worker)
                self._released = True
                if closed:
                    logger.warning("Closed %d blog page click(s) left open when this pipeline last stopped.", closed)
            while self._registry.has_queued_blog_action():
                action = self._registry.claim_blog_action(self._worker)
                if not action:
                    break
                out = handle(self._registry, action)
                self._registry.finish_blog_action(int(action["id"]), "done" if out.ok else "failed", out.message,
                                                  result_url=out.url, site_host=out.host, result=out.result)
                done += 1
        except Exception as exc:  # noqa: BLE001 - tried again on the next poll
            if not self._failing:
                logger.warning("Blog page buttons check failed (tried again shortly): %s", redact(str(exc))[:200])
            self._failing = True
            return done
        self._failing = False
        return done


def start_thread(worker: str, seconds: int | None = None) -> threading.Thread | None:
    """Poll in a background thread (--mode scheduler), so a running batch does not hold clicks up."""
    every = poll_seconds() if seconds is None else seconds
    if not every:
        return None
    watch = BlogActionWatch(worker=worker)

    def loop() -> None:
        while True:
            watch.poll()
            time.sleep(every)

    thread = threading.Thread(target=loop, name="blog-actions", daemon=True)
    thread.start()
    logger.info("Blog page buttons (WordPress draft, Google Sheet, image preview) are answered within %d seconds.", every)
    return thread
