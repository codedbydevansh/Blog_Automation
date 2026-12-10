import argparse
import logging
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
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

import branding

from content_evaluator import ContentRequest
from content_generator import generate_content_package
from content_reviser import run_quality_gate
from discord_approval_bot import send_discord_approval_request
from execution_log import ExecutionLogger, ExecutionRecord
from llm_client import provider_chain, reset_usage, usage_snapshot
from notifier import Notifier
from pipeline import Generated, GspreadSheet, PipelineConfig, RequestProcessor, Services
from reliability import (
    ConfigError,
    env_flag,
    Status,
    install_discord_voice_filter,
    install_log_redaction,
    trigger_for_status,
)
from request_store import RequestStore
from sheets_client import (
    COLUMNS,
    append_execution_log,
    create_audit_pending,
    get_audit_record,
    get_worksheet,
    request_retry,
)
from validation import DuplicateIndex, is_blank, parse_row, site_host
from image_generator import featured_image_enabled, generate_featured_image
from wp_publisher import (
    create_wordpress_draft,
    external_link_domains,
    related_posts,
    set_post_featured_media,
    upload_featured_image,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("content-agent")
install_log_redaction()
install_discord_voice_filter()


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


def preflight_errors() -> list[str]:
    """Configuration problems that would fail every request.

    Found before any row is touched, so a bad .env produces one alert
    instead of burning every request's retry budget.
    """
    errors: list[str] = []
    for name in ("GOOGLE_SHEET_ID", "GOOGLE_CREDS_FILE", "WP_SITE_URL", "WP_USERNAME", "WP_APP_PASSWORD", "DISCORD_BOT_TOKEN"):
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
    return errors


def _generate(req) -> Generated:
    """Generation + quality gate for one request."""
    # Only the keywords actually typed in the sheet: when there are none, the
    # outline stage chooses a focus keyword (keywords_text would substitute the title).
    keywords = ", ".join(req.keywords)
    topic = req.title or keywords
    # Published posts on the site the article may link to (SEO standard: 2-5 internal links).
    candidates = related_posts(f"{topic} {keywords}".strip(), focus=req.keywords[0] if req.keywords else "")
    brief = ""
    if req.plan_id:
        # Row queued by the topic planner: its brief and planned links (key
        # service pages + related posts) steer the outline and draft.
        from topic_planner import brief_text, load_plan, merge_links, plan_link_candidates

        plan = load_plan(req.plan_id)
        if plan is None:
            logger.warning("Row %d: topic plan %s not found; generating from the row alone", req.row, req.plan_id)
        else:
            brief = brief_text(plan)
            candidates = merge_links(plan_link_candidates(plan, site_host(os.environ.get("WP_SITE_URL", ""))), candidates)
    pkg = generate_content_package(
        topic=topic,
        audience=req.audience,
        tone=req.tone,
        keywords=keywords,
        internal_links=candidates,
        brief=brief,
        experience=req.experience,
    )
    # Blank audience/tone cells get the defaults the outline stage inferred from the topic.
    request = ContentRequest(
        topic=topic,
        audience=req.audience or str(pkg.plan.get("audience") or ""),
        tone=req.tone or str(pkg.plan.get("tone") or ""),
        keywords=keywords,
        internal_links=tuple((c["title"], c["url"]) for c in candidates),
        experience=req.experience,
    )
    # Quality gate: evaluate, revise a limited number of times, and flag
    # anything that still fails. A human approves either way.
    outcome = run_quality_gate(pkg, request)
    logger.info("Row %d quality: %s", req.row, outcome.report.summary_line())
    return Generated(package=outcome.package, report=outcome.report)


def build_services() -> Services:
    images = featured_image_enabled()
    return Services(
        generate=_generate,
        create_draft=lambda title, html, request_id, featured_media, **seo_fields: create_wordpress_draft(
            title, html, request_id=request_id, featured_media=featured_media, **seo_fields
        ),
        get_audit=get_audit_record,
        create_audit=create_audit_pending,
        send_card=send_discord_approval_request,
        link_domains=external_link_domains,
        usage_reset=reset_usage,
        usage_snapshot=usage_snapshot,
        generate_image=generate_featured_image if images else None,
        upload_image=upload_featured_image if images else None,
        set_featured_media=set_post_featured_media if images else None,
        render_visual=_render_visual if visuals_enabled() else None,
        upload_visual=upload_featured_image if visuals_enabled() else None,
    )


def visuals_enabled() -> bool:
    return env_flag("VISUALS_ENABLED", True)


def _render_visual(spec: dict) -> tuple:
    from visuals import VisualSpec, render

    return render(VisualSpec.model_validate(spec))


def _sheet_log_sink():
    if os.environ.get("EXECUTION_LOG_TO_SHEET", "true").strip().lower() in {"0", "false", "no", "off"}:
        return None
    return append_execution_log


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
) -> list[ExecutionRecord]:
    """Process every eligible row once. Returns one record per execution.

    Each row runs in isolation: a failure is recorded on that row and the
    loop moves on to the next.
    """
    if load_env:
        _load_env_override(_ENV_PATH)
        _setup_file_logging()
    lock_path = os.environ.get("LOCK_FILE_PATH", "logs/agent.lock")
    notifier = notifier or Notifier()
    records: list[ExecutionRecord] = []

    try:
        with (run_lock(lock_path) if use_lock else _no_lock()):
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
            sites = research_sites() if real_sheet else []
            if auto_plan_enabled() and real_sheet and _auto_plan_topics(rows, notifier, sites):
                rows = sheet.rows()
            if len(rows) <= 1:
                logger.info("No rows found in worksheet.")
                return records
            try:
                sheet.ensure_headers(rows)
            except Exception as exc:
                logger.warning("Could not write header names: %s", exc)

            processor = RequestProcessor(
                services=services,
                sheet=sheet,
                store=store or RequestStore(),
                exec_log=exec_log or ExecutionLogger(sheet_sink=_sheet_log_sink()),
                notifier=notifier,
                config=config or PipelineConfig.from_env(),
            )
            index = DuplicateIndex.from_rows(rows)
            max_requests = _max_requests_per_run()
            deferred = 0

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
                if max_requests and len(records) >= max_requests:
                    # Bounds LLM spend per run; untouched rows wait for the next run.
                    deferred += 1
                    continue
                try:
                    with branding.for_site(brand_site_for(req, sites)):
                        records.append(processor.process(req, trigger, index))
                except Exception:
                    # process() records its own failures; this only guards the loop.
                    logger.exception("Unexpected error escaped row %d; continuing with the next row", row_idx)

            if deferred:
                logger.warning("MAX_REQUESTS_PER_RUN=%d reached; %d request(s) left for the next run", max_requests, deferred)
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
    return records


