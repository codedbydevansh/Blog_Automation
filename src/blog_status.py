"""Blog status flow (TK-1525): one editorial status per blog.

    Created -> Generating -> Draft -> In Review -> Approved -> Scheduled -> Published
                                       In Review -> Rejected
    Created / Generating / Draft -> Failed;  Failed / Rejected / In Review -> Generating (rewrite)

Supabase `blogs.status` is the source of truth, and the database checks every change
(public.move_blog_status, migration 20261215000000_blog_status_flow.sql): the allowed
transitions, who made each change and when (blog_status_history), the live URL for a
published blog and the time for a scheduled one. Who moves a blog:

  * the pipeline: Generating when it starts a row, In Review (flagged "needs review"
    when the quality gate failed) when it finishes, Failed with the error otherwise;
  * Discord: Approve & Publish -> Published with the live URL (a WordPress client with a
    login: Approved, then sent to its own site, TK-1527), Reject -> Rejected,
    no decision within the approval window -> stays In Review, flagged "expired";
  * the team, in the admin panel: approve, reject, schedule, mark published with the
    live URL (any platform), or step back.

Sheet1 column X
"Blog Status" shows the same status for every row, worked out from its lifecycle
Status (D) and Approval Status (S), which are kept as they are for debugging.
"""
from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

logger = logging.getLogger("blog-status")

LABELS: dict[str, str] = {
    "created": "Created",
    "generating": "Generating",
    "draft": "Draft",
    "in_review": "In Review",
    "approved": "Approved",
    "scheduled": "Scheduled",
    "published": "Published",
    "rejected": "Rejected",
    "failed": "Failed",
}
STATUSES = tuple(LABELS)
FLAG_LABELS = {"needs_review": "Needs review (quality gate)", "expired": "Approval expired"}
# A blog in one of these has its article written: the topic counts as used.
WRITTEN = frozenset({"draft", "in_review", "approved", "scheduled", "published", "rejected"})


def label(status: str) -> str:
    return LABELS.get((status or "").strip().lower(), status or "")


# ---------------------------------------------------------------------------
# Today's Sheet1 values -> the new status
# ---------------------------------------------------------------------------
_FROM_APPROVAL = {
    "PUBLISHED": ("published", ""),
    "APPROVED": ("published", ""),
    "REJECTED": ("rejected", ""),
    "EXPIRED": ("in_review", "expired"),
    "NEEDS_REVIEW": ("in_review", "needs_review"),
    "PENDING_APPROVAL": ("in_review", ""),
    "PENDING": ("in_review", ""),
    # A WordPress client's blog (TK-1527): approved and sent to its own site, then scheduled there.
    "SENT_TO_SITE": ("approved", ""),
    "SCHEDULED": ("scheduled", ""),
}
_FROM_LIFECYCLE = {
    "": "created",
    "NEW": "created",
    "READY": "created",
    "PROCESSING": "generating",
    "CONTENT_GENERATED": "generating",
    "WP_DRAFT_CREATED": "draft",
    "COMPLETED": "in_review",
    "FAILED": "failed",
    "NEEDS_RESEARCH": "failed",   # too few current sources; the error says so
    "RETRY_REQUIRED": "failed",   # waiting for its automatic retry
    "RETRY": "failed",            # a person asked for a retry; the next run picks it up
}


def from_sheet(lifecycle: str, approval: str = "") -> tuple[str, str]:
    """(status, review flag) for a Sheet1 row from its Status (D) and Approval Status (S).

    The approval decision wins once there is one; a row being rewritten (D shows the
    pipeline at work again) follows D.
    """
    life = (lifecycle or "").strip().upper()
    appr = (approval or "").strip().upper()
    if appr in _FROM_APPROVAL and life in ("", "COMPLETED"):
        return _FROM_APPROVAL[appr]
    if life in _FROM_LIFECYCLE:
        return _FROM_LIFECYCLE[life], ""
    # Legacy values typed by hand (e.g. "Pending", "Retry"): see reliability.trigger_for_status.
    from reliability import Trigger, trigger_for_status

    trig = trigger_for_status(life)
    if trig is Trigger.NEW:
        return "created", ""
    if trig is not None:
        return ("generating", "") if trig is Trigger.RESUME else ("failed", "")
    return "created", ""


def sheet_label(lifecycle: str, approval: str = "") -> str:
    """The Blog Status cell (Sheet1 column X) for these D and S values."""
    return label(from_sheet(lifecycle, approval)[0])


def with_sheet_status(fields: dict[str, str], current: dict[str, str] | None = None) -> dict[str, str]:
    """`fields` plus the Blog Status (X) they imply, when they set Status or Approval Status.

    current: the row's other values ({"status", "approval_status"}) when only one is written.
    """
    if "blog_status" in fields or not ({"status", "approval_status"} & fields.keys()):
        return fields
    cur = current or {}
    # from_sheet ignores the approval value while D shows the pipeline at work, so an
    # unknown current Approval Status only matters for a COMPLETED row written alone.
    life = fields.get("status", cur.get("status", "COMPLETED"))
    appr = fields.get("approval_status", cur.get("approval_status", ""))
    return {**fields, "blog_status": sheet_label(life, appr)}


