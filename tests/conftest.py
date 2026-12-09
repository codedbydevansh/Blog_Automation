import pytest


@pytest.fixture(autouse=True)
def _no_live_humanizer(monkeypatch):
    """The humanizer calls the LLM; tests that need it pass a fake `ask` instead."""
    monkeypatch.setenv("HUMANIZER_ENABLED", "false")


@pytest.fixture(autouse=True)
def _run_logs_in_tmp(monkeypatch, tmp_path_factory):
    """Website research runs write a decision log; keep test runs out of logs/site_runs."""
    monkeypatch.setenv("SITE_RUN_LOG_DIR", str(tmp_path_factory.mktemp("site_runs")))
