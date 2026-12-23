import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# runner loads .env (over what is set) the first time it is imported. Done here, before any test, so
# that import cannot bring real keys back after the fixtures below removed them.
import runner  # noqa: F401


@pytest.fixture(autouse=True)
def _no_live_humanizer(monkeypatch):
    """The humanizer calls the LLM; tests that need it pass a fake `ask` instead."""
    monkeypatch.setenv("HUMANIZER_ENABLED", "false")
    monkeypatch.setenv("SEO_KEYWORD_REWRITE", "false")   # the keyword paragraph fix calls the LLM too
    monkeypatch.setenv("IMAGE_ART_DIRECTION", "false")   # the image idea step calls the LLM too


@pytest.fixture(autouse=True)
def _run_logs_in_tmp(monkeypatch, tmp_path_factory):
    """Website research runs write a decision log; keep test runs out of logs/site_runs."""
    monkeypatch.setenv("SITE_RUN_LOG_DIR", str(tmp_path_factory.mktemp("site_runs")))


@pytest.fixture(autouse=True)
def _no_live_client_registry(monkeypatch):
    """Never reach a real Supabase project from tests, even with keys in .env."""
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _seo_features_local(monkeypatch, tmp_path_factory):
    """The SEO store goes to a temporary file, and the features that reach a site or a model are
    off; their own tests switch them on with fakes."""
    monkeypatch.setenv("SEO_DB_PATH", str(tmp_path_factory.mktemp("seo") / "seo.sqlite"))
    monkeypatch.setenv("SEO_CANNIBALIZATION_ENABLED", "false")
    monkeypatch.setenv("LLM_CALL_LOG_PATH", str(tmp_path_factory.mktemp("spend") / "llm_calls.jsonl"))