# ---------------------------------------------------------------------------
# Topic planner (src/topic_planner.py): website URL -> queued rows
# ---------------------------------------------------------------------------
@dataclass
class ResearchSite:
    """One website to research: a row of the Sites tab (row > 0) or RESEARCH_SITE_URL (row 0)."""

    url: str
    min_queue: int
    max_per_day: int
    row: int = 0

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


def research_sites(read_sheet=None) -> list[ResearchSite]:
    """The sites to research: --site on the command line, else every enabled row of
    the Sites tab, else RESEARCH_SITE_URL.

    Sites are added, paused and removed in the sheet (or passed per command), so
    .env never has to change. A Sites tab that cannot be read falls back to .env.
    """
    min_queue = _env_int("TOPIC_PLANNER_MIN_QUEUE", 3, 0, 50)
    per_day = _env_int("TOPIC_PLANNER_MAX_PER_DAY", 10, 0, 100)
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
        if req.website and site_host(req.website) != host:
            continue
        if plan_ids is not None and req.plan_id not in plan_ids:
            continue
        n += 1
    return n


def _site_note(site: ResearchSite, result: str) -> None:
    """Record the outcome on the site's Sites row (best effort)."""
    if not site.row:
        return
    try:
        from sheets_client import update_site_fields, utc_now_iso

        update_site_fields(site.row, {"last_planned_at": utc_now_iso(), "last_result": result})
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not update the Sites tab row %d: %s", site.row, exc)


