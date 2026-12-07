import argparse
import logging
import os
import sys
import time
from contextlib import contextmanager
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

from content_evaluator import ContentRequest
from content_generator import generate_content_package
from content_reviser import run_quality_gate
from discord_approval_bot import send_discord_approval_request
from execution_log import ExecutionLogger, ExecutionRecord
from llm_client import provider_chain, reset_usage, usage_snapshot
from notifier import Notifier
from pipeline import Generated, GspreadSheet, PipelineConfig, RequestProcessor, Services
from reliability import ConfigError, Status, install_log_redaction, trigger_for_status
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
    set_post_featured_media,
    upload_featured_image,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("content-agent")
install_log_redaction()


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
    request = ContentRequest(topic=req.title, audience=req.audience, tone=req.tone, keywords=req.keywords_text)
    pkg = generate_content_package(
        topic=req.title,
        audience=req.audience,
        tone=req.tone,
        keywords=req.keywords_text,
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
        create_draft=lambda title, html, request_id, featured_media: create_wordpress_draft(
            title, html, request_id=request_id, featured_media=featured_media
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
    )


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
    return parser.parse_args()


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