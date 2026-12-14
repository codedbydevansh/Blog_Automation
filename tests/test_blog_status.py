"""TK-1525: blog status flow (the database side is checked in admin_panel/tests/database.test.mjs)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import blog_library as bl  # noqa: E402
import blog_status as bs  # noqa: E402
import client_registry as cr  # noqa: E402
from sheets_client import COLUMNS, MAIN_COLUMNS  # noqa: E402
from test_client_registry import Resp, registry  # noqa: E402


# ---------------------------------------------------------------------------
# Today's Sheet1 values -> one status
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("life, appr, want", [
    ("COMPLETED", "PENDING_APPROVAL", ("in_review", "")),
    ("COMPLETED", "NEEDS_REVIEW", ("in_review", "needs_review")),
    ("COMPLETED", "EXPIRED", ("in_review", "expired")),
    ("COMPLETED", "PUBLISHED", ("published", "")),
    ("COMPLETED", "REJECTED", ("rejected", "")),
    ("COMPLETED", "", ("in_review", "")),
    ("NEW", "", ("created", "")),
    ("", "", ("created", "")),
    ("Pending", "", ("created", "")),               # legacy hand-typed value
    ("PROCESSING", "", ("generating", "")),
    ("CONTENT_GENERATED", "", ("generating", "")),
    ("WP_DRAFT_CREATED", "", ("draft", "")),
    ("FAILED", "", ("failed", "")),
    ("RETRY_REQUIRED", "", ("failed", "")),
    ("RETRY", "REJECTED", ("failed", "")),          # a retry was asked for: D wins over the old decision
    ("PROCESSING", "REJECTED", ("generating", "")), # being rewritten
])
def test_sheet_values_map_to_one_status(life, appr, want):
    assert bs.from_sheet(life, appr) == want


def test_labels_cover_exactly_the_ticket_statuses():
    assert list(bs.LABELS.values()) == ["Created", "Generating", "Draft", "In Review", "Approved", "Scheduled",
                                        "Published", "Rejected", "Failed"]
    assert bs.label("in_review") == "In Review" and bs.label("odd") == "odd"


def test_blog_status_column_follows_status_and_approval_writes():
    assert bs.with_sheet_status({"status": "PROCESSING"}) == {"status": "PROCESSING", "blog_status": "Generating"}
    done = bs.with_sheet_status({"status": "COMPLETED", "approval_status": "NEEDS_REVIEW"})
    assert done["blog_status"] == "In Review"
    assert bs.with_sheet_status({"approval_status": "PUBLISHED"})["blog_status"] == "Published"
    assert bs.with_sheet_status({"error": "x"}) == {"error": "x"}           # nothing status-like: untouched
    assert COLUMNS["blog_status"] == 23 and MAIN_COLUMNS[23] == ("blog_status", "Blog Status")   # column X


def test_sheet_writes_add_the_blog_status_cell(monkeypatch):
    import sheets_client as sc

    class WS:
        col_count = 30

        def __init__(self):
            self.data = []

        def batch_update(self, data, value_input_option=None):
            self.data += data

    ws = WS()
    sc.update_row_fields(ws, 5, {"status": "FAILED", "error": "boom"})
    assert {"range": "X5", "values": [["Failed"]]} in ws.data


# ---------------------------------------------------------------------------
# Pipeline outcome -> target
# ---------------------------------------------------------------------------
def test_pipeline_targets():
    done = SimpleNamespace(status="COMPLETED")
    assert bs.pipeline_target(done, {"content": {"report": {"status": "PASSED"}}}) == ("in_review", {"flag": ""})
    assert bs.pipeline_target(done, {"content": {"report": {"status": "NEEDS_REVIEW"}}}) == ("in_review", {"flag": "needs_review"})
    failed = SimpleNamespace(status="FAILED", error_stage="wordpress_draft", error_message="401 Unauthorized")
    assert bs.pipeline_target(failed) == ("failed", {"error": "wordpress_draft: 401 Unauthorized"})
    retry = SimpleNamespace(status="RETRY_REQUIRED", error_stage="", error_message="timeout")
    assert bs.pipeline_target(retry)[1]["error"] == "timeout (an automatic retry is queued)"
    assert bs.pipeline_target(SimpleNamespace(status="PROCESSING")) == ("", {})   # interrupted: left generating


# ---------------------------------------------------------------------------
# Registry call
# ---------------------------------------------------------------------------
def test_move_blog_status_sends_only_the_fields_given():
    reg = registry({("POST", "/rest/v1/rpc/move_blog_status"): Resp(200, {"steps": ["approved", "published"]})})
    out = reg.move_blog_status("CL-0001-tp_0123456789", "published", by="discord:vikas", live_url="https://x.test/a")
    body = reg._session.calls[0].json
    assert out["steps"] == ["approved", "published"]
    assert body == {"p_blog_id": "CL-0001-tp_0123456789", "p_status": "published", "p_by": "discord:vikas",
                    "p_note": "", "p_live_url": "https://x.test/a"}


def test_a_refused_move_and_a_missing_blog_are_told_apart():
    refused = registry({("POST", "/rest/v1/rpc/move_blog_status"): Resp(400, {
        "code": "23514", "message": "blog status cannot go from rejected to published"})})
    with pytest.raises(cr.BlogStatusError, match="rejected to published"):
        refused.move_blog_status("CL-0001-tp_0123456789", "published", live_url="https://x.test/a")
    missing = registry({("POST", "/rest/v1/rpc/move_blog_status"): Resp(400, {
        "code": "P0002", "message": "blog CL-0001-tp_0123456789 not found"})})
    with pytest.raises(cr.BlogNotFound):
        missing.move_blog_status("CL-0001-tp_0123456789", "generating")
    assert len(refused._session.calls) == 1        # a refusal is not retried


# ---------------------------------------------------------------------------
# Runner: Generating at the start, refused rows left alone
# ---------------------------------------------------------------------------
class MoveRegistry:
    def __init__(self, raise_with=None):
        self.moves, self.raise_with = [], raise_with

    def move_blog_status(self, blog_id, status, **kw):
        self.moves.append((blog_id, status, kw))
        if self.raise_with:
            raise self.raise_with
        return {}


def _plan(plan_id="tp_0123456789"):
    return SimpleNamespace(client_id="CL-0001", plan_id=plan_id)


def test_start_blog_marks_generating_and_stops_only_on_a_refusal():
    import runner

    req = SimpleNamespace(request_id="", row=4)
    reg = MoveRegistry()
    assert runner._start_blog(reg, _plan(), None, req) == ""
    assert reg.moves == [("CL-0001-tp_0123456789", "generating", {"by": "pipeline"})]

    published = MoveRegistry(cr.BlogStatusError("blog status cannot go from published to generating"))
    note = runner._start_blog(published, _plan(), None, req)
    assert "Not regenerated" in note and "published" in note

    for harmless in (cr.BlogNotFound("x"), cr.RegistryError("unreachable"), AttributeError("fake")):
        assert runner._start_blog(MoveRegistry(harmless), _plan(), None, req) == ""
    assert runner._start_blog(None, _plan(), None, req) == ""


def test_typed_in_rows_use_their_request_id_once_they_have_one():
    import runner

    client = SimpleNamespace(client_id="CL-0002")
    assert runner._blog_id_of(None, client, SimpleNamespace(request_id="req_abcdef123456")) == "CL-0002-req_abcdef123456"
    assert runner._blog_id_of(None, client, SimpleNamespace(request_id="")) == ""        # first run: none yet
    assert runner._blog_id_of(None, None, SimpleNamespace(request_id="req_abcdef123456")) == ""   # not a client


# ---------------------------------------------------------------------------
# Discord decisions
# ---------------------------------------------------------------------------
class DecisionRegistry(MoveRegistry):
    def __init__(self, blog=None, **kw):
        super().__init__(**kw)
        self.blog = blog

    def blog_by_request(self, request_id):
        return self.blog


def test_discord_decisions_move_the_blog():
    blog = {"blog_id": "CL-0001-tp_0123456789", "status": "in_review"}
    reg = DecisionRegistry(blog)
    assert bs.record_decision("req_abcdef123456", "APPROVED", "vikas (1)", "https://wp.test/p", registry=reg)
    assert bs.record_decision("req_abcdef123456", "REJECTED", "vikas (1)", registry=reg)
    assert bs.record_decision("req_abcdef123456", "EXPIRED", "SYSTEM_TIMEOUT", registry=reg)
    (b1, s1, k1), (_, s2, k2), (_, s3, k3) = reg.moves
    assert (b1, s1, k1["live_url"], k1["by"]) == ("CL-0001-tp_0123456789", "published", "https://wp.test/p", "discord:vikas (1)")
    assert s2 == "rejected" and k2["by"] == "discord:vikas (1)"
    assert s3 == "in_review" and k3["flag"] == "expired"


def test_discord_decisions_never_raise():
    assert not bs.record_decision("req_abcdef123456", "APPROVED", "v", registry=DecisionRegistry(None))   # not a library blog
    refused = DecisionRegistry({"blog_id": "CL-0001-tp_0123456789"}, raise_with=cr.BlogStatusError("no"))
    assert not bs.record_decision("req_abcdef123456", "REJECTED", "v", registry=refused)
    assert not bs.record_decision("", "APPROVED", "v", registry=DecisionRegistry({"blog_id": "x"}))


# ---------------------------------------------------------------------------
# Migration of existing rows
# ---------------------------------------------------------------------------
def _row(**kw):
    r = [""] * len(MAIN_COLUMNS)
    r[COLUMNS["topic"]] = "T"
    for key, value in kw.items():
        r[COLUMNS[key]] = value
    return r


class MigrationRegistry(MoveRegistry):
    def __init__(self, blogs):
        super().__init__()
        self.blogs = blogs

    def library_blogs(self, only_dirty=True, limit=200):
        assert only_dirty is False
        return self.blogs


def test_migration_fills_column_x_and_moves_blogs_without_touching_d_s_or_f():
    rows = [[h for _, h in MAIN_COLUMNS],
            _row(status="COMPLETED", approval_status="PUBLISHED", wp_url="https://wp.test/a", request_id="req_aaaaaaaaaaaa"),
            _row(status="COMPLETED", approval_status="NEEDS_REVIEW", blog_id="CL-0001-tp_0123456789"),
            _row(status="COMPLETED", approval_status="PUBLISHED", request_id="req_bbbbbbbbbbbb"),   # no URL in F
            _row(status="NEW", blog_status="Created"),
            [""] * 5]
    before = [list(r) for r in rows]
    reg = MigrationRegistry([
        {"blog_id": "CL-0001-req_aaaaaaaaaaaa", "request_id": "req_aaaaaaaaaaaa", "status": "in_review"},
        {"blog_id": "CL-0001-tp_0123456789", "request_id": "req_cccccccccccc", "status": "in_review", "review_flag": ""},
        {"blog_id": "CL-0001-req_bbbbbbbbbbbb", "request_id": "req_bbbbbbbbbbbb", "status": "in_review"},
        {"blog_id": "CL-0001-tp_aaaaaaaaaa", "request_id": "", "status": "created"},              # not on Sheet1
    ])
    written = []
    out = bs.migrate(rows, reg, write_cells=written.extend)
    assert rows == before                                            # D, S and F are never changed
    assert written == [(2, "Published"), (3, "In Review"), (4, "Published")]   # row 5 already right
    assert out["rows"] == 4 and out["by_status"] == {"Published": 2, "In Review": 1, "Created": 1}
    assert [(b, s) for b, s, _ in reg.moves] == [("CL-0001-req_aaaaaaaaaaaa", "published"), ("CL-0001-tp_0123456789", "in_review")]
    assert reg.moves[0][2]["live_url"] == "https://wp.test/a" and reg.moves[0][2]["by"] == "migration"
    assert reg.moves[1][2]["flag"] == "needs_review"
    assert out["blogs_moved"] == 2 and len(out["problems"]) == 1 and "CL-0001-req_bbbbbbbbbbbb" in out["problems"][0]


def test_migration_dry_run_writes_nothing():
    rows = [[h for _, h in MAIN_COLUMNS], _row(status="COMPLETED", approval_status="REJECTED", request_id="req_aaaaaaaaaaaa")]
    reg = MigrationRegistry([{"blog_id": "CL-0001-req_aaaaaaaaaaaa", "request_id": "req_aaaaaaaaaaaa", "status": "in_review"}])
    written = []
    out = bs.migrate(rows, reg, apply=False, write_cells=written.extend)
    assert written == [] and reg.moves == [] and out["sheet_changed"] == 1 and out["blogs_moved"] == 1


# ---------------------------------------------------------------------------
# Blog_Library columns
# ---------------------------------------------------------------------------
def test_library_row_shows_the_status_and_its_details():
    blog = {"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "client_name": "Acme", "status": "published",
            "status_changed_at": "2026-12-15T09:30:00+00:00", "status_changed_by": "panel:vikas@sts.test",
            "published_at": "2026-12-15T09:30:00+00:00", "published_url": "https://acme.test/blog/logs"}
    row = dict(zip([k for k, _ in bl.LIBRARY_COLUMNS], bl.sheet_row(blog)))
    assert row["status"] == "Published" and row["flag"] == ""
    assert row["status_changed_at"] == "2026-12-15 09:30:00" and row["status_changed_by"] == "panel:vikas@sts.test"
    assert row["published_url"] == "https://acme.test/blog/logs" and row["content_html"] == ""   # planned: no content
    failed = dict(zip([k for k, _ in bl.LIBRARY_COLUMNS], bl.sheet_row({"status": "failed", "last_error": "draft: 401"})))
    assert failed["status"] == "Failed" and failed["flag"] == "draft: 401"
    flagged = dict(zip([k for k, _ in bl.LIBRARY_COLUMNS], bl.sheet_row({"status": "in_review", "review_flag": "expired"})))
    assert flagged["flag"] == "Approval expired"
    assert bl.HEADERS[bl.STATUS_COL] == "Status" and bl.HEADERS[1] == "Client ID"   # client views filter column B


def test_status_dropdown_allows_only_the_ticket_statuses():
    rule = bl._status_dropdown(99, 500)["setDataValidation"]
    assert rule["range"]["startColumnIndex"] == bl.STATUS_COL and rule["range"]["endRowIndex"] == 500
    assert rule["rule"]["strict"] is True
    assert [v["userEnteredValue"] for v in rule["rule"]["condition"]["values"]] == list(bs.LABELS.values())


class LayoutWorksheet:
    id = 99

    def __init__(self, header):
        self.header, self.col_count, self.row_count = list(header), 17, 300
        self.written = None
        self.spreadsheet = LayoutSpreadsheet()

    def row_values(self, n):
        return self.header

    def add_cols(self, n):
        self.col_count += n

    def update(self, range_name, values, value_input_option=None):
        self.written = (range_name, values, value_input_option)


class LayoutSpreadsheet:
    def __init__(self):
        self.requests = []

    def batch_update(self, body):
        self.requests += body["requests"]

    def fetch_sheet_metadata(self, params=None):
        return {"sheets": [{"properties": {"sheetId": 99}, "filterViews": [{"filterViewId": 5}]}]}


def test_an_old_library_tab_gets_the_new_columns_and_a_full_rewrite():
    old_headers = ["Blog ID", "Client ID", "Client", "Status", "Blog Title"]   # TK-1524 layout
    ws = LayoutWorksheet(old_headers)
    sheet = bl.LibrarySheet(worksheet=ws)
    assert sheet.ensure_layout() is True
    assert ws.col_count >= len(bl.HEADERS) and ws.written == ("A1", [bl.HEADERS], "RAW")
    kinds = [next(iter(r)) for r in ws.spreadsheet.requests]
    assert "setDataValidation" in kinds and "setBasicFilter" in kinds and "updateFilterView" in kinds
    current = LayoutWorksheet(bl.HEADERS)
    assert bl.LibrarySheet(worksheet=current).ensure_layout() is False and current.written is None


def test_sync_rewrites_every_blog_after_a_layout_change():
    class Sheet(bl.LibrarySheet):
        def __init__(self):
            super().__init__(worksheet=object())
            self.rows = []

        def ensure_layout(self):
            return True

        def write(self, rows):
            self.rows += rows
            return len(rows), 0

        def ensure_client_views(self, clients):
            return 0

    class Reg:
        asked = None

        def library_blogs(self, only_dirty=True, limit=200):
            Reg.asked = (only_dirty, limit)
            return [{"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "status": "created", "revision": 1}]

        def mark_blog_mirrored(self, blog_id, revision, row_url=""):
            return True

    sheet = Sheet()
    result = bl.sync(Reg(), sheet)
    assert Reg.asked == (False, 1000) and result.updated == 1 and sheet.rows[0][bl.STATUS_COL] == "Created"
