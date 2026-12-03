import argparse
import logging
import os
import time
import uuid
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

from content_generator import generate_content_package
from discord_approval_bot import send_discord_approval_request
from sheets_client import (
    create_audit_pending,
    get_worksheet,
    mark_done,
    mark_error,
    mark_processing,
    read_rows,
)
from wp_publisher import create_wordpress_draft, external_link_domains

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("content-agent")

RETRYABLE_STATUSES = {"", "PENDING", "ERROR"}


# Byte range locked on Windows. It sits past the PID text so the holder can
# still rewrite the file contents while holding the lock.
_WIN_LOCK_OFFSET = 1 << 20


def _try_lock(fd: int) -> None:
    """Take an exclusive, non-blocking OS lock on fd; raise OSError if held."""
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    if os.name == "nt":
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
            raise RuntimeError(f"Another agent run is active (lock held: {lock_path})") from None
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


def _safe_mark_error(worksheet, row_idx: int, message: str) -> None:
    try:
        mark_error(worksheet, row_idx, message)
    except Exception:
        logger.exception("Could not write ERROR status to Google Sheets for row %d", row_idx)


def run_batch() -> None:
    _load_env_override(_ENV_PATH)
    lock_path = os.environ.get("LOCK_FILE_PATH", "logs/agent.lock")

    try:
        with run_lock(lock_path):
            worksheet = get_worksheet()
            rows = read_rows(worksheet)
            if len(rows) <= 1:
                logger.info("No rows found in worksheet.")
                return

            for row_idx in range(2, len(rows) + 1):
                row = rows[row_idx - 1]
                topic = row[0].strip() if len(row) > 0 else ""
                audience = row[1].strip() if len(row) > 1 and row[1].strip() else "creators"
                tone = row[2].strip() if len(row) > 2 and row[2].strip() else "Practical and clear"
                status = row[3].strip().upper() if len(row) > 3 else ""
                source_url = row[10].strip() if len(row) > 10 and row[10].strip() else "N/A"

                if not topic or status not in RETRYABLE_STATUSES:
                    continue

                logger.info("Processing row %d (status=%r): %s", row_idx, status, topic)
                mark_processing(worksheet, row_idx)

                try:
                    pkg = generate_content_package(
                        topic=topic,
                        audience=audience,
                        tone=tone,
                        keywords=topic,
                    )
                    draft = create_wordpress_draft(
                        title=pkg.blog_title,
                        html_content=pkg.blog_html,
                    )
                    approval_id = f"apr_{uuid.uuid4().hex[:10]}"
                    create_audit_pending(
                        approval_id=approval_id,
                        sheet_row=row_idx,
                        wp_post_id=draft["post_id"],
                        blog_title=pkg.blog_title,
                        source_url=source_url,
                        preview_url=draft["preview_url"],
                        seo_title=pkg.seo_title,
                        meta_description=pkg.meta_description,
                        ai_cost=pkg.estimated_ai_cost,
                    )
                    send_discord_approval_request(
                        approval_id=approval_id,
                        wp_post_id=draft["post_id"],
                        blog_title=pkg.blog_title,
                        source_url=source_url,
                        preview_url=draft["preview_url"],
                        seo_title=pkg.seo_title,
                        meta_description=pkg.meta_description,
                        ai_cost=pkg.estimated_ai_cost,
                        link_domains=external_link_domains(pkg.blog_html),
                    )
                    mark_done(
                        worksheet=worksheet,
                        row_idx=row_idx,
                        blog_title=pkg.blog_title,
                        wp_url=draft["preview_url"],
                        linkedin_post=pkg.linkedin_post,
                        x_post=pkg.x_post,
                        instagram_post=pkg.instagram_caption,
                        status="PENDING_APPROVAL",
                    )
                    logger.info(
                        "Row %d sent for approval (%s) -> %s",
                        row_idx,
                        approval_id,
                        draft["preview_url"],
                    )
                except Exception as exc:
                    logger.exception("Failed row %d", row_idx)
                    _safe_mark_error(worksheet, row_idx, str(exc))

    except RuntimeError as lock_exc:
        logger.warning("Skipping scheduled run: %s", lock_exc)
    except Exception:
        logger.exception("Batch execution failed")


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
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.once:
        run_batch()
    else:
        start_scheduler(
            mode=args.mode,
            daily_time=args.daily_time,
            interval_minutes=args.interval_minutes,
            run_on_start=args.run_on_start,
        )