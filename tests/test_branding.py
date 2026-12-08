"""WordPress logo download goes through the SSRF guard."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import branding  # noqa: E402
import safe_http  # noqa: E402


def test_wordpress_logo_refuses_private_address(monkeypatch):
    monkeypatch.delenv("PLANNER_ALLOW_PRIVATE_HOSTS", raising=False)
    with pytest.raises(ValueError):
        branding._download("https://127.0.0.1/logo.png", "127.0.0.1")


def test_wordpress_logo_uses_safe_http(monkeypatch):
    monkeypatch.delenv("PLANNER_ALLOW_PRIVATE_HOSTS", raising=False)
    calls = []

    class Resp:
        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield b"png-bytes"

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return Resp()

    monkeypatch.setattr(safe_http, "get", fake_get)
    monkeypatch.setattr(branding.requests, "get", lambda *a, **k: pytest.fail("plain requests.get used"))
    assert branding._download("https://example.com/logo.png", "example.com") == b"png-bytes"
    assert calls and calls[0][1]["allow_redirects"] is False
