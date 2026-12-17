"""TK-1531 Part A: no research run after every blog.

Planning refills the queue in one go (low/high mark), a top-up the backlog covers needs no
crawl and no LLM call, and the saved post lists are reused while they are fresh.
"""
import logging
from types import SimpleNamespace
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import topic_planner as tp  # noqa: E402
from sheets_client import COLUMNS, MAIN_COLUMNS  # noqa: E402
from test_topic_backlog import HOST, A, B, C, _events, _ideas_calls  # noqa: E402
from test_topic_planner import PUB, SITE, FakeLLM, MemorySink, crawl_fn, idea, two_site_crawl  # noqa: E402

D = idea("Pipeline Review Meeting Agenda for Sales Managers", "pipeline review meeting")


class CountingCrawl:
    def __init__(self, crawl=crawl_fn):
        self.crawl, self.calls = crawl, []

    def __call__(self, url, deep=True):
        self.calls.append((url, deep))
        return self.crawl(url, deep=deep)


def no_crawl(url, deep=True):
    pytest.fail(f"must not crawl {url}")


def _plan(reg, llm, count, crawl=crawl_fn, sink=None, **kw):
    return tp.plan_topics(SITE, count, ask=llm, sink=sink or MemorySink(), registry=reg, crawl=crawl,
                          max_rounds=1, **kw)


def _seed_backlog(reg):
    """A first run that plans A and leaves B and C in the backlog (and saves the crawl)."""
    _plan(reg, FakeLLM([[A, B, C]]), 1)
    assert [b["idea"]["title"] for b in reg.backlog(HOST)] == [B["title"], C["title"]]


# ---------------------------------------------------------------------------
# Backlog first, no crawl
# ---------------------------------------------------------------------------
def test_a_top_up_the_backlog_covers_needs_no_crawl_and_no_llm_call(tmp_path, monkeypatch):
    reg = tp.TopicRegistry(tmp_path)
    _seed_backlog(reg)
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")   # saved post lists count as old
    monkeypatch.setenv("TOPIC_PLANNER_PROFILE_DAYS", "0")  # and so does the profile

    llm = FakeLLM([])
    result = _plan(reg, llm, 2, crawl=no_crawl, reason="2 row(s) waiting, below the low mark of 3")

    assert [p.title for p in result.plans] == [B["title"], C["title"]]
    assert result.source == "backlog"
    assert llm.prompts == []                                  # not even the site profile
    assert reg.backlog(HOST) == []
    events = _events(result)
    [settings] = [e for e in events if e["title"] == "Settings"]
    assert settings["detail"]["why planning ran"] == "2 row(s) waiting, below the low mark of 3"
    assert any(e["title"].startswith("No crawl: the backlog covers every topic") for e in events)
    assert result.queued_rows == [10, 11]


def test_the_crawl_runs_when_the_backlog_covers_only_part(tmp_path, monkeypatch):
    reg = tp.TopicRegistry(tmp_path)
    _seed_backlog(reg)
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")
    crawl = CountingCrawl()
    llm = FakeLLM([[D]])

    result = _plan(reg, llm, 3, crawl=crawl)
    assert [p.title for p in result.plans] == [B["title"], C["title"], D["title"]]
    assert result.source == "crawl" and crawl.calls
    assert len(_ideas_calls(llm)) == 1                        # the model is asked for the one missing
    assert any(e["title"] == "Backlog covers 2 of the 3 topic(s) asked for: crawling for the rest"
               for e in _events(result))


def test_a_backlog_idea_that_repeats_a_sheet_row_does_not_count(tmp_path, monkeypatch):
    reg = tp.TopicRegistry(tmp_path)
    _seed_backlog(reg)
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")
    sink = MemorySink([tp.KnownTopic(B["title"], "lead scoring", "sheet", "row 40")])
    crawl = CountingCrawl()

    result = _plan(reg, FakeLLM([[D]]), 2, crawl=crawl, sink=sink)
    assert crawl.calls and result.source == "crawl"
    assert [p.title for p in result.plans] == [C["title"], D["title"]]


def test_backlog_only_still_checks_the_saved_post_lists(tmp_path, monkeypatch):
    reg = tp.TopicRegistry(tmp_path)
    _seed_backlog(reg)
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")
    data = reg.load(HOST)
    data["crawl_cache"]["research"]["posts"].append({"title": C["title"], "url": f"{SITE}/blog/forecasting/"})
    reg.save(HOST, data)

    crawl = CountingCrawl()
    result = _plan(reg, FakeLLM([[D]]), 2, crawl=crawl)
    # C is in the saved post list now, so the backlog covers only 1 of 2: the run crawls. The
    # fresh crawl (which wins over the saved list) does not have C, so C is planned after all.
    assert crawl.calls and result.source == "crawl"