def _auto_plan_topics(rows: list[list[str]], notifier: Notifier, sites: list[ResearchSite] | None = None) -> bool:
    """Top each site's queue up to its min_queue planned topics. Returns True when rows were added.

    Never fatal: a failed plan is alerted and the batch carries on with the rows it has.
    """
    from topic_planner import SheetsTopicSink, TopicRegistry, plan_topics, plans_in_last_day

    sites = research_sites() if sites is None else sites
    if not sites:
        if os.environ.get("TOPIC_PLANNER_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
            msg = "TOPIC_PLANNER_ENABLED is on but there is no website to research: add one to the Sites tab of the sheet."
            logger.error("Topic planner skipped: %s", msg)
            notifier.system_alert("Topic planner is misconfigured", msg)
        else:
            logger.info("Topic planner: no site in the Sites tab, nothing to plan")
        return False
    publish_url = publish_site_url()
    registry = TopicRegistry()
    added = False
    for site in sites:
        host = site.host
        problem = _plan_site_problem(site.url, publish_url)
        if problem:
            logger.error("Topic planner skipped %s: %s", site.url, problem)
            notifier.system_alert("Topic planner is misconfigured", problem)
            _site_note(site, f"skipped: {problem}")
            continue
        # Queued rows carry the publishing site in their Website cell. With one
        # site every waiting row counts; with several, only the rows planned from it.
        plan_ids = {p.plan_id for p in registry.plans(host)} if len(sites) > 1 else None
        waiting = _waiting_rows(rows, site_host(publish_url), plan_ids)
        if waiting >= site.min_queue:
            continue
        budget = site.max_per_day - plans_in_last_day(registry, host)
        count = min(site.min_queue - waiting, budget)
        if count <= 0:
            logger.info("Topic planner: daily cap of %d reached for %s", site.max_per_day, host)
            continue
        logger.info("Topic planner: %d row(s) waiting, planning %d more from %s", waiting, count, host)
        try:
            result = plan_topics(site.url, count, sink=SheetsTopicSink(), registry=registry, publish_url=publish_url)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Topic planning failed for %s", host)
            notifier.system_alert("Topic planner failed", f"{host}: {type(exc).__name__}: {str(exc)[:500]}")
            _site_note(site, f"failed: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        logger.info("Topic planner queued %d topic(s) for %s in row(s) %s", len(result.plans), host, result.queued_rows)
        _site_note(site, f"queued {len(result.queued_rows)} topic(s) in row(s) {', '.join(map(str, result.queued_rows)) or '-'}")
        added = added or bool(result.queued_rows)
    return added


def brand_site_for(req, sites: list[ResearchSite]) -> str:
    """The website whose logo goes on this row's featured image.

    A planned row: the site it was planned from. Otherwise: the only research
    site, when there is exactly one ('' = the usual LOGO_SITE_URL / WordPress lookup).
    """
    if req.plan_id:
        from topic_planner import load_plan

        try:
            plan = load_plan(req.plan_id)
        except Exception:  # noqa: BLE001 - the logo is never worth failing a row for
            plan = None
        if plan is not None:
            return plan.research_site or plan.website
    return sites[0].url if len(sites) == 1 else ""


def publish_site_url() -> str:
    """Where planned articles are published: always the configured WordPress site."""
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
    from topic_planner import SheetsTopicSink, TopicSink, plan_topics

    _setup_file_logging()
    sites = [ResearchSite(url, 0, 0)] if url else research_sites()
    if not sites:
        print("error: no website to research; add one with --add-site URL (the Sites tab of the sheet), or pass a URL")
        return 1
    publish_url = publish_site_url()
    queued: list[int] = []
    planned = 0
    for site in sites:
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
                    dry_run=dry_run, refresh_profile=refresh_profile, publish_url=publish_url,
                )
        except LockHeldError as exc:
            print(f"error: {exc}")
            return 1
        _print_plan(result, dry_run)
        if not dry_run:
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
    sites = research_sites()
    if not sites:
        print("No site to research. Add one: python src/runner.py --add-site https://example.com")
        return 1
    for site in sites:
        where = "--site" if _cli_sites else f"Sites row {site.row}" if site.row else "RESEARCH_SITE_URL in .env"
        print(f"{site.url:<45} min_queue={site.min_queue:<3} max_per_day={site.max_per_day:<3} ({where})")
    return 0


def _cli_add_site(url: str) -> int:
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
        if status in {Status.FAILED.value, Status.RETRY_REQUIRED.value, "RETRY"}:
            out.append({
                "row": str(row_idx),
                "status": status,
                "request_id": get("request_id"),
                "attempts": get("attempts"),
                "title": get("topic")[:50],
                "error": get("error")[:120],
            })
    return out


def start_scheduler(mode: str, daily_time: str, interval_minutes: int, run_on_start: bool) -> None:
    if mode == "interval":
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
    parser.add_argument("--mode", choices=["daily", "interval"], default="daily")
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
    return parser.parse_args()


def _cli_interlink(dry_run: bool) -> int:
    from interlinker import interlink_all
    from wp_publisher import WordPressError

    try:
        links = interlink_all(dry_run=dry_run)
    except WordPressError as exc:
        print(f"error: {exc}")
        return 1
    for link in links:
        print(f"{link['source_title'][:60]!r} -> {link['target_title'][:60]!r}  anchor: {link['anchor']!r}")
    print(f"{len(links)} internal link(s) {'would be added (dry run)' if dry_run else 'added'}")
    return 0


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
    if args.add_site:
        raise SystemExit(_cli_add_site(args.add_site))
    if args.list_sites:
        raise SystemExit(_cli_list_sites())
    if args.plan_topics is not None:
        raise SystemExit(_cli_plan_topics(args.plan_topics, args.count, args.dry_run, args.refresh_profile, args.then_run))
    if args.interlink:
        raise SystemExit(_cli_interlink(args.dry_run))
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