from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit
import time
from typing import TypeVar
from collections.abc import Callable
from google.auth.exceptions import TransportError as GoogleAuthTransportError
from google.oauth2.service_account import Credentials
from gspread.client import Client
from gspread.exceptions import APIError, WorksheetNotFound
from gspread.utils import ValueInputOption, absolute_range_name, rowcol_to_a1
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
    # Quality evaluation results. Appended after created_at so the existing
    # column positions (status/decided_by/decided_at = J:L) never move.
    "quality_score",
    "quality_status",
    "revision_count",
    "quality_report",
    # Reliability fields, appended for the same reason.
    "request_id",
    "execution_id",
]

# Main worksheet layout. A-L predate the reliability work and keep their
# positions; M-S were added after them. "You" = filled in by a person.
MAIN_COLUMNS: list[tuple[str, str]] = [
    ("topic", "Blog Title / Topic"),          # A  you (required)
    ("audience", "Audience"),                 # B  you (required)
    ("tone", "Tone"),                         # C  you (required)
    ("status", "Status"),                     # D  lifecycle status
    ("blog_title", "Generated Blog Title"),   # E
    ("wp_url", "WordPress URL"),              # F
    ("linkedin", "LinkedIn Post"),            # G
    ("x", "X Post"),                          # H
    ("instagram", "Instagram Caption"),       # I
    ("error", "Error / Note"),                # J
    ("source_url", "Source Social Post URL"), # K  you (optional)
    ("quality", "Quality Score"),             # L
    ("keywords", "Keywords"),                 # M  you (required, comma-separated)
    ("website", "Website"),                   # N  you (required)
    ("request_id", "Request ID"),             # O
    ("execution_id", "Last Execution ID"),    # P
    ("attempts", "Attempts"),                 # Q
    ("updated_at", "Last Updated (UTC)"),     # R
    ("approval_status", "Approval Status"),   # S  PENDING_APPROVAL / NEEDS_REVIEW / PUBLISHED / REJECTED / EXPIRED
    ("topic_plan_id", "Topic Plan ID"),       # T  set by the topic planner (tp_...); blank for typed-in rows
    ("experience", "Our Experience / Data"),  # U  you (optional): first-hand results, numbers, opinions the post must use
    ("blog_id", "Blog ID"),                   # V  set by the topic planner: client ID + plan ID (CL-0001-tp_...)
    ("wp_post_id", "WordPress Post ID"),      # W  set with the WordPress URL when the draft is created
    ("blog_status", "Blog Status"),           # X  TK-1525: one status from D + S (Created ... Published, Failed)
]
COLUMNS: dict[str, int] = {key: i for i, (key, _) in enumerate(MAIN_COLUMNS)}


def col_letter(key: str) -> str:
    return chr(ord("A") + COLUMNS[key])


# Kept for callers that still use the letter directly.
QUALITY_COLUMN = col_letter("quality")
APPROVAL_COLUMN = col_letter("approval_status")

EXECUTION_LOG_HEADERS = [
    "execution_id",
    "request_id",
    "sheet_row",
    "attempt",
    "trigger",
    "started_at",
    "ended_at",
    "duration_s",
    "status",
    "stage_reached",
    "models",
    "llm_calls",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cost_usd",
    "wp_post_id",
    "approval_id",
    "error_stage",
    "error_kind",
    "error_retryable",
    "error_message",
]


# gspread methods worth naming in a log line, in the order they are looked for.
_SHEETS_CALLS = (
    "open_by_key", "worksheets", "add_worksheet", "worksheet", "values_batch_get", "get_all_values",
    "row_values", "append_rows", "append_row", "batch_update", "update", "add_rows", "add_cols",
)


def _describe_call(fn: Callable) -> str:
    """'append_row on Execution_Log': the gspread method a retried callable makes, and its tab.

    Read from the lambda itself (its code names, closure and defaults), so every
    call site is named in the log without spelling out a label at each one.
    """
    code = getattr(fn, "__code__", None)
    names = set(code.co_names) if code else set()
    method = next((m for m in _SHEETS_CALLS if m in names), getattr(fn, "__name__", "call"))
    values: dict[str, object] = {}
    for name, cell in zip(code.co_freevars if code else (), getattr(fn, "__closure__", None) or ()):
        try:
            values[name] = cell.cell_contents
        except ValueError:  # an unset closure cell
            pass
    candidates = list(values.values()) + list(getattr(fn, "__defaults__", None) or ())
    tab = next((v.title for v in candidates if isinstance(v, Worksheet)), None)
    if tab is None:
        tab = next((values[n] for n in ("tab", "tab_name", "audit_tab") if isinstance(values.get(n), str)), None)
    return f"{method} on {tab}" if tab else method


