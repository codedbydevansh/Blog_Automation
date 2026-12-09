"""Issue #17: the planner reads Sheets once per run, with one client and one timeout, and names failed calls."""
import logging
import sys
from pathlib import Path

import pytest
from gspread.worksheet import Worksheet
from requests.exceptions import ReadTimeout

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import sheets_client as sc  # noqa: E402
import topic_planner as tp  # noqa: E402

MAIN = "Sheet1"
SHARED = "Topic_Plans"
POSH = "Topic_Plans - poshworkplace.com"
OTHER = "Topic_Plans - letmecheck.ai"


def _ws(title):
    ws = Worksheet.__new__(Worksheet)
    ws._properties = {"title": title, "sheetId": 1, "index": 0, "gridProperties": {"rowCount": 10, "columnCount": 26}}
    return ws


class FakeSpreadsheet:
    """Answers values:batchGet from per-tab column data; counts every call."""

    def __init__(self, tabs):
        self.tabs = tabs   # {title: {key: [cells...]}}; plan tabs include their header cell
        self.calls = []

    def worksheets(self):
        self.calls.append("worksheets")
        return [_ws(t) for t in self.tabs]

    def worksheet(self, title):
        self.calls.append(f"worksheet {title}")
        return _ws(title)

    def values_batch_get(self, ranges, params=None):
        self.calls.append("values_batch_get")
        assert params == {"majorDimension": "COLUMNS"}
        out = []
        for r in ranges:
            tab, a1 = r.rsplit("!", 1)
            tab = tab.strip("'")
            letter = a1.split(":")[0].rstrip("0123456789")
            col = self.tabs[tab].get(_letter_index(letter), [])
            out.append({"range": r, "values": [col]} if col else {"range": r})
        return {"valueRanges": out}


def _letter_index(letter):
    n = 0
    for ch in letter:
        n = n * 26 + ord(ch) - 64
    return n - 1


def _main(rows):
    """rows: [{key: value}] -> {column index: cells from row 2}."""
    cols = {}
    for key in sc._PLANNING_MAIN_KEYS:
        cells = [r.get(key, "") for r in rows]
        while cells and not cells[-1]:
            cells.pop()
        cols[sc.COLUMNS[key]] = cells
    return cols


def _plans(rows, headers=None):
    headers = headers or sc.TOPIC_PLAN_HEADERS
    cols = {}
    for key in sc._PLANNING_PLAN_KEYS:
        if key in headers:
            i = headers.index(key)
            cols[i] = [key] + [r.get(key, "") for r in rows]
    return cols


@pytest.fixture
def sheet(monkeypatch):
    tabs = {
        MAIN: _main([
            {"topic": "POSH Act Checklist", "keywords": "posh act checklist, x", "website": "https://www.poshworkplace.com"},
            {"topic": "Lovable Security Settings", "keywords": "lovable security", "website": "https://apt-coral-goat-21.hostingersite.com"},
            {"topic": "No site row", "keywords": "anything"},
            {"topic": "Other site", "website": "letmecheck.ai"},
        ]),
        SHARED: _plans([{"plan_id": "tp_old", "title": "Old POSH plan", "focus_keyword": "posh old",
                         "website": "https://apt-coral-goat-21.hostingersite.com", "research_site": "https://poshworkplace.com"}]),
        POSH: _plans([{"plan_id": "tp_1", "title": "POSH Training for Employees", "focus_keyword": "posh training"}]),
        OTHER: _plans([{"plan_id": "tp_2", "title": "AI detector guide", "focus_keyword": "ai detector"}]),
    }
    fake = FakeSpreadsheet(tabs)
    monkeypatch.setattr(sc, "_get_client_and_spreadsheet", lambda: (None, fake))
    monkeypatch.setenv("GOOGLE_WORKSHEET_NAME", MAIN)
    monkeypatch.setenv("GOOGLE_TOPIC_PLAN_WORKSHEET_NAME", SHARED)
    return fake


def test_planning_read_is_two_calls_and_only_the_needed_columns(sheet):
    main_rows, plans = sc.read_planning_sources()
    assert sheet.calls == ["worksheets", "values_batch_get"]
    assert [r["row"] for r in main_rows] == ["2", "3", "4", "5"]
    assert main_rows[0]["keywords"] == "posh act checklist, x"
    assert {p["plan_id"]: p["tab"] for p in plans} == {"tp_old": SHARED, "tp_1": POSH, "tp_2": OTHER}
    assert all(set(p) == {*sc._PLANNING_PLAN_KEYS, "tab"} for p in plans)   # no plan_json


