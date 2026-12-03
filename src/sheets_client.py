from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import time
from typing import Callable, TypeVar
from google.oauth2.service_account import Credentials
from gspread.client import Client
from gspread.worksheet import Worksheet
from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout as RequestsTimeout
from urllib3.exceptions import ProtocolError

logger = logging.getLogger("sheets-client")

T = TypeVar("T")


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


_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ENV_PATH = _PROJECT_ROOT / ".env"
_load_env_override(_ENV_PATH)

# Sheets-only: open_by_key and all worksheet calls use the Sheets API.
# Do not add the Drive scope; it grants access to every file shared with
# the service account.
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
]

AUDIT_HEADERS = [
    "approval_id",
    "sheet_row",
    "wp_post_id",
    "blog_title",
    "source_url",
    "preview_url",
    "seo_title",
    "meta_description",
    "ai_cost",
    "status",
    "decided_by",
    "decided_at",
    "created_at",
]


def _retry_sheets(fn: Callable[[], T], attempts: int = 3, base_delay: float = 0.8) -> T:
    last_exc: Exception | None = None
    for attempt in range(1, max(attempts, 1) + 1):
        try:
            return fn()
        except (RequestsConnectionError, RequestsTimeout, ProtocolError, OSError) as exc:
            last_exc = exc
            if attempt == attempts:
                raise
            logger.warning(
                "Google Sheets call failed (attempt %d/%d): %s; retrying...",
                attempt,
                attempts,
                exc,
            )
            time.sleep(base_delay * attempt)
    raise RuntimeError("Google Sheets call failed") from last_exc


def _resolve_creds_path() -> str:
    raw = os.environ["GOOGLE_CREDS_FILE"].strip().strip('"').strip("'")
    creds_path = Path(raw)
    if not creds_path.is_absolute():
        creds_path = _PROJECT_ROOT / creds_path
    return str(creds_path)


def _get_client_and_spreadsheet():
    _load_env_override(_ENV_PATH)
    creds_file = _resolve_creds_path()
    sheet_id = os.environ["GOOGLE_SHEET_ID"].strip().strip('"').strip("'")
    creds = Credentials.from_service_account_file(creds_file, scopes=SCOPES)
    client = Client(auth=creds)
    spreadsheet = _retry_sheets(lambda: client.open_by_key(sheet_id))
    return client, spreadsheet


def get_worksheet() -> Worksheet:
    tab_name = os.environ.get("GOOGLE_WORKSHEET_NAME", "Sheet1").strip()
    _, spreadsheet = _get_client_and_spreadsheet()
    return _retry_sheets(lambda: spreadsheet.worksheet(tab_name))


def get_audit_worksheet() -> Worksheet:
    audit_tab = os.environ.get("GOOGLE_AUDIT_WORKSHEET_NAME", "Audit_Log").strip()
    _, spreadsheet = _get_client_and_spreadsheet()
    try:
        ws = _retry_sheets(lambda: spreadsheet.worksheet(audit_tab))
    except Exception:
        ws = _retry_sheets(
            lambda: spreadsheet.add_worksheet(title=audit_tab, rows=200, cols=len(AUDIT_HEADERS))
        )
        _retry_sheets(lambda: ws.append_row(AUDIT_HEADERS))
        return ws

    if not _retry_sheets(lambda: ws.row_values(1)):
        _retry_sheets(lambda: ws.append_row(AUDIT_HEADERS))
    return ws


def read_rows(worksheet: Worksheet) -> list[list[str]]:
    return _retry_sheets(lambda: worksheet.get_all_values())


def mark_processing(worksheet: Worksheet, row_idx: int) -> None:
    _retry_sheets(
        lambda: worksheet.update(
            range_name=f"D{row_idx}:J{row_idx}",
            values=[["PROCESSING", "", "", "", "", "", ""]],
        )
    )


def mark_done(
    worksheet: Worksheet,
    row_idx: int,
    blog_title: str,
    wp_url: str,
    linkedin_post: str,
    x_post: str,
    instagram_post: str,
    status: str = "PENDING_APPROVAL",
) -> None:
    _retry_sheets(
        lambda: worksheet.update(
            range_name=f"D{row_idx}:J{row_idx}",
            values=[
                [
                    status,
                    blog_title,
                    wp_url,
                    linkedin_post,
                    x_post,
                    instagram_post,
                    "",
                ]
            ],
        )
    )


def mark_error(worksheet: Worksheet, row_idx: int, error_msg: str) -> None:
    _retry_sheets(
        lambda: worksheet.update(
            range_name=f"D{row_idx}:J{row_idx}",
            values=[["ERROR", "", "", "", "", "", error_msg[:300]]],
        )
    )