def _retry_sheets(fn: Callable[[], T], attempts: int = 3, base_delay: float = 0.8, what: str = "") -> T:
    """Run one Sheets call, retrying network errors and quota/server errors.

    `what` names the call in the log; it defaults to the gspread method and tab
    the callable uses (see _describe_call).
    """
    what = what or _describe_call(fn)
    last_exc: Exception | None = None
    for attempt in range(1, max(attempts, 1) + 1):
        try:
            return fn()
        except (RequestsConnectionError, RequestsTimeout, ProtocolError, OSError, APIError, GoogleAuthTransportError) as exc:
            if isinstance(exc, APIError) and exc.response.status_code not in (408, 429, 500, 502, 503, 504):
                raise
            last_exc = exc
            if attempt == attempts:
                logger.warning("Google Sheets call %s failed after %d attempts: %s", what, attempts, exc)
                raise
            if attempt == 1 and isinstance(exc, (RequestsConnectionError, ProtocolError, ConnectionResetError)):
                # Google closes keep-alive connections left idle during long
                # LLM/image steps; the first call after that fails once and the
                # reconnect succeeds. Expected, so not a warning.
                logger.info("Google Sheets connection was closed while idle (%s); reconnecting", what)
                time.sleep(base_delay)
                continue
            logger.warning(
                "Google Sheets call %s failed (attempt %d/%d): %s; retrying...",
                what,
                attempt,
                attempts,
                exc,
            )
            # Sheets quota errors (429) need a longer pause than network blips.
            delay = base_delay * attempt * (8 if isinstance(exc, APIError) else 1)
            time.sleep(delay)
    raise RuntimeError("Google Sheets call failed") from last_exc


def _resolve_creds_path() -> str:
    raw = os.environ["GOOGLE_CREDS_FILE"].strip().strip('"').strip("'")
    creds_path = Path(raw)
    if not creds_path.is_absolute():
        creds_path = _PROJECT_ROOT / creds_path
    return str(creds_path)


DEFAULT_SHEETS_TIMEOUT = 20.0


