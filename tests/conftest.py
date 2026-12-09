import pytest


@pytest.fixture(autouse=True)
def _no_live_humanizer(monkeypatch):
    """The humanizer calls the LLM; tests that need it pass a fake `ask` instead."""
    monkeypatch.setenv("HUMANIZER_ENABLED", "false")