def create_audit_pending(
    approval_id: str,
    sheet_row: int,
    wp_post_id: int,
    blog_title: str,
    source_url: str,
    preview_url: str,
    seo_title: str,
    meta_description: str,
    ai_cost: str,
) -> None:
    ws = get_audit_worksheet()
    now_iso = datetime.now(timezone.utc).isoformat()
    _retry_sheets(
        lambda: ws.append_row(
            [
                approval_id,
                str(sheet_row),
                str(wp_post_id),
                blog_title,
                source_url,
                preview_url,
                seo_title,
                meta_description,
                ai_cost,
                "PENDING",
                "",
                "",
                now_iso,
            ]
        )
    )


def get_audit_record(approval_id: str) -> tuple[int, dict[str, str]] | None:
    ws = get_audit_worksheet()
    rows = _retry_sheets(lambda: ws.get_all_values())
    if len(rows) <= 1:
        return None
    headers = rows[0]
    for idx in range(2, len(rows) + 1):
        raw = rows[idx - 1]
        rec = {headers[c]: (raw[c] if c < len(raw) else "") for c in range(len(headers))}
        if rec.get("approval_id") == approval_id:
            return idx, rec
    return None


def list_audit_records() -> list[dict[str, str]]:
    ws = get_audit_worksheet()
    rows = _retry_sheets(lambda: ws.get_all_values())
    if len(rows) <= 1:
        return []
    headers = rows[0]
    return [
        {headers[c]: (raw[c] if c < len(raw) else "") for c in range(len(headers))}
        for raw in rows[1:]
    ]


def _set_cell_raw(ws: Worksheet, a1: str, value: str) -> None:
    # RAW so a value can never be interpreted as a formula.
    _retry_sheets(lambda: ws.update(range_name=a1, values=[[value]]))


def finalize_audit_status(
    approval_id: str,
    status: str,
    decided_by: str,
    published_url: str = "",
) -> bool:
    found = get_audit_record(approval_id)
    if not found:
        return False
    row_idx, rec = found
    if rec.get("status", "").upper() != "PENDING":
        return False

    ws = get_audit_worksheet()
    now_iso = datetime.now(timezone.utc).isoformat()
    _retry_sheets(
        lambda: ws.update(
            range_name=f"J{row_idx}:L{row_idx}",
            values=[[status, decided_by, now_iso]],
        )
    )

    sheet_row = int(rec["sheet_row"]) if rec.get("sheet_row", "").isdigit() else 0
    if sheet_row >= 2:
        try:
            main_ws = get_worksheet()
            if status == "APPROVED":
                _set_cell_raw(main_ws, f"D{sheet_row}", "PUBLISHED")
                if published_url:
                    _set_cell_raw(main_ws, f"F{sheet_row}", published_url)
            elif status in {"REJECTED", "EXPIRED"}:
                _set_cell_raw(main_ws, f"D{sheet_row}", status)
        except Exception as exc:
            logger.warning(
                "Audit status %s recorded for %s, but updating main sheet row %d failed: %s",
                status,
                approval_id,
                sheet_row,
                exc,
            )
    return True


def expire_stale_approvals(max_age_hours: float = 72.0) -> list[dict[str, str]]:
    ws = get_audit_worksheet()
    rows = _retry_sheets(lambda: ws.get_all_values())
    if len(rows) <= 1:
        return []
    headers = rows[0]
    now = datetime.now(timezone.utc)
    expired_items: list[dict[str, str]] = []

    for idx in range(2, len(rows) + 1):
        raw = rows[idx - 1]
        rec = {headers[c]: (raw[c] if c < len(raw) else "") for c in range(len(headers))}
        if rec.get("status", "").upper() != "PENDING":
            continue
        created_str = rec.get("created_at", "")
        if not created_str:
            continue
        try:
            created_dt = datetime.fromisoformat(created_str)
            if created_dt.tzinfo is None:
                created_dt = created_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

        age_hours = (now - created_dt).total_seconds() / 3600.0
        if age_hours >= max_age_hours:
            now_iso = now.isoformat()
            _retry_sheets(
                lambda: ws.update(range_name=f"J{idx}:L{idx}", values=[["EXPIRED", "SYSTEM_TIMEOUT", now_iso]])
            )
            sheet_row = int(rec["sheet_row"]) if rec.get("sheet_row", "").isdigit() else 0
            if sheet_row >= 2:
                try:
                    main_ws = get_worksheet()
                    _set_cell_raw(main_ws, f"D{sheet_row}", "EXPIRED")
                except Exception as exc:
                    logger.warning(
                        "Audit record %s expired, but updating main sheet row %d failed: %s",
                        rec.get("approval_id"),
                        sheet_row,
                        exc,
                    )
            expired_items.append(rec)

    return expired_items