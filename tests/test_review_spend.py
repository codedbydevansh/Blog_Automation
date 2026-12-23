"""The spend limits cannot block planning, and cover every paid call (found by the independent review of the audit fixes)."""
import pytest

import llm_spend


@pytest.fixture
def spend(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_CALL_LOG_PATH", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("MAX_COST_PER_ARTICLE_USD", "0.5")
    llm_spend.set_context(request_id="", client_id="", stage="")
    llm_spend.start_article()
    yield llm_spend
    llm_spend.set_context(request_id="", client_id="", stage="")
    llm_spend.start_article()


def test_an_article_over_its_limit_does_not_block_the_planning_after_it(spend):
    spend.set_context(request_id="req_1")
    spend.record(model="m", kind="chat", cost_usd=0.6)
    with pytest.raises(spend.BudgetExceeded):
        spend.check()
    spend.set_context(request_id="")
    spend.check()                                             # planning, client research
    spend.record(model="m", kind="chat", cost_usd=0.6)
    spend.set_context(request_id="req_2")
    spend.start_article()
    spend.check()                                             # and planning does not count for the next article


def test_a_day_limit_lets_the_row_run_again_and_an_article_limit_does_not(spend, monkeypatch):
    spend.set_context(request_id="req_1")
    spend.record(model="m", kind="chat", cost_usd=0.6)
    with pytest.raises(spend.BudgetExceeded) as err:
        spend.check()
    assert err.value.retryable is False
    monkeypatch.setenv("MAX_COST_PER_ARTICLE_USD", "0")
    monkeypatch.setenv("MAX_COST_PER_DAY_USD", "0.5")
    with pytest.raises(spend.BudgetExceeded) as err:
        spend.check()
    assert err.value.retryable is True


def test_embeddings_and_image_style_ask_the_limit_first(spend, monkeypatch):
    import embeddings
    import image_style

    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.setenv("MAX_COST_PER_DAY_USD", "0.5")
    spend.record(model="m", kind="chat", cost_usd=0.6)
    sent = []
    monkeypatch.setattr(embeddings, "_post", lambda *a, **k: sent.append(1) or {"data": []})
    monkeypatch.setattr(image_style.requests, "post", lambda *a, **k: sent.append(1))
    with pytest.raises(embeddings.EmbeddingsUnavailable, match="limit"):
        embeddings._openrouter(["a"], "m", 5)
    with pytest.raises(llm_spend.BudgetExceeded):
        image_style.describe(["https://x.example/a.png"])
    assert sent == []