# ---------------------------------------------------------------------------
# Pipeline outcome -> the new status
# ---------------------------------------------------------------------------
def pipeline_target(record: Any, state: dict | None = None) -> tuple[str, dict]:
    """(status, move_blog_status keywords) for a finished execution; ("", {}) = leave it.

    COMPLETED -> in_review (flagged needs_review when the quality gate did not pass);
    FAILED / RETRY_REQUIRED -> failed with the error. An interrupted run stays generating.
    """
    status = str(getattr(record, "status", "") or "").upper()
    if status == "COMPLETED":
        report = ((state or {}).get("content") or {}).get("report") if isinstance(state, dict) else None
        passed = not (isinstance(report, dict) and str(report.get("status") or "").upper() == "NEEDS_REVIEW")
        return "in_review", {"flag": "" if passed else "needs_review"}
    if status in ("FAILED", "RETRY_REQUIRED", "NEEDS_RESEARCH"):
        stage = str(getattr(record, "error_stage", "") or "")
        msg = str(getattr(record, "error_message", "") or getattr(record, "error_kind", "") or "unknown error")
        prefix = f"{stage}: " if stage else ""
        suffix = " (an automatic retry is queued)" if status == "RETRY_REQUIRED" else ""
        return "failed", {"error": f"{prefix}{msg}{suffix}"[:2000]}
    return "", {}


# ---------------------------------------------------------------------------
# Best-effort moves for the pipeline and the Discord bot
# ---------------------------------------------------------------------------
def move(registry, blog_id: str, status: str, **kwargs) -> bool:
    """move_blog_status, never raising: True = done (or nothing to do). A refused move is
    logged as a warning: the blog keeps its status and the next sync shows that."""
    from client_registry import BlogNotFound

    try:
        registry.move_blog_status(blog_id, status, **kwargs)
        return True
    except BlogNotFound:
        return False
    except Exception as exc:  # noqa: BLE001 - best effort: the row and the Audit_Log keep the outcome
        logger.warning("Blog %s not moved to %s: %s", blog_id, label(status), exc)
        return False


class CardCheck(NamedTuple):
    """May this Discord card approve its blog? problem: why not ('' = it may). The rest is None/'' for a
    blog that is not in the library (no database behind it)."""
    problem: str = ""
    version: int | None = None      # the text_version the approval covers
    blog_id: str = ""
    status: str = ""


CLOCK_SLACK = timedelta(minutes=5)   # generated_at is this computer's clock, the card's time Discord's


