"""Run one sheet request through the processing lifecycle, safely retryable.

    NEW -> READY -> PROCESSING -> CONTENT_GENERATED -> WP_DRAFT_CREATED -> COMPLETED
                                         |
                    RETRY_REQUIRED (transient, auto-retried) / FAILED (needs a person)

Every execution gets a unique execution ID and one ExecutionRecord (timing,
models, tokens, cost, outcome, error). Each stage saves a checkpoint in the
RequestStore before the next begins, so retrying a request never repeats a
stage that already succeeded:

* content is generated once per request (unless the inputs change before a
  draft exists);
* the featured image is generated once (file kept under the store's assets/)
  and uploaded to the Media Library once (checkpoint, plus a lookup by the
  request ID and image hash in the filename when an upload response was lost);
* the WordPress draft is created once (checkpoint, plus a marker in the post
  that is searched for when a create response was lost);
* the Audit_Log record uses an approval ID derived from the request ID and
  is only appended when absent;
* the approval card is only posted when the channel does not already hold it;
* social posts (only with GENERATE_SOCIAL_POSTS on) are written to fixed
  cells of the request's own row;
* the final article HTML is kept in the request's state, for the blog
  library (Supabase `blogs`, TK-1524).

process() never raises: one failing request cannot stop the batch.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Protocol
from collections.abc import Callable

import llm_spend
from content_evaluator import QualityReport
from content_generator import ContentPackage
from execution_log import ExecutionLogger, ExecutionRecord, utc_now
from notifier import Alert, Notifier
from reliability import (
    DuplicateRequestError,
    ErrorInfo,
    RequestValidationError,
    Status,
    Trigger,
    approval_id_for,
    classify_error,
    new_execution_id,
    new_request_id,
    one_line,
    redact,
    retry_call,
)
from request_store import RequestStore
from validation import DuplicateIndex, RequestInput, ValidationSettings, validate_request
import visuals as vis

logger = logging.getLogger("pipeline")

_REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9]{6,40}$")


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(lo, min(hi, int(raw))) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class PipelineConfig:
    max_attempts: int = 3          # executions per request before FAILED
    generation_attempts: int = 2   # in-run tries of the generation + quality stage
    step_attempts: int = 3         # in-run tries of the audit / Discord stages
    validation: ValidationSettings = field(default_factory=ValidationSettings)

    @classmethod
    def from_env(cls) -> PipelineConfig:
        return cls(
            max_attempts=_env_int("MAX_EXECUTION_ATTEMPTS", 3, 1, 10),
            generation_attempts=_env_int("GENERATION_STEP_ATTEMPTS", 2, 1, 5),
            step_attempts=_env_int("STEP_RETRY_ATTEMPTS", 3, 1, 8),
            validation=ValidationSettings.from_env(),
        )


class SheetGateway(Protocol):
    def update(self, row: int, fields: dict[str, str]) -> None: ...
    def row_url(self, row: int) -> str: ...


class GspreadSheet:
    """SheetGateway over the real main worksheet."""

    def __init__(self, worksheet):
        self.ws = worksheet

    def rows(self) -> list[list[str]]:
        from sheets_client import read_rows

        return read_rows(self.ws)

    def ensure_headers(self, rows: list[list[str]]) -> None:
        from sheets_client import ensure_main_headers

        ensure_main_headers(self.ws, rows)

    def update(self, row: int, fields: dict[str, str]) -> None:
        from sheets_client import update_row_fields

        update_row_fields(self.ws, row, fields)

    def row_url(self, row: int) -> str:
        return f"{self.ws.url}&range=A{row}"


@dataclass
class Generated:
    package: ContentPackage
    report: QualityReport


@dataclass
class Services:
    """Everything the pipeline talks to. The runner wires the real ones;
    the reliability tests wire in-memory fakes."""

    generate: Callable[..., Generated]                     # req[, research=pack] -> Generated
    create_draft: Callable[..., dict]  # title, html, request_id, featured_media, *, slug, excerpt -> {post_id, preview_url, featured_media, reused}
    get_audit: Callable[[str], Any]                        # approval_id -> record | None
    create_audit: Callable[..., None]
    send_card: Callable[..., str]                          # -> "sent" | "already_sent"
    link_domains: Callable[[str], list[str]]
    usage_reset: Callable[[], Any]
    usage_snapshot: Callable[[], dict]
    # Featured image. None disables the image stages (FEATURED_IMAGE_ENABLED=false).
    generate_image: Callable[..., Any] | None = None          # title, summary, scene=, keyword= -> GeneratedImage
    upload_image: Callable[..., dict] | None = None           # data, mime, alt_text, title, request_id -> {media_id, source_url}
    set_featured_media: Callable[[int, int], None] | None = None  # post_id, media_id
    # In-article graphics (src/visuals.py). None disables them: placeholders are removed, tables stay.
    render_visual: Callable[[dict], tuple] | None = None      # spec -> (bytes, mime, width, height)
    upload_visual: Callable[..., dict] | None = None          # same signature as upload_image
    svg_visual: Callable[[dict], tuple | None] | None = None  # the same graphic as SVG, None = the site cannot take it
    # The WordPress site the WordPress calls go to now: '' for the test site (WP_SITE_URL),
    # else the client's own host (client_wordpress.draft_site). Media IDs and post IDs
    # only mean something on the site they were made on.
    site_key: Callable[[], str] = lambda: ""
    # Make the WordPress draft as part of the run (True), or leave it to the "Send to
    # WordPress as draft" button on the blog's page in the admin panel (False: the runner,
    # for a blog filed in the blog library, unless WP_AUTO_DRAFT=true). Without a draft the
    # images go to store_image instead of the WordPress Media Library.
    auto_draft: Callable[[], bool] = lambda: True
    store_image: Callable[[str, bytes, str], str] | None = None   # path, data, mime -> public URL
    # The client's Discord switch (admin panel): off = no Audit_Log approval row and no card.
    discord_on: Callable[[], bool] = lambda: True
    # Where the card links when there is no draft yet: the blog's page in the admin panel ('' = none).
    panel_link: Callable[[str], str] = lambda request_id: ""   # request_id -> URL
    # Research pack before writing (src/research.py): req -> pack dict, or None when research is
    # off. Raises research.ResearchError (kind "research") when too few usable sources exist.
    research: Callable[[RequestInput], dict | None] | None = None
    # Extra approval-card fields (SEO notes): req, state, pkg, post_id -> [{"name", "value"}]. Never raises.
    card_notes: Callable[..., list[dict]] | None = None


def _calls_breakdown(usage: dict) -> str:
    """" (11 text, 1 image, 3 abandoned)": what the call total is made of, so it adds up
    against the per-call lines ('' when every call was a text call that was used)."""
    image = int(usage.get("image_calls") or 0)
    abandoned = int(usage.get("abandoned_calls") or 0)
    if not image and not abandoned:
        return ""
    text = max(0, int(usage.get("calls") or 0) - image - abandoned)
    parts = [f"{text} text"] + ([f"{image} image"] if image else []) + ([f"{abandoned} abandoned"] if abandoned else [])
    return f" ({', '.join(parts)})"


def _now_iso() -> str:
    return utc_now().isoformat(timespec="seconds")


def _cost_label(usage: dict) -> str:
    hosted = int(usage.get("hosted_calls") or 0)
    if hosted:
        return f"${float(usage.get('cost_usd') or 0):.4f} (OpenRouter, {hosted} call{'' if hosted == 1 else 's'})"
    return os.environ.get("ESTIMATED_AI_COST", "$0.00 (Local Ollama)")


_COST_LABEL_RE = re.compile(r"^\$([0-9.]+) \(OpenRouter, (\d+) calls?\)")


def _text_usage(content: dict[str, Any]) -> tuple[float, int]:
    """(OpenRouter cost, OpenRouter calls) spent writing the content."""
    usage = content.get("usage")
    if isinstance(usage, dict):
        return float(usage.get("cost_usd") or 0.0), int(usage.get("hosted_calls") or 0)
    # Checkpoints saved before the usage was stored: read the label back.
    m = _COST_LABEL_RE.match(str((content.get("package") or {}).get("estimated_ai_cost") or ""))
    return (float(m.group(1)), int(m.group(2))) if m else (0.0, 0)


def _combined_cost_label(state: dict[str, Any], text_label: str) -> str:
    """One total for the article: text calls plus the featured image."""
    image = state.get("image")
    if not image:
        return text_label
    text_cost, text_calls = _text_usage(state.get("content") or {})
    total = text_cost + float(image.get("cost_usd") or 0.0)
    calls = text_calls + 1
    label = f"${total:.4f} (OpenRouter, {calls} call{'' if calls == 1 else 's'})"
    return label if text_calls else f"{label[:-1]} + local Ollama)"


def _checked_alt(alt: str, pkg: ContentPackage) -> str:
    """The alt text written after the fact check may describe the picture, not state facts the article does
    not (audit A9): with a number, Act, court or case of its own, a plain description is used instead."""
    import fact_check

    article = " ".join([pkg.blog_title, pkg.meta_description, pkg.image_alt, fact_check.article_text(pkg.blog_html)])
    new = set(fact_check.fact_tokens(alt)) - set(fact_check.fact_tokens(article))
    if new:
        logger.info("Alt text of the featured image states what the article does not (%s); a plain one is used", ", ".join(sorted(new)))
        return f"Illustration for the article: {pkg.blog_title}"[:125]
    return alt


class RequestProcessor:
    def __init__(
        self,
        services: Services,
        sheet: SheetGateway,
        store: RequestStore,
        exec_log: ExecutionLogger,
        notifier: Notifier,
        config: PipelineConfig,
    ):
        self.s = services
        self.sheet = sheet
        self.store = store
        self.exec_log = exec_log
        self.notifier = notifier
        self.cfg = config

    # ------------------------------------------------------------------
    def process(self, req: RequestInput, trigger: Trigger, index: DuplicateIndex, note: str = "") -> ExecutionRecord:
        """note: added to the row's Error / Note cell when the request completes."""
        started = time.monotonic()
        request_id = req.request_id or new_request_id()
        rec = ExecutionRecord(
            execution_id=new_execution_id(),
            request_id=request_id,
            sheet_row=req.row,
            trigger=trigger.value,
            started_at=_now_iso(),
        )
        state: dict[str, Any] | None = None
        stage = "validation"
        stage_t0 = time.monotonic()

        def enter(name: str) -> None:
            nonlocal stage, stage_t0
            rec.stages.append({"stage": stage, "seconds": round(time.monotonic() - stage_t0, 3), "result": "ok"})
            stage, stage_t0 = name, time.monotonic()
            rec.stage_reached = name
            llm_spend.set_context(stage=name)
            logger.info("[%s] row %d -> %s", rec.execution_id, req.row, name)

        rec.stage_reached = stage
        llm_spend.set_context(request_id=request_id, stage=stage)
        llm_spend.start_article()
        try:
            self.s.usage_reset()
        except Exception:
            logger.exception("Could not reset LLM usage counters")
        logger.info("[%s] row %d %s (%s): %s", rec.execution_id, req.row, request_id, trigger.value, req.title[:80])

        try:
            if not _REQUEST_ID_RE.match(request_id):
                raise RequestValidationError(
                    f"Request ID cell (column O) holds {request_id[:40]!r}, which the agent did not write. "
                    "Clear it to submit the row as a new request."
                )
            # Checked before loading state: the copy must never touch the
            # original request's checkpoints.
            clash = index.find_request_id_clash(req)
            if clash:
                raise DuplicateRequestError(
                    f"Row {req.row} has the same Request ID as row {clash.row} (was the row copied?). "
                    "Clear the Request ID cell (column O) to submit it as a new request."
                )
            state = self.store.load(request_id) or self.store.new_state(request_id)
            if trigger == Trigger.MANUAL_RETRY:
                state["attempts"] = 0
                state["manual_retries"] = int(state.get("manual_retries") or 0) + 1
            else:
                # The sheet's count survives even if local state was lost.
                state["attempts"] = max(int(state.get("attempts") or 0), req.attempts)
            state["attempts"] += 1
            rec.attempt = state["attempts"]
            state["sheet_row"] = req.row
            state["executions"] = (state.get("executions") or []) + [rec.execution_id]

            # -- validation ---------------------------------------------------
            errors = validate_request(req, self.cfg.validation)
            if errors:
                raise RequestValidationError(" ".join(errors), details=errors)

            fingerprint = req.fingerprint
            if not state.get("wp"):
                dup = index.find_duplicate(req, request_id)
                if dup:
                    raise DuplicateRequestError(
                        f"Duplicate of row {dup.row}"
                        + (f" ({dup.request_id})" if dup.request_id else "")
                        + ": same title, audience, tone, keywords and website."
                    )
                earlier = self.store.find_drafted_duplicate(fingerprint, request_id)
                if earlier:
                    raise DuplicateRequestError(
                        f"Duplicate of request {earlier['request_id']} (row {earlier.get('sheet_row')}), "
                        f"which already has WordPress draft #{earlier['wp'].get('post_id')}."
                    )
                if state.get("content") and state.get("fingerprint") and state["fingerprint"] != fingerprint:
                    logger.info("[%s] inputs changed since content was generated; regenerating", rec.execution_id)
                    state["content"] = None
                    state["research"] = None
                    state["image"] = None
                    state["media"] = None
            elif state.get("fingerprint") and state["fingerprint"] != fingerprint:
                logger.warning(
                    "[%s] inputs changed after the WordPress draft was created; keeping the existing draft",
                    rec.execution_id,
                )
            # The draft site changed since this request uploaded anything (a client's tested
            # WordPress login was added, removed or changed): before it reached review, redo
            # the uploads and the draft on the new site. After that it stays where it is.
            # Drafting now: by default only when the run makes the draft, or one exists already.
            drafting = bool(self.s.auto_draft()) or bool(state.get("wp"))
            site = self.s.site_key() or ""
            if drafting and state.get("wp_site", "") != site:
                if state.get("audit"):
                    logger.info("[%s] draft stays on %s (already sent for review)",
                                rec.execution_id, state.get("wp_site") or "the test site")
                else:
                    if state.get("wp") or state.get("media") or state.get("visuals"):
                        logger.info("[%s] drafting on %s now: images and the draft are made there again",
                                    rec.execution_id, site or "the test site")
                    state["wp"] = None
                    state["media"] = None
                    state["visuals"] = {}
                    state["wp_site"] = site

            state["fingerprint"] = fingerprint
            state["inputs"] = {
                "title": req.title,
                "audience": req.audience,
                "tone": req.tone,
                "keywords": list(req.keywords),
                "website": req.website,
                "source_url": req.source_url,
                "experience": req.experience,
            }

            enter("ready")
            # The Request ID reaches the sheet before any work happens, so the
            # same row is always recognised as the same request afterwards.
            self._sheet(req.row, {
                "status": Status.READY.value,
                "request_id": request_id,
                "execution_id": rec.execution_id,
                "attempts": str(state["attempts"]),
                "updated_at": _now_iso(),
                "error": "",
            })
            state["status"] = Status.READY.value
            self.store.save(state)
            index.update(req.row, fingerprint, request_id, Status.READY.value)

            # -- research -------------------------------------------------------
            # Current, dated sources before writing; kept as a checkpoint so a retry of the
            # writing never searches again. Not enough sources: the post is not written.
            pack: dict | None = None
            if not state.get("content") and self.s.research is not None:
                if state.get("research"):
                    rec.reused_checkpoints.append("research")
                    pack = state["research"]
                else:
                    enter("research")
                    self._sheet(req.row, {"status": Status.PROCESSING.value, "updated_at": _now_iso()})
                    pack = self.s.research(req)
                    if pack:
                        state["research"] = pack
                        self.store.save(state)

            # -- content --------------------------------------------------------
            enter("content_generation")
            if state.get("content"):
                rec.reused_checkpoints.append("content")
                gen = Generated(
                    package=ContentPackage.model_validate(state["content"]["package"]),
                    report=QualityReport.model_validate(state["content"]["report"]),
                )
            else:
                self._sheet(req.row, {"status": Status.PROCESSING.value, "updated_at": _now_iso()})
                gen = retry_call(
                    lambda: self.s.generate(req, research=pack) if pack else self.s.generate(req),
                    attempts=self.cfg.generation_attempts,
                    base_delay=5.0,
                    label=f"content generation for {request_id}",
                )
                usage = self.s.usage_snapshot()
                gen.package = gen.package.model_copy(update={"estimated_ai_cost": _cost_label(usage)})
                state["content"] = {
                    "generated_at": _now_iso(),
                    "package": gen.package.model_dump(mode="json"),
                    "report": gen.report.model_dump(mode="json"),
                    "usage": {
                        "cost_usd": round(float(usage.get("cost_usd") or 0.0), 6),
                        "hosted_calls": int(usage.get("hosted_calls") or 0),
                    },
                }
                state["status"] = Status.CONTENT_GENERATED.value
                self.store.save(state)
            pkg, report = gen.package, gen.report
            # Fixed cells of this row: rewriting them on a retry never duplicates posts.
            content_fields = {
                "status": Status.CONTENT_GENERATED.value,
                "blog_title": pkg.blog_title,
                "quality": report.summary_line(),
                "updated_at": _now_iso(),
            }
            if pkg.linkedin_post or pkg.x_post or pkg.instagram_caption:
                # Captions exist only when GENERATE_SOCIAL_POSTS is on (TK-1524).
                content_fields.update({"linkedin": pkg.linkedin_post, "x": pkg.x_post, "instagram": pkg.instagram_caption})
            self._sheet(req.row, content_fields)

            # -- featured image --------------------------------------------------
            image_path, media_id = self._featured_image(req, rec, state, pkg, enter, drafting)
            ai_cost = _combined_cost_label(state, pkg.estimated_ai_cost)

            # -- in-article graphics ------------------------------------------------
            article_html = self._visuals(rec, state, pkg, enter, drafting)
            if state.get("article_html") != article_html:
                state["article_html"] = article_html   # what the blog library copies (TK-1524)
                self.store.save(state)

            # -- WordPress draft ------------------------------------------------
            # Without auto drafts the team sends the draft from the blog's page (admin panel).
            wp: dict[str, Any] | None = None
            if drafting:
                wp = self._draft(req, rec, state, pkg, article_html, media_id, request_id, enter)
            else:
                rec.reused_checkpoints.append("wordpress_draft(left to the admin panel button)")

            # Only the first completion sets the approval status: a request run
            # again after COMPLETED must not overwrite PUBLISHED / REJECTED.
            first_completion = not (state.get("completed_once") or state.get("card_sent"))

            # -- Audit_Log ------------------------------------------------------
            discord = bool(self.s.discord_on())
            approval_id = approval_id_for(request_id)
            rec.approval_id = approval_id
            post_id = int(wp["post_id"]) if wp else 0
            preview_url = wp["preview_url"] if wp else (self.s.panel_link(request_id) or "")
            if not discord:
                # The client's Discord notifications are off: approval is in the admin panel.
                rec.notifications.append("approval_card(Discord off for this client)")
            if discord:
                self._audit_and_card(req, rec, state, pkg, report, approval_id, post_id, preview_url,
                                     ai_cost, image_path, enter)

            # -- complete -------------------------------------------------------
            enter("complete")
            done_note = " ".join(filter(None, [
                "" if report.passed else ("Quality: " + " ".join(report.failure_reasons))[:300], note]))
            done_fields = {
                "status": Status.COMPLETED.value,
                "error": done_note[:500],
                "updated_at": _now_iso(),
            }
            if first_completion:
                done_fields["approval_status"] = "PENDING_APPROVAL" if report.passed else "NEEDS_REVIEW"
            self._sheet(req.row, done_fields)
            state["completed_once"] = True
            state["status"] = Status.COMPLETED.value
            state["last_error"] = None
            self.store.save(state)
            index.update(req.row, fingerprint, request_id, Status.COMPLETED.value)
            rec.status = Status.COMPLETED.value
            rec.stages.append({"stage": stage, "seconds": round(time.monotonic() - stage_t0, 3), "result": "ok"})
        except Exception as exc:  # noqa: BLE001 - every failure is recorded, none escapes
            rec.stages.append({"stage": stage, "seconds": round(time.monotonic() - stage_t0, 3), "result": "error"})
            self._handle_failure(req, rec, state, stage, exc, index, started)
        finally:
            if not rec.status:
                # Only reached when the process is being torn down mid-stage
                # (KeyboardInterrupt / SystemExit): the next run resumes it.
                rec.status = "INTERRUPTED"
            self._finish_record(rec, started)
            llm_spend.set_context(request_id="", stage="")
        return rec

    # ------------------------------------------------------------------
    def _draft(self, req, rec, state, pkg, article_html, media_id, request_id, enter) -> dict[str, Any]:
        """Create the WordPress draft once (checkpoint), attach the featured image, record it in the row."""
        enter("wordpress_draft")
        if state.get("wp"):
            rec.reused_checkpoints.append("wordpress_draft")
        else:
            draft = self.s.create_draft(
                pkg.blog_title, article_html, request_id, media_id,
                slug=pkg.slug, excerpt=pkg.meta_description,
                table_style=pkg.design.get("table_style", ""),
                seo_title=pkg.seo_title, focus_keyword=pkg.focus_keyword,
            )
            if draft.get("reused"):
                rec.reused_checkpoints.append("wordpress_draft(found by marker)")
            state["wp"] = {
                "post_id": int(draft["post_id"]),
                "preview_url": draft["preview_url"],
                "featured_media": int(draft.get("featured_media") or 0) or None,
            }
            state["status"] = Status.WP_DRAFT_CREATED.value
            self.store.save(state)
        wp = state["wp"]
        rec.wp_post_id = wp["post_id"]
        if media_id and wp.get("featured_media") != media_id and self.s.set_featured_media is not None:
            # A draft found by its marker, or created before featured
            # images existed, does not carry the image yet.
            self.s.set_featured_media(wp["post_id"], media_id)
            wp["featured_media"] = media_id
            self.store.save(state)
        self._sheet(req.row, {
            "status": Status.WP_DRAFT_CREATED.value,
            "wp_url": wp["preview_url"],
            "wp_post_id": str(wp["post_id"]),
            "updated_at": _now_iso(),
        })
        return wp

    def _audit_and_card(self, req, rec, state, pkg, report, approval_id, post_id, preview_url,
                        ai_cost, image_path, enter) -> None:
        """The Audit_Log approval row (appended once) and the Discord approval card (posted once).
        post_id 0: no WordPress draft yet; the card links to the blog's page in the admin panel."""
        request_id = state["request_id"]
        enter("audit_log")
        if state.get("audit"):
            rec.reused_checkpoints.append("audit_log")
        else:
            if retry_call(lambda: self.s.get_audit(approval_id), attempts=self.cfg.step_attempts, label="audit lookup"):
                rec.reused_checkpoints.append("audit_log(found)")
            else:
                retry_call(
                    lambda: self.s.create_audit(
                        approval_id=approval_id,
                        sheet_row=req.row,
                        wp_post_id=post_id,
                        blog_title=pkg.blog_title,
                        source_url=req.source_url,
                        preview_url=preview_url,
                        seo_title=pkg.seo_title,
                        meta_description=pkg.meta_description,
                        ai_cost=ai_cost,
                        quality_score=report.overall_score,
                        quality_status=report.status,
                        revision_count=report.revision_count,
                        quality_report=report.compact_json(),
                        request_id=request_id,
                        execution_id=rec.execution_id,
                    ),
                    attempts=self.cfg.step_attempts,
                    label="audit append",
                )
            state["audit"] = {"approval_id": approval_id}
            self.store.save(state)

        # -- Discord approval card ("draft created" notification) -----------
        enter("discord_approval_card")
        if state.get("card_sent"):
            rec.reused_checkpoints.append("approval_card")
        else:
            notes = self.s.card_notes(req, state, pkg, post_id) if self.s.card_notes else []
            extra = {"notes": notes} if notes else {}
            result = retry_call(
                lambda: self.s.send_card(
                    approval_id=approval_id,
                    wp_post_id=post_id,
                    blog_title=pkg.blog_title,
                    source_url=req.source_url,
                    preview_url=preview_url,
                    seo_title=pkg.seo_title,
                    meta_description=pkg.meta_description,
                    ai_cost=ai_cost,
                    link_domains=self.s.link_domains(pkg.blog_html),
                    quality_report=report,
                    content_sheet_url=self.sheet.row_url(req.row),
                    request_id=request_id,
                    featured_image=self._card_image(state, image_path),
                    **extra,
                ),
                attempts=self.cfg.step_attempts,
                label="Discord approval card",
            )
            rec.notifications.append("approval_card" if result != "already_sent" else "approval_card(already posted)")
            state["card_sent"] = True
            self.store.save(state)

    # ------------------------------------------------------------------
    def _stored_image(self, request_id: str, data: bytes, mime: str, name: str) -> str:
        """Keep an image of a blog that has no WordPress draft yet (Supabase Storage): its public URL."""
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime, "")
        if not ext or self.s.store_image is None:
            raise RuntimeError(f"cannot keep a {mime or 'typeless'} image without WordPress")
        digest = hashlib.sha256(data).hexdigest()[:12]
        stem = re.sub(r"[^a-z0-9]+", "-", (name or "image").lower()).strip("-")[:60] or "image"
        return self.s.store_image(f"{request_id}/{stem}-{digest}.{ext}", data, mime)

    def _featured_image(self, req, rec, state, pkg, enter, drafting: bool = True) -> tuple[str | None, int | None]:
        """Generate (once) and upload (once) the featured image.

        Returns (local image path or None, Media Library id or None). Skipped
        entirely when no image generator is configured. Without a draft (drafting False)
        the image is kept in Supabase Storage instead: no Media Library id.
        """
        if self.s.generate_image is None or self.s.upload_image is None:
            return None, None
        request_id = state["request_id"]

        enter("featured_image")
        img = state.get("image")
        path = self.store.asset_path(request_id, img["file"]) if img else None
        if img and path is not None and (path.exists() or state.get("media")):
            rec.reused_checkpoints.append("featured_image")
        else:
            generated = retry_call(
                # The image is drawn from the scene its alt text describes, so alt text and image match.
                lambda: self.s.generate_image(  # type: ignore[misc]
                    pkg.blog_title, pkg.meta_description, scene=pkg.image_alt, keyword=pkg.focus_keyword
                ),
                attempts=self.cfg.generation_attempts,
                base_delay=5.0,
                label=f"featured image for {request_id}",
            )
            name = f"featured.{generated.extension}"
            path = self.store.save_asset(request_id, name, generated.data)
            state["image"] = {
                "file": name,
                "mime": generated.mime,
                # Art direction (image_concept) drew a new scene: its alt text describes that picture.
                "alt_text": _checked_alt(generated.alt_text, pkg) if getattr(generated, "art_directed", False)
                else (pkg.image_alt or generated.alt_text),
                "model": generated.model,
                "cost_usd": round(float(generated.cost_usd or 0.0), 6),
                "prompt": generated.prompt,
                "note": getattr(generated, "note", ""),
                "generated_at": _now_iso(),
            }
            base = getattr(generated, "base_data", b"")
            if base and getattr(generated, "base_mime", "") == "image/webp":
                # The picture before its headline and logo: the admin panel edits those from it.
                self.store.save_asset(request_id, "featured-base.webp", base)
                state["image"]["base_file"] = "featured-base.webp"
                state["image"]["settings"] = dict(getattr(generated, "settings", None) or {})
            state["media"] = None  # a new image needs a new upload
            self.store.save(state)
            img = state["image"]

        self._keep_clean_copy(request_id, state, img, pkg)
        media_ok = bool(state.get("media")) and (not drafting or bool(state["media"].get("media_id")))
        if not drafting:
            enter("image_storage")
            if media_ok:
                rec.reused_checkpoints.append("image_storage")
            else:
                url = self._stored_image(request_id, path.read_bytes(), img["mime"],  # type: ignore[union-attr]
                                         f"{pkg.slug or pkg.blog_title}-featured")
                state["media"] = {"media_id": None, "source_url": url, "stored": True}
                self.store.save(state)
            return (str(path) if path is not None and path.exists() else None), None

        enter("wordpress_media")
        if media_ok:
            rec.reused_checkpoints.append("wordpress_media")
        else:
            media = self.s.upload_image(
                path.read_bytes(), img["mime"], img["alt_text"], pkg.blog_title, request_id,  # type: ignore[union-attr]
                slug=pkg.slug or pkg.blog_title, caption=pkg.image_caption or pkg.meta_description,
            )
            if media.get("reused"):
                rec.reused_checkpoints.append("wordpress_media(found by request id)")
            state["media"] = {"media_id": int(media["media_id"]), "source_url": media.get("source_url", "")}
            self.store.save(state)
        return (str(path) if path is not None and path.exists() else None), int(state["media"]["media_id"])

    def _keep_clean_copy(self, request_id: str, state: dict, img: dict, pkg) -> None:
        """Store the image's clean copy (no headline, no logo) once, so the admin panel can
        move or remove the logo later without a new generation. Best effort: without it the
        image is still used, only its logo cannot be changed."""
        if img.get("base_url") or not img.get("base_file") or self.s.store_image is None:
            return
        path = self.store.asset_path(request_id, img["base_file"])
        if path is None or not path.exists():
            return
        try:
            img["base_url"] = self._stored_image(request_id, path.read_bytes(), "image/webp",
                                                 f"{pkg.slug or pkg.blog_title}-clean")
            self.store.save(state)
        except Exception as exc:  # noqa: BLE001 - never holds back the article
            logger.warning("[%s] clean copy of the featured image not stored: %s", request_id, one_line(exc))

    def _visuals(self, rec, state, pkg, enter, drafting: bool = True) -> str:
        """Render and upload each graphic once (checkpointed per graphic), then place them.

        Returns the article HTML with <figure> elements in place of the
        [[visual:id]] placeholders. A graphic that still fails after retries
        is skipped, never fatal: its placeholder is removed and the article
        ships without it (recorded as a 'skipped' stage).
        """
        specs = vis.usable_specs(pkg.visuals)
        if not specs or self.s.render_visual is None or self.s.upload_visual is None:
            return vis.strip_placeholders(pkg.blog_html)
        enter("visuals")
        request_id = state["request_id"]
        done: dict[str, Any] = state.setdefault("visuals", {})
        figures: dict[str, str] = {}
        for spec in specs:
            spec = vis.styled(spec, pkg.design)
            t0 = time.monotonic()
            # Keyed by content, so a regenerated article never reuses a stale graphic with the same id.
            key = f"{spec.id}-{hashlib.sha256(spec.model_dump_json().encode()).hexdigest()[:10]}"
            # A graphic kept in Storage (no draft then) is uploaded to WordPress once drafting.
            if key in done and (not drafting or done[key].get("media_id")):
                rec.reused_checkpoints.append(f"visual:{spec.id}")
            elif not drafting:
                try:
                    data, mime, width, height = self.s.render_visual(spec.model_dump())
                    url = retry_call(
                        lambda data=data, mime=mime, spec=spec: self._stored_image(
                            request_id, data, mime, vis.file_slug(spec, pkg.focus_keyword)),
                        attempts=self.cfg.step_attempts,
                        label=f"store graphic {spec.id}",
                    )
                except Exception as exc:  # noqa: BLE001 - one graphic never sinks the article
                    logger.warning("[%s] graphic %r skipped: %s", rec.execution_id, spec.id, one_line(exc))
                    rec.stages.append({"stage": f"visual:{spec.id}", "seconds": round(time.monotonic() - t0, 3), "result": "skipped"})
                    continue
                done[key] = {"media_id": None, "url": url, "width": width, "height": height, "stored": True}
                self.store.save(state)
            else:
                try:
                    media, width, height = self._upload_graphic(spec, request_id, pkg)
                except Exception as exc:  # noqa: BLE001 - one graphic never sinks the article
                    logger.warning("[%s] graphic %r skipped: %s", rec.execution_id, spec.id, one_line(exc))
                    rec.stages.append({"stage": f"visual:{spec.id}", "seconds": round(time.monotonic() - t0, 3), "result": "skipped"})
                    continue
                done[key] = {
                    "media_id": int(media["media_id"]),
                    "url": media.get("source_url", ""),
                    "width": width,
                    "height": height,
                }
                self.store.save(state)
            v = done[key]
            if v.get("url"):
                figures[spec.id] = vis.figure_html(v["url"], vis.alt_text(spec), spec.caption, v["width"], v["height"], v.get("media_id"))
        return vis.insert_figures(pkg.blog_html, figures)

    def _upload_graphic(self, spec, request_id: str, pkg) -> tuple[dict, int, int]:
        """(media, width, height): the SVG when it is switched on and the site takes it, else the WebP."""
        def send(rendered: tuple) -> tuple[dict, int, int]:
            data, mime, width, height = rendered
            media = retry_call(
                lambda: self.s.upload_visual(  # type: ignore[misc]
                    data, mime, vis.alt_text(spec), spec.title, request_id,
                    slug=vis.file_slug(spec, pkg.focus_keyword), caption=spec.caption,
                ),
                attempts=self.cfg.step_attempts,
                label=f"upload graphic {spec.id}",
            )
            return media, width, height

        make_svg = getattr(self.s, "svg_visual", None)
        if make_svg is not None:
            try:
                rendered = make_svg(spec.model_dump())
                if rendered:
                    return send(rendered)
            except Exception as exc:  # noqa: BLE001 - the WebP works everywhere
                logger.warning("SVG of graphic %r not uploaded, sending the WebP: %s", spec.id, one_line(exc))
        return send(self.s.render_visual(spec.model_dump()))  # type: ignore[misc]

    @staticmethod
    def _card_image(state: dict[str, Any], image_path: str | None) -> dict | None:
        img, media = state.get("image"), state.get("media")
        if not img or not media:
            return None
        return {
            "path": image_path,
            "mime": img.get("mime", ""),
            "alt_text": img.get("alt_text", ""),
            "media_id": media.get("media_id"),
            "media_url": media.get("source_url", ""),
            "model": img.get("model", ""),
            "note": img.get("note", ""),
        }

    def _sheet(self, row: int, fields: dict[str, str]) -> None:
        self.sheet.update(row, fields)

    def _handle_failure(
        self,
        req: RequestInput,
        rec: ExecutionRecord,
        state: dict[str, Any] | None,
        stage: str,
        exc: BaseException,
        index: DuplicateIndex,
        started: float,
    ) -> None:
        info: ErrorInfo = classify_error(exc)
        attempts = rec.attempt or 1
        if info.kind == "research" and not info.retryable:
            # Too few current sources: never written from memory instead. A person adds sources
            # or changes the topic, then sets the row to RETRY.
            final = Status.NEEDS_RESEARCH.value
            reason = "Research found too few usable sources, so the post was not written."
        elif not info.retryable:
            final = Status.FAILED.value
            reason = {
                "validation": "The request failed validation.",
                "duplicate": "The request duplicates another request.",
            }.get(info.kind, f"Permanent {info.kind} error; retrying automatically would not help.")
        elif attempts >= self.cfg.max_attempts:
            final = Status.FAILED.value
            reason = f"Automatic retries exhausted ({attempts} of {self.cfg.max_attempts} attempts failed)."
        else:
            final = Status.RETRY_REQUIRED.value
            reason = ""

        rec.status = final
        rec.error_stage = stage
        rec.error_kind = info.kind
        rec.error_type = info.type
        rec.error_retryable = info.retryable
        rec.error_message = info.message
        rec.traceback = redact("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))[-6000:]
        log = logger.warning if final == Status.RETRY_REQUIRED.value else logger.error
        log("[%s] row %d %s -> %s at %s: %s: %s", rec.execution_id, req.row, rec.request_id, final, stage, info.type, info.message[:300])

        try:
            self._sheet(req.row, {
                "status": final,
                "request_id": rec.request_id,
                "execution_id": rec.execution_id,
                "attempts": str(attempts),
                "error": f"[{stage}] {info.kind}: {info.message}"[:300],
                "updated_at": _now_iso(),
            })
        except Exception as sheet_exc:
            # The row keeps its previous status; an in-flight status is resumed
            # on the next run, so the request is not lost.
            logger.error("[%s] could not write %s to row %d: %s", rec.execution_id, final, req.row, sheet_exc)
            rec.notifications.append("sheet_update_failed")
        index.update(req.row, req.fingerprint, rec.request_id, final)

        if state is not None:
            try:
                state["status"] = final
                state["last_error"] = {"stage": stage, "execution_id": rec.execution_id, **info.as_dict()}
                self.store.save(state)
            except Exception:
                logger.exception("[%s] could not save request state", rec.execution_id)

        details = list(getattr(exc, "details", None) or [])
        alert = Alert(
            kind="retry_scheduled" if final == Status.RETRY_REQUIRED.value else "manual_intervention",
            request_id=rec.request_id,
            execution_id=rec.execution_id,
            sheet_row=req.row,
            blog_title=req.title,
            stage=stage,
            error=info,
            attempt=attempts,
            max_attempts=self.cfg.max_attempts,
            final_status=final,
            reason=reason,
            details=details,
            sheet_url=self._safe_row_url(req.row),
            wp_post_id=state["wp"]["post_id"] if state and state.get("wp") else None,
        )
        self._fill_usage(rec)
        alert.models, alert.cost_usd = rec.models, rec.cost_usd
        alert.duration_s = time.monotonic() - started
        if not self.notifier.wants(alert):
            rec.notifications.append(f"{alert.kind}(not posted)")
        elif self.notifier.send(alert):
            rec.notifications.append(alert.kind)
        else:
            rec.notifications.append(f"{alert.kind}(not delivered)")

    def _safe_row_url(self, row: int) -> str:
        try:
            return self.sheet.row_url(row)
        except Exception:
            return ""

    def _fill_usage(self, rec: ExecutionRecord) -> None:
        self._unpriced = 0
        self._calls_note = ""
        try:
            usage = self.s.usage_snapshot()
        except Exception:
            return
        rec.models = list(usage.get("models") or [])
        rec.llm_calls = int(usage.get("calls") or 0)
        rec.prompt_tokens = int(usage.get("prompt_tokens") or 0)
        rec.completion_tokens = int(usage.get("completion_tokens") or 0)
        rec.total_tokens = rec.prompt_tokens + rec.completion_tokens
        rec.cost_usd = round(float(usage.get("cost_usd") or 0.0), 6)
        self._unpriced = int(usage.get("unpriced_calls") or 0)
        self._calls_note = _calls_breakdown(usage)

    def _finish_record(self, rec: ExecutionRecord, started: float) -> None:
        self._fill_usage(rec)
        rec.ended_at = _now_iso()
        rec.duration_s = round(time.monotonic() - started, 3)
        self.exec_log.write(rec)
        logger.info(
            "[%s] %s %s in %.1fs (attempt %d, %d LLM calls%s, %d tokens = %d in + %d out, $%.4f%s)",
            rec.execution_id, rec.request_id, rec.status, rec.duration_s, rec.attempt,
            rec.llm_calls, getattr(self, "_calls_note", ""), rec.total_tokens, rec.prompt_tokens,
            rec.completion_tokens, rec.cost_usd,
            f" + {self._unpriced} abandoned attempt{'' if self._unpriced == 1 else 's'} not priced"
            if getattr(self, "_unpriced", 0) else "",
        )
