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


def test_abandoned_attempt_without_usage_is_logged_as_unknown_cost(post, caplog, monkeypatch):
    monkeypatch.setattr(llm_client, "_generation_cost", lambda gen_id: None)   # OpenRouter has no record
    llm_client.reset_usage()
    cut = [b"data: " + json.dumps({"id": "gen-abc", "model": "m", "choices": [{"delta": {"content": REPLY[:40]}}]}).encode()]
    post(cut, _lines(REPLY, finish="stop", done=True))
    with caplog.at_level(logging.WARNING, logger="llm-client"):
        assert _chat() == REPLY
    usage = llm_client.usage_snapshot(settle=5)
    assert usage["hosted_calls"] == 1 and usage["unpriced_calls"] == 1
    assert "gen-abc: no cost found" in caplog.text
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



def test_a_racing_attempt_dropped_before_its_headers_is_still_counted(monkeypatch, caplog):
    # Issue #35: attempt 2 was still waiting for headers when attempt 1 won, so it was
    # neither priced nor counted as unpriced.
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_GAP_SECONDS", "5")
    monkeypatch.setattr(reliability, "_sleep", lambda s: None)
    monkeypatch.setattr(llm_client, "_generation_cost", lambda gen_id: None)
    full = _lines(REPLY, finish="stop", done=True)
    silent = _BlockingStream(full[:3], full[3:])
    accepted = threading.Event()
    sent = []

    def fake_post(url, headers=None, json=None, timeout=None, stream=None):  # noqa: A002
        sent.append(json["model"])
        if len(sent) == 1:
            return silent
        accepted.wait(10)                 # attempt 2: OpenRouter is slow to open the stream
        return FakeStream(full)

    monkeypatch.setattr(llm_client.requests, "post", fake_post)
    llm_client.reset_usage()
    threading.Timer(6.0, silent.release.set).start()   # attempt 1 recovers after attempt 2 was sent
    with caplog.at_level(logging.INFO, logger="llm-client"):
        assert _chat() == REPLY
        assert llm_client.usage_snapshot()["unpriced_calls"] == 0   # attempt 2 has no headers yet
        accepted.set()                                             # ...and now OpenRouter accepts it
        usage = llm_client.usage_snapshot(settle=5)
    assert len(sent) == 2
    assert usage["hosted_calls"] == 1 and usage["unpriced_calls"] == 1
    assert "attempt 2 closed: attempt 1 finished first" in caplog.text