def _time(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def check_card(request_id: str, card_at: datetime | None, registry=None) -> CardCheck:
    """An approver on Discord read the text the card was made from. When the blog changed after that (an edit
    in the panel, a new writing), or needs a written reason, it is approved on its page in the admin panel."""
    import client_registry

    if not request_id or (registry is None and not client_registry.configured()):
        return CardCheck()
    try:
        blog = (registry or client_registry.ClientRegistry()).approval_state(request_id)
    except client_registry.RegistryError as exc:
        logger.warning("Could not check the blog of %s before its approval: %s", request_id, exc)
        return CardCheck("Could not check whether the article changed since this card was posted (blog library error). "
                         "Nothing was approved; try again in a moment.")
    if not blog:
        return CardCheck()
    blog_id = str(blog.get("blog_id") or "")
    base = os.environ.get("ADMIN_PANEL_URL", "").strip().rstrip("/")
    where = f"on its page in the admin panel: {base}/#/blog/{blog_id}" if base else f"on its page in the admin panel ({blog_id})"
    problem = ""
    if blog.get("status") == "in_review":
        edits = [t for t in (_time(blog.get("edited_at")), _time(blog.get("image_edited_at"))) if t]
        written = _time(blog.get("generated_at"))
        if card_at is None or any(t > card_at for t in edits) or (written and written - CLOCK_SLACK > card_at):
            problem = f"The article changed after this card was posted. Nothing was approved: read it and approve it {where}"
        elif blog.get("approval_needs_reason") is not False:
            problem = ("This article failed its checks or was never fact-checked, so approving it needs a written reason. "
                       f"Nothing was approved: do it {where}")
    version = blog.get("text_version")
    return CardCheck(problem, int(version) if version is not None else None, blog_id, str(blog.get("status") or ""))


def record_decision(request_id: str, decision: str, actor: str, live_url: str = "", registry=None,
                    version: int | None = None) -> bool:
    """Apply a Discord decision (APPROVED / REJECTED / EXPIRED) to the request's blog, if it
    is in the blog library. Best effort: the Audit_Log stays the record of the decision.
    version: the text_version an approval covers (check_card)."""
    import client_registry

    if not request_id or (registry is None and not client_registry.configured()):
        return False
    try:
        reg = registry or client_registry.ClientRegistry()
        blog = reg.blog_by_request(request_id)
    except client_registry.RegistryError as exc:
        logger.warning("Could not look up the blog of %s for its %s decision: %s", request_id, decision, exc)
        return False
    if not blog:
        return False
    by = f"discord:{actor}"[:200]
    d = (decision or "").upper()
    read = {} if version is None else {"version": version}
    if d == "APPROVED":
        return move(reg, blog["blog_id"], "published", by=by, live_url=live_url or None,
                    note="Approve & Publish in Discord", **read)
    if d == "APPROVED_FOR_SITE":
        # A WordPress client with a login (TK-1527): Approved, which queues it for its site.
        return move(reg, blog["blog_id"], "approved", by=by, note="Approved in Discord: sent to the client's WordPress site", **read)
    if d == "APPROVED_NO_DRAFT":
        # Approved in Discord before any WordPress draft existed: nothing was published.
        return move(reg, blog["blog_id"], "approved", by=by, note="Approved in Discord (no WordPress draft yet)", **read)
    if d == "REJECTED":
        return move(reg, blog["blog_id"], "rejected", by=by, note="Rejected in Discord")
    if d == "EXPIRED":
        return move(reg, blog["blog_id"], "in_review", by=by, flag="expired",
                    note="No approval decision within the approval window")
    return False


def withdraw_site_approval(blog_id: str, actor: str, registry=None) -> bool:
    """Undo an APPROVED_FOR_SITE move whose Audit_Log update then failed (#30): back to In
    Review, which also cancels its WordPress delivery (database trigger). False = not undone."""
    import client_registry

    if not blog_id or (registry is None and not client_registry.configured()):
        return False
    try:
        reg = registry or client_registry.ClientRegistry()
    except client_registry.RegistryError as exc:
        logger.warning("Could not withdraw the approval of %s: %s", blog_id, exc)
        return False
    return move(reg, blog_id, "in_review", by=f"discord:{actor}"[:200],
                note="Approval withdrawn: the Audit_Log could not record it")


# ---------------------------------------------------------------------------
# One-off migration of existing rows: python src/runner.py --migrate-statuses [--dry-run]
# ---------------------------------------------------------------------------
def migrate(rows: list[list[str]], registry=None, *, apply: bool = True,
            write_cells=None) -> dict[str, Any]:
    """Give every Sheet1 row its Blog Status (column X) and move every library blog to the
    status its row implies. Nothing is lost: D, S and F are read, never changed.

    rows: Sheet1 values (header first). write_cells(list of (row, value)) writes column X.
    Returns counts and the problems found, for the CLI to print.
    """
    from sheets_client import COLUMNS

    def cell(row: list[str], key: str) -> str:
        i = COLUMNS[key]
        return row[i].strip() if i < len(row) else ""

    out: dict[str, Any] = {"rows": 0, "sheet_changed": 0, "by_status": {}, "blogs_moved": 0,
                           "blogs_ok": 0, "problems": []}
    x_updates: list[tuple[int, str]] = []
    wanted: dict[str, tuple[str, str, str, int]] = {}   # blog_id or request_id -> (status, flag, url, row)
    for idx, row in enumerate(rows[1:], start=2):
        if not any(str(c).strip() for c in row):
            continue
        status, flag = from_sheet(cell(row, "status"), cell(row, "approval_status"))
        out["rows"] += 1
        out["by_status"][label(status)] = out["by_status"].get(label(status), 0) + 1
        if cell(row, "blog_status") != label(status):
            x_updates.append((idx, label(status)))
        key = cell(row, "blog_id") or cell(row, "request_id")
        if key:
            wanted[key] = (status, flag, cell(row, "wp_url"), idx)
    out["sheet_changed"] = len(x_updates)
    if apply and x_updates and write_cells is not None:
        write_cells(x_updates)

    if registry is None:
        return out
    blogs = registry.library_blogs(limit=1000)
    for b in blogs:
        hit = wanted.get(str(b.get("blog_id") or "")) or wanted.get(str(b.get("request_id") or ""))
        if not hit:
            continue
        status, flag, url, row = hit
        if b.get("status") == status and (status != "in_review" or (b.get("review_flag") or "") == flag):
            out["blogs_ok"] += 1
            continue
        kwargs: dict[str, Any] = {"by": "migration", "note": f"from Sheet1 row {row}"}
        if status == "in_review":
            kwargs["flag"] = flag
        if status == "published":
            if not url.lower().startswith(("http://", "https://")):
                out["problems"].append(f"{b['blog_id']}: row {row} is published but its WordPress URL (F) is empty")
                continue
            kwargs["live_url"] = url
        if not apply:
            out["blogs_moved"] += 1
            continue
        from client_registry import RegistryError

        try:
            registry.move_blog_status(str(b["blog_id"]), status, **kwargs)
            out["blogs_moved"] += 1
        except RegistryError as exc:
            out["problems"].append(f"{b['blog_id']}: {label(b.get('status') or '')} -> {label(status)} refused: {exc}")
    return out
