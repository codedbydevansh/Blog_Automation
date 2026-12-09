import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_trace  # noqa: E402
import topic_planner as tp  # noqa: E402
from test_topic_planner import PROFILE, SITE, FakeLLM, MemorySink, crawl_fn, idea  # noqa: E402


def _events(result):
    path = Path(result.log_path).with_suffix(".jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_every_planning_run_writes_a_decision_log(tmp_path, monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    good = idea("Sales Email Templates for B2B Follow Ups", "sales email templates")
    good.update(keyword_reason="Sales leads search for it", audience_reason="Managers write the follow ups",
                outline_reason="Answers the searcher's questions in order")

    class LLM(FakeLLM):
        def __call__(self, system, user, schema, opts):
            if "auditing a company's website" in system:
                return json.dumps({**PROFILE, "evidence": ["Services page: CRM setup services"]})
            return json.dumps({
                "ideas": [idea("CRM Data Migration Checklist for 2026", "crm data migration"),   # repeats a site post
                          good,
                          idea("Lead Scoring for Small Sales Teams: A Guide", "lead scoring")],
                "rejected": [{"title": "CRM history", "reason": "No buyer searches for it"}],
            })

    result = tp.plan_topics(SITE, 1, ask=LLM([]), sink=MemorySink(), registry=tp.TopicRegistry(tmp_path),
                            crawl=crawl_fn, max_rounds=1)
    md = Path(result.log_path)
    assert md.is_file() and md.parent.name == "acme-crm.example"
    text = md.read_text(encoding="utf-8")
    for heading in ("## 1. What it read", "## 2. What it decided", "## 3. What it skipped", "## 4. Steps"):
        assert heading in text

    events = _events(result)
    by = {s: [e for e in events if e["section"] == s] for s in ("read", "decide", "skip", "step")}
    titles = " | ".join(e["title"] for e in by["read"])
    assert "Home page" in titles and "Key page" in titles and "Site profile" in titles
    profile = next(e for e in by["read"] if e["title"].startswith("Site profile"))
    assert profile["detail"]["evidence (from the model)"] == ["Services page: CRM setup services"]

    [decided] = by["decide"]
    d = decided["detail"]
    assert decided["title"] == "Topic 1: Sales Email Templates for B2B Follow Ups"
    assert d["why this keyword"] == "Sales leads search for it"
    assert d["why this audience and tone"] == "Managers write the follow ups"
    assert d["why this structure"] == "Answers the searcher's questions in order"
    assert d["outline (H2 > H3)"][1] == "Steps > Step one"

    skipped = {e["title"]: e["detail"]["reason"] for e in by["skip"]}
    assert "repeats an existing topic" in skipped["Idea dropped: CRM Data Migration Checklist for 2026"]
    assert "already chosen" in skipped["Saved to backlog: Lead Scoring for Small Sales Teams: A Guide"]
    assert skipped["Considered by the model, not proposed: CRM history"] == "No buyer searches for it"
    left_out = next(e for e in by["skip"] if "not treated as business pages" in e["title"])
    assert f"{SITE}/login/" in left_out["detail"]["pages (first 30)"]

    steps = [e["title"] for e in by["step"]]
    assert any(s.startswith("LLM call for site profile") for s in steps)
    assert any(s.startswith("Queued 1 of 1") for s in steps)
    assert all(e["ts"] and e["run_id"] == events[0]["run_id"] for e in events)


def test_failed_run_still_leaves_a_log(tmp_path):
    def broken_crawl(url, deep=True):
        raise RuntimeError("site is down")

    log_dir = Path(run_trace.default_dir())
    with pytest.raises(RuntimeError):
        tp.plan_topics(SITE, 1, ask=FakeLLM([]), sink=MemorySink(), registry=tp.TopicRegistry(tmp_path), crawl=broken_crawl)
    [md] = list((log_dir / "acme-crm.example").glob("*.md"))
    text = md.read_text(encoding="utf-8")
    assert "**Status**: FAILED" in text and "site is down" in text


def test_log_write_errors_never_stop_the_run(tmp_path, monkeypatch):
    blocker = tmp_path / "not_a_folder"
    blocker.write_text("x")
    monkeypatch.setenv("SITE_RUN_LOG_DIR", str(blocker))
    result = tp.plan_topics(SITE, 1, ask=FakeLLM([[idea("Sales Email Templates for B2B", "sales email templates")]]),
                            sink=MemorySink(), registry=tp.TopicRegistry(tmp_path / "reg"), crawl=crawl_fn, max_rounds=1)
    assert len(result.plans) == 1


def test_trace_is_inactive_outside_a_run():
    run_trace.record("read", "ignored")           # no active trace: a no-op
    assert run_trace.current() is None
