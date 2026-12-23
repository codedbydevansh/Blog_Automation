import argparse
import logging
import os
import sys
import time
from contextlib import contextmanager
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime as datetime_cls
from typing import Any
from pathlib import Path
import schedule


def _load_env_override(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip()
        if len(clean_val) >= 2 and clean_val[0] == clean_val[-1] and clean_val[0] in {'"', "'"}:
            clean_val = clean_val[1:-1]
        if clean_key:
            os.environ[clean_key] = clean_val


_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
_load_env_override(_ENV_PATH)

import logging.handlers

import blog_library
import blog_status
import link_pool
import llm_spend
import branding
import client_look
import image_fallback
import image_style
import client_registry
import client_wordpress
import seo_config
from client_registry import ClientRegistry, RegistryError

from content_evaluator import ContentRequest
from content_generator import finalize_links, generate_content_package
from content_reviser import run_quality_gate
from discord_approval_bot import send_discord_approval_request
from execution_log import ExecutionLogger, ExecutionRecord
from llm_client import provider_chain, reset_usage, usage_snapshot
from notifier import Notifier, discord_for_client, discord_on
from pipeline import Generated, GspreadSheet, PipelineConfig, RequestProcessor, Services
from reliability import (
    ConfigError,
    env_flag,
    Status,
    Trigger,
    install_discord_voice_filter,
    install_log_redaction,
    utf8_console,
    redact,
    trigger_for_status,
)
from request_store import RequestStore
from scheduler import HeldRow, ScheduleRun
from scheduler import plan_days as scheduler_plan_days
from scheduler import tick_minutes as scheduler_tick_minutes
from scheduler import grace as scheduler_grace
from sheets_client import (
    COLUMNS,
    append_execution_log,
    create_audit_pending,
    get_audit_record,
    get_worksheet,
    request_retry,
)
from validation import DuplicateIndex, is_blank, parse_row, site_host
from image_generator import featured_image_enabled
from wp_publisher import (
    create_wordpress_draft,
    external_link_domains,
    related_posts,
    set_post_featured_media,
    upload_featured_image,
)

utf8_console()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("content-agent")
install_log_redaction()
install_discord_voice_filter()


# Sites already told "Topic planner off" in this process (low mark 0, no schedule).
_PLANNER_OFF_NOTED: set[str] = set()


def _setup_file_logging() -> None:
    """Rotating log file (LOG_FILE_PATH, default logs/agent.log) alongside the console."""
    raw = os.environ.get("LOG_FILE_PATH", "logs/agent.log").strip() or "logs/agent.log"
    path = Path(raw)
    if not path.is_absolute():
        path = _ENV_PATH.parent / path
    root = logging.getLogger()
    if any(getattr(h, "baseFilename", None) == str(path) for h in root.handlers):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(handler)
    install_log_redaction()


# Byte range locked on Windows. It sits past the PID text so the holder can
# still rewrite the file contents while holding the lock.
_WIN_LOCK_OFFSET = 1 << 20


class LockHeldError(RuntimeError):
    pass


def _try_lock(fd: int) -> None:
    """Take an exclusive, non-blocking OS lock on fd; raise OSError if held."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def run_lock(lock_path: str):
    """Single-instance guard using an OS file lock.

    Acquisition is atomic, and the OS releases the lock when the process
    exits (including crashes), so a leftover lock file never blocks later
    runs. The file itself is left in place; only the lock matters.
    """
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            _try_lock(fd)
        except OSError:
            raise LockHeldError(f"Another agent run is active (lock held: {lock_path})") from None
        try:
            # Informational only: which process holds the lock.
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, str(os.getpid()).encode("ascii"))
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


_warned: set[str] = set()


def preflight_errors() -> list[str]:
    """Configuration problems that would fail every request.

    Found before any row is touched, so a bad .env produces one alert
    instead of burning every request's retry budget.
    """
    errors: list[str] = []
    # With the client registry there is no shared WordPress site: each client's drafts go to
    # its own tested login. WP_SITE_URL and its login are only needed without the registry.
    wp_names = () if client_registry.configured() else ("WP_SITE_URL", "WP_USERNAME", "WP_APP_PASSWORD")
    for name in ("GOOGLE_SHEET_ID", "GOOGLE_CREDS_FILE", *wp_names, "DISCORD_BOT_TOKEN"):
        if not os.environ.get(name, "").strip():
            errors.append(f"{name} is not set")
    site = os.environ.get("WP_SITE_URL", "").strip()
    if site and "://" in site and not site.lower().startswith("https://"):
        errors.append("WP_SITE_URL must use https://")
    if site and not site_host(site):
        errors.append("WP_SITE_URL is not a valid URL")
    if not os.environ.get("DISCORD_APPROVAL_CHANNEL_ID", "").strip().isdigit():
        errors.append("DISCORD_APPROVAL_CHANNEL_ID must be a numeric channel ID")
    alert_ch = os.environ.get("DISCORD_ALERT_CHANNEL_ID", "").strip()
    if alert_ch and not alert_ch.isdigit():
        errors.append("DISCORD_ALERT_CHANNEL_ID must be a numeric channel ID")
    creds = os.environ.get("GOOGLE_CREDS_FILE", "").strip().strip('"').strip("'")
    if creds:
        creds_path = Path(creds) if Path(creds).is_absolute() else _ENV_PATH.parent / creds
        if not creds_path.exists():
            errors.append(f"GOOGLE_CREDS_FILE {creds_path.name} does not exist")
    try:
        provider_chain("generator")
    except RuntimeError as exc:
        errors.append(str(exc))
    if featured_image_enabled() and not os.environ.get("OPENROUTER_API_KEY", "").strip():
        errors.append("FEATURED_IMAGE_ENABLED is on but OPENROUTER_API_KEY is not set")
    import research

    errors.extend(research.startup_problems())
    for warning in research.startup_warnings():
        if warning not in _warned:        # once per start, not every batch
            _warned.add(warning)
            logger.warning("%s", warning)
    return errors


def _research(req) -> dict | None:
    """The research pack for a request (research.ResearchPack.to_dict()), or None when research
    is off (config/grounding.json). Raises research.ResearchError when too few usable sources exist."""
    import research

    if not research.load_config().enabled:
        return None
    client = _writing_for.get()
    pack = research.research_topic(req.title or ", ".join(req.keywords), list(req.keywords),
                                   niche=str(getattr(client, "niche", "") or "") if client is not None else "")
    path = research.save_pack(pack)
    logger.info("Row %d research: %s (%s)", req.row, pack.summary_line(), path.name)
    return pack.to_dict()


def _generate(req, research: dict | None = None, internal_links: list[dict] | None = None) -> Generated:
    """Generation + quality gate for one request.

    research: the request's research pack; facts and citations come from it.
    internal_links: given (even empty), used as the link candidates instead of asking the client's
    link pool or the WordPress site (a dry run reads and writes nothing outside this machine)."""
    import grounding

    # Only the keywords actually typed in the sheet: when there are none, the
    # outline stage chooses a focus keyword (keywords_text would substitute the title).
    keywords = ", ".join(req.keywords)
    topic = req.title or keywords
    brief = ""
    plan = None
    if req.plan_id:
        # Row queued by the topic planner: its brief and planned links (key
        # service pages + related posts) steer the outline and draft.
        from topic_planner import load_plan

        plan = load_plan(req.plan_id)
        if plan is None:
            logger.warning("Row %d: topic plan %s not found; generating from the row alone", req.row, req.plan_id)
    focus = req.keywords[0] if req.keywords else (plan.focus_keyword if plan is not None else "")
    # A topic planned before the client's settings were edited is written with them as they are now.
    client = _writing_for.get()
    audience, tone = client_voice(client, req.audience, req.tone)
    if client is not None and (audience, tone) != (req.audience, req.tone):
        logger.info("Row %d: tone and audience from %s's current settings", req.row, client.client_id)
        if plan is not None and tone != req.tone:
            from dataclasses import replace

            plan = replace(plan, site={**(plan.site or {}), "brand_tone": tone})
    # A registry client's article links to the client's own website (TK-1526), from its link pool.
    candidates = None if internal_links is not None else link_pool.candidates_for_article(
        title=topic, focus=focus,
        secondary=list(plan.secondary_keywords) if plan is not None else list(req.keywords[1:]),
        pillar=plan.pillar if plan is not None else "")
    if internal_links is not None:
        candidates = list(internal_links)
    elif candidates is not None:
        if plan is not None:
            from dataclasses import replace

            from topic_planner import brief_text

            # The client's own pages are internal links now, not business pages to cite.
            brief = brief_text(replace(plan, business_links=[]))
    else:
        # Not a registry client: published posts on the WordPress site (SEO standard: 2-5 internal links).
        candidates = related_posts(f"{topic} {keywords}".strip(), focus=focus)
        if plan is not None:
            from topic_planner import brief_text, merge_links, plan_link_candidates

            brief = brief_text(plan)
            candidates = merge_links(plan_link_candidates(plan, site_host(os.environ.get("WP_SITE_URL", ""))), candidates)
    pkg = generate_content_package(
        topic=topic,
        audience=audience,
        tone=tone,
        keywords=keywords,
        internal_links=candidates,
        brief=brief,
        experience=req.experience,
        research=research,
    )
    # Blank audience/tone cells get the defaults the outline stage inferred from the topic.
    request = ContentRequest(
        topic=topic,
        audience=audience or str(pkg.plan.get("audience") or ""),
        tone=tone or str(pkg.plan.get("tone") or ""),
        keywords=keywords,
        internal_links=tuple((c["title"], c["url"]) for c in candidates),
        experience=req.experience,
        research_text=grounding.prompt_block(research) if research else "",
        citation_urls=frozenset(grounding.pack_urls(research)),
        research_pack=research,
    )
    # Quality gate: evaluate, revise a limited number of times, and flag
    # anything that still fails. A human approves either way.
    outcome = run_quality_gate(pkg, request)
    logger.info("Row %d quality: %s", req.row, outcome.report.summary_line())
    pkg = outcome.package
    # After the gate, which failed any link it could not verify ("Links verified"): whatever is left
    # goes now, so nothing unverified reaches a draft even if a person approves a flagged post.
    html = finalize_links(pkg.blog_html, candidates)
    if research:
        # Links outside the pack go, then the "Last updated" line and the disclaimer are added from the pack.
        html = grounding.finish_article(grounding.keep_pack_links(html, research), research)
    pkg = pkg.model_copy(update={"blog_html": html})
    return Generated(package=pkg, report=outcome.report)


def build_services() -> Services:
    images = featured_image_enabled()
    return Services(
        generate=_generate,
        research=_research,
        create_draft=lambda title, html, request_id, featured_media, **seo_fields: create_wordpress_draft(
            title, html, request_id=request_id, featured_media=featured_media, **seo_fields
        ),
        get_audit=get_audit_record,
        create_audit=create_audit_pending,
        send_card=send_discord_approval_request,
        link_domains=external_link_domains,
        usage_reset=reset_usage,
        usage_snapshot=lambda: usage_snapshot(settle=45.0),   # abandoned attempts priced first
        generate_image=image_fallback.generate if images else None,
        upload_image=upload_featured_image if images else None,
        set_featured_media=set_post_featured_media if images else None,
        render_visual=_render_visual if visuals_enabled() else None,
        upload_visual=upload_featured_image if visuals_enabled() else None,
        svg_visual=_svg_visual if visuals_enabled() and seo_config.section("graphics")["upload_svg"] else None,
        site_key=_draft_site_key,
        auto_draft=_auto_draft,
        store_image=_store_blog_image,
        discord_on=discord_on,
        panel_link=_panel_link,
        card_notes=_card_notes,
    )


def _card_notes(req, state: dict, pkg, post_id: int) -> list[dict]:
    """SEO notes for the approval card. Each one is optional: a failure is logged and left out."""
    notes: list[dict] = []

    def add(name: str, make: Callable[[], str]) -> None:
        try:
            value = make()
        except Exception as exc:  # noqa: BLE001 - a note never stops a card
            logger.warning("Approval card note %r left out: %s", name, redact(str(exc))[:200])
            return
        if value:
            notes.append({"name": name, "value": value})

    if not _filed_blog.get()[1]:      # typed into the sheet by a person, so the planner never checked it
        add("Similar pages on the site", lambda: _overlap_note(req, pkg, post_id))
    add("Structured data", lambda: _schema_note(req, state, pkg))
    return notes


def _site_of_request(req) -> str:
    client = _writing_for.get()
    return getattr(client, "website_url", "") or os.environ.get("WP_SITE_URL", "") or req.website


def _schema_note(req, state: dict, pkg) -> str:
    import content_index
    import structured_data

    if not seo_config.enabled("structured_data"):
        return ""
    size = None
    name = (state.get("image") or {}).get("file")
    if name:
        from PIL import Image

        with Image.open(RequestStore().asset_path(req.request_id, name)) as im:
            size = im.size
    problems = structured_data.article_problems(content_index.host_of(_site_of_request(req)), pkg.blog_title,
                                                pkg.meta_description, pkg.blog_html, size)
    return "\n".join(f"• {p}" for p in problems)


def _overlap_note(req, pkg, post_id: int) -> str:
    import cannibalization
    import seo_config

    if not seo_config.enabled("cannibalization"):
        return ""
    site = _site_of_request(req)
    return cannibalization.overlap_note(site, pkg.blog_title, pkg.focus_keyword,
                                        exclude=(f"post:{post_id}", f"sheet:row {req.row}")) if site else ""


# The blog-library blog the running request belongs to: (client_id, plan_id); ("", "") = none
# (a row for a site that is not a client). Set around each request in run_batch.
_filed_blog: ContextVar[tuple[str, str]] = ContextVar("filed_blog", default=("", ""))


# The registry client whose blog is being written (None: not a client). Set around each request in
# run_batch, so _generate uses the client's settings as they are now, not as they were when its
# topic was planned.
_writing_for: ContextVar[Any] = ContextVar("writing_for", default=None)


def client_voice(client, audience: str, tone: str) -> tuple[str, str]:
    """(audience, tone) for an article: the client's current tone of voice replaces the topic's; its
    target audience leads, with the topic's own, more specific reader kept after it."""
    if client is None:
        return audience, tone
    set_tone = (getattr(client, "tone_of_voice", "") or "").strip()
    set_audience = (getattr(client, "target_audience", "") or "").strip()
    if set_tone:
        tone = set_tone
    if set_audience:
        topic = (audience or "").strip()
        audience = set_audience if not topic or topic.lower() in set_audience.lower() else (
            f"{set_audience}. This article in particular: {topic}")
    return audience, tone


@contextmanager
def _filing(client, plan):
    plan_id = str(getattr(plan, "plan_id", "") or "") if plan is not None else ""
    client_id = (str(getattr(plan, "client_id", "") or "") if plan is not None else "") or (
        client.client_id if client is not None else "")
    token = _filed_blog.set((client_id, plan_id))
    writer = _writing_for.set(client)
    llm_spend.set_context(client_id=client_id)
    try:
        yield
    finally:
        llm_spend.set_context(client_id="")
        _writing_for.reset(writer)
        _filed_blog.reset(token)


def _suggest_categories(registry, client, plan) -> None:
    """A WordPress client's new blog gets its categories chosen now (wp_categories), from its own
    site, so the blog's page shows them and the team can change them before it is sent. Only with
    a login that passed its test; reads the site, never writes to it. Never fails the row."""
    blog_id = str(getattr(plan, "blog_id", "") or "") if plan is not None else ""
    if registry is None or client is None or not blog_id:
        return
    try:
        blog = registry.get_blog(blog_id)
        if not blog or blog.get("wp_categories") or blog.get("status") not in ("draft", "in_review", "approved"):
            return
        import wp_categories

        with client_wordpress.drafts_on_client_site(registry, client) as site:
            if site is not None:
                wp_categories.for_blog(registry, blog)
    except Exception as exc:  # noqa: BLE001 - chosen again when the blog is sent
        logger.warning("Categories for %s not chosen yet (%s); they are chosen when it is sent",
                       blog_id, redact(str(exc))[:200])


def _auto_draft() -> bool:
    """Make the WordPress draft in the run? Always for a blog that is not in the blog library
    (the admin panel's button cannot reach it). A library blog is previewed in the panel and
    sent from its page ("Send to WordPress as draft"); with WP_AUTO_DRAFT=true it is drafted
    in the run, but only on the client's own tested WordPress site, never on a test site."""
    import wp_publisher

    if not (_filed_blog.get()[0] and client_registry.configured() and blog_library.enabled()):
        return True
    return env_flag("WP_AUTO_DRAFT", False) and wp_publisher.active_site() is not None


def _store_blog_image(path: str, data: bytes, mime: str) -> str:
    return ClientRegistry().upload_blog_image(path, data, mime)


def admin_panel_url() -> str:
    """ADMIN_PANEL_URL: where the admin panel is served (for links in Discord), '' = unknown."""
    url = os.environ.get("ADMIN_PANEL_URL", "").strip().rstrip("/")
    return url if url.startswith(("https://", "http://localhost", "http://127.0.0.1")) else ""


def _panel_link(request_id: str) -> str:
    """The running blog's page in the admin panel ('' without ADMIN_PANEL_URL or a library blog)."""
    base = admin_panel_url()
    client_id, plan_id = _filed_blog.get()
    if not base or not client_id:
        return ""
    key = plan_id or (request_id if client_registry.REQUEST_ID_RE.match(request_id or "") else "")
    return f"{base}/#/blog/{client_registry.blog_id_for(client_id, key)}" if key else ""


@contextmanager
def _article_layout(client):
    """The client's article layout (admin panel): its contents box and unwanted graphic kinds."""
    import visuals
    import wp_blocks

    with (wp_blocks.toc_for(getattr(client, "show_toc", True) if client is not None else True),
          visuals.skipping(getattr(client, "hidden_graphics", ()) if client is not None else ())):
        yield


def _draft_site_key() -> str:
    """'' while drafting on the test site; the client's host inside drafts_on_client_site()."""
    import wp_publisher

    site = wp_publisher.active_site()
    return site.host if site is not None else ""


def visuals_enabled() -> bool:
    return env_flag("VISUALS_ENABLED", True)


def _render_visual(spec: dict) -> tuple:
    from visuals import VisualSpec, render

    return render(VisualSpec.model_validate(spec))


def _svg_visual(spec: dict) -> tuple | None:
    """The graphic as SVG, None when the site cannot take SVG safely."""
    from visuals import VisualSpec, render_svg
    from wp_publisher import svg_is_safe

    return render_svg(VisualSpec.model_validate(spec)) if svg_is_safe() else None


def _sheet_log_sink():
    if os.environ.get("EXECUTION_LOG_TO_SHEET", "true").strip().lower() in {"0", "false", "no", "off"}:
        return None
    return append_execution_log


# Batches in this process that got past the run lock. NewClientWatch compares it before and after
# run_batch() to know whether its batch ran or was skipped because another run held the lock.
_batches_started = 0


def run_batch(
    only_request_ids: set[str] | None = None,
    only_rows: set[int] | None = None,
    *,
    services: Services | None = None,
    sheet=None,
    store: RequestStore | None = None,
    exec_log: ExecutionLogger | None = None,
    notifier: Notifier | None = None,
    config: PipelineConfig | None = None,
    use_lock: bool = True,
    load_env: bool = True,
    generate: bool = False,
) -> list[ExecutionRecord]:
    """Process every eligible row once. Returns one record per execution.

    Each row runs in isolation: a failure is recorded on that row and the
    loop moves on to the next.

    generate: answer one "Generate blog" click from the admin panel instead (GenerateWatch):
    plan one new topic for that client and write only that row, whatever the planner's
    queue limits and the client's publishing schedule say.
    """
    if load_env:
        _load_env_override(_ENV_PATH)
        _setup_file_logging()
    lock_path = os.environ.get("LOCK_FILE_PATH", "logs/agent.lock")
    notifier = notifier or Notifier()
    records: list[ExecutionRecord] = []
    job: GenerateJob | None = None

    try:
        with (run_lock(lock_path) if use_lock else _no_lock()):
            global _batches_started
            _batches_started += 1
            if services is None:
                problems = preflight_errors()
                if problems:
                    msg = "; ".join(problems)
                    logger.error("Configuration check failed, batch skipped: %s", msg)
                    notifier.system_alert("Blog automation is misconfigured", msg)
                    raise ConfigError(msg)
            services = services or build_services()
            sheet = sheet or GspreadSheet(get_worksheet())
            rows = sheet.rows()
            # Real sheet only: tests drive run_batch with in-memory fakes.
            real_sheet = isinstance(sheet, GspreadSheet)
            # The client registry (Supabase), when configured: the sites to research, and which
            # clients are paused. Down = no planning this run (never a fallback to the Sites tab,
            # which could research a paused client) and planned rows wait for the next run.
            registry, registry_error = _open_registry(notifier) if real_sheet else (None, "")
            gate = ClientGate.build(registry, registry_error)
            sites = [] if registry_error or not real_sheet else research_sites(registry=registry)
            # Publishing schedules (TK-1523): scheduled clients' planned rows wait for their slot.
            sched = (ScheduleRun.load(registry, {c.client_id for c in registry.active_clients()})
                     if registry is not None and not registry_error else None)
            if sched is not None:
                _schedule_targets(sites, sched)
            if generate:
                # Taken only now, inside the run lock: while another run is busy it stays queued.
                job = _start_generate_job(registry, registry_error, real_sheet, sites, notifier)
                if job is None:
                    return records
                rows = sheet.rows()
                only_rows, only_request_ids = {job.row}, None
            else:
                if registry is not None and not registry_error and real_sheet:
                    _research_new_clients(registry)
                if (auto_plan_enabled() and real_sheet and not registry_error
                        and _auto_plan_topics(rows, notifier, sites, registry=registry, sched=sched)):
                    rows = sheet.rows()
            if len(rows) <= 1:
                logger.info("No rows found in worksheet.")
                return records
            try:
                sheet.ensure_headers(rows)
            except Exception as exc:
                logger.warning("Could not write header names: %s", exc)

            store = store or RequestStore()
            processor = RequestProcessor(
                services=services,
                sheet=sheet,
                store=store,
                exec_log=exec_log or ExecutionLogger(sheet_sink=_sheet_log_sink()),
                notifier=notifier,
                config=config or PipelineConfig.from_env(),
            )
            index = DuplicateIndex.from_rows(rows)
            max_requests = _max_requests_per_run()
            deferred = 0
            waiting_on_client = 0
            waiting_on_slot = 0
            waiting_on_budget = 0
            if sched is not None and only_rows is None and only_request_ids is None:
                # A targeted run (--retry, --then-run) never claims slots; a full run does.
                sched.assign(*_held_rows(rows, gate, sched))

            for row_idx in range(2, len(rows) + 1):
                row = rows[row_idx - 1]
                if is_blank(row):
                    continue
                req = parse_row(row_idx, row)
                trigger = trigger_for_status(req.status)
                if trigger is None:
                    continue
                if only_rows is not None and row_idx not in only_rows:
                    continue
                if only_request_ids is not None and req.request_id not in only_request_ids:
                    continue
                plan_error = ""
                from topic_planner import PlanLookupError

                try:
                    plan = _plan_of(req)
                except PlanLookupError as exc:
                    plan, plan_error = None, str(exc)
                client = gate.client_for(req, plan) if gate else None
                if trigger is Trigger.NEW and plan is not None and getattr(plan, "status", "") == "DROPPED":
                    # Its topic left the queue (the client's schedule was switched off): never generated.
                    _cancel_row(sheet, row_idx, req)
                    continue
                if gate:
                    reason = gate.blocked(req, plan, plan_error)
                    if reason:
                        # Left exactly as it is: the row runs once the client is reactivated.
                        logger.info("Row %d skipped: %s", row_idx, reason)
                        waiting_on_client += 1
                        continue
                if (sched is not None and trigger is Trigger.NEW and job is None
                        and sched.holds(row_idx, client.client_id if client else "", req.plan_id)):
                    waiting_on_slot += 1   # left as it is: a later run gives it a schedule slot
                    continue
                if max_requests and len(records) >= max_requests:
                    # Bounds LLM spend per run; untouched rows wait for the next run.
                    deferred += 1
                    continue
                over = llm_spend.problem(client.client_id if client else "", article=False)
                if over:
                    # Left as it is: it runs once the limit allows (a new day, or a higher limit).
                    logger.warning("Row %d waits: %s", row_idx, over)
                    waiting_on_budget += 1
                    continue
                refused = _start_blog(registry, plan, client, req)
                if refused:
                    logger.warning("Row %d skipped: %s", row_idx, refused)
                    try:
                        sheet.update(row_idx, {"error": refused[:500], "updated_at": _now_utc_iso()})
                    except Exception as exc:  # noqa: BLE001 - the log line above already says why
                        logger.warning("Could not write the skip note to row %d: %s", row_idx, exc)
                    continue
                try:
                    with (branding.for_site(brand_site_for(req, sites, plan), logo=_client_logo(registry, client)),
                          image_style.for_client(_client_image_style(registry, client)),
                          link_pool.for_client(registry, client),
                          client_wordpress.drafts_on_client_site(registry, client),
                          _article_layout(client),
                          discord_for_client(client),
                          _filing(client, plan)):
                        record = processor.process(req, trigger, index, note=_library_note(registry, client, req, plan))
                        records.append(record)
                    _record_blog(registry, plan, client, req, record, store, sheet)
                    _suggest_categories(registry, client, plan)
                    if sched is not None and client is not None and plan is not None:
                        sched.finish(client.client_id, plan.plan_id, record.status, record.request_id,
                                     getattr(plan, "blog_id", ""))
                except Exception:
                    # process() records its own failures; this only guards the loop.
                    logger.exception("Unexpected error escaped row %d; continuing with the next row", row_idx)

            if deferred:
                logger.warning("MAX_REQUESTS_PER_RUN=%d reached; %d request(s) left for the next run", max_requests, deferred)
            if waiting_on_budget:
                _budget_alert(notifier, waiting_on_budget)
            if waiting_on_client:
                logger.info("%d row(s) wait for a paused client (or the client registry) and were not generated", waiting_on_client)
            if waiting_on_slot:
                logger.info("%d planned row(s) wait for their client's next schedule slot", waiting_on_slot)
            if job is not None:
                job.finish(records)
            if sched is not None:
                trace_path = sched.write_trace()
                if trace_path:
                    logger.info("Scheduler decision log: %s", trace_path)
            if real_sheet and registry is not None:
                _raise_alerts(registry, notifier)
            notifier.flush_suppressed()
            _log_summary(records)
    except LockHeldError as lock_exc:
        logger.warning("Skipping run: %s", lock_exc)
    except ConfigError:
        pass
    except Exception as exc:
        # Rows already processed keep their results; unprocessed rows keep
        # their status and are picked up by the next run.
        logger.exception("Batch execution failed")
        notifier.system_alert("Blog automation batch failed", f"{type(exc).__name__}: {exc}")
        if job is not None and not job.closed:
            job.fail(f"The run failed: {type(exc).__name__}. Click Generate blog to try again.")
    return records


# ---------------------------------------------------------------------------
# "Generate blog" in the admin panel: one new blog for one client, now
# ---------------------------------------------------------------------------
@dataclass
class GenerateJob:
    """One click of "Generate blog" (Supabase generate_requests), as the pipeline works on it.
    Progress goes back to the row the panel watches; a failed write is only logged."""

    registry: Any = field(repr=False)
    request_id: int
    client_id: str
    row: int = 0
    blog_id: str = ""
    closed: bool = False

    def update(self, status: str, message: str, **fields: Any) -> None:
        body: dict[str, Any] = {"status": status, "message": message, **fields}
        if status in ("done", "failed"):
            body["finished_at"] = _now_utc_iso()
            self.closed = True
        try:
            self.registry.update_generate_request(self.request_id, body)
        except Exception as exc:  # noqa: BLE001 - the blog itself is recorded elsewhere
            logger.warning("Could not update generate request %s (%s): %s", self.request_id, status,
                           redact(str(exc))[:200])

    def fail(self, message: str) -> None:
        logger.warning("Generate blog for %s failed: %s", self.client_id, message)
        self.update("failed", message)

    def finish(self, records: list[ExecutionRecord]) -> None:
        rec = next((r for r in records if r.sheet_row == self.row), None)
        if rec is None:
            self.fail("The planned topic was not written (the client may have been paused meanwhile).")
        elif rec.status == "COMPLETED":
            self.update("done", "The blog is In Review: open it below to review and approve it.")
        else:
            again = " The next run tries again by itself." if rec.status == "RETRY_REQUIRED" else ""
            self.fail(f"Writing failed at {rec.error_stage or 'a step'}: {redact(rec.error_message)[:300]}{again}")


_budget_alert_day = ""


def _budget_alert(notifier: Notifier, rows: int) -> None:
    """Tell the team once a day that articles wait for the spend limit."""
    global _budget_alert_day
    today = datetime_cls.now().date().isoformat()
    if _budget_alert_day != today:
        _budget_alert_day = today
        notifier.system_alert("Spend limit reached", f"{rows} article(s) wait. They run by themselves tomorrow, or "
                              "sooner with a higher limit.", next_step="Check the spend, then raise MAX_COST_PER_DAY_USD or "
                              "MAX_COST_PER_CLIENT_DAY_USD in .env if it is right.")


def _start_generate_job(registry, registry_error: str, real_sheet: bool, sites: "list[ResearchSite]",
                        notifier: Notifier) -> GenerateJob | None:
    """Take the oldest "Generate blog" click and plan its topic. The job (with the queued
    row to write) or None: nothing waiting, or the click already answered with a failure."""
    if registry is None or registry_error or not real_sheet:
        return None
    try:
        req = registry.claim_generate_request(worker_name())
    except Exception as exc:  # noqa: BLE001 - stays queued: the next poll asks again
        logger.warning("Could not take a Generate blog request: %s", redact(str(exc))[:200])
        return None
    if not req:
        return None
    job = GenerateJob(registry, int(req["id"]), str(req.get("client_id") or ""))
    logger.info("Generate blog for %s (admin panel request %s): planning one topic", job.client_id, job.request_id)
    site = next((s for s in sites if s.client is not None and s.client.client_id == job.client_id), None)
    if site is None:
        job.fail("The client is paused or no longer active, so no blog was generated.")
        return None
    publish_url = publish_site_url(site)
    problem = _plan_site_problem(site.url, publish_url)
    if problem:
        job.fail(problem)
        return None
    # A content profile edited just before the click is researched first, so the topic follows it.
    import client_research

    client_research.refresh_if_changed(site.client, registry)
    try:
        from topic_planner import SheetsTopicSink, plan_topics, topic_store

        # One topic, now: the low mark, the daily cap and the publishing schedule do not apply.
        result = plan_topics(site.url, 1, sink=SheetsTopicSink(), registry=topic_store(site.client, registry, site.url),
                             publish_url=publish_url, client=site.client,
                             reason="Generate blog in the admin panel: one topic now (queue limits and schedule not applied)")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Topic planning for Generate blog failed for %s", job.client_id)
        notifier.system_alert("Topic planner failed", f"{site.host}: {type(exc).__name__}: {str(exc)[:500]}")
        job.fail(f"Planning a topic failed: {type(exc).__name__}: {redact(str(exc))[:250]}")
        return None
    _record_blogs(registry, result.plans)
    if not result.queued_rows or not result.plans:
        why = "; ".join(str(s.get("reason") or "") for s in (result.skipped or [])[:2] if isinstance(s, dict))
        job.fail("No new topic could be planned" + (f": {why}" if why else " (every idea repeated an existing post)."))
        return None
    plan = result.plans[0]
    job.row = int(result.queued_rows[0])
    job.blog_id = str(getattr(plan, "blog_id", "") or "")
    job.update("writing", "Writing the article and its images",
               blog_id=job.blog_id, title=str(plan.title or "")[:300])
    return job


def worker_name() -> str:
    """Which pipeline this is, for the Generate blog requests it takes: PIPELINE_WORKER_NAME,
    else the machine's host name (fixed in docker-compose.yml, so a new container is the same worker)."""
    import socket

    return (os.environ.get("PIPELINE_WORKER_NAME", "").strip() or socket.gethostname() or "pipeline")[:200]


class GenerateWatch:
    """Answers "Generate blog" clicks within seconds (--mode scheduler, every NEW_CLIENT_POLL_SECONDS).

    A cheap read first; only when a click waits does it start a batch (generate=True), which
    takes the request inside the run lock. If another run holds the lock, the request stays
    queued and the next poll tries again.
    """

    def __init__(self, registry_factory: Any = ClientRegistry, run: Any = None) -> None:
        self._factory = registry_factory
        self._run = run or run_batch
        self._registry: Any = None
        self._failing = False
        self._released = False

    def _release_leftovers(self) -> None:
        """Once per start: requests this pipeline took before it was stopped are closed, so
        their clients can click again. Only while holding the run lock (no batch of ours runs)."""
        try:
            with run_lock(os.environ.get("LOCK_FILE_PATH", "logs/agent.lock")):
                closed = self._registry.release_generate_requests(worker_name())
        except LockHeldError:
            return   # a run is busy: try on the next poll
        except Exception as exc:  # noqa: BLE001 - never let the clean-up block new clicks
            logger.warning("Could not free Generate blog requests left open by the last stop: %s", redact(str(exc))[:200])
            closed = 0
        self._released = True
        if closed:
            logger.warning("Closed %d Generate blog request(s) left open when this pipeline last stopped.", closed)

    def poll(self) -> None:
        try:
            if self._registry is None:
                self._registry = self._factory()
            if not self._released:
                self._release_leftovers()
            waiting = self._registry.has_queued_generate_request()
        except (RegistryError, ValueError, TypeError, KeyError) as exc:
            if not self._failing:
                logger.warning("Generate-blog check failed (tried again shortly): %s", redact(str(exc))[:200])
            self._failing = True
            return
        self._failing = False
        if waiting:
            logger.info("Generate blog clicked in the admin panel: running it now.")
            self._run(generate=True)


# ---------------------------------------------------------------------------
# Topic planner (src/topic_planner.py): website URL -> queued rows
# ---------------------------------------------------------------------------
@dataclass
class ResearchSite:
    """One website to research: a registry client (client set), a row of the Sites tab
    (row > 0) or RESEARCH_SITE_URL (row 0)."""

    url: str
    min_queue: int
    max_per_day: int
    row: int = 0
    client: Any = field(default=None, compare=False)   # client_registry.Client
    # High mark for this site (0 = TOPIC_PLANNER_TARGET_QUEUE): a scheduled client's
    # upcoming slots (TK-1523), with the reason shown in the planning log.
    target_queue: int = field(default=0, compare=False)
    target_reason: str = field(default="", compare=False)
    # The client has a publishing schedule: its slots get topics whatever the low mark and daily cap.
    scheduled: bool = field(default=False, compare=False)

    @property
    def host(self) -> str:
        return site_host(self.url)


_OFF = {"no", "n", "false", "0", "off", "paused", "pause", "disabled"}


def planner_site_url() -> str:
    """RESEARCH_SITE_URL in .env: the older single-site setting, used when the Sites tab has no site.

    WordPress (WP_SITE_URL) is never used as a research source: it only publishes.
    TOPIC_PLANNER_SITE_URL is still read as an older name for the same setting.
    """
    for name in ("RESEARCH_SITE_URL", "TOPIC_PLANNER_SITE_URL"):
        value = os.environ.get(name, "").strip().strip('"').strip("'")
        if value:
            return value
    return ""


def _cell_int(value: str, default: int, lo: int, hi: int) -> int:
    value = (value or "").strip()
    return max(lo, min(hi, int(value))) if value.isdigit() else default


# Set by --site on the command line: research only these sites in this process.
_cli_sites: list[str] = []
# Set by --client on the command line: research only these registry clients.
_cli_clients: list[str] = []


def _registry_sites(registry: ClientRegistry, min_queue: int, per_day: int) -> list[ResearchSite]:
    """Active registry clients (or the --client / --site ones). Paused clients are never researched."""

    def site(c) -> ResearchSite:
        return ResearchSite(
            url=c.website_url,
            min_queue=c.min_queue if c.min_queue is not None else min_queue,
            max_per_day=c.max_per_day if c.max_per_day is not None else per_day,
            client=c,
        )

    def usable(c, asked_as: str) -> bool:
        if not c.active:
            logger.warning("Skipping %s: client %s (%s) is paused in the client registry", asked_as, c.client_id, c.name)
            return False
        return True

    if _cli_clients or _cli_sites:
        out: list[ResearchSite] = []
        for client_id in _cli_clients:
            c = registry.get_client(client_id)
            if c is None:
                raise RegistryError(f"{client_id} is not in the client registry")
            if usable(c, client_id):
                out.append(site(c))
        for url in _cli_sites:
            c = registry.find_by_host(url)
            if c is None:
                logger.warning("%s is not in the client registry: researched with detected settings only", url)
                out.append(ResearchSite(url, min_queue, per_day))
            elif usable(c, url) and all(s.client is not c for s in out):
                out.append(site(c))
        return out
    return [site(c) for c in registry.active_clients()]


def research_sites(read_sheet=None, registry: ClientRegistry | None = None) -> list[ResearchSite]:
    """The sites to research.

    With the client registry configured (SUPABASE_URL + key): its active clients, or the
    ones named with --client / --site. Raises RegistryError when it cannot be read.
    Otherwise: --site on the command line, else every enabled row of the Sites tab,
    else RESEARCH_SITE_URL. A Sites tab that cannot be read falls back to .env.
    """
    min_queue = _env_int("TOPIC_PLANNER_MIN_QUEUE", 3, 0, 50)
    per_day = _env_int("TOPIC_PLANNER_MAX_PER_DAY", 10, 0, 100)
    if registry is None and client_registry.configured():
        registry = ClientRegistry()
    if registry is not None:
        return _registry_sites(registry, min_queue, per_day)
    if _cli_sites:
        return [ResearchSite(url, min_queue, per_day) for url in _cli_sites]
    if read_sheet is None:
        from sheets_client import list_sites as read_sheet
    sites: list[ResearchSite] = []
    try:
        records = read_sheet()
    except Exception as exc:  # noqa: BLE001 - planning must never stop a batch
        logger.warning("Could not read the Sites tab (%s); using RESEARCH_SITE_URL from .env", exc)
        records = []
    seen: set[str] = set()
    for rec in records:
        url = (rec.get("website_url") or "").strip()
        if not url or (rec.get("enabled") or "").strip().lower() in _OFF:
            continue
        host = site_host(url)
        if host in seen:
            continue
        seen.add(host)
        sites.append(ResearchSite(
            url=url,
            min_queue=_cell_int(rec.get("min_queue", ""), min_queue, 0, 50),
            max_per_day=_cell_int(rec.get("max_per_day", ""), per_day, 0, 100),
            row=int(rec.get("row") or 0),
        ))
    if not sites and planner_site_url():
        sites.append(ResearchSite(planner_site_url(), min_queue, per_day))
    return sites


def auto_plan_enabled() -> bool:
    """Plan topics automatically before each batch (TOPIC_PLANNER_ENABLED, default on).

    With no site in the Sites tab (or RESEARCH_SITE_URL) there is simply nothing
    to plan; that is only reported when TOPIC_PLANNER_ENABLED=true is set explicitly.
    """
    return env_flag("TOPIC_PLANNER_ENABLED", True)


def _waiting_rows(rows: list[list[str]], host: str, plan_ids: set[str] | None = None) -> int:
    """Rows a run will still process (new, retrying or in flight) for the publishing site `host`.

    plan_ids: count only rows planned from one research site (several sites share the sheet).
    """
    n = 0
    for row_idx in range(2, len(rows) + 1):
        row = rows[row_idx - 1]
        if is_blank(row):
            continue
        req = parse_row(row_idx, row)
        if trigger_for_status(req.status) is None:
            continue
        # A client's rows are found by their plan IDs: older ones still name the retired test site.
        if plan_ids is None and req.website and site_host(req.website) != host:
            continue
        if plan_ids is not None and req.plan_id not in plan_ids:
            continue
        n += 1
    return n


def _site_note(site: ResearchSite, result: str) -> None:
    """Record the outcome on the client (registry) or the site's Sites row (best effort)."""
    if site.client is not None:
        try:
            ClientRegistry().record_planning(site.client.client_id, result)
        except RegistryError as exc:
            logger.warning("Could not record the planning result on %s: %s", site.client.client_id, exc)
        return
    if not site.row:
        return
    try:
        from sheets_client import update_site_fields, utc_now_iso

        update_site_fields(site.row, {"last_planned_at": utc_now_iso(), "last_result": result})
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not update the Sites tab row %d: %s", site.row, exc)


# Topics planned at most per run for one scheduled client: a schedule with many slots is
# filled over a few runs (every SCHEDULER_TICK_MINUTES) instead of one long research call.
SCHEDULED_PLAN_STEP = 10


def _auto_plan_topics(rows: list[list[str]], notifier: Notifier, sites: list[ResearchSite] | None = None,
                      registry: ClientRegistry | None = None, sched: ScheduleRun | None = None) -> bool:
    """Refill a site's queue once it falls below min_queue (the low mark), up to
    TOPIC_PLANNER_TARGET_QUEUE (the high mark). Returns True when rows were added.

    Backlog ideas the team put in a content-calendar slot (TK-1528) are planned first,
    and even above the low mark, so they are queued before their slot comes.

    A client with a publishing schedule is not held to the low mark or the daily cap: its
    slots in the next SCHEDULER_PLAN_DAYS always get topics (up to SCHEDULED_PLAN_STEP a
    run), as a Generate blog click always gets one. TOPIC_PLANNER_MIN_QUEUE=0 and
    MAX_PER_DAY=0 then only stop planning for clients without a schedule.

    Never fatal: a failed plan is alerted and the batch carries on with the rows it has.
    """
    from topic_planner import SheetsTopicSink, plan_topics, plans_in_last_day, topic_store

    sites = research_sites() if sites is None else sites
    if not sites:
        if os.environ.get("TOPIC_PLANNER_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
            msg = ("TOPIC_PLANNER_ENABLED is on but there is no website to research: add an active client in the "
                   "admin panel" if client_registry.configured() else
                   "TOPIC_PLANNER_ENABLED is on but there is no website to research: add one to the Sites tab of the sheet.")
            logger.error("Topic planner skipped: %s", msg)
            notifier.system_alert("Topic planner is misconfigured", msg)
        else:
            logger.info("Topic planner: no active client or site to research, nothing to plan")
        return False
    target_queue = _env_int("TOPIC_PLANNER_TARGET_QUEUE", 10, 1, 50)
    added = False
    for site in sites:
        host = site.host
        publish_url = publish_site_url(site)
        problem = _plan_site_problem(site.url, publish_url)
        if problem:
            logger.error("Topic planner skipped %s: %s", site.url, problem)
            notifier.system_alert("Topic planner is misconfigured", problem)
            _site_note(site, f"skipped: {problem}")
            continue
        # Planner state: Supabase for a registry client, else the local JSON files.
        try:
            plan_registry = topic_store(site.client, registry, site.url)
            # Queued rows carry the publishing site in their Website cell. With one
            # site every waiting row counts; with several, only the rows planned from it.
            # A registry client counts only its own plans, even when it is the only active site:
            # rows of a paused or deleted client on the same WordPress site never run for it, and
            # counting them left its queue looking full forever (row of a deleted client, 2026-12-15).
            plan_ids = ({p.plan_id for p in plan_registry.plans(host)}
                        if len(sites) > 1 or site.client is not None else None)
            done_today = plans_in_last_day(plan_registry, host)
        except Exception as exc:  # noqa: BLE001 - e.g. the planner tables are not migrated yet
            logger.error("Topic planner skipped %s: could not read its topic plans: %s", host, exc)
            notifier.system_alert("Topic planner failed", f"{host}: {type(exc).__name__}: {str(exc)[:500]}")
            _site_note(site, f"failed: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        waiting = _waiting_rows(rows, site_host(publish_url), plan_ids)
        cid = getattr(site.client, "client_id", "")
        wanted = sched.backlog_wanted(cid, scheduler_plan_days()) if sched is not None and cid else []
        backlog_note = f" ({len(wanted)} backlog idea(s) the team put in the content calendar go first)" if wanted else ""
        if site.scheduled:
            # A publishing schedule asks for its blogs, as a Generate blog click does: its slots
            # get topics whatever the low mark and the daily cap (TOPIC_PLANNER_MIN_QUEUE /
            # MAX_PER_DAY, or the client's own) say, and however many blogs were made today.
            short = max(site.target_queue - waiting, len(wanted))
            if short <= 0:
                logger.info("Topic planner skipped %s: %d row(s) waiting cover the %d slot(s) of its publishing schedule",
                            host, waiting, site.target_queue)
                continue
            count = min(short, SCHEDULED_PLAN_STEP)
            reason = (f"{waiting} row(s) waiting for {site.target_queue} slot(s) of its publishing schedule "
                      f"({site.target_reason}): planning {count}" + backlog_note
                      + (f" ({short - count} more on the next runs)" if short > count else "")
                      + " (the low mark and the daily cap do not apply to a schedule)")
        else:
            # Low/high mark: plan only below min_queue, then fill up to the target, so research
            # runs once every several blogs instead of after each one.
            if waiting >= site.min_queue and not wanted:
                if site.min_queue <= 0:
                    # Low mark 0 and no schedule: by design nothing is ever planned here, so say it
                    # once per process instead of every few minutes (TK-1586).
                    level = logging.DEBUG if host in _PLANNER_OFF_NOTED else logging.INFO
                    _PLANNER_OFF_NOTED.add(host)
                    logger.log(level, "Topic planner off for %s: low mark 0 and no publishing schedule, so its "
                               "topics come only from Generate blog, the content calendar or rows added by hand "
                               "(not repeated until restart)", host)
                    continue
                logger.info("Topic planner skipped %s: %d row(s) waiting, not below the low mark of %d",
                            host, waiting, site.min_queue)
                continue
            target = max(site.min_queue, site.target_queue or target_queue)
            budget = site.max_per_day - done_today
            count = min(max(target - waiting if waiting < site.min_queue else 0, len(wanted)), budget)
            if count <= 0:
                logger.info("Topic planner skipped %s: %d row(s) waiting, below the low mark of %d, but the daily "
                            "cap of %d is reached", host, waiting, site.min_queue, site.max_per_day)
                continue
            reason = ((f"{waiting} row(s) waiting, below the low mark of {site.min_queue}: planning {count} to fill "
                       f"up to {target}" + (f" ({site.target_reason})" if site.target_queue and site.target_reason else "")
                       if waiting < site.min_queue else
                       f"{waiting} row(s) waiting, not below the low mark of {site.min_queue}: planning {count}")
                      + backlog_note
                      + (f" (daily cap of {site.max_per_day} leaves {budget})" if budget < max(target - waiting, len(wanted)) else ""))
        logger.info("Topic planner for %s: %s", host, reason)
        try:
            result = plan_topics(site.url, count, sink=SheetsTopicSink(), registry=plan_registry,
                                 publish_url=publish_url, client=site.client, reason=reason, prefer=wanted)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Topic planning failed for %s", host)
            notifier.system_alert("Topic planner failed", f"{host}: {type(exc).__name__}: {str(exc)[:500]}")
            _site_note(site, f"failed: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        logger.info("Topic planner queued %d topic(s) for %s in row(s) %s (site data: %s)",
                    len(result.plans), host, result.queued_rows, getattr(result, "source", "crawl"))
        _record_blogs(registry, result.plans)
        _site_note(site, f"queued {len(result.queued_rows)} topic(s): "
                         f"{', '.join(p.blog_id or p.plan_id for p in result.plans) or '-'}")
        added = added or bool(result.queued_rows)
    return added


_NO_PLAN = object()


def brand_site_for(req, sites: list[ResearchSite], plan: Any = _NO_PLAN) -> str:
    """The website whose logo goes on this row's featured image.

    A planned row: the site it was planned from. Otherwise: the only research
    site, when there is exactly one ('' = the usual LOGO_SITE_URL / WordPress lookup).
    """
    if plan is _NO_PLAN:
        from topic_planner import PlanLookupError

        try:
            plan = _plan_of(req)
        except PlanLookupError:
            plan = None
    if plan is not None:
        return plan.research_site or plan.website
    return sites[0].url if len(sites) == 1 else ""


def _plan_of(req):
    """The topic plan behind a row, or None (typed-in row, or no source has the plan).

    Raises PlanLookupError when the plan was not found because a lookup failed
    (Supabase or the sheet did not answer): the row's client is then unknown,
    and pause and schedule checks must wait rather than treat it as unplanned.
    """
    if not getattr(req, "plan_id", ""):
        return None
    from topic_planner import PlanLookupError, load_plan

    try:
        return load_plan(req.plan_id, strict=True)
    except PlanLookupError:
        raise
    except Exception as exc:  # noqa: BLE001 - any other lookup crash is a failed lookup too
        raise PlanLookupError(f"topic plan {req.plan_id} could not be loaded ({type(exc).__name__}: {str(exc)[:150]})") from exc


CANCEL_NOTE = "Not generated: its topic was removed from the queue when the client's publishing schedule was switched off."


def _cancel_row(sheet, row_idx: int, req) -> None:
    """Mark a waiting row whose topic was dropped: CANCELLED, never generated. The row stays
    (other rows keep their numbers); a person can type RETRY in Status to generate it anyway."""
    logger.info("Row %d cancelled: topic %s was dropped from the queue (schedule switched off)", row_idx, req.plan_id)
    try:
        sheet.update(row_idx, {"status": Status.CANCELLED.value, "error": CANCEL_NOTE, "updated_at": _now_utc_iso()})
    except Exception as exc:  # noqa: BLE001 - still skipped this run; the next run tries the note again
        logger.warning("Could not mark row %d as cancelled: %s", row_idx, exc)


def _open_registry(notifier: Notifier | None = None) -> tuple[ClientRegistry | None, str]:
    """(registry with its clients loaded, '') / (None, error) / (None, '') when not configured."""
    if not client_registry.configured():
        return None, ""
    try:
        registry = ClientRegistry()
        registry.list_clients()
        return registry, ""
    except RegistryError as exc:
        logger.error("Client registry unavailable: %s. No planning this run; planned rows wait.", exc)
        if notifier is not None:
            notifier.system_alert("Client registry unavailable",
                                  f"{exc}. No topics were planned and planned rows were not generated; "
                                  "they run on the next batch once the registry answers.")
        return None, str(exc)


def _schedule_targets(sites: list[ResearchSite], sched: ScheduleRun) -> None:
    """A scheduled client's queue is filled up to its slots in the next SCHEDULER_PLAN_DAYS."""
    days = scheduler_plan_days()
    for site in sites:
        cid = getattr(site.client, "client_id", "")
        if cid and sched.scheduled(cid):
            site.target_queue = max(1, sched.upcoming(cid, days))
            site.target_reason = f"its schedule has {site.target_queue} slot(s) in the next {days} days"
            site.scheduled = True


def _held_rows(rows: list[list[str]], gate: "ClientGate | None", sched: ScheduleRun) -> tuple[list[HeldRow], set[str]]:
    """NEW rows with a Topic Plan ID whose client has a schedule, oldest first, and the plan IDs
    of NEW rows whose plan could not be loaded (their calendar slots keep the topic)."""
    from topic_planner import PlanLookupError

    held, unsure = [], set()
    for row_idx in range(2, len(rows) + 1):
        row = rows[row_idx - 1]
        if is_blank(row):
            continue
        req = parse_row(row_idx, row)
        if trigger_for_status(req.status) is not Trigger.NEW or not req.plan_id:
            continue
        try:
            plan = _plan_of(req)
        except PlanLookupError:
            unsure.add(req.plan_id)
            continue  # client unknown: the main loop holds this row until the plan loads
        client = gate.client_for(req, plan) if gate else None
        if client is None or not client.active or not sched.scheduled(client.client_id):
            continue
        held.append(HeldRow(row_idx, client.client_id, req.plan_id, getattr(plan, "blog_id", "") or "", req.title[:120]))
    return held, unsure


class ClientGate:
    """Which rows may be generated: a paused client's rows wait until it is reactivated."""

    def __init__(self, clients: list | None, error: str = ""):
        self.error = error
        self._clients = list(clients or [])
        self._by_id = {c.client_id: c for c in self._clients}

    @classmethod
    def build(cls, registry: ClientRegistry | None, error: str = "") -> "ClientGate | None":
        if error:
            return cls(None, error)
        return cls(registry.list_clients()) if registry is not None else None

    def client_for(self, req, plan):
        """The registry client a row belongs to, or None."""
        if plan is not None and getattr(plan, "client_id", ""):
            return self._by_id.get(plan.client_id)
        # Plans made before the registry: matched by the site they were researched from.
        urls = [plan.research_site or plan.website] if plan is not None else [getattr(req, "website", "")]
        for url in urls:
            host = site_host(url) if url else ""
            for c in self._clients:
                if host and c.host == host.removeprefix("www."):
                    return c
        return None

    def blocked(self, req, plan, plan_error: str = "") -> str:
        """Why this row must not be generated now ('' = go ahead).

        plan_error: why the row's topic plan could not be loaded ('' = it
        loaded, or the row has none).
        """
        if self.error:
            # Without the registry a planned row's client cannot be checked: wait, never guess.
            return f"the client registry is unavailable ({self.error[:150]})" if getattr(req, "plan_id", "") else ""
        if plan_error and getattr(req, "plan_id", ""):
            # Same rule for one row: without its plan the client (paused? scheduled?) is unknown.
            return f"its topic plan is unavailable, waiting ({plan_error[:150]})"
        client = self.client_for(req, plan)
        if client is None:
            planned_for = str(getattr(plan, "client_id", "") or "") if plan is not None else ""
            return f"client {planned_for} is no longer in the client registry" if planned_for else ""
        if not client.active:
            return f"client {client.client_id} ({client.name}) is paused; reactivate it in the admin panel to generate this row"
        return ""


# A client's logo and image style, as its featured images use them (shared with the
# blog page's image preview in blog_actions). Each new image also gets its look: the client's
# brand look, or a fresh one for 2 of every 5 (image_style.choose_look).
_client_logo = client_look.client_logo
_client_image_style = client_look.image_style_for_new_image


def _record_blogs(registry: ClientRegistry | None, plans: list) -> None:
    """One blogs record per planned article of a registry client (best effort)."""
    records = [{"client_id": p.client_id, "plan_id": p.plan_id, "title": p.title, "focus_keyword": p.focus_keyword,
                "legacy_sheet_row": p.sheet_row} for p in plans if getattr(p, "client_id", "")]
    if not records:
        return
    try:
        (registry or ClientRegistry()).upsert_blogs(records)
    except RegistryError as exc:
        logger.warning("Could not record %d blog(s) in the client registry: %s", len(records), exc)


def _library_note(registry: ClientRegistry | None, client, req, plan) -> str:
    """Error / Note text for a row whose blog cannot go into the blog library ('' = it can)."""
    if registry is None or client is not None or not blog_library.enabled():
        return ""
    host = site_host(getattr(req, "website", "") or (getattr(plan, "website", "") if plan is not None else "")) or "(blank)"
    return (f"Not in the blog library: no client in the admin panel has the website {host}. "
            "Add the client there to file this site's future blogs.")


def _record_blog(registry: ClientRegistry | None, plan, client, req, record, store, sheet) -> None:
    """Write the row's blog to Supabase `blogs` by blog ID (best effort): status always,
    plus title, meta, content, image and links once content exists (TK-1524).

    A planned topic's blog is client + plan ID. A typed-in row of a client's site becomes
    a blog only once it has content (client + request ID), and its Blog ID cell is filled.
    """
    if registry is None or record is None:
        return
    client_id = str(getattr(plan, "client_id", "") or "") if plan is not None else ""
    client_id = client_id or (client.client_id if client is not None else "")
    if not client_id:
        return
    plan_id = str(getattr(plan, "plan_id", "") or "") if plan is not None else ""
    request_id = str(getattr(record, "request_id", "") or "")
    try:
        state = store.load(request_id) if request_id else None
    except Exception as exc:  # noqa: BLE001 - a missing state file leaves the library fields as they are
        logger.warning("Could not read the saved state of %s: %s", request_id, exc)
        state = None
    blog = blog_library.blog_record(
        state, client_id=client_id, plan_id=plan_id, request_id=request_id, status=getattr(record, "status", ""),
        publish_host=site_host(publish_site_url()), client_host=client.host if client is not None else "",
    )
    if not plan_id and "content_html" not in blog:
        return   # a typed-in row with no article yet (e.g. it failed validation): nothing to file
    if client is not None and "content_html" in blog and link_pool.enabled():
        # Older posts on the client's site that should link to this blog: for the team (TK-1526).
        state_pkg = ((state or {}).get("content") or {}).get("package") or {}
        try:
            blog["backlink_suggestions"] = link_pool.backlink_suggestions(
                link_pool.all_targets(registry, client), title=str(blog.get("title") or ""),
                focus=str(blog.get("focus_keyword") or ""), long_tail=str((state_pkg.get("plan") or {}).get("long_tail_keyword") or ""),
                lsi=list(state_pkg.get("lsi_keywords") or []), pillar=str(getattr(plan, "pillar", "") or ""))
        except Exception as exc:  # noqa: BLE001 - suggestions are a convenience
            logger.warning("Could not suggest back-links for %s: %s", request_id, exc)
    blog_id = client_registry.blog_id_for(client_id, plan_id or request_id)
    _keep_panel_edits(registry, blog_id, blog, state)
    try:
        registry.upsert_blogs([blog])
        target, extra = blog_status.pipeline_target(record, state)
        if target:
            blog_status.move(registry, blog_id, target, by="pipeline", **extra)
        if plan_id and getattr(record, "status", "") == Status.COMPLETED.value:
            # The topic became a blog: still counts as taken, now as used rather than queued.
            registry.update_topic_plan(plan_id, {"status": "used"}, only_status="queued")
    except RegistryError as exc:
        logger.warning("Could not update blog %s in the client registry: %s", blog_id, exc)
        return
    if not plan_id:
        try:
            sheet.update(getattr(req, "row", 0), {"blog_id": blog_id})
        except Exception as exc:  # noqa: BLE001 - the library record is what counts
            logger.warning("Could not write Blog ID %s to row %s: %s", blog_id, getattr(req, "row", "?"), exc)


# Text the team edits on the blog's page (save_blog_text). A run that did not write a new
# article since then leaves it as the team saved it.
_EDITABLE_FIELDS = ("title", "meta_description", "content_html", "word_count", "internal_links")
# The featured image the team changed on the blog's page (replace, remove, logo, alt text):
# kept unless the run made a new image since.
_IMAGE_FIELDS = ("featured_image_url", "featured_image_alt", "image_base_url", "image_settings")


def _keep_panel_edits(registry: ClientRegistry, blog_id: str, blog: dict, state: dict | None) -> None:
    if "content_html" not in blog:
        return
    try:
        current = registry.get_blog(blog_id, "edited_at,image_edited_at")
    except Exception as exc:  # noqa: BLE001 - unknown: keep what the run wrote, as before
        logger.warning("Could not check blog %s for edits made in the admin panel: %s", blog_id, exc)
        return
    edited = _parse_when((current or {}).get("edited_at"))
    written = _parse_when(((state or {}).get("content") or {}).get("generated_at"))
    if edited and (written is None or written <= edited):
        for key in _EDITABLE_FIELDS:
            blog.pop(key, None)
        logger.info("Blog %s keeps the text edited in the admin panel (%s)", blog_id, edited.isoformat())
    image_edited = _parse_when((current or {}).get("image_edited_at"))
    drawn = _parse_when(((state or {}).get("image") or {}).get("generated_at"))
    if image_edited and (drawn is None or drawn <= image_edited):
        for key in _IMAGE_FIELDS:
            blog.pop(key, None)
        logger.info("Blog %s keeps the featured image changed in the admin panel (%s)", blog_id, image_edited.isoformat())


def _parse_when(value: Any) -> "datetime_cls | None":
    from datetime import UTC

    text = str(value or "").strip()
    if not text:
        return None
    try:
        when = datetime_cls.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _blog_id_of(plan, client, req) -> str:
    """The blog ID a row's article is filed under ('' = none yet / not a client's)."""
    client_id = str(getattr(plan, "client_id", "") or "") if plan is not None else ""
    client_id = client_id or (client.client_id if client is not None else "")
    if not client_id:
        return ""
    plan_id = str(getattr(plan, "plan_id", "") or "") if plan is not None else ""
    request_id = str(getattr(req, "request_id", "") or "")
    if plan_id:
        return client_registry.blog_id_for(client_id, plan_id)
    return client_registry.blog_id_for(client_id, request_id) if client_registry.REQUEST_ID_RE.match(request_id) else ""


def _start_blog(registry: ClientRegistry | None, plan, client, req) -> str:
    """Move the row's blog to Generating (TK-1525). Returns why the row must not run ('' = go on).

    A blog the team has approved, scheduled or published is never rewritten: the database
    refuses the move and the row is left for a person (the admin panel can send an
    approved blog back to review first). Any other problem never stops generation.
    """
    if registry is None:
        return ""
    blog_id = _blog_id_of(plan, client, req)
    if not blog_id:
        return ""
    try:
        registry.move_blog_status(blog_id, "generating", by="pipeline")
    except client_registry.BlogNotFound:
        return ""   # a typed-in row's first run: the blog is filed once it has content
    except client_registry.BlogStatusError as exc:
        return (f"Not regenerated: blog {blog_id} is past review ({exc}). Approved or scheduled blogs can be sent "
                "back to In Review in the admin panel; a published blog is final.")
    except Exception as exc:  # noqa: BLE001 - best effort: only a refused move stops the row
        logger.warning("Could not mark blog %s as generating: %s", blog_id, exc)
    return ""


def _now_utc_iso() -> str:
    from sheets_client import utc_now_iso

    return utc_now_iso()


def _cli_refresh_link_pools(client_ids: list[str]) -> int:
    """TK-1526: rebuild the internal-link pool of each active client (or the --client ones)."""
    _load_env_override(_ENV_PATH)
    if not client_registry.configured():
        print("error: link pools need the client registry (SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)")
        return 1
    registry = ClientRegistry()
    clients = [c for c in registry.list_clients() if (c.client_id in client_ids if client_ids else c.active)]
    missing = sorted(set(client_ids) - {c.client_id for c in clients})
    for cid in missing:
        print(f"! {cid}: not in the client registry")
    failed = bool(missing)
    for c in clients:
        try:
            pool = link_pool.refresh(registry, c)
        except Exception as exc:  # noqa: BLE001 - reported per client
            print(f"! {c.client_id} {c.host}: no link pool ({exc})")
            failed = True
            continue
        pages = sum(1 for t in pool.targets if t.get("kind") == "page")
        state = f"kept the pool of {pool.refreshed_at} ({pool.last_error})" if pool.last_error else "refreshed"
        print(f"{c.client_id} {c.host}: {state}: {pages} page(s), {len(pool.targets) - pages} post(s) via "
              f"{', '.join(pool.sources) or '-'}")
        for note in pool.notes:
            print(f"    note: {note}")
        failed = failed or bool(pool.last_error)
    return 1 if failed else 0


def _cli_research_clients(client_ids: list[str], refresh: bool) -> int:
    """Research each client's website once and save it (client_research): every client, paused
    ones too, or the --client ones. Only what is missing, unless refresh."""
    import client_research

    _load_env_override(_ENV_PATH)
    if not client_registry.configured():
        print("error: client research needs the client registry (SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)")
        return 1
    registry = ClientRegistry()
    clients = [c for c in registry.list_clients() if not client_ids or c.client_id in client_ids]
    missing = sorted(set(client_ids) - {c.client_id for c in clients})
    for cid in missing:
        print(f"! {cid}: not in the client registry")
    failed = bool(missing)
    for c in clients:
        outcome = client_research.research(c, registry, refresh=refresh)
        print(f"{'!' if outcome.error else ' '} {c.client_id} {c.host}: {outcome.describe()}")
        failed = failed or bool(outcome.error)
    return 1 if failed else 0


def _research_new_clients(registry) -> None:
    """New active clients get their site researched once (profile and logo). Never fails the batch."""
    import client_research

    try:
        client_research.research_new_clients(registry)
    except Exception as exc:  # noqa: BLE001 - the next run tries again
        logger.warning("Client research failed: %s", redact(str(exc))[:300])


def _raise_alerts(registry, notifier: Notifier) -> None:
    """TK-1529: per-client alerts (missed slots, failures, long reviews, low queues, behind
    schedule) to Discord and the admin panel. Never fails the batch."""
    import alerts

    if not alerts.enabled():
        return
    try:
        result = alerts.run(registry, notifier, handled_requests=set(getattr(notifier, "handled_requests", ()) or ()))
    except Exception as exc:  # noqa: BLE001 - the next run checks again
        logger.warning("Client alert check failed: %s", redact(str(exc))[:300])
        return
    (logger.warning if result.problems else logger.info)("Client alerts: %s", result)


def _cli_check_alerts() -> int:
    """TK-1529: check every client for alerts now (the batch run does this after each run)."""
    _load_env_override(_ENV_PATH)
    import alerts

    if not alerts.enabled():
        print("Client alerts are off (ALERTS_ENABLED) or the client registry is not configured")
        return 1
    result = alerts.run(client_registry.ClientRegistry(), Notifier())
    print(f"Client alerts: {result}")
    return 1 if result.problems else 0


def _cli_sync_wordpress() -> int:
    """TK-1527: send approved blogs of WordPress clients to their sites, retry failed sends,
    and sync each post's status back (the Discord bot also does this on a timer)."""
    _load_env_override(_ENV_PATH)
    import client_wordpress

    if not client_wordpress.enabled():
        print("WordPress publishing is off (WP_CLIENT_PUBLISHING) or the client registry is not configured")
        return 1
    lines = client_wordpress.run()
    for line in lines:
        print(line)
    print(f"{len(lines)} change(s)" if lines else "Nothing to send or sync.")
    return 1 if any("failed" in line for line in lines) else 0


def _cli_test_wordpress(client_ids: list[str]) -> int:
    """TK-1527: check each client's saved WordPress login (URL, password, permissions)."""
    _load_env_override(_ENV_PATH)
    import client_wordpress

    if not client_registry.configured():
        print("error: needs the client registry (SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)")
        return 1
    if not client_ids:
        print("error: name the client(s) with --client CL-0001")
        return 1
    registry = ClientRegistry()
    failed = False
    for cid in client_ids:
        ok, message = client_wordpress.test_connection(cid, registry)
        print(f"{'OK  ' if ok else 'FAIL'} {cid}: {message}")
        failed = failed or not ok
    return 1 if failed else 0


def _cli_migrate_statuses(dry_run: bool) -> int:
    """TK-1525: fill Sheet1's Blog Status column and bring the library's blogs to the status
    their rows imply (Approval Status published / rejected / expired / needs review)."""
    _load_env_override(_ENV_PATH)
    from gspread.utils import ValueInputOption
    from sheets_client import _retry_sheets, col_letter, ensure_main_headers, get_worksheet, read_rows

    ws = get_worksheet()
    rows = read_rows(ws)
    col = col_letter("blog_status")

    def write_cells(cells: list[tuple[int, str]]) -> None:
        ensure_main_headers(ws, rows)
        data = [{"range": f"{col}{r}", "values": [[v]]} for r, v in cells]
        for i in range(0, len(data), 200):
            chunk = data[i:i + 200]
            _retry_sheets(lambda chunk=chunk: ws.batch_update([dict(d) for d in chunk], value_input_option=ValueInputOption.raw),
                          what="write Blog Status")

    registry = ClientRegistry() if client_registry.configured() else None
    result = blog_status.migrate(rows, registry, apply=not dry_run, write_cells=write_cells)
    verb = "would change" if dry_run else "changed"
    print(f"Sheet1: {result['rows']} rows; Blog Status (column {col}) {verb} on {result['sheet_changed']}")
    for name, n in sorted(result["by_status"].items(), key=lambda kv: -kv[1]):
        print(f"  {name}: {n}")
    if registry is None:
        print("Blog library: skipped (no client registry configured)")
    else:
        print(f"Blog library: {result['blogs_moved']} blog(s) {'to move' if dry_run else 'moved'}, "
              f"{result['blogs_ok']} already right")
    for problem in result["problems"]:
        print(f"  ! {problem}")
    return 1 if result["problems"] else 0


def publish_site_url(site: "ResearchSite | None" = None) -> str:
    """Where planned articles are published: a registry client's own website (its blogs are
    previewed in the admin panel and sent to its own WordPress), else the configured
    WordPress site (WP_SITE_URL) for a site in the sheet's Sites tab."""
    if site is not None and site.client is not None:
        return site.url
    return os.environ.get("WP_SITE_URL", "").strip().strip('"').strip("'")


def _plan_site_problem(url: str, publish_url: str) -> str:
    """Why planned rows could not be queued, or '' when they can.

    The researched site may differ from the WordPress site (research one site,
    publish to another); the rows always go to the WordPress site.
    """
    if not site_host(url) or "." not in site_host(url):
        return f"{url!r} is not a website URL"
    if not site_host(publish_url):
        return "WP_SITE_URL is not set: there is no WordPress site to publish the planned articles to"
    return ""


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(lo, min(hi, int(raw))) if raw else default
    except ValueError:
        return default


def _cli_plan_topics(url: str, count: int, dry_run: bool, refresh_profile: bool, then_run: bool) -> int:
    """Plan for `url`, else for every enabled site of the Sites tab (else RESEARCH_SITE_URL)."""
    from topic_planner import SheetsTopicSink, TopicSink, plan_topics, topic_store

    _setup_file_logging()
    registry: ClientRegistry | None = None
    try:
        if client_registry.configured():
            registry = ClientRegistry()
        if url:
            client = registry.find_by_host(url) if registry else None
            if client is not None and not client.active:
                print(f"error: {url} belongs to {client.client_id} ({client.name}), which is paused in the client registry")
                return 1
            sites = [ResearchSite(url, 0, 0, client=client)]
        else:
            sites = research_sites(registry=registry)
    except RegistryError as exc:
        print(f"error: {exc}")
        return 1
    if not sites:
        print("error: no website to research; add an active client in the admin panel, or pass a URL"
              if registry else
              "error: no website to research; add one with --add-site URL (the Sites tab of the sheet), or pass a URL")
        return 1
    queued: list[int] = []
    planned = 0
    for site in sites:
        publish_url = publish_site_url(site)
        if site.client is not None:
            print(f"Client           : {site.client.client_id}  {site.client.name}")
        print(f"Research website : {site.url}")
        print(f"Publish to (WP)  : {publish_url or '(WP_SITE_URL not set: preview only)'}")
        if not dry_run:
            problem = _plan_site_problem(site.url, publish_url)
            if problem:
                print(f"error: {problem}")
                _site_note(site, f"skipped: {problem}")
                continue
        lock_path = os.environ.get("LOCK_FILE_PATH", "logs/agent.lock")
        try:
            with run_lock(lock_path):
                result = plan_topics(
                    site.url, count,
                    sink=TopicSink() if dry_run else SheetsTopicSink(),
                    registry=topic_store(site.client, registry, site.url),
                    dry_run=dry_run, refresh_profile=refresh_profile, publish_url=publish_url,
                    client=site.client,
                )
        except LockHeldError as exc:
            print(f"error: {exc}")
            return 1
        _print_plan(result, dry_run)
        if not dry_run:
            _record_blogs(registry, result.plans)
            _site_note(site, f"queued {len(result.queued_rows)} topic(s) by hand")
        planned += len(result.plans)
        queued += result.queued_rows
        print()
    if then_run and queued:
        records = run_batch(only_rows=set(queued))
        for r in records:
            print(f"row {r.sheet_row} {r.request_id}: {r.status}" + (f" ({r.error_message[:120]})" if r.error_message else ""))
    return 0 if planned else 2


def _cli_list_sites() -> int:
    try:
        sites = research_sites()
    except RegistryError as exc:
        print(f"error: {exc}")
        return 1
    if not sites:
        print("No active client in the client registry: add one in the admin panel" if client_registry.configured()
              else "No site to research. Add one: python src/runner.py --add-site https://example.com")
        return 1
    for site in sites:
        if site.client is not None:
            c = site.client
            print(f"{c.client_id:<8} {c.name[:28]:<28} {site.url:<40} {c.platform:<9} "
                  f"min_queue={site.min_queue:<3} max_per_day={site.max_per_day}")
            continue
        where = "--site" if _cli_sites else f"Sites row {site.row}" if site.row else "RESEARCH_SITE_URL in .env"
        print(f"{site.url:<45} min_queue={site.min_queue:<3} max_per_day={site.max_per_day:<3} ({where})")
    return 0


def _opt_cell_int(value: str, hi: int) -> int | None:
    value = (value or "").strip()
    return min(hi, int(value)) if value.isdigit() else None


def _cli_import_sites() -> int:
    """Copy every Sites-tab row into the client registry (once, when moving to the admin panel)."""
    from sheets_client import list_sites

    if not client_registry.configured():
        print("error: set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env first (see admin_panel/README.md)")
        return 1
    try:
        registry = ClientRegistry()
        registry.list_clients()
        added = 0
        for rec in list_sites():
            url = (rec.get("website_url") or "").strip()
            existing = registry.find_by_host(url)
            if existing is not None:
                print(f"= {url}: already {existing.client_id} ({existing.name})")
                continue
            paused = (rec.get("enabled") or "").strip().lower() in _OFF
            c = registry.create_client(
                site_host(url).removeprefix("www.") or url, url,
                status="paused" if paused else "active",
                notes=f"Imported from the Sites tab (row {rec.get('row')}). Set the platform and settings in the panel. "
                      + (rec.get("notes") or ""),
                min_queue=_opt_cell_int(rec.get("min_queue", ""), 50),
                max_per_day=_opt_cell_int(rec.get("max_per_day", ""), 100),
            )
            registry.list_clients(refresh=True)
            added += 1
            print(f"+ {url}: {c.client_id} ({c.status})")
    except RegistryError as exc:
        print(f"error: {exc}")
        return 1
    print(f"{added} client(s) added. Open the admin panel to set each one's name, platform and settings.")
    return 0


def _cli_add_site(url: str) -> int:
    if client_registry.configured():
        print("The client registry is in use: add clients in the admin panel (admin_panel/), not the Sites tab.")
        return 1
    from sheets_client import add_site, list_sites
    from site_crawler import CrawlError, normalize_site_url

    try:
        url = normalize_site_url(url)
    except CrawlError as exc:
        print(f"error: {exc}")
        return 1
    for rec in list_sites():
        if site_host(rec.get("website_url", "")) == site_host(url):
            print(f"{url} is already in the Sites tab (row {rec['row']}, enabled={rec.get('enabled') or 'yes'})")
            return 0
    row = add_site(url)
    print(f"Added {url} to the Sites tab" + (f" (row {row})" if row else "") + "; it is researched from the next run")
    return 0


def _print_plan(result, dry_run: bool) -> None:
    p = result.profile
    print(f"\nResearched: {result.website}  ({result.existing_posts} existing post(s) found)")
    if result.publish_site:
        print(f"Publishing: {result.publish_site}  ({result.published_posts} existing post(s) found)")
    print(f"  Purpose:  {p.business_purpose}")
    print(f"  Audience: {p.target_audience}")
    print(f"  Tone:     {p.brand_tone}")
    print(f"  Pillars:  {', '.join(p.content_pillars)}")
    for note in result.crawl_notes:
        print(f"  Note:     {note}")
    print(f"\n{len(result.plans)} topic(s) {'planned (dry run, nothing written)' if dry_run else 'queued'}:")
    for plan in result.plans:
        row = f"row {plan.sheet_row}  " if plan.sheet_row else ""
        print(f"\n- {row}{plan.plan_id}  {plan.title}")
        print(f"    keyword: {plan.focus_keyword}  |  secondary: {', '.join(plan.secondary_keywords)}")
        print(f"    audience: {plan.audience}  |  tone: {plan.tone}")
        print(f"    intent: {plan.search_intent}  |  pillar: {plan.pillar}")
        print(f"    meta: {plan.seo.get('meta_title')}  |  /{plan.seo.get('slug')}/")
        print(f"    meta description: {plan.seo.get('meta_description')}")
        for o in plan.seo.get("outline") or []:
            print(f"      H2 {o['h2']}")
        for link in plan.internal_links:
            print(f"    links to: {link['title']} ({link['url']})")
        for link in plan.business_links:
            print(f"    may cite the business page: {link['title']} ({link['url']})")
        for link in plan.inbound_links:
            print(f"    link from (add by hand once live): {link['title']} ({link['url']})")
        for note in plan.seo.get("notes") or []:
            print(f"    seo note: {note}")
    if result.skipped:
        print(f"\n{len(result.skipped)} idea(s) skipped:")
        for s in result.skipped:
            print(f"  - {s['title']}: {s['reason']}" + (f" ({s['duplicate_of']})" if s["duplicate_of"] else ""))
    if result.log_path:
        print(f"\nDecision log (what it read, decided and skipped): {result.log_path}")


def _max_requests_per_run() -> int:
    """MAX_REQUESTS_PER_RUN (default 25; 0 = unlimited)."""
    raw = os.environ.get("MAX_REQUESTS_PER_RUN", "").strip()
    return max(0, int(raw)) if raw.isdigit() else 25


@contextmanager
def _no_lock():
    yield


def _log_summary(records: list[ExecutionRecord]) -> None:
    if not records:
        logger.info("Batch finished: nothing to process.")
        return
    counts: dict[str, int] = {}
    for r in records:
        counts[r.status] = counts.get(r.status, 0) + 1
    cost = sum(r.cost_usd for r in records)
    logger.info(
        "Batch finished: %d execution(s) %s, total $%.4f",
        len(records),
        ", ".join(f"{k}={v}" for k, v in sorted(counts.items())),
        cost,
    )


def list_failed() -> list[dict[str, str]]:
    """Rows that need attention: FAILED or waiting for an automatic retry."""
    ws = get_worksheet()
    rows = ws.get_all_values()
    out = []
    for row_idx in range(2, len(rows) + 1):
        row = rows[row_idx - 1]
        get = lambda k, row=row: row[COLUMNS[k]].strip() if COLUMNS[k] < len(row) else ""  # noqa: E731
        status = get("status").upper()
        if status in {Status.FAILED.value, Status.NEEDS_RESEARCH.value, Status.RETRY_REQUIRED.value, "RETRY"}:
            out.append({
                "row": str(row_idx),
                "status": status,
                "request_id": get("request_id"),
                "attempts": get("attempts"),
                "title": get("topic")[:50],
                "error": get("error")[:120],
            })
    return out


def new_client_poll_seconds() -> int:
    """NEW_CLIENT_POLL_SECONDS: how often --mode scheduler looks for clients just added (default 5, 0 = off)."""
    raw = os.environ.get("NEW_CLIENT_POLL_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 5
    except ValueError:
        logger.warning("NEW_CLIENT_POLL_SECONDS=%r is not a whole number: using 5", raw)
        return 5
    return 0 if value <= 0 else max(5, min(value, 600))


class NewClientWatch:
    """Run-on-save: a client added in the admin panel starts a batch within seconds instead of at the next tick.

    Every 5 seconds (by default) it asks Supabase for active clients added after the newest one it has seen.
    A new one starts a batch at once: its site is researched, its topics planned and, with no schedule,
    its first blogs written. Only adding a client does this; editing, pausing or reactivating one
    waits for the next tick as before. If another run holds the lock, the batch is tried again on the
    next poll until one runs, so the new client is never left for the slower tick.
    """

    def __init__(self, registry_factory: Any = ClientRegistry, run: Any = None) -> None:
        self._factory = registry_factory
        self._run = run or run_batch
        self._registry: Any = None
        self._since: datetime_cls | None = None     # newest created_at seen, from the database's clock
        self._since_text = ""
        self._pending: dict[str, None] = {}       # new clients whose batch has not run yet (ordered)
        self._failing = False

    # What is watched, and how the log names it (ScheduleWatch watches schedules instead).
    _STAMP = "created_at"
    _CHECK = "New-client check"
    _WHY = "New client added"
    _WHAT = "new client"

    def _newest(self) -> str:
        return self._registry.newest_client_created_at()

    def _after(self, since: str) -> list[dict]:
        return self._registry.active_clients_created_after(since)

    def poll(self) -> None:
        try:
            if self._registry is None:
                self._registry = self._factory()
            if self._since is None:
                self._mark(self._newest() or "1970-01-01T00:00:00+00:00")
                return
            for row in self._after(self._since_text):
                self._pending[str(row["client_id"])] = None
                self._mark(str(row[self._STAMP]))
        except (RegistryError, ValueError, TypeError, KeyError) as exc:
            if not self._failing:   # once per outage, not every poll
                logger.warning("%s failed (tried again shortly): %s", self._CHECK, redact(str(exc))[:200])
            self._failing = True
            return
        if self._failing:
            logger.info("%s works again.", self._CHECK)
            self._failing = False
        if not self._pending:
            return
        if self._handle(", ".join(self._pending)):
            self._pending.clear()

    def _handle(self, names: str) -> bool:
        """Answer the pending clients; True when done (False: try again on the next poll)."""
        logger.info("%s (%s): running a batch now instead of waiting for the next tick.", self._WHY, names)
        before = _batches_started
        self._run()
        if _batches_started > before:
            return True
        logger.info("Batch for %s %s did not start (another run is active): trying again shortly.", self._WHAT, names)
        return False

    def _mark(self, created_at: str) -> None:
        when = datetime_cls.fromisoformat(created_at.replace("Z", "+00:00"))
        if self._since is None or when > self._since:
            self._since, self._since_text = when, when.isoformat()


class ScheduleWatch(NewClientWatch):
    """"Schedule blogs" in the admin panel: a schedule switched on or changed there starts a batch
    within seconds, so the content calendar is planned (slots, and a topic for each) at once
    instead of at the next tick. The blogs themselves are still written only when each slot comes.

    It watches client_schedules.effective_from, which the database moves only when the rules
    change; the pipeline's own writes (next slot, last checked) never move it, so a batch does
    not set off another. A schedule switched off starts nothing: the database closes its slots.
    """

    _STAMP = "effective_from"
    _CHECK = "Schedule check"
    _WHY = "Publishing schedule saved"
    _WHAT = "the schedule of"

    def _newest(self) -> str:
        return self._registry.newest_schedule_change()

    def _after(self, since: str) -> list[dict]:
        return self._registry.schedules_turned_on_after(since)


class ProfileWatch(NewClientWatch):
    """A content profile edited in the admin panel (niche, tone, audience, pillars, keywords or the
    website) is researched again within seconds, with the new settings as fixed facts, so the next
    topics and blogs follow it. Only the research runs here, not a batch.

    It watches clients.profile_changed_at, which only the database sets, and only when one of those
    settings changes. If another run holds the lock, it tries again on the next poll; a batch or a
    Generate blog click also researches an outdated profile first, so nothing waits on this watch.
    """

    _STAMP = "profile_changed_at"
    _CHECK = "Content profile check"
    _WHY = "Content profile changed"
    _WHAT = "the content profile of"

    def _newest(self) -> str:
        return self._registry.newest_profile_change()

    def _after(self, since: str) -> list[dict]:
        return self._registry.profiles_changed_after(since)

    def _handle(self, names: str) -> bool:
        import client_research

        try:
            with run_lock(os.environ.get("LOCK_FILE_PATH", "logs/agent.lock")):
                self._registry.list_clients(refresh=True)   # the settings as just saved
                for client_id in list(self._pending):
                    client = self._registry.get_client(client_id)
                    if client is not None and client.active:
                        logger.info("Content profile of %s changed in the admin panel: researching it again now.",
                                    client_id)
                        client_research.refresh_if_changed(client, self._registry)
        except LockHeldError:
            logger.info("Content profile update for %s waits: another run is active (trying again shortly).", names)
            return False
        except (RegistryError, ValueError, TypeError) as exc:
            logger.warning("Content profile update for %s failed (the next batch tries again): %s",
                           names, redact(str(exc))[:200])
        return True


class SlotWatch:
    """Starts a scheduled blog at its time: every NEW_CLIENT_POLL_SECONDS it asks for planned
    slots whose time has come (and is under SCHEDULER_GRACE_HOURS old). A slot not answered yet
    starts a batch at once, instead of waiting up to SCHEDULER_TICK_MINUTES for the next tick;
    the batch claims the slot and writes its blog (planning its topic first if none waits).

    Each slot is answered once. If that batch could not start it (no topic could be planned),
    the regular ticks try again, not this watch every few seconds. If another run holds the
    lock, the slot waits and the next poll tries again.
    """

    def __init__(self, registry_factory: Any = ClientRegistry, run: Any = None, clock: Any = None) -> None:
        from datetime import UTC

        self._factory = registry_factory
        self._run = run or run_batch
        self._clock = clock or (lambda: datetime_cls.now(UTC))
        self._registry: Any = None
        self._done: set[int] = set()           # slots a batch already ran for
        self._pending: dict[int, str] = {}     # due slots whose batch has not run yet -> client id
        self._failing = False

    def poll(self) -> None:
        try:
            if self._registry is None:
                self._registry = self._factory()
            now = self._clock()
            rows = self._registry.due_planned_slots(now - scheduler_grace(), now)
            due = {int(r["slot_id"]): str(r["client_id"]) for r in rows}
        except (RegistryError, ValueError, TypeError, KeyError) as exc:
            if not self._failing:   # once per outage, not every poll
                logger.warning("Due-slot check failed (tried again shortly): %s", redact(str(exc))[:200])
            self._failing = True
            return
        if self._failing:
            logger.info("Due-slot check works again.")
            self._failing = False
        self._done &= set(due)                 # forget slots that are started, missed or moved
        for sid, cid in due.items():
            if sid not in self._done:
                self._pending[sid] = cid
        self._pending = {sid: cid for sid, cid in self._pending.items() if sid in due}
        if not self._pending:
            return
        names = ", ".join(sorted(set(self._pending.values())))
        logger.info("Scheduled blog due (%s): starting it now instead of waiting for the next tick.", names)
        before = _batches_started
        self._run()
        if _batches_started > before:
            self._done.update(self._pending)
            self._pending.clear()
        else:
            logger.info("Batch for the scheduled blog of %s did not start (another run is active): trying again shortly.", names)


def start_scheduler(mode: str, daily_time: str, interval_minutes: int, run_on_start: bool) -> None:
    if mode == "scheduler":
        # Publishing schedules (TK-1523): each run fills the slots that are due, so it runs often.
        interval_minutes = scheduler_tick_minutes()
        logger.info("Starting the publishing scheduler: a batch every %d minutes (SCHEDULER_TICK_MINUTES).",
                    interval_minutes)
        schedule.every(interval_minutes).minutes.do(run_batch)
        poll = new_client_poll_seconds()
        if poll and client_registry.configured():
            watch = NewClientWatch()
            watch.poll()   # remembers the newest client now; the batch below covers everything up to here
            schedule.every(poll).seconds.do(watch.poll)
            logger.info("Run-on-save: a client added in the admin panel starts a batch within %d seconds "
                        "(NEW_CLIENT_POLL_SECONDS).", poll)
            schedule.every(poll).seconds.do(GenerateWatch().poll)
            logger.info("Generate blog: a click in the admin panel is answered within %d seconds.", poll)
            sched_watch = ScheduleWatch()
            sched_watch.poll()   # remembers the newest schedule change; the batch below covers the rest
            schedule.every(poll).seconds.do(sched_watch.poll)
            logger.info("Schedule blogs: a schedule saved in the admin panel is planned within %d seconds.", poll)
            profile_watch = ProfileWatch()
            profile_watch.poll()   # remembers the newest edit; the batch below researches older ones first
            schedule.every(poll).seconds.do(profile_watch.poll)
            logger.info("Content profile: an edit in the admin panel is researched again within %d seconds.", poll)
            schedule.every(poll).seconds.do(SlotWatch().poll)
            logger.info("Scheduled blogs: a slot's blog starts within %d seconds of its time.", poll)
        if client_registry.configured():
            import blog_actions

            blog_actions.start_thread(worker_name())
            import seo_audits

            seo_audits.start_thread(worker_name())
        import seo_jobs

        seo_jobs.start_thread(Notifier())
    elif mode == "interval":
        logger.info("Starting interval scheduler every %d minutes.", interval_minutes)
        schedule.every(interval_minutes).minutes.do(run_batch)
    else:
        logger.info("Starting daily scheduler at %s.", daily_time)
        schedule.every().day.at(daily_time).do(run_batch)

    if run_on_start:
        run_batch()

    while True:
        schedule.run_pending()
        time.sleep(1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI Content & Social Media Agent")
    parser.add_argument("--once", action="store_true", help="Run once immediately and exit")
    parser.add_argument("--mode", choices=["daily", "interval", "scheduler"], default="daily",
                        help="scheduler: run every SCHEDULER_TICK_MINUTES (5) and fill each client's schedule slots")
    parser.add_argument("--daily-time", default="09:00", help="HH:MM 24-hour time")
    parser.add_argument("--interval-minutes", type=int, default=30)
    parser.add_argument("--run-on-start", action="store_true")
    parser.add_argument(
        "--retry",
        action="append",
        metavar="REQUEST_ID_OR_ROW",
        help="Re-run a FAILED request on its existing row (repeatable), then exit",
    )
    parser.add_argument("--retry-failed", action="store_true", help="Re-run every FAILED request, then exit")
    parser.add_argument("--list-failed", action="store_true", help="List FAILED / RETRY_REQUIRED rows and exit")
    parser.add_argument(
        "--plan-topics", metavar="WEBSITE_URL", nargs="?", const="",
        help="Crawl the site, plan new non-repeating blog topics and queue them as NEW rows, then exit. "
        "Without a URL: every enabled site in the Sites tab of the sheet. Articles are always published to WP_SITE_URL",
    )
    parser.add_argument(
        "--site", metavar="WEBSITE_URL", action="append",
        help="Website to research for this run only (repeatable), with any command. "
        "Overrides the Sites tab and RESEARCH_SITE_URL",
    )
    parser.add_argument(
        "--client", metavar="CLIENT_ID", action="append",
        help="Registry client to research for this run only (repeatable), e.g. CL-0001. Needs the client registry",
    )
    parser.add_argument("--import-sites", action="store_true",
                        help="Copy the Sites tab into the client registry (admin panel), then exit")
    parser.add_argument("--add-site", metavar="WEBSITE_URL", help="Add a website to research to the Sites tab, then exit")
    parser.add_argument("--list-sites", action="store_true", help="List the websites the topic planner researches, then exit")
    parser.add_argument("--count", type=int, default=5, help="Topics to plan with --plan-topics (1-10, default 5)")
    parser.add_argument("--dry-run", action="store_true", help="With --plan-topics or --interlink: print the plan, write nothing")
    parser.add_argument(
        "--interlink", action="store_true",
        help="Add contextual internal links between the agent's related published posts, then exit",
    )
    parser.add_argument("--refresh-profile", action="store_true", help="With --plan-topics: re-crawl key pages and rebuild the site profile")
    parser.add_argument("--then-run", action="store_true", help="With --plan-topics: process the queued rows right away")
    parser.add_argument("--sync-wordpress", action="store_true",
                        help="Send approved blogs of WordPress clients to their own sites and sync their status back (TK-1527).")
    parser.add_argument("--test-wordpress", action="store_true",
                        help="Check the saved WordPress login of the --client client(s) (TK-1527).")
    parser.add_argument("--refresh-link-pools", action="store_true",
                        help="TK-1526: rebuild the internal-link pool of every active client (or each --client), "
                             "from its own website's sitemap or a crawl, then exit")
    parser.add_argument("--research-clients", action="store_true",
                        help="Research each client's website once (niche, audience, tone, content pillars and its "
                             "logo) and save it for the admin panel and planning; only what is missing, every client "
                             "or each --client (with --refresh-profile: research again), then exit")
    parser.add_argument("--check-alerts", action="store_true",
                        help="TK-1529: check every client for alerts (missed slots, failures, long reviews, low "
                             "topic queues, behind schedule), post the due ones to Discord, then exit")
    parser.add_argument("--dry-run-topic", metavar="TOPIC",
                        help="Research, write and fact-check one topic, save it under logs/dry_runs, then exit. "
                             "Writes nothing to the sheet, WordPress, the admin panel or Discord; no image")
    parser.add_argument("--keywords", default="", help="With --dry-run-topic: keywords, comma separated (first = focus)")
    parser.add_argument("--audience", default="", help="With --dry-run-topic: the audience (default: inferred)")
    parser.add_argument("--tone", default="", help="With --dry-run-topic: the tone (default: inferred)")
    parser.add_argument("--seo-jobs", action="store_true",
                        help="Sync the content index and Search Console and prepare rewrites once (docs/seo-features.md)")
    parser.add_argument("--rollback-rewrite", type=int, metavar="ID",
                        help="Put back the version a post had before rewrite ID went live")
    parser.add_argument("--recheck-published", action="store_true",
                        help="Research again and fact-check published legal, tax and government blogs (all clients, "
                             "or --client); writes reports under logs/rechecks and changes nothing, then exit")
    parser.add_argument("--limit", type=int, default=10, help="With --recheck-published: most blogs to check (1-50)")
    parser.add_argument("--migrate-statuses", action="store_true",
                        help="TK-1525: fill Sheet1's Blog Status column and move library blogs to the status "
                             "their rows imply (with --dry-run: print only), then exit")
    return parser.parse_args()


def _cli_interlink(dry_run: bool) -> int:
    from interlinker import InterlinkBusy, interlink_all
    from wp_publisher import WordPressError

    try:
        links = interlink_all(dry_run=dry_run)
    except (WordPressError, InterlinkBusy) as exc:
        print(f"error: {exc}")
        return 1
    for link in links:
        print(f"{link['source_title'][:60]!r} -> {link['target_title'][:60]!r}  anchor: {link['anchor']!r}")
    print(f"{len(links)} internal link(s) {'would be added (dry run)' if dry_run else 'added'}")
    return 0


def _cli_seo_jobs() -> int:
    import seo_jobs

    notifier = Notifier()
    lines = seo_jobs.after_publishing(notifier) + seo_jobs.run(notifier)
    print("\n".join(lines) or "Nothing to do.")
    return 2 if any(" failed: " in line or "not done (try" in line for line in lines) else 0


def _cli_rollback_rewrite(rewrite_id: int) -> int:
    import rewrites
    import seo_jobs
    from wp_publisher import WordPressError

    row = rewrites.get(rewrite_id)
    site = seo_jobs.site_for(row["host"], row["client_id"]) if row else None
    if row is None or site is None or site.login is None:
        print("error: no such rewrite, or no tested WordPress login for its site")
        return 1
    try:
        print(f"Previous version restored: {rewrites.rollback(rewrite_id, site.login)}")
    except (rewrites.RewriteError, WordPressError) as exc:
        print(f"error: {exc}")
        return 1
    return 0


def _cli_dry_run_topic(topic: str, keywords: str, audience: str, tone: str) -> int:
    import dry_run
    import research

    problems = research.startup_problems() or ([] if research.api_key() else ["TAVILY_API_KEY is not set"])
    if problems:
        print("error: " + "; ".join(problems))
        return 1
    code, data = dry_run.run(topic.strip(), [k for k in keywords.split(",") if k.strip()], generate=_generate,
                             audience=audience.strip(), tone=tone.strip())
    dry_run.print_summary(data)
    return code


def _cli_recheck_published(client_ids: list[str], limit: int) -> int:
    import recheck
    import research

    if not client_registry.configured():
        print("error: --recheck-published needs the client registry (SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)")
        return 1
    if not research.api_key():
        print("error: TAVILY_API_KEY is not set")
        return 1
    if not 1 <= limit <= 50:
        print("error: --limit must be from 1 to 50")
        return 1
    code, results, folder = recheck.run(ClientRegistry(), client_ids, limit)
    recheck.print_results(results, folder)
    return code


def _cli_retry(identifiers: list[str]) -> int:
    rows: set[int] = set()
    for ident in identifiers:
        try:
            row, request_id, previous = request_retry(ident, requested_by="CLI")
        except (LookupError, ValueError) as exc:
            print(f"skip {ident}: {exc}")
            continue
        print(f"queued row {row} ({request_id or 'no request id'}), was {previous}")
        rows.add(row)
    if not rows:
        return 1
    records = run_batch(only_rows=rows)
    for r in records:
        print(f"row {r.sheet_row} {r.request_id} {r.execution_id}: {r.status}" + (f" ({r.error_message[:120]})" if r.error_message else ""))
    return 0 if records and all(r.status == Status.COMPLETED.value for r in records) else 2


if __name__ == "__main__":
    args = parse_args()
    if args.site:
        from site_crawler import CrawlError, normalize_site_url

        try:
            _cli_sites[:] = list(dict.fromkeys(normalize_site_url(u) for u in args.site))
        except CrawlError as exc:
            raise SystemExit(f"error: {exc}") from None
        print("Research website(s) for this run: " + ", ".join(_cli_sites))
    if args.client:
        bad = [c for c in args.client if not client_registry.CLIENT_ID_RE.match(c.strip().upper())]
        if bad:
            raise SystemExit(f"error: not a client ID: {', '.join(bad)} (expected e.g. CL-0001)")
        if not client_registry.configured():
            raise SystemExit("error: --client needs the client registry (SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)")
        _cli_clients[:] = list(dict.fromkeys(c.strip().upper() for c in args.client))
        print("Client(s) for this run: " + ", ".join(_cli_clients))
    if args.seo_jobs:
        raise SystemExit(_cli_seo_jobs())
    if args.rollback_rewrite is not None:
        raise SystemExit(_cli_rollback_rewrite(args.rollback_rewrite))
    if args.recheck_published:
        raise SystemExit(_cli_recheck_published(list(_cli_clients), args.limit))
    if args.dry_run_topic:
        raise SystemExit(_cli_dry_run_topic(args.dry_run_topic, args.keywords, args.audience, args.tone))
    if args.import_sites:
        raise SystemExit(_cli_import_sites())
    if args.add_site:
        raise SystemExit(_cli_add_site(args.add_site))
    if args.list_sites:
        raise SystemExit(_cli_list_sites())
    if args.plan_topics is not None:
        raise SystemExit(_cli_plan_topics(args.plan_topics, args.count, args.dry_run, args.refresh_profile, args.then_run))
    if args.interlink:
        raise SystemExit(_cli_interlink(args.dry_run))
    if args.refresh_link_pools:
        raise SystemExit(_cli_refresh_link_pools(list(_cli_clients)))
    if args.research_clients:
        raise SystemExit(_cli_research_clients(list(_cli_clients), args.refresh_profile))
    if args.sync_wordpress:
        raise SystemExit(_cli_sync_wordpress())
    if args.test_wordpress:
        raise SystemExit(_cli_test_wordpress(list(_cli_clients)))
    if args.migrate_statuses:
        raise SystemExit(_cli_migrate_statuses(args.dry_run))
    if args.check_alerts:
        raise SystemExit(_cli_check_alerts())
    if args.list_failed:
        failed = list_failed()
        for f in failed:
            print(f"row {f['row']:>4}  {f['status']:<15} {f['request_id']:<17} attempts={f['attempts'] or 0}  {f['title']}  | {f['error']}")
        print(f"{len(failed)} request(s) need attention")
    elif args.retry or args.retry_failed:
        idents = list(args.retry or [])
        if args.retry_failed:
            idents += [f["row"] for f in list_failed() if f["status"] == Status.FAILED.value]
        raise SystemExit(_cli_retry(idents))
    elif args.once:
        run_batch()
    else:
        start_scheduler(
            mode=args.mode,
            daily_time=args.daily_time,
            interval_minutes=args.interval_minutes,
            run_on_start=args.run_on_start,
        )