def test_sink_reads_once_for_both_websites_and_filters_by_host(sheet):
    sink = tp.SheetsTopicSink()
    posh = sink.known_topics("poshworkplace.com")
    publish = sink.known_topics("apt-coral-goat-21.hostingersite.com")
    assert sheet.calls.count("values_batch_get") == 1 and sheet.calls.count("worksheets") == 1
    # A row's empty blog_title still adds its keyword (as before), hence the blank titles.
    assert {k.title for k in posh} - {""} == {"POSH Training for Employees", "Old POSH plan", "POSH Act Checklist", "No site row"}
    assert {k.title for k in publish} - {""} == {"Old POSH plan", "Lovable Security Settings", "No site row"}
    assert "AI detector guide" not in {k.title for k in posh + publish}


def test_plan_tab_with_moved_columns_is_read_whole(sheet, monkeypatch):
    moved = ["title", "plan_id", "website", "focus_keyword", "research_site"]
    sheet.tabs[OTHER] = _plans([{"plan_id": "tp_2", "title": "AI detector guide", "focus_keyword": "ai detector"}], moved)
    monkeypatch.setattr(sc, "_records", lambda ws: [{"plan_id": "tp_2", "title": "AI detector guide",
                                                     "focus_keyword": "ai detector", "plan_json": "{}"}])
    _, plans = sc.read_planning_sources()
    assert f"worksheet {OTHER}" in sheet.calls
    assert [p for p in plans if p["tab"] == OTHER] == [
        {"plan_id": "tp_2", "website": "", "title": "AI detector guide", "focus_keyword": "ai detector",
         "research_site": "", "tab": OTHER}]


def test_failed_calls_are_named(monkeypatch, caplog):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    ws = _ws("Execution_Log")

    def boom(row):
        raise ReadTimeout("Read timed out. (read timeout=20.0)")

    ws.append_row = boom   # the network call times out every time
    with caplog.at_level(logging.WARNING, logger="sheets-client"), pytest.raises(ReadTimeout):
        sc._retry_sheets(lambda: ws.append_row(["x"]))
    assert "append_row on Execution_Log failed (attempt 1/3)" in caplog.text
    assert "append_row on Execution_Log failed after 3 attempts" in caplog.text

    tab = "Topic_Plans - poshworkplace.com"
    assert sc._describe_call(lambda: FakeSpreadsheet({}).worksheet(tab)) == f"worksheet on {tab}"
    assert sc._describe_call(lambda ws=ws, rows=[]: ws.append_rows(rows)) == "append_rows on Execution_Log"
    assert sc._retry_sheets(lambda: 7, what="custom") == 7


def test_one_timeout_and_one_client_per_thread(monkeypatch):
    made = []

    class FakeClient:
        def __init__(self, auth):
            made.append(self)

        def set_timeout(self, t):
            self.timeout = t

        def open_by_key(self, key):
            return f"sheet {key}"

    monkeypatch.setattr(sc, "Client", FakeClient)
    monkeypatch.setattr(sc.Credentials, "from_service_account_file", lambda *a, **k: object())
    monkeypatch.setattr(sc, "_load_env_override", lambda p: None)
    monkeypatch.setenv("GOOGLE_CREDS_FILE", "creds.json")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "abc")
    monkeypatch.delenv("SHEETS_TIMEOUT_SECONDS", raising=False)
    sc.reset_client_cache()
    try:
        first = sc._get_client_and_spreadsheet()
        assert sc._get_client_and_spreadsheet() == first and len(made) == 1
        assert made[0].timeout == 20.0             # a single number: connect and read alike

        monkeypatch.setenv("SHEETS_TIMEOUT_SECONDS", "45")
        sc._get_client_and_spreadsheet()
        assert len(made) == 2 and made[1].timeout == 45.0
        for bad in ("0", "abc", "1000"):
            monkeypatch.setenv("SHEETS_TIMEOUT_SECONDS", bad)
            assert sc.sheets_timeout() == 20.0
    finally:
        sc.reset_client_cache()
