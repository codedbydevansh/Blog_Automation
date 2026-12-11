"""A stream that stops before [DONE] or a finish_reason was cut off, and is retried."""
import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import llm_client  # noqa: E402
import reliability  # noqa: E402

REPLY = json.dumps({"ideas": [{"title": "POSH policy checklist"}, {"title": "Internal Committee formation"}]})


def _lines(text, *, finish=None, done=False, usage=True):
    """SSE lines for `text` sent in 3 chunks, then the optional end markers."""
    out = [b": OPENROUTER PROCESSING", b""]
    step = max(1, len(text) // 3)
    for i in range(0, len(text), step):
        out.append(b"data: " + json.dumps({"choices": [{"delta": {"content": text[i:i + step]}}]}).encode())
    if finish:
        tail = {"choices": [{"delta": {}, "finish_reason": finish}]}
        if usage:
            tail["usage"] = {"prompt_tokens": 100, "completion_tokens": 50, "cost": 0.001}
        out.append(b"data: " + json.dumps(tail).encode())
    if done:
        out.append(b"data: [DONE]")
    return out


class FakeStream:
    status_code = 200
    text = ""

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self):
        yield from self._lines

    def close(self):
        pass


@pytest.fixture
def post(monkeypatch):
    """Answers successive requests.post calls with the given SSE line lists."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(reliability, "_sleep", lambda s: None)
    calls = []

    def install(*streams):
        queue = list(streams)

        def fake_post(url, headers=None, json=None, timeout=None, stream=None):  # noqa: A002
            calls.append(json)
            return FakeStream(queue.pop(0))

        monkeypatch.setattr(llm_client.requests, "post", fake_post)
        return calls

    return install


def _chat():
    return llm_client.openrouter_chat("sys", "user", {"type": "object"}, model="m", temperature=0.7,
                                      max_tokens=100, schema_name="TopicIdeas")


def test_cut_off_stream_is_retried(post, caplog):
    cut = _lines(REPLY[:40])                                  # connection closed mid-reply: no end marker
    calls = post(cut, _lines(REPLY, finish="stop", done=True))
    with caplog.at_level(logging.WARNING, logger="llm-client"):
        assert _chat() == REPLY
    assert len(calls) == 2
    assert "stream ended after 40 characters without [DONE] or a finish reason" in caplog.text


def test_finish_reason_without_done_is_a_whole_reply(post):
    calls = post(_lines(REPLY, finish="stop"))
    assert _chat() == REPLY and len(calls) == 1


def test_done_without_finish_reason_is_a_whole_reply(post):
    calls = post(_lines(REPLY, done=True))
    assert _chat() == REPLY and len(calls) == 1


def test_every_attempt_cut_off_fails(post):
    post(_lines(REPLY[:40]), _lines(REPLY[:40]), _lines(REPLY[:40]))
    with pytest.raises(RuntimeError, match="stream ended after 40 characters"):
        _chat()


def test_read_stream_raises_on_cut_off():
    with pytest.raises(llm_client.StreamCutOff):
        llm_client._read_stream(FakeStream(_lines(REPLY[:10])), stall=60, total=60)


class _Clock:
    """time.monotonic() that advances by the given step per read of each SSE line."""

    def __init__(self, steps):
        self.now = 0.0
        self.steps = list(steps)

    def tick(self):
        if self.steps:
            self.now += self.steps.pop(0)
        return self.now


def _timed_stream(monkeypatch, lines, steps):
    clock = _Clock(steps)
    monkeypatch.setattr(llm_client.time, "monotonic", lambda: clock.now)

    class Timed(FakeStream):
        def iter_lines(self):
            for line in self._lines:
                clock.tick()
                yield line

    return Timed(lines)


def test_slow_first_output_within_stall_is_kept(monkeypatch):
    # 25s before the first token is fine with stall=30; later tokens are quick.
    lines = _lines(REPLY, finish="stop", done=True)
    resp = _timed_stream(monkeypatch, lines, [0, 25] + [0.1] * 20)
    out = llm_client._read_stream(resp, stall=30, total=300)
    assert out["choices"][0]["message"]["content"] == REPLY
    assert out["first_output_s"] is not None


def test_gap_mid_reply_is_a_stall(monkeypatch):
    # The first token comes quickly, then the model goes quiet for 20s: over the 15s gap limit.
    lines = _lines(REPLY, finish="stop", done=True)
    resp = _timed_stream(monkeypatch, lines, [0, 0, 1, 20] + [0.1] * 20)
    with pytest.raises(llm_client.StreamStalled, match="mid-reply"):
        llm_client._read_stream(resp, stall=30, total=300)


def test_no_first_output_within_stall_is_a_stall(monkeypatch):
    lines = [b": OPENROUTER PROCESSING"] * 5 + _lines(REPLY, finish="stop", done=True)
    resp = _timed_stream(monkeypatch, lines, [10] * 5)
    with pytest.raises(llm_client.StreamStalled, match="before the first output"):
        llm_client._read_stream(resp, stall=30, total=300)


def test_default_stall_is_30s(monkeypatch):
    monkeypatch.delenv("OPENROUTER_STALL_SECONDS", raising=False)
    assert llm_client._stall_seconds() == 30.0