def sheets_timeout() -> float:
    """Seconds any one Sheets request may take (SHEETS_TIMEOUT_SECONDS, default 20).

    One value for connecting and for reading: urllib3 reports a stalled TLS
    handshake as "Read timed out (read timeout=<connect timeout>)", so a
    (connect, read) pair made one client log two different read timeouts.
    """
    raw = os.environ.get("SHEETS_TIMEOUT_SECONDS", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_SHEETS_TIMEOUT
    except ValueError:
        value = DEFAULT_SHEETS_TIMEOUT
    return value if 1 <= value <= 300 else DEFAULT_SHEETS_TIMEOUT


# One client per thread, reused: each new client costs a token fetch, a TLS
# handshake and a spreadsheet metadata read (~3 s), and every new connection is
# another chance to stall. Per thread because the Discord bot calls Sheets from
# worker threads and a requests session is not documented as thread-safe.
_client_cache = threading.local()


def _get_client_and_spreadsheet():
    _load_env_override(_ENV_PATH)
    creds_file = _resolve_creds_path()
    sheet_id = os.environ["GOOGLE_SHEET_ID"].strip().strip('"').strip("'")
    timeout = sheets_timeout()
    key = (creds_file, sheet_id, timeout)
    cached = getattr(_client_cache, "value", None)
    if cached and cached[0] == key:
        return cached[1], cached[2]
    creds = Credentials.from_service_account_file(creds_file, scopes=SCOPES)
    client = Client(auth=creds)
    # Without a timeout a stalled Sheets request blocks the whole run forever.
    client.set_timeout(timeout)
    spreadsheet = _retry_sheets(lambda: client.open_by_key(sheet_id), what="open spreadsheet")
    _client_cache.value = (key, client, spreadsheet)
    return client, spreadsheet


def reset_client_cache() -> None:
    """Forget this thread's Sheets client (tests, or after changing credentials)."""
    _client_cache.value = None


def get_worksheet() -> Worksheet:
    tab_name = os.environ.get("GOOGLE_WORKSHEET_NAME", "Sheet1").strip()
    _, spreadsheet = _get_client_and_spreadsheet()
    return _retry_sheets(lambda: spreadsheet.worksheet(tab_name))


def get_audit_worksheet() -> Worksheet:
    audit_tab = os.environ.get("GOOGLE_AUDIT_WORKSHEET_NAME", "Audit_Log").strip()
    _, spreadsheet = _get_client_and_spreadsheet()
    try:
        ws = _retry_sheets(lambda: spreadsheet.worksheet(audit_tab))
    except WorksheetNotFound:
        ws = _retry_sheets(
            lambda: spreadsheet.add_worksheet(title=audit_tab, rows=200, cols=len(AUDIT_HEADERS))
        )
        _retry_sheets(lambda: ws.append_row(AUDIT_HEADERS))
        return ws

    header = _retry_sheets(lambda: ws.row_values(1))
    if not header:
        _retry_sheets(lambda: ws.append_row(AUDIT_HEADERS))
    elif len(header) < len(AUDIT_HEADERS) and header == AUDIT_HEADERS[: len(header)]:
        # Sheet created before the quality columns existed: add them.
        if ws.col_count < len(AUDIT_HEADERS):
            _retry_sheets(lambda: ws.add_cols(len(AUDIT_HEADERS) - ws.col_count))
        _retry_sheets(lambda: ws.update(range_name="A1", values=[AUDIT_HEADERS], value_input_option=ValueInputOption.raw))
    return ws


def read_rows(worksheet: Worksheet) -> list[list[str]]:
    return _retry_sheets(lambda: worksheet.get_all_values())


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_main_headers(worksheet: Worksheet, rows: list[list[str]] | None = None) -> None:
    """Name any unnamed header cells for the columns the agent uses.

    Only blank header cells are written, so a person's own header text is kept.
    """
    header = (rows[0] if rows else None) or _retry_sheets(lambda: worksheet.row_values(1))
    updates = []
    for key, name in MAIN_COLUMNS:
        idx = COLUMNS[key]
        if idx >= len(header) or not header[idx].strip():
            updates.append({"range": f"{col_letter(key)}1", "values": [[name]]})
    if not updates:
        return
    if worksheet.col_count < len(MAIN_COLUMNS):
        _retry_sheets(lambda: worksheet.add_cols(len(MAIN_COLUMNS) - worksheet.col_count))
    # Fresh copies each attempt: gspread rewrites each range in place, so a
    # retry after a timeout would otherwise send 'Sheet1'!'Sheet1'!D16.
    _retry_sheets(lambda: worksheet.batch_update([dict(d) for d in updates], value_input_option=ValueInputOption.raw))


def update_row_fields(worksheet: Worksheet, row_idx: int, fields: dict[str, str]) -> None:
    """Write named main-sheet fields of one row in a single API call (RAW, never formulas)."""
    if not fields:
        return
    from blog_status import with_sheet_status

    fields = with_sheet_status(fields)   # Blog Status (X) follows Status (D) / Approval Status (S)
    data = [
        {"range": f"{col_letter(key)}{row_idx}", "values": [[str(value)[:49000]]]}
        for key, value in fields.items()
    ]
    if worksheet.col_count < len(MAIN_COLUMNS):
        _retry_sheets(lambda: worksheet.add_cols(len(MAIN_COLUMNS) - worksheet.col_count))
    # Fresh copies each attempt: gspread rewrites each range in place, so a
    # retry after a timeout would otherwise send 'Sheet1'!'Sheet1'!D16.
    _retry_sheets(lambda: worksheet.batch_update([dict(d) for d in data], value_input_option=ValueInputOption.raw))


def find_row_by_request_id(worksheet: Worksheet, request_id: str) -> tuple[int, list[str]] | None:
    rows = read_rows(worksheet)
    idx = COLUMNS["request_id"]
    for row_idx in range(2, len(rows) + 1):
        row = rows[row_idx - 1]
        if idx < len(row) and row[idx].strip() == request_id:
            return row_idx, row
    return None


RETRYABLE_BY_PERSON = {"FAILED", "RETRY_REQUIRED", "NEEDS_RESEARCH", "ERROR"}


def request_retry(identifier: str, requested_by: str = "manual") -> tuple[int, str, str]:
    """Queue a failed request for another run on the same row.

    identifier is a Request ID (req_...) or a sheet row number. Sets the
    status to RETRY, which the next run picks up with a fresh attempt
    budget and the same Request ID. Returns (row, request_id, previous_status).
    """
    ws = get_worksheet()
    ident = identifier.strip()
    if ident.isdigit():
        row_idx = int(ident)
        rows = read_rows(ws)
        if row_idx < 2 or row_idx > len(rows):
            raise LookupError(f"Row {row_idx} does not exist")
        row = rows[row_idx - 1]
    else:
        found = find_row_by_request_id(ws, ident)
        if not found:
            raise LookupError(f"No row has Request ID {ident}")
        row_idx, row = found
    status_idx, rid_idx = COLUMNS["status"], COLUMNS["request_id"]
    status = row[status_idx].strip().upper() if status_idx < len(row) else ""
    request_id = row[rid_idx].strip() if rid_idx < len(row) else ""
    if status not in RETRYABLE_BY_PERSON:
        raise ValueError(f"Row {row_idx} is {status or 'empty'}; only FAILED, NEEDS_RESEARCH or RETRY_REQUIRED requests can be retried")
    update_row_fields(
        ws,
        row_idx,
        {"status": "RETRY", "updated_at": utc_now_iso(), "error": f"Retry requested by {requested_by}"[:300]},
    )
    return row_idx, request_id, status


def get_execution_log_worksheet() -> Worksheet:
    tab = os.environ.get("GOOGLE_EXECUTION_LOG_WORKSHEET_NAME", "Execution_Log").strip()
    _, spreadsheet = _get_client_and_spreadsheet()
    try:
        ws = _retry_sheets(lambda: spreadsheet.worksheet(tab))
    except WorksheetNotFound:
        ws = _retry_sheets(
            lambda: spreadsheet.add_worksheet(title=tab, rows=500, cols=len(EXECUTION_LOG_HEADERS))
        )
        _retry_sheets(lambda: ws.append_row(EXECUTION_LOG_HEADERS))
        return ws
    if not _retry_sheets(lambda: ws.row_values(1)):
        _retry_sheets(lambda: ws.append_row(EXECUTION_LOG_HEADERS))
    return ws


_exec_ws_cache: dict[str, Worksheet] = {}


def get_link_suggestions_worksheet() -> Worksheet:
    from link_suggestions import HEADERS

    tab = os.environ.get("GOOGLE_LINK_SUGGESTIONS_WORKSHEET_NAME", "Link_Suggestions").strip()
    _, spreadsheet = _get_client_and_spreadsheet()
    try:
        ws = _retry_sheets(lambda: spreadsheet.worksheet(tab))
    except WorksheetNotFound:
        ws = _retry_sheets(lambda: spreadsheet.add_worksheet(title=tab, rows=500, cols=len(HEADERS)))
    if not _retry_sheets(lambda: ws.row_values(1)):
        _retry_sheets(lambda: ws.append_row(HEADERS))
    return ws


def append_link_suggestions(rows: list[list[str]]) -> None:
    """Internal link suggestions (link_suggestions.py), written RAW: never formulas."""
    ws = get_link_suggestions_worksheet()
    known = set(_retry_sheets(lambda: ws.col_values(1)))      # a retry after a lost answer adds nothing twice
    rows = [r for r in rows if r[0] not in known]
    if rows:
        _retry_sheets(lambda: ws.append_rows(rows, value_input_option="RAW"))


def set_link_suggestion_status(suggestion_id: int, status: str, actor: str) -> None:
    from link_suggestions import HEADERS

    ws = get_link_suggestions_worksheet()
    ids = _retry_sheets(lambda: ws.col_values(1))
    if str(suggestion_id) not in ids:
        raise ValueError(f"suggestion {suggestion_id} is not in the sheet")
    row = ids.index(str(suggestion_id)) + 1
    for name, value in (("Status", status), ("Decided By", actor[:200])):
        column = HEADERS.index(name) + 1
        _retry_sheets(lambda col=column, v=value: ws.update_cell(row, col, v))


def append_execution_log(record: dict) -> None:
    """Mirror one execution record into the Execution_Log worksheet."""
    ws = _exec_ws_cache.get("ws")
    if ws is None:
        ws = get_execution_log_worksheet()
        _exec_ws_cache["ws"] = ws
    row = [str(record.get(h, "") if record.get(h) is not None else "")[:5000] for h in EXECUTION_LOG_HEADERS]
    _retry_sheets(lambda: ws.append_row(row))


# ---------------------------------------------------------------------------
# Topic planner: queued rows + the Topic_Plans record of every planned topic
# ---------------------------------------------------------------------------
TOPIC_PLAN_HEADERS = [
    "plan_id",
    "website",
    "created_at",
    "status",
    "sheet_row",
    "title",
    "focus_keyword",
    "secondary_keywords",
    "audience",
    "tone",
    "search_intent",
    "pillar",
    "meta_title",
    "meta_description",
    "slug",
    "outline",
    "internal_links",
    "inbound_link_suggestions",
    "related_planned",
    "seo_notes",
    "plan_json",
    # Appended later; existing sheets get them added (see get_topic_plan_worksheet).
    "research_site",
    "business_links",
    "client_id",     # registry client (CL-0001)
    "blog_id",       # CL-0001-tp_...: links this plan to its Sheet1 row (Blog ID column) and the blogs table
]


def _topic_plan_base() -> str:
    return os.environ.get("GOOGLE_TOPIC_PLAN_WORKSHEET_NAME", "Topic_Plans").strip() or "Topic_Plans"


def _host(url: str) -> str:
    value = (url or "").strip()
    try:
        host = (urlsplit(value if "://" in value else f"https://{value}").hostname or "").lower()
    except ValueError:
        return ""
    return host.removeprefix("www.")


def topic_plan_tab_name(site: str = "") -> str:
    """The worksheet holding one researched website's plans: "Topic_Plans - letmecheck.ai".

    No site: the shared "Topic_Plans" tab (older plans were all written there).
    """
    host = re.sub(r"[\[\]:*?/\']", "_", _host(site))
    return f"{_topic_plan_base()} - {host}"[:100] if host else _topic_plan_base()


def plan_site(plan: dict) -> str:
    """The website a plan was researched from (its research_site, else the site it was planned for)."""
    return str(plan.get("research_site") or plan.get("website") or "")


def get_topic_plan_worksheet(site: str = "", create: bool = True) -> Worksheet | None:
    """The topic-plan tab of one website (see topic_plan_tab_name); None when missing and create=False."""
    tab = topic_plan_tab_name(site)
    _, spreadsheet = _get_client_and_spreadsheet()
    try:
        ws = _retry_sheets(lambda: spreadsheet.worksheet(tab))
    except WorksheetNotFound:
        if not create:
            return None
        ws = _retry_sheets(lambda: spreadsheet.add_worksheet(title=tab, rows=200, cols=len(TOPIC_PLAN_HEADERS)))
        _retry_sheets(lambda: ws.append_row(TOPIC_PLAN_HEADERS, value_input_option=ValueInputOption.raw))
        return ws
    header = _retry_sheets(lambda: ws.row_values(1))
    if not header:
        _retry_sheets(lambda: ws.append_row(TOPIC_PLAN_HEADERS, value_input_option=ValueInputOption.raw))
    elif len(header) < len(TOPIC_PLAN_HEADERS) and header == TOPIC_PLAN_HEADERS[: len(header)]:
        if ws.col_count < len(TOPIC_PLAN_HEADERS):
            _retry_sheets(lambda: ws.add_cols(len(TOPIC_PLAN_HEADERS) - ws.col_count))
        _retry_sheets(lambda: ws.update(range_name="A1", values=[TOPIC_PLAN_HEADERS], value_input_option=ValueInputOption.raw))
    return ws


def topic_plan_row(plan: dict) -> list[str]:
    seo = plan.get("seo") or {}
    outline = " | ".join(
        o.get("h2", "") + (f" > {'; '.join(o.get('h3') or [])}" if o.get("h3") else "")
        for o in seo.get("outline") or []
    )
    values = {
        "plan_id": plan.get("plan_id", ""),
        "website": plan.get("website", ""),
        "created_at": plan.get("created_at", ""),
        "status": plan.get("status", ""),
        # Row numbers clashed between sites (two plans both "row 32"), so plans link to
        # Sheet1 by blog_id / plan_id only. The column stays for older rows' sake.
        "sheet_row": "",
        "title": plan.get("title", ""),
        "focus_keyword": plan.get("focus_keyword", ""),
        "secondary_keywords": ", ".join(plan.get("secondary_keywords") or []),
        "audience": plan.get("audience", ""),
        "tone": plan.get("tone", ""),
        "search_intent": plan.get("search_intent", ""),
        "pillar": plan.get("pillar", ""),
        "meta_title": seo.get("meta_title", ""),
        "meta_description": seo.get("meta_description", ""),
        "slug": seo.get("slug", ""),
        "outline": outline,
        "internal_links": "\n".join(f"{l.get('anchor') or l.get('title')} -> {l.get('url')}" for l in plan.get("internal_links") or []),
        "inbound_link_suggestions": "\n".join(f"{l.get('title')} -> {l.get('url')}" for l in plan.get("inbound_links") or []),
        "related_planned": "\n".join(f"{l.get('plan_id')}: {l.get('title')}" for l in plan.get("related_planned") or []),
        "seo_notes": " ".join(seo.get("notes") or []),
        "plan_json": json.dumps(plan, ensure_ascii=False, separators=(",", ":")),
        "research_site": plan.get("research_site", ""),
        "business_links": "\n".join(f"{l.get('title')} -> {l.get('url')}" for l in plan.get("business_links") or []),
        "client_id": plan.get("client_id", ""),
        "blog_id": plan.get("blog_id", "") or plan.get("plan_id", ""),
    }
    return [str(values[h])[:49000] for h in TOPIC_PLAN_HEADERS]


def append_topic_plans(plans: list[dict]) -> None:
    """Write each plan to its website's own tab (created the first time)."""
    by_tab: dict[str, list[dict]] = {}
    for plan in plans:
        by_tab.setdefault(plan_site(plan), []).append(plan)
    for site, group in by_tab.items():
        ws = get_topic_plan_worksheet(site)
        rows = [topic_plan_row(p) for p in group]
        _retry_sheets(lambda ws=ws, rows=rows: ws.append_rows(rows, value_input_option=ValueInputOption.raw))


def _records(ws: Worksheet | None) -> list[dict[str, str]]:
    if ws is None:
        return []
    rows = _retry_sheets(lambda: ws.get_all_values())
    if len(rows) <= 1:
        return []
    headers = rows[0]
    return [{headers[c]: (raw[c] if c < len(raw) else "") for c in range(len(headers))} for raw in rows[1:]]


_PLANNING_MAIN_KEYS = ("topic", "blog_title", "keywords", "website")
_PLANNING_PLAN_KEYS = ("plan_id", "website", "title", "focus_keyword", "research_site")


def _column(value_range: dict) -> list[str]:
    """The cells of a one-column range read with majorDimension=COLUMNS ([] when empty)."""
    values = value_range.get("values") or [[]]
    return [str(v) for v in values[0]]


def read_planning_sources() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """What the topic planner de-duplicates against, read in one request.

    Returns (main-sheet rows as {topic, blog_title, keywords, website, row},
    topic-plan records from every topic-plan tab as {plan_id, website, title,
    focus_keyword, research_site, tab}). Only those columns are read: the plan
    tabs' plan_json and the main sheet's article columns are the bulk of the
    data and the planner never needs them.

    Two calls in all: list the tabs, then one values:batchGet. Before, each
    website looked at made 3 clients and read 3 whole tabs.
    """
    _, spreadsheet = _get_client_and_spreadsheet()
    titles = [ws.title for ws in _retry_sheets(lambda: spreadsheet.worksheets(), what="list tabs")]
    main_tab = os.environ.get("GOOGLE_WORKSHEET_NAME", "Sheet1").strip()
    base = _topic_plan_base()
    plan_tabs = [t for t in titles if t == base or t.startswith(f"{base} - ")]

    def col(tab: str, key: str, headers: list[str], first_row: int) -> str:
        letter = rowcol_to_a1(1, headers.index(key) + 1).rstrip("0123456789")
        return absolute_range_name(tab, f"{letter}{first_row}:{letter}")

    main_keys = [k for k, _ in MAIN_COLUMNS]
    ranges: list[str] = []
    if main_tab in titles:
        ranges += [col(main_tab, k, main_keys, 2) for k in _PLANNING_MAIN_KEYS]
    for tab in plan_tabs:   # header row included, to check the columns are where we expect
        ranges += [col(tab, k, TOPIC_PLAN_HEADERS, 1) for k in _PLANNING_PLAN_KEYS]
    if not ranges:
        return [], []
    resp = _retry_sheets(
        lambda: spreadsheet.values_batch_get(ranges, params={"majorDimension": "COLUMNS"}),
        what=f"read planning columns from {len(plan_tabs) + (main_tab in titles)} tab(s)",
    )
    columns = [_column(vr) for vr in resp.get("valueRanges") or []]
    if len(columns) != len(ranges):
        raise RuntimeError(f"Sheets returned {len(columns)} of {len(ranges)} ranges")

    main_rows: list[dict[str, str]] = []
    if main_tab in titles:
        cols, columns = columns[: len(_PLANNING_MAIN_KEYS)], columns[len(_PLANNING_MAIN_KEYS):]
        for i in range(max((len(c) for c in cols), default=0)):
            rec = {k: (c[i] if i < len(c) else "") for k, c in zip(_PLANNING_MAIN_KEYS, cols)}
            if any(v.strip() for v in rec.values()):
                main_rows.append({**rec, "row": str(i + 2)})

    plans: list[dict[str, str]] = []
    n = len(_PLANNING_PLAN_KEYS)
    for t, tab in enumerate(plan_tabs):
        cols = columns[t * n:(t + 1) * n]
        header = [c[0].strip() if c else "" for c in cols]
        if any(h and h != k for k, h in zip(_PLANNING_PLAN_KEYS, header)):   # blank: column not added yet
            # Columns moved by hand: fall back to reading this tab by its header row.
            logger.info("Topic-plan tab %s has its columns in another order; reading it whole", tab)
            ws = _retry_sheets(lambda tab=tab: spreadsheet.worksheet(tab))
            plans += [{**{k: r.get(k, "") for k in _PLANNING_PLAN_KEYS}, "tab": tab} for r in _records(ws)]
            continue
        for i in range(1, max((len(c) for c in cols), default=0)):
            rec = {k: (c[i] if i < len(c) else "") for k, c in zip(_PLANNING_PLAN_KEYS, cols)}
            if any(v.strip() for v in rec.values()):
                plans.append({**rec, "tab": tab})
    return main_rows, plans


def find_topic_plan(plan_id: str) -> dict | None:
    """A plan by id, searched in every topic-plan tab (shared and per website)."""
    _, spreadsheet = _get_client_and_spreadsheet()
    base = _topic_plan_base()
    tabs = [ws for ws in _retry_sheets(lambda: spreadsheet.worksheets())
            if ws.title == base or ws.title.startswith(f"{base} - ")]
    for ws in tabs:
        for rec in _records(ws):
            if rec.get("plan_id") == plan_id:
                try:
                    data = json.loads(rec.get("plan_json") or "")
                except ValueError:
                    return None
                return data if isinstance(data, dict) else None
    return None


# ---------------------------------------------------------------------------
# Sites: the websites the topic planner researches, one row each
# ---------------------------------------------------------------------------
# Edited by hand in the sheet: add a row to research a new site, set enabled to
# "no" to pause it. The agent only writes last_planned_at and last_result.
SITES_HEADERS = [
    "website_url",      # the site to research, e.g. https://letmecheck.ai
    "enabled",          # yes (blank = yes) / no
    "min_queue",        # optional: keep this many planned rows waiting (default TOPIC_PLANNER_MIN_QUEUE)
    "max_per_day",      # optional: cap on topics planned per 24 h (default TOPIC_PLANNER_MAX_PER_DAY)
    "notes",            # free text for people; never read by the agent
    "last_planned_at",  # written by the agent
    "last_result",      # written by the agent
]


def get_sites_worksheet() -> Worksheet:
    """The Sites tab, created with its header row the first time."""
    tab = os.environ.get("GOOGLE_SITES_WORKSHEET_NAME", "Sites").strip() or "Sites"
    _, spreadsheet = _get_client_and_spreadsheet()
    try:
        ws = _retry_sheets(lambda: spreadsheet.worksheet(tab))
    except WorksheetNotFound:
        ws = _retry_sheets(lambda: spreadsheet.add_worksheet(title=tab, rows=50, cols=len(SITES_HEADERS)))
        _retry_sheets(lambda: ws.append_row(SITES_HEADERS, value_input_option=ValueInputOption.raw))
        return ws
    if not _retry_sheets(lambda: ws.row_values(1)):
        _retry_sheets(lambda: ws.append_row(SITES_HEADERS, value_input_option=ValueInputOption.raw))
    return ws


def list_sites(worksheet: Worksheet | None = None) -> list[dict[str, str]]:
    """Every non-empty row of the Sites tab, keyed by header, plus "row" (its sheet row number).

    Columns are found by header name, so people may reorder them or add their own.
    """
    ws = worksheet or get_sites_worksheet()
    rows = _retry_sheets(lambda: ws.get_all_values())
    if len(rows) <= 1:
        return []
    headers = [h.strip().lower() for h in rows[0]]
    out = []
    for i, raw in enumerate(rows[1:], start=2):
        rec = {h: (raw[c].strip() if c < len(raw) else "") for c, h in enumerate(headers) if h}
        if rec.get("website_url"):
            rec["row"] = str(i)
            out.append(rec)
    return out


def add_site(url: str, notes: str = "") -> int:
    """Append a site to the Sites tab (enabled). Returns its row number."""
    ws = get_sites_worksheet()
    headers = [h.strip().lower() for h in _retry_sheets(lambda: ws.row_values(1))] or SITES_HEADERS
    values = {"website_url": url, "enabled": "yes", "notes": notes}
    row = [values.get(h, "") for h in headers]
    result = _retry_sheets(lambda: ws.append_row(row, value_input_option=ValueInputOption.raw))
    updated = ((result or {}).get("updates") or {}).get("updatedRange", "") if isinstance(result, dict) else ""
    match = re.search(r"(\d+)(?::[A-Z]+\d+)?$", updated)
    return int(match.group(1)) if match else 0


def update_site_fields(row: int, fields: dict[str, str], worksheet: Worksheet | None = None) -> None:
    """Write agent-owned cells (last_planned_at, last_result) on one Sites row, by header name."""
    ws = worksheet or get_sites_worksheet()
    headers = [h.strip().lower() for h in _retry_sheets(lambda: ws.row_values(1))]
    for key, value in fields.items():
        if key in headers:
            a1 = rowcol_to_a1(row, headers.index(key) + 1)
            _retry_sheets(lambda a1=a1, value=value: ws.update(
                range_name=a1, values=[[str(value)[:1000]]], value_input_option=ValueInputOption.raw
            ))


def append_main_rows(rows: list[dict[str, str]], worksheet: Worksheet | None = None) -> list[int]:
    """Write new request rows (named fields, RAW) after the last used row. Returns their row numbers.

    Callers hold the run lock, so no batch is reading row positions meanwhile.
    """
    if not rows:
        return []
    ws = worksheet or get_worksheet()
    existing = read_rows(ws)
    ensure_main_headers(ws, existing)
    start = max(len(existing), 1) + 1
    end = start + len(rows) - 1
    if ws.row_count < end:
        _retry_sheets(lambda: ws.add_rows(end - ws.row_count))
    if ws.col_count < len(MAIN_COLUMNS):
        _retry_sheets(lambda: ws.add_cols(len(MAIN_COLUMNS) - ws.col_count))
    values = [[str(r.get(key, ""))[:49000] for key, _ in MAIN_COLUMNS] for r in rows]
    last = col_letter(MAIN_COLUMNS[-1][0])
    _retry_sheets(
        lambda: ws.update(range_name=f"A{start}:{last}{end}", values=values, value_input_option=ValueInputOption.raw)
    )
    return list(range(start, end + 1))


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
    quality_score: int | str = "",
    quality_status: str = "",
    revision_count: int | str = "",
    quality_report: str = "",
    request_id: str = "",
    execution_id: str = "",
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
                str(quality_score),
                quality_status,
                str(revision_count),
                quality_report,
                request_id,
                execution_id,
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


def set_audit_draft(approval_id: str, wp_post_id: int, preview_url: str) -> bool:
    """Point a still-PENDING Audit_Log row at the WordPress draft sent later from the admin
    panel (columns C and F), so Discord's Approve finds it. True = updated."""
    found = get_audit_record(approval_id)
    if not found:
        return False
    row_idx, rec = found
    if rec.get("status", "").upper() != "PENDING":
        return False
    ws = get_audit_worksheet()
    _set_cell_raw(ws, f"C{row_idx}", str(int(wp_post_id)))
    _set_cell_raw(ws, f"F{row_idx}", preview_url)
    return True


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
    _retry_sheets(lambda: ws.update(range_name=a1, values=[[value]], value_input_option=ValueInputOption.raw))


def finalize_audit_status(
    approval_id: str,
    status: str,
    decided_by: str,
    published_url: str = "",
    sheet_approval: str = "",
) -> bool:
    """Record the decision in the Audit_Log and Sheet1's Approval Status (S).

    sheet_approval: S for an approval when it is not PUBLISHED, e.g. SENT_TO_SITE for a
    WordPress client's blog sent to its own site as a draft (TK-1527).
    """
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
            value_input_option=ValueInputOption.raw,
        )
    )

    sheet_row = int(rec["sheet_row"]) if rec.get("sheet_row", "").isdigit() else 0
    if sheet_row >= 2:
        try:
            # The approval decision has its own column (S); column D keeps
            # the processing lifecycle status (COMPLETED).
            main_ws = get_worksheet()
            if status == "APPROVED":
                fields = {"approval_status": sheet_approval or "PUBLISHED"}
                if published_url:
                    fields["wp_url"] = published_url
                update_row_fields(main_ws, sheet_row, fields)
            elif status in {"REJECTED", "EXPIRED"}:
                update_row_fields(main_ws, sheet_row, {"approval_status": status})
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

            def mark_expired(row: int = idx, at: str = now_iso):
                return ws.update(
                    range_name=f"J{row}:L{row}",
                    values=[["EXPIRED", "SYSTEM_TIMEOUT", at]],
                    value_input_option=ValueInputOption.raw,
                )

            _retry_sheets(mark_expired)
            sheet_row = int(rec["sheet_row"]) if rec.get("sheet_row", "").isdigit() else 0
            if sheet_row >= 2:
                try:
                    main_ws = get_worksheet()
                    update_row_fields(main_ws, sheet_row, {"approval_status": "EXPIRED"})
                except Exception as exc:
                    logger.warning(
                        "Audit record %s expired, but updating main sheet row %d failed: %s",
                        rec.get("approval_id"),
                        sheet_row,
                        exc,
                    )
            expired_items.append(rec)

    return expired_items