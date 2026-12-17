"""A stream that stops before [DONE] or a finish_reason was cut off, and is retried."""
import json
import logging
import threading
import time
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


def test_gap_is_configurable(monkeypatch):
    monkeypatch.setenv("OPENROUTER_GAP_SECONDS", "45")
    assert llm_client._gap_seconds() == 45.0
    # A 20s pause mid-reply is fine with a 45s gap (and a 60s stall limit).
    lines = _lines(REPLY, finish="stop", done=True)
    resp = _timed_stream(monkeypatch, lines, [0, 0, 1, 20] + [0.1] * 20)
    out = llm_client._read_stream(resp, stall=60, total=300)
    assert out["choices"][0]["message"]["content"] == REPLY


def test_default_gap_is_15s(monkeypatch):
    monkeypatch.delenv("OPENROUTER_GAP_SECONDS", raising=False)
    assert llm_client._gap_seconds() == 15.0


def _with_keepalives_mid_reply(text, count):
    """First chunk of output, then `count` keep-alive comments, then the rest."""
    lines = _lines(text, finish="stop", done=True)
    first_data = next(i for i, line in enumerate(lines) if line.startswith(b"data:"))
    return lines[:first_data + 1] + [b": OPENROUTER PROCESSING"] * count + lines[first_data + 1:]


def test_keepalives_mid_reply_are_not_a_stall(monkeypatch):
    # Output, then 25s of keep-alives every 5s (each gap under 15s), then the rest: kept.
    lines = _with_keepalives_mid_reply(REPLY, 5)
    resp = _timed_stream(monkeypatch, lines, [0, 0, 1] + [5] * 5 + [0.1] * 20)
    out = llm_client._read_stream(resp, stall=30, gap=15, total=300)
    assert out["choices"][0]["message"]["content"] == REPLY


def test_keepalives_mid_reply_still_bounded_by_stall(monkeypatch):
    # Keep-alives every 5s but no output for 35s: over the 30s stall limit.
    lines = _with_keepalives_mid_reply(REPLY, 7)
    resp = _timed_stream(monkeypatch, lines, [0, 0, 1] + [5] * 7 + [0.1] * 20)
    with pytest.raises(llm_client.StreamStalled, match="keep-alives only"):
        llm_client._read_stream(resp, stall=30, gap=15, total=300)


def test_abandoned_attempt_with_usage_is_recorded(post):
    llm_client.reset_usage()
    cut = _lines(REPLY[:40])
    cut.append(b"data: " + json.dumps(
        {"id": "gen-1", "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 7, "cost": 0.0004}}
    ).encode())
    post(cut, _lines(REPLY, finish="stop", done=True))
    assert _chat() == REPLY
    usage = llm_client.usage_snapshot()
    assert usage["hosted_calls"] == 2
    assert usage["completion_tokens"] == 57
    assert usage["cost_usd"] == pytest.approx(0.0014)
    assert usage["unpriced_calls"] == 0


def test_abandoned_attempt_without_usage_is_logged_as_unknown_cost(post, caplog):
    llm_client.reset_usage()
    cut = [b"data: " + json.dumps({"id": "gen-abc", "model": "m", "choices": [{"delta": {"content": REPLY[:40]}}]}).encode()]
    post(cut, _lines(REPLY, finish="stop", done=True))
    with caplog.at_level(logging.WARNING, logger="llm-client"):
        assert _chat() == REPLY
    usage = llm_client.usage_snapshot()
    assert usage["hosted_calls"] == 1 and usage["unpriced_calls"] == 1
    assert "after 40 characters; cost unknown" in caplog.text
    assert "generation gen-abc" in caplog.text
    assert llm_client.reset_usage()["unpriced_calls"] == 1
    assert llm_client.usage_snapshot()["unpriced_calls"] == 0


class _BlockingStream(FakeStream):
    """Sends its first lines, then goes silent until released or closed (a stalled network path)."""

    def __init__(self, head, tail):
        super().__init__(head)
        self._tail = tail
        self.release = threading.Event()
        self.closed = False

    def iter_lines(self):
        yield from self._lines
        while not self.release.wait(0.05):
            if self.closed:
                raise ConnectionError("closed")
        yield from self._tail

    def close(self):
        self.closed = True


def _race(monkeypatch, streams, gap="5"):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_GAP_SECONDS", gap)
    monkeypatch.setattr(reliability, "_sleep", lambda s: None)
    queue = list(streams)
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None, stream=None):  # noqa: A002
        calls.append(timeout)
        return queue.pop(0)

    monkeypatch.setattr(llm_client.requests, "post", fake_post)
    return calls


def test_silent_stream_is_raced_and_closed_when_the_new_attempt_wins(monkeypatch, caplog):
    full = _lines(REPLY, finish="stop", done=True)
    silent = _BlockingStream(full[:3], full[3:])
    calls = _race(monkeypatch, [silent, FakeStream(full)])
    started = time.monotonic()
    with caplog.at_level(logging.INFO, logger="llm-client"):
        assert _chat() == REPLY
    assert len(calls) == 2 and 5 <= time.monotonic() - started < 9
    assert calls[0] == (15, 90.0)            # a dead connection is given up only after 90s
    assert silent.closed
    assert "starting attempt 2 alongside it" in caplog.text
    assert "attempt 1 closed: attempt 2 finished first" in caplog.text


def test_silent_stream_that_recovers_still_wins(monkeypatch):
    full = _lines(REPLY, finish="stop", done=True)
    silent = _BlockingStream(full[:3], full[3:])
    never = _BlockingStream([], [])
    calls = _race(monkeypatch, [silent, never])
    threading.Timer(6.0, silent.release.set).start()   # network recovers after the race began
    assert _chat() == REPLY
    assert len(calls) == 2 and never.closed