def test_refresh_profile_always_crawls(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _seed_backlog(reg)
    crawl = CountingCrawl()
    result = _plan(reg, FakeLLM([]), 1, crawl=crawl, refresh_profile=True)
    assert crawl.calls and result.source == "crawl"


def test_a_dry_run_saves_no_crawl(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _plan(reg, FakeLLM([[A]]), 1, dry_run=True)
    assert "crawl_cache" not in reg.load(HOST)


# ---------------------------------------------------------------------------
# Saved post lists
# ---------------------------------------------------------------------------
def test_fresh_profile_and_post_lists_skip_the_crawl(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    _plan(reg, FakeLLM([[A]]), 1)                              # saves the profile and the crawl

    llm = FakeLLM([[D]])
    result = _plan(reg, llm, 1, crawl=no_crawl)
    assert [p.title for p in result.plans] == [D["title"]]
    assert result.source == "cache"
    assert len(llm.prompts) == 1 and _ideas_calls(llm)        # ideas only: the profile is reused
    # The repeat check still knows the site's posts from the saved list.
    assert result.existing_posts > 0


def test_old_post_lists_are_crawled_again(tmp_path, monkeypatch):
    reg = tp.TopicRegistry(tmp_path)
    _plan(reg, FakeLLM([[A]]), 1)
    monkeypatch.setenv("TOPIC_PLANNER_POSTS_HOURS", "0")
    crawl = CountingCrawl()
    result = _plan(reg, FakeLLM([[D]]), 1, crawl=crawl)
    assert crawl.calls == [(SITE, False)]                      # posts only: the profile is still fresh
    assert result.source == "crawl"


def test_the_publishing_site_is_cached_with_the_research_site(tmp_path):
    reg = tp.TopicRegistry(tmp_path)
    tp.plan_topics(SITE, 1, ask=FakeLLM([[A]]), sink=MemorySink(), registry=reg, crawl=two_site_crawl,
                   max_rounds=1, publish_url=PUB)
    data = reg.load(HOST)
    research, publish, _ = tp.cached_crawl(data, "blog.publisher.example")
    assert research.url == SITE and publish is not None and publish.url == PUB
    assert {p["url"] for p in publish.posts} >= {f"{PUB}/blog/sales-email-follow-up-templates/"}
    assert tp.cached_crawl(data, "another-publisher.example") is None   # never used for another site


# ---------------------------------------------------------------------------
# Runner: low/high mark
# ---------------------------------------------------------------------------
def _rows(n_waiting):
    header = [h for _, h in MAIN_COLUMNS]
    rows = [header]
    for i in range(n_waiting):
        row = [""] * len(MAIN_COLUMNS)
        row[COLUMNS["topic"]], row[COLUMNS["status"]], row[COLUMNS["website"]] = f"Topic {i}", "NEW", PUB
        rows.append(row)
    return rows


class _NoAlerts:
    def system_alert(self, title, msg):
        pytest.fail(msg)


@pytest.fixture
def planner_env(monkeypatch, tmp_path):
    import runner

    monkeypatch.setenv("WP_SITE_URL", PUB)
    monkeypatch.setenv("TOPIC_PLAN_DIR", str(tmp_path))
    monkeypatch.delenv("TOPIC_PLANNER_TARGET_QUEUE", raising=False)
    monkeypatch.setattr(runner, "_site_note", lambda site, result: None)
    calls = []

    def fake_plan(url, count, **k):
        calls.append((count, k.get("reason", "")))
        return tp.PlanResult(url, None, [], [], 0)

    monkeypatch.setattr("topic_planner.plan_topics", fake_plan)
    return runner, calls


def test_five_blogs_in_a_row_need_at_most_one_research_run(planner_env):
    runner, calls = planner_env
    site = runner.ResearchSite(SITE, 3, 10)
    waiting = 2                                               # one under the low mark of 3
    for _ in range(5):
        before = len(calls)
        runner._auto_plan_topics(_rows(waiting), _NoAlerts(), [site])
        if len(calls) > before:
            waiting += calls[-1][0]                           # the planned topics are queued
        waiting -= 1                                          # a blog is published
    assert len(calls) == 1
    count, reason = calls[0]
    assert count == 8                                         # 2 waiting, filled up to 10
    assert reason == "2 row(s) waiting, below the low mark of 3: planning 8 to fill up to 10"


def test_the_target_never_falls_below_the_low_mark(planner_env, monkeypatch):
    runner, calls = planner_env
    monkeypatch.setenv("TOPIC_PLANNER_TARGET_QUEUE", "2")
    runner._auto_plan_topics(_rows(1), _NoAlerts(), [runner.ResearchSite(SITE, 5, 10)])
    assert [c for c, _ in calls] == [4]                       # up to min_queue (5), not to 2


def test_the_daily_cap_still_limits_a_refill(planner_env):
    runner, calls = planner_env
    runner._auto_plan_topics(_rows(0), _NoAlerts(), [runner.ResearchSite(SITE, 3, 4)])
    [(count, reason)] = calls
    assert count == 4 and "daily cap of 4 leaves 4" in reason


def test_a_skipped_planning_run_says_why(planner_env, caplog):
    runner, calls = planner_env
    with caplog.at_level(logging.INFO):
        runner._auto_plan_topics(_rows(3), _NoAlerts(), [runner.ResearchSite(SITE, 3, 10)])
    assert calls == []
    assert "3 row(s) waiting, not below the low mark of 3" in caplog.text


def test_a_registry_client_ignores_rows_of_other_clients_on_the_same_wordpress_site(planner_env, monkeypatch):
    """2026-12-15: Bakshi was the only active client; a NEW row of a deleted client (CL-0012) on
    the shared WordPress site counted as its queue, so nothing was ever planned for it."""
    runner, calls = planner_env

    class Store:
        def plans(self, host):
            return []                      # this client has nothing queued

    monkeypatch.setattr("topic_planner.topic_store", lambda client, registry, url: Store())
    rows = _rows(1)
    rows[1][COLUMNS["topic_plan_id"]] = "tp_c0e156d117"   # another (deleted) client's planned row
    client = SimpleNamespace(client_id="CL-0001")
    runner._auto_plan_topics(rows, _NoAlerts(), [runner.ResearchSite(SITE, 1, 17, client=client)])
    assert [c for c, _ in calls] == [10]                  # 0 of its own waiting: filled up to the target
    assert calls[0][1].startswith("0 row(s) waiting, below the low mark of 1")


# ---------------------------------------------------------------------------
# A publishing schedule gets its topics whatever the low mark and the daily cap say
# (2026-12-16: Bakshi's 22:27 slot was due with no topic, because TOPIC_PLANNER_MIN_QUEUE=0
# and TOPIC_PLANNER_MAX_PER_DAY=0 stopped all planning).
# ---------------------------------------------------------------------------
def _scheduled_site(runner, slots, min_queue=0, per_day=0):
    site = runner.ResearchSite(SITE, min_queue, per_day)
    site.scheduled, site.target_queue = True, slots
    site.target_reason = f"its schedule has {slots} slot(s) in the next 28 days"
    return site


def test_a_scheduled_client_gets_topics_with_planning_switched_off(planner_env):
    runner, calls = planner_env
    runner._auto_plan_topics(_rows(0), _NoAlerts(), [_scheduled_site(runner, 5)])
    [(count, reason)] = calls
    assert count == 5
    assert reason.startswith("0 row(s) waiting for 5 slot(s) of its publishing schedule")
    assert "the low mark and the daily cap do not apply" in reason


def test_a_scheduled_client_plans_only_the_topics_its_slots_lack(planner_env, caplog):
    runner, calls = planner_env
    runner._auto_plan_topics(_rows(3), _NoAlerts(), [_scheduled_site(runner, 5)])
    assert [c for c, _ in calls] == [2]
    calls.clear()
    with caplog.at_level(logging.INFO):
        runner._auto_plan_topics(_rows(5), _NoAlerts(), [_scheduled_site(runner, 5)])
    assert calls == [] and "5 row(s) waiting cover the 5 slot(s) of its publishing schedule" in caplog.text


def test_a_big_schedule_is_planned_over_a_few_runs(planner_env):
    runner, calls = planner_env
    runner._auto_plan_topics(_rows(0), _NoAlerts(), [_scheduled_site(runner, 28)])
    [(count, reason)] = calls
    assert count == runner.SCHEDULED_PLAN_STEP and "18 more on the next runs" in reason


def test_an_unscheduled_client_still_follows_the_zero_settings(planner_env, caplog, monkeypatch):
    runner, calls = planner_env
    monkeypatch.setattr(runner, "_PLANNER_OFF_NOTED", set())
    with caplog.at_level(logging.INFO):
        runner._auto_plan_topics(_rows(0), _NoAlerts(), [runner.ResearchSite(SITE, 0, 0)])
    assert calls == [] and "low mark 0 and no publishing schedule" in caplog.text
    # TK-1586: said once, not on every batch.
    caplog.clear()
    with caplog.at_level(logging.INFO):
        runner._auto_plan_topics(_rows(0), _NoAlerts(), [runner.ResearchSite(SITE, 0, 0)])
    assert calls == [] and "Topic planner off" not in caplog.text


def test_schedule_targets_mark_only_scheduled_clients():
    import runner

    class Sched:
        def scheduled(self, cid):
            return cid == "CL-0001"

        def upcoming(self, cid, days):
            return 5

    on = runner.ResearchSite(SITE, 0, 0, client=SimpleNamespace(client_id="CL-0001"))
    off = runner.ResearchSite("https://other.example", 0, 0, client=SimpleNamespace(client_id="CL-0002"))
    runner._schedule_targets([on, off], Sched())
    assert on.scheduled and on.target_queue == 5
    assert not off.scheduled and off.target_queue == 0
