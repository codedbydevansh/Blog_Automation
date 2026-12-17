"""Humanizer replies that use the wrong key or carry a bad item keep the good rewrites."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import humanizer  # noqa: E402
import llm_client  # noqa: E402


def test_paragraph_key_is_read_as_the_rewrite():
    reply = json.dumps({"rewrites": [{"id": 3, "paragraph": "You buy first, then build."}]})
    assert humanizer.SentenceRewrites.model_validate_json(reply).rewrites[0].rewrite == "You buy first, then build."


def test_one_bad_item_does_not_fail_the_batch():
    reply = json.dumps({"rewrites": [{"id": 0, "rewrite": "Good one."}, {"rewrite": "no id"}, "junk",
                                     {"id": 2}]})
    out = humanizer._rewrites(lambda *a: reply, [], "")
    assert out == {0: "Good one."}


def test_echoed_original_is_not_counted_as_a_change():
    html = "<p>" + " ".join(["The plan works when the team owns the sales process from day one."] * 2) + "</p>"
    text = humanizer._body_paragraphs(html)[0]

    def ask(items_json, keyword):
        items = json.loads(items_json)
        return json.dumps({"rewrites": [{"id": i["id"], "paragraph": i["paragraph"]} for i in items]})

    assert humanizer.voice_html(html, "", ask=ask) == (html, [])
    assert text


def test_malformed_reply_is_retried_without_benching_the_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("HUMANIZER_MODELS", "m/one")
    humanizer._down_until.clear()
    replies = iter(['{"oops": true}', '{"rewrites": [{"id": 0, "rewrite": "Fine."}]}'])
    monkeypatch.setattr(llm_client, "openrouter_chat", lambda *a, **k: next(replies))
    assert json.loads(humanizer._ask_rewriter("sys", "user", 100))["rewrites"][0]["rewrite"] == "Fine."
    assert "m/one" not in humanizer._down_until


def test_failed_call_still_benches_the_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("HUMANIZER_MODELS", "m/one")
    monkeypatch.setenv("HUMANIZER_FALLBACK", "none")
    humanizer._down_until.clear()

    def down(*a, **k):
        raise RuntimeError("OpenRouter call failed after retries")

    monkeypatch.setattr(llm_client, "openrouter_chat", down)
    try:
        humanizer._ask_rewriter("sys", "user", 100)
    except RuntimeError:
        pass
    assert "m/one" in humanizer._down_until
    humanizer._down_until.clear()
