import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import sheets_client  # noqa: E402
from gspread.utils import absolute_range_name  # noqa: E402


class _MutatingWorksheet:
    """Mimics gspread: batch_update rewrites each range in place, and the first call times out."""

    title = "Sheet1"
    col_count = 30

    def __init__(self):
        self.calls = 0
        self.sent: list[list[str]] = []

    def batch_update(self, data, value_input_option=None):
        self.calls += 1
        for values in data:
            values["range"] = absolute_range_name(self.title, values["range"])
        self.sent.append([v["range"] for v in data])
        if self.calls == 1:
            raise requests.Timeout("Read timed out")
        return {}


def test_row_write_retried_after_timeout_keeps_valid_ranges(monkeypatch):
    monkeypatch.setattr(sheets_client.time, "sleep", lambda _s: None)
    ws = _MutatingWorksheet()
    sheets_client.update_row_fields(ws, 16, {"status": "CONTENT_GENERATED", "blog_title": "T"})
    assert ws.calls == 2
    assert ws.sent[1] == ["'Sheet1'!D16", "'Sheet1'!E16"], ws.sent


def test_google_token_refresh_timeout_is_retried(monkeypatch):
    from google.auth.exceptions import TransportError

    from reliability import classify_error

    exc = TransportError("HTTPSConnectionPool(host='oauth2.googleapis.com', port=443): Read timed out.")
    info = classify_error(exc)
    assert info.retryable and info.kind == "timeout"

    monkeypatch.setattr(sheets_client.time, "sleep", lambda _s: None)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise exc
        return "ok"

    assert sheets_client._retry_sheets(flaky) == "ok" and len(calls) == 2


def test_cost_label_combines_text_and_image():
    from pipeline import _combined_cost_label

    text = "$0.0054 (OpenRouter, 4 calls)"
    image = {"cost_usd": 0.018}
    # New checkpoints store the numbers; old ones only the label.
    assert _combined_cost_label({"content": {"usage": {"cost_usd": 0.0054, "hosted_calls": 4}}, "image": image}, text) == "$0.0234 (OpenRouter, 5 calls)"
    assert _combined_cost_label({"content": {"package": {"estimated_ai_cost": text}}, "image": image}, text) == "$0.0234 (OpenRouter, 5 calls)"
    assert _combined_cost_label({"content": {"package": {"estimated_ai_cost": "$0.00 (Local Ollama)"}}, "image": image},
                                "$0.00 (Local Ollama)") == "$0.0180 (OpenRouter, 1 call + local Ollama)"
    assert _combined_cost_label({"content": {}}, text) == text