def test_an_abandoned_attempt_is_labelled_with_the_model_it_was_sent_with(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    llm_client.reset_usage()
    gate = threading.Event()
    monkeypatch.setattr(llm_client.requests, "post", lambda *a, **k: gate.wait(5) and FakeStream([]))
    attempt = llm_client._Attempt(3, {"model": "fallback-m"}, 30, 90, 300, threading.Event(), "blog")
    attempt.cancel("test")
    gate.set()
    attempt.thread.join(5)
    assert attempt.status == 200
    assert llm_client.usage_snapshot()["models"] == ["openrouter:fallback-m"]

def test_first_output_counts_from_when_the_request_was_sent(monkeypatch):
    # Audit row 96: headers held 12s, then output 1s later, was logged as "first output after 1.0s".
    lines = _lines(REPLY, finish="stop", done=True)
    resp = _timed_stream(monkeypatch, lines, [0, 1] + [0.1] * 20)
    out = llm_client._read_stream(resp, stall=30, total=300, sent_at=-12.0)
    assert out["first_output_s"] == pytest.approx(13.1)   # first data line is read at 1.1s


def test_a_stall_names_the_limit_that_fired(monkeypatch):
    lines = [b": OPENROUTER PROCESSING"] * 5 + _lines(REPLY, finish="stop", done=True)
    resp = _timed_stream(monkeypatch, lines, [10] * 5)
    with pytest.raises(llm_client.StreamStalled, match=r"\(limit 30s\)"):
        llm_client._read_stream(resp, stall=30, total=300)


class _GenResp:
    status_code = 200

    def __init__(self, data):
        self._data = data

    def json(self):
        return {"data": self._data}


def test_an_abandoned_attempt_is_priced_from_its_generation_record(monkeypatch):
    # Audit row 96: four abandoned attempts left out of the logged spend.
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(reliability, "_sleep", lambda s: None)
    replies = iter([None, {"model": "m", "tokens_prompt": 900, "tokens_completion": 300, "total_cost": 0.0021}])
    monkeypatch.setattr(llm_client, "_generation_cost", lambda gen_id: next(replies))
    llm_client.reset_usage()
    llm_client._record_abandoned("m", "blog", {"chars": 120, "id": "gen-1"})
    usage = llm_client.usage_snapshot(settle=5)
    assert usage["unpriced_calls"] == 0 and usage["cost_usd"] == pytest.approx(0.0021)
    assert usage["completion_tokens"] == 300


def test_a_late_price_never_lands_in_the_next_run(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    gate = threading.Event()
    monkeypatch.setattr(reliability, "_sleep", lambda s: gate.wait(5))
    monkeypatch.setattr(llm_client, "_generation_cost",
                        lambda gen_id: {"model": "m", "tokens_prompt": 1, "tokens_completion": 1, "total_cost": 0.5})
    llm_client.reset_usage()
    llm_client._record_abandoned("m", "blog", {"chars": 1, "id": "gen-2"})
    llm_client.reset_usage()          # the run was logged before the price came back
    gate.set()
    usage = llm_client.usage_snapshot(settle=5)
    assert usage["cost_usd"] == 0.0 and usage["calls"] == 0


def _on(provider, lines):
    """The SSE lines with every data chunk marked as served by `provider`."""
    out = []
    for line in lines:
        if line.startswith(b"data: {"):
            chunk = json.loads(line[6:])
            chunk["provider"] = provider
            line = b"data: " + json.dumps(chunk).encode()
        out.append(line)
    return out


def test_a_retry_never_goes_back_to_the_provider_that_failed(post, monkeypatch, caplog):
    # TK-1575: every retry went to the same model through the same slow provider.
    monkeypatch.setattr(llm_client, "_generation_cost", lambda gen_id: None)
    monkeypatch.delenv("OPENROUTER_FALLBACK_MODEL", raising=False)
    calls = post(_on("SlowCo", _lines(REPLY[:40])), _on("FastCo", _lines(REPLY, finish="stop", done=True)))
    with caplog.at_level(logging.INFO, logger="llm-client"):
        assert _chat() == REPLY
    assert "provider" not in calls[0]
    assert calls[1]["provider"] == {"ignore": ["SlowCo"]}
    assert "failed on SlowCo" in caplog.text and "via FastCo" in caplog.text


def test_the_fallback_model_leads_on_the_last_attempt(post, monkeypatch):
    monkeypatch.setattr(llm_client, "_generation_cost", lambda gen_id: None)
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODEL", "backup/model")
    cut = _lines(REPLY[:40])
    calls = post(cut, cut, _lines(REPLY, finish="stop", done=True))
    assert _chat() == REPLY
    assert calls[0]["models"] == ["m", "backup/model"] and calls[0]["model"] == "m"
    assert calls[2]["models"] == ["backup/model", "m"] and calls[2]["model"] == "backup/model"


def test_no_fallback_list_without_a_fallback_model(post, monkeypatch):
    monkeypatch.delenv("OPENROUTER_FALLBACK_MODEL", raising=False)
    calls = post(_lines(REPLY, finish="stop", done=True))
    assert _chat() == REPLY
    assert "models" not in calls[0] and "provider" not in calls[0]


class _SilentStream(FakeStream):
    """Sends nothing more, then the socket read times out (a fully silent connection)."""

    def iter_lines(self):
        yield from self._lines
        raise llm_client.requests.ConnectionError("HTTPSConnectionPool(host='openrouter.ai'): Read timed out.")


def test_a_silent_connection_names_the_limit_from_the_call_line(monkeypatch, caplog):
    # TK-1582: a silent socket failed as a bare "Read timed out" that matched no logged limit.
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_GIVEUP_SECONDS", "90")
    monkeypatch.setattr(reliability, "_sleep", lambda s: None)
    monkeypatch.setattr(llm_client, "_generation_cost", lambda gen_id: None)
    streams = [_SilentStream(_lines(REPLY[:40])), FakeStream(_lines(REPLY, finish="stop", done=True))]
    monkeypatch.setattr(llm_client.requests, "post", lambda *a, **k: streams.pop(0))
    with caplog.at_level(logging.INFO, logger="llm-client"):
        assert _chat() == REPLY
    assert "nothing received for 90s mid-reply (connection limit 90s)" in caplog.text
    assert "dropped after 90s with nothing received" in caplog.text       # the same limit on the call line
