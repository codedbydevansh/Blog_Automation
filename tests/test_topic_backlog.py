"""Issue #21: good leftover ideas are kept as a backlog and used first on the next run."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import topic_planner as tp  # noqa: E402
from test_topic_planner import SITE, FakeLLM, MemorySink, crawl_fn, idea  # noqa: E402

HOST = "acme-crm.example"
A = idea("Sales Email Templates for B2B Follow Ups", "sales email templates", links=(2,))
B = idea("Lead Scoring for Small Sales Teams: A Guide", "lead scoring")
C = idea("Sales Forecasting Basics for Small Teams", "sales forecasting basics")


def _events(result):
    path = Path(result.log_path).with_suffix(".jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _ideas_calls(llm):
    return [u for s, u in llm.prompts if "auditing a company's website" not in s]


def _run(reg, llm, count, sink=None, dry_run=False):
    return tp.plan_topics(SITE, count, ask=llm, sink=sink or MemorySink(), registry=reg, crawl=crawl_fn,
                          max_rounds=1, dry_run=dry_run)


def test_leftovers_that_pass_every_check_are_saved(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    dup = idea("CRM Data Migration Checklist for 2026", "crm data migration")   # repeats a live post
    result = _run(reg, FakeLLM([[A, B, dup, C]]), 1)

    assert [p.title for p in result.plans] == [A["title"]]
    saved = reg.backlog(HOST)
    assert [b["idea"]["title"] for b in saved] == [B["title"], C["title"]]   # the duplicate is not kept
    assert all(b["publish_host"] == HOST and b["saved_at"] for b in saved)
    assert all(b["link_urls"] and all(u.startswith(SITE) for u in b["link_urls"]) for b in saved)
    skips = {e["title"] for e in _events(result) if e["section"] == "skip"}
    assert f"Saved to backlog: {B['title']}" in skips and f"Saved to backlog: {C['title']}" in skips


def test_next_run_uses_the_backlog_before_the_model(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _run(reg, FakeLLM([[A, B, C]]), 1)

    llm = FakeLLM([])
    result = _run(reg, llm, 2)
    assert [p.title for p in result.plans] == [B["title"], C["title"]]
    assert _ideas_calls(llm) == []                    # no model call needed
    assert reg.backlog(HOST) == []                    # used up
    decided = [e for e in _events(result) if e["section"] == "decide"]
    assert [e["title"] for e in decided] == [f"Topic 1: {B['title']} (taken from backlog)",
                                             f"Topic 2: {C['title']} (taken from backlog)"]
    assert decided[0]["detail"]["source"].startswith("taken from backlog (saved ")


def test_the_model_is_asked_only_for_the_rest(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _run(reg, FakeLLM([[A, B]]), 1)                  # B goes to the backlog

    d = idea("Pipeline Review Meeting Agenda for Sales Managers", "pipeline review meeting")
    llm = FakeLLM([[d]])
    result = _run(reg, llm, 2)
    assert [p.title for p in result.plans] == [B["title"], d["title"]]
    [ask] = _ideas_calls(llm)
    assert "Return 2 new article ideas" in ask       # 1 still needed, asked for twice that


def test_backlog_ideas_are_rechecked_for_duplicates(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _run(reg, FakeLLM([[A, B, C]]), 1)

    # Since then, B was planned elsewhere (it is in the sheet now).
    sink = MemorySink([tp.KnownTopic(B["title"], "lead scoring", "sheet", "row 40")])
    llm = FakeLLM([])
    result = _run(reg, llm, 1, sink=sink)
    assert [p.title for p in result.plans] == [C["title"]]
    assert {"title": B["title"], "reason": "same focus keyword",
            "duplicate_of": f"sheet row 40: {B['title']}"} in result.skipped
    assert reg.backlog(HOST) == []                    # B dropped, C used


def test_saved_links_are_mapped_to_this_runs_numbers(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _run(reg, FakeLLM([[B, A]]), 1)                   # A is saved with its link (#2) as a URL
    [entry] = reg.backlog(HOST)
    url = entry["link_urls"][0]
    assert url == f"{SITE}/about/"

    result = _run(reg, FakeLLM([]), 1)
    assert [p.title for p in result.plans] == [A["title"]]
    [decided] = [e for e in _events(result) if e["section"] == "decide"]
    # "picked by the model" only when the saved URL became this run's link number again.
    assert f"About us ({url}): picked by the model" in decided["detail"]["internal links"][0]


def test_dry_run_reads_the_backlog_but_never_changes_it(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _run(reg, FakeLLM([[A, B]]), 1)
    before = reg.backlog(HOST)

    result = _run(reg, FakeLLM([[C, idea("Another Good Idea for Sales Teams", "another good idea")]]), 1, dry_run=True)
    assert [p.title for p in result.plans] == [B["title"]]
    assert reg.backlog(HOST) == before


def test_expired_and_other_site_entries(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=tp.BACKLOG_DAYS + 1)).isoformat(timespec="seconds")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reg.save_backlog(HOST, [
        {"idea": B, "link_urls": [], "publish_host": HOST, "saved_at": old},              # expired: dropped
        {"idea": C, "link_urls": [], "publish_host": "other.example", "saved_at": now},   # another site: kept
        {"idea": {"title": 5}, "publish_host": HOST, "saved_at": now},                    # damaged: dropped
    ])
    llm = FakeLLM([[A]])
    result = _run(reg, llm, 1)
    assert [p.title for p in result.plans] == [A["title"]]
    assert len(_ideas_calls(llm)) == 1
    assert [b["idea"]["title"] for b in reg.backlog(HOST)] == [C["title"]]


def test_backlog_is_capped(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reg.save_backlog(HOST, [{"idea": {**B, "title": f"Idea {i}"}, "link_urls": [], "publish_host": "x", "saved_at": now}
                            for i in range(tp.BACKLOG_MAX + 5)])
    assert len(reg.backlog(HOST)) == tp.BACKLOG_MAX
    assert reg.backlog(HOST)[-1]["idea"]["title"] == f"Idea {tp.BACKLOG_MAX + 4}"   # newest kept
