"""TK-1584: one log entry per line, and a per-run export that keeps UTF-8."""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import export_run_log
from reliability import RedactingFilter


def test_a_multi_line_message_becomes_one_line():
    record = logging.LogRecord("humanizer", logging.WARNING, __file__, 1,
                               "Humanize reply unusable (%s)", ("2 validation errors\nrewrites.0.rewrite\n  Field required",), None)
    RedactingFilter().filter(record)
    assert record.getMessage() == "Humanize reply unusable (2 validation errors | rewrites.0.rewrite | Field required)"


def test_the_export_keeps_utf8_and_stops_at_the_end_of_the_batch(tmp_path):
    log = tmp_path / "agent.log"
    (tmp_path / "agent.log.1").write_text("2026-12-17 10:00:00 [INFO] x: earlier batch\n", encoding="utf-8")
    log.write_text(
        "2026-12-17 10:43:59 [INFO] pipeline: [exe_abc] row 96 (new)\n"
        "2026-12-17 10:47:00 [INFO] content-reviser:   needs review: Blog · Factual accuracy\n"
        "2026-12-17 10:53:33 [INFO] pipeline: [exe_abc] req_x COMPLETED\n"
        "2026-12-17 10:53:40 [INFO] content-agent: Batch finished: 1 processed.\n"
        "2026-12-17 10:58:40 [INFO] content-agent: next batch\n", encoding="utf-8")
    out = tmp_path / "row96.log"
    assert export_run_log.main(["exe_abc", "--log", str(log), "--out", str(out)]) == 0
    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")                       # no byte-order mark
    text = raw.decode("utf-8")
    assert "Blog · Factual" in text and "Â" not in text
    assert text.splitlines()[0].endswith("row 96 (new)") and text.splitlines()[-1].endswith("1 processed.")
    assert export_run_log.main(["exe_missing", "--log", str(log), "--out", str(out)]) == 1
