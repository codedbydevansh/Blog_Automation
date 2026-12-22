"""The relay between the SEO audit's Claude process and the model API (GitHub #37, #40)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import seo_relay  # noqa: E402

KEY = "sk-or-seo-real-key"


class FakeResponse:
    def __init__(self, status=200, body=b"", ctype="application/json", chunks=None):
        self.status_code = status
        self.headers = {"Content-Type": ctype}
        self.content = body
        self._chunks = chunks or []

    def iter_content(self, chunk_size=None):
        yield from self._chunks

    def json(self):
        return json.loads(self.content)

    def close(self):
        pass


class FakeUpstream:
    """Stands in for OpenRouter: records what reached it and answers from a list."""

    def __init__(self, answers, generations=None):
        self.answers = list(answers)
        self.generations = generations or {}
        self.posts = []

    def post(self, url, data=None, headers=None, **kw):
        self.posts.append({"url": url, "body": data, "headers": dict(headers or {})})
        return self.answers.pop(0)

    def get(self, url, params=None, headers=None, **kw):
        cost = self.generations.get(params["id"])
        if cost is None:
            return FakeResponse(404, b"{}")
        return FakeResponse(200, json.dumps({"data": {"total_cost": cost}}).encode())


def _whole(cost, gen_id="gen-1"):
    return FakeResponse(body=json.dumps({"id": gen_id, "type": "message", "content": [],
                                         "usage": {"input_tokens": 100, "output_tokens": 20, "cost": cost}}).encode())


def _stream(cost=None, gen_id="gen-s"):
    events = [
        {"type": "message_start", "message": {"id": gen_id, "usage": {"input_tokens": 300, "output_tokens": 1}}},
        {"type": "content_block_delta", "delta": {"text": "hi"}},
        {"type": "message_delta", "usage": {"output_tokens": 40, **({"cost": cost} if cost is not None else {})}},
        {"type": "message_stop"},
    ]
    raw = b"".join(b"event: x\ndata: " + json.dumps(e).encode() + b"\n\n" for e in events)
    return FakeResponse(ctype="text/event-stream", chunks=[raw[:50], raw[50:]])


def _post(relay, path="/v1/messages", token=None, body=None):
    return requests.post(relay.base_url + path, json=body or {"model": "m", "messages": []}, timeout=10,
                         headers={"Authorization": f"Bearer {token or relay.token}", "anthropic-version": "2023-06-01"})


def test_the_real_key_is_added_on_the_way_out_and_only_there():
    up = FakeUpstream([_whole(0.01)])
    with seo_relay.ModelRelay("openrouter", KEY, session=up) as relay:
        resp = _post(relay)
    assert resp.status_code == 200 and KEY not in resp.text
    assert up.posts[0]["url"] == "https://openrouter.ai/api/v1/messages"
    assert up.posts[0]["headers"]["Authorization"] == f"Bearer {KEY}"
    assert up.posts[0]["headers"]["anthropic-version"] == "2023-06-01"
    assert relay.token not in json.dumps(up.posts[0]["headers"])


def test_the_anthropic_api_gets_its_key_as_x_api_key():
    up = FakeUpstream([_whole(None)])
    with seo_relay.ModelRelay("anthropic", "sk-ant-real", session=up) as relay:
        _post(relay)
    assert up.posts[0]["url"] == "https://api.anthropic.com/v1/messages"
    assert up.posts[0]["headers"]["x-api-key"] == "sk-ant-real" and "Authorization" not in up.posts[0]["headers"]
    assert relay.spent() is None and relay.usage.snapshot()["input_tokens"] == 100


def test_a_wrong_token_or_any_other_path_is_refused():
    up = FakeUpstream([])
    with seo_relay.ModelRelay("openrouter", KEY, session=up) as relay:
        assert _post(relay, token="relay-guess").status_code == 401
        assert _post(relay, path="/v1/models").status_code == 404
        assert _post(relay, path="/api/v1/credits").status_code == 404
        assert requests.get(relay.base_url + "/v1/messages", timeout=5).status_code == 404
    assert up.posts == []


def test_the_spend_is_read_from_whole_and_streamed_answers():
    up = FakeUpstream([_whole(0.0125), _stream(0.031)])
    with seo_relay.ModelRelay("openrouter", KEY, session=up) as relay:
        _post(relay)
        streamed = _post(relay)
    assert "message_stop" in streamed.text
    usage = relay.usage.snapshot()
    assert relay.spent() == pytest.approx(0.0435)
    assert usage["calls"] == 2 and usage["input_tokens"] == 400 and usage["output_tokens"] == 60


def test_an_answer_without_a_cost_is_priced_from_its_generation_record():
    up = FakeUpstream([_stream(None, gen_id="gen-abc")], generations={"gen-abc": 0.2})
    with seo_relay.ModelRelay("openrouter", KEY, session=up) as relay:
        _post(relay)
    assert relay.usage.snapshot()["unpriced"] == ["gen-abc"]
    relay.settle(wait_s=0)
    assert relay.spent() == pytest.approx(0.2) and relay.usage.snapshot()["unpriced"] == []


def test_calls_stop_once_the_budget_is_spent():
    up = FakeUpstream([_whole(0.6), _whole(0.6), FakeResponse(body=b"{\"input_tokens\": 5}")])
    with seo_relay.ModelRelay("openrouter", KEY, budget_usd=1.0, session=up) as relay:
        assert _post(relay).status_code == 200
        assert _post(relay).status_code == 200      # $0.60 spent, still under $1
        refused = _post(relay)
        count = _post(relay, path="/v1/messages/count_tokens")
    assert refused.status_code == 400 and "budget" in refused.json()["error"]["message"] and count.status_code == 200
    assert len(up.posts) == 3 and up.posts[2]["url"].endswith("/count_tokens")   # counting tokens costs nothing
    assert relay.over_budget()


def test_a_refused_request_with_a_large_body_still_gets_its_answer():
    """Refused before its body was read, the connection was reset on Windows and the answer lost."""
    with seo_relay.ModelRelay("openrouter", KEY, session=FakeUpstream([])) as relay:
        for _ in range(5):
            resp = requests.post(relay.base_url + "/v1/messages", data=b"x" * 3_000_000,
                                 headers={"Authorization": "Bearer wrong"}, timeout=10)
            assert resp.status_code == 401
