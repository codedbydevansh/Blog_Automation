"""The model call log and the spend limits (audit S5, P5)."""
import json

import pytest

import llm_client
import llm_spend


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    llm_spend.set_context(request_id="", client_id="", stage="")
    llm_spend.start_article()
    for name in ("ARTICLE", "DAY", "CLIENT_DAY"):
        monkeypatch.delenv({"ARTICLE": "MAX_COST_PER_ARTICLE_USD", "DAY": "MAX_COST_PER_DAY_USD",
                            "CLIENT_DAY": "MAX_COST_PER_CLIENT_DAY_USD"}[name], raising=False)
    yield
    llm_spend.set_context(request_id="", client_id="", stage="")
    llm_spend.start_article()


def _lines():
    return [json.loads(x) for x in llm_spend.log_path().read_text(encoding="utf-8").splitlines()]


def test_each_call_is_logged_with_its_article_stage_and_cached_tokens():
    llm_spend.set_context(request_id="req_1", client_id="CL-0001", stage="content_generation")
    usage = {"prompt_tokens": 1000, "completion_tokens": 50, "cost": 0.01, "prompt_tokens_details": {"cached_tokens": 640}}
    llm_client.record_usage("openrouter", "m", 1000, 50, 0.01, schema="FactCheck", backend="Azure", seconds=2.5,
                            first_output_s=0.5, cached_tokens=llm_client.cached_tokens(usage))
    [row] = _lines()
    assert (row["request_id"], row["client_id"], row["stage"], row["call"]) == ("req_1", "CL-0001", "content_generation", "FactCheck")
    assert row["cached_tokens"] == 640 and row["seconds"] == 2.5 and row["started_at"] < row["at"]


@pytest.mark.parametrize("usage", [{}, {"prompt_tokens_details": None}, {"prompt_tokens_details": {}}])
def test_a_reply_without_cache_details_counts_as_no_cache(usage):
    assert llm_client.cached_tokens(usage) == 0


def _spend(cost):
    llm_client.record_usage("openrouter", "m", 1, 1, cost)


def test_the_article_limit_stops_the_next_call_and_a_new_article_starts_at_zero(monkeypatch):
    monkeypatch.setenv("MAX_COST_PER_ARTICLE_USD", "0.10")
    llm_spend.set_context(request_id="req_1")
    _spend(0.09)
    llm_spend.check()
    _spend(0.02)
    with pytest.raises(llm_spend.BudgetExceeded, match="MAX_COST_PER_ARTICLE_USD"):
        llm_spend.check()
    llm_spend.start_article()
    llm_spend.check()


def test_the_client_limit_stops_only_that_client(monkeypatch):
    monkeypatch.setenv("MAX_COST_PER_CLIENT_DAY_USD", "1")
    llm_spend.set_context(client_id="CL-0001")
    _spend(1.0)
    assert "CL-0001" in llm_spend.problem(article=False)
    assert llm_spend.problem("CL-0002", article=False) == ""


def test_the_day_limit_counts_other_processes_and_not_yesterday(monkeypatch):
    monkeypatch.setenv("MAX_COST_PER_DAY_USD", "1")
    path = llm_spend.log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"at": "2020-01-01T00:00:00+00:00", "client_id": "", "cost_usd": 50}\nnot json\n', encoding="utf-8")
    assert llm_spend.problem(article=False) == ""
    from datetime import UTC, datetime
    with path.open("a", encoding="utf-8") as f:      # the Discord bot, say
        f.write(json.dumps({"at": datetime.now(UTC).isoformat(), "client_id": "", "cost_usd": 1.2}) + "\n")
    assert "MAX_COST_PER_DAY_USD" in llm_spend.problem(article=False)


def test_zero_switches_a_limit_off(monkeypatch):
    for name in ("MAX_COST_PER_ARTICLE_USD", "MAX_COST_PER_DAY_USD", "MAX_COST_PER_CLIENT_DAY_USD"):
        monkeypatch.setenv(name, "0")
    _spend(500)
    llm_spend.check()


def test_a_call_over_the_limit_is_never_sent(monkeypatch):
    monkeypatch.setenv("MAX_COST_PER_ARTICLE_USD", "0.01")
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    llm_spend.set_context(request_id="req_1")
    monkeypatch.setattr(llm_client.requests, "post", lambda *a, **k: pytest.fail("the call was sent"))
    _spend(0.02)
    with pytest.raises(llm_spend.BudgetExceeded):
        llm_client.openrouter_chat("s", "u", None, model="m", temperature=0, max_tokens=5)


def test_a_fact_check_stopped_by_the_limit_is_flagged_not_passed(monkeypatch):
    import fact_check
    from content_generator import ContentPackage

    def stopped(*_):
        raise llm_spend.BudgetExceeded("Spend limit: used up")

    pkg = ContentPackage(blog_title="T", seo_title="T", meta_description="M", estimated_ai_cost="", blog_html="<p>x</p>",
                         linkedin_post="", x_post="", instagram_caption="")
    report = fact_check.check_article(pkg, {"sources": [], "created_at": "budget"}, ask=stopped)
    assert report.checked is False and "Spend limit" in report.error
