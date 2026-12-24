"""24 December 2026: three "Generate blog" clicks for a law firm planned nothing. All 18 ideas repeated topics it had: its 27
target keywords were used up and the prompt still asked for ideas around them, the model saw 120 of 503 titles, and a click
stopped after six ideas. Fakes only: no network."""
import pytest
from test_topic_planner import SITE, FakeLLM, MemorySink, crawl_fn, idea

import topic_planner as tp

K = tp.KnownTopic
KNOWN = [K("Wife Rights in Divorce: 2026 Maintenance Guide", "wife rights in divorce"), K("What Happens After FIR Is Filed", "after fir is filed"),
         K("Anticipatory Bail in Faridabad: Documents Checklist", "anticipatory bail"), K("Reply to Divorce Notice: 2026 Guide", "divorce notice")]


def test_used_up_keywords_are_told_from_free_ones():
    free, used = tp.open_keywords(["wife rights in divorce in India", "anticipatory bail in India", "cheque bounce notice", "reply to divorce notice; FIR quashing"], KNOWN)
    assert free == ["cheque bounce notice", "FIR quashing"]
    assert used == ["wife rights in divorce in India", "anticipatory bail in India", "reply to divorce notice"]


def test_a_place_does_not_make_a_covered_keyword_free():
    assert tp.open_keywords(["anticipatory bail in Palwal"], KNOWN, tp.terms("Palwal, Haryana"))[0] == []
    assert tp.open_keywords(["anticipatory bail in Palwal"], KNOWN)[0] == ["anticipatory bail in Palwal"]


def test_services_with_the_fewest_articles_come_first():
    offerings = ["Criminal Defense & Litigation: anticipatory bail, FIR quashing and cheque bounce", "Civil & Miscellaneous Legal Services: legal advice, consumer cases…",
                 "Labour Law"]
    got = tp.service_coverage(offerings, KNOWN)
    assert got[-1] == ("anticipatory bail", 1)
    assert {name for name, n in got if n == 0} >= {"FIR quashing", "cheque bounce", "consumer cases", "Labour Law"}
    assert not {"Criminal Defense", "Litigation", "Civil", "legal"} & {name for name, _ in got}      # headings are no service


def _plan(tmp_path, llm, known=(), count=1, **kw):
    return tp.plan_topics(SITE, count, ask=llm, sink=MemorySink(known), registry=tp.TopicRegistry(tmp_path), crawl=crawl_fn, dry_run=True, **kw)


def _ideas_prompts(llm):
    return [u for _, u in llm.prompts if "new article ideas in `ideas`" in u]


def test_the_model_is_steered_to_what_is_free(tmp_path):
    from types import SimpleNamespace

    client = SimpleNamespace(client_id="CL-0001", name="C", niche="", target_audience="", tone_of_voice="", content_pillars=(),
                             keywords=("sales forecasting", "deal room software"))
    llm = FakeLLM([[idea("Deal Room Software: Buyer Guide", "deal room software")]])
    result = _plan(tmp_path, llm, [K("Quarterly sales forecasting made simple", "sales forecasting", "sheet", "row 4")], client=client)
    [prompt] = _ideas_prompts(llm)
    wanted = prompt.split("CLIENT'S TARGET KEYWORDS")[1].split("</site_content>")[0]
    done = prompt.split("ALREADY HAVE AN ARTICLE")[1].split("</site_content>")[0]
    assert "deal room software" in wanted and "sales forecasting" not in wanted and "sales forecasting" in done
    assert "HOW MANY ARTICLES EACH HAS" in prompt and "Return 5 new article ideas" in prompt
    assert len(result.plans) == 1


def test_every_known_title_is_shown(tmp_path):
    known = [K(f"Subject number {i} zebra{i}", f"zebra{i}", "sheet", str(i)) for i in range(400)]
    llm = FakeLLM([[idea("Sales Email Templates for B2B", "sales email templates")]])
    _plan(tmp_path, llm, known)
    assert all(f"zebra{i}" in _ideas_prompts(llm)[0] for i in range(400))


def test_a_small_local_model_gets_a_shorter_list(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    known = [K(f"Subject number {i} zebra{i}", f"zebra{i}", "sheet", str(i)) for i in range(400)]
    llm = FakeLLM([[idea("Sales Email Templates for B2B", "sales email templates")]])
    _plan(tmp_path, llm, known)
    assert _ideas_prompts(llm)[0].count("Subject number") <= tp.MAX_TITLES_LOCAL_MODEL


def test_repeats_do_not_end_the_search_after_three_rounds_and_stay_repeats(tmp_path):
    repeat = [idea("Quarterly Sales Forecasting Guide", "sales forecasting")]
    llm = FakeLLM([repeat, repeat, repeat, repeat, [idea("Deal Room Software: Buyer Guide", "deal room software")]])
    result = _plan(tmp_path, llm, [K("Quarterly sales forecasting made simple", "sales forecasting", "sheet", "row 4")])
    assert [p.title for p in result.plans] == ["Deal Room Software: Buyer Guide"]
    assert len(result.skipped) == 4 and all(s["duplicate_of"] for s in result.skipped)
    assert "Their SUBJECTS are covered" in _ideas_prompts(llm)[1]


def test_it_still_gives_up(tmp_path):
    repeat = [idea("Quarterly Sales Forecasting Guide", "sales forecasting")]
    llm = FakeLLM([repeat] * 20)
    result = _plan(tmp_path, llm, [K("Quarterly sales forecasting made simple", "sales forecasting", "sheet", "row 4")])
    assert result.plans == [] and len(_ideas_prompts(llm)) == tp.MAX_ROUNDS


@pytest.mark.parametrize(("asked", "spare_needs_answer"), [(1, False), (2, True)])
def test_a_spare_idea_is_never_put_to_a_person(tmp_path, monkeypatch, asked, spare_needs_answer):
    import cannibalization as cn

    held = []

    class Guard:
        rows, note, failure, dry_run = [], "", "", False

        def check(self, title, focus, intent, entry):
            if "Email" in title:
                return cn.Decision(cn.ALLOW, "ok", [])
            if not self.dry_run:
                held.append(title)
            return cn.Decision(cn.REVIEW, "close topic", [])

        def add(self, *a):
            pass

        def approved_entries(self):
            return []

        def mark_queued(self, keywords):
            pass

        def send_reviews(self):
            return 0
    monkeypatch.setattr(cn, "guard_for", lambda *a, **k: Guard())
    llm = FakeLLM([[idea("Sales Email Templates for B2B", "sales email templates"), idea("Deal Room Software: Buyer Guide", "deal room software")]])
    tp.plan_topics(SITE, asked, ask=llm, sink=MemorySink(), registry=tp.TopicRegistry(tmp_path), crawl=crawl_fn, max_rounds=1)
    assert bool(held) is spare_needs_answer


@pytest.mark.parametrize(("skipped", "says"), [
    ([{"reason": "same focus keyword", "duplicate_of": "plan x"}] * 3 + [{"reason": "weak", "duplicate_of": ""}], "3 of 4 ideas repeated topics this client already has. Add new target keywords"),
    ([{"reason": "no stated link to the business", "duplicate_of": ""}], "No new topic could be planned: no stated link to the business"),
    ([], "No new topic could be planned.")])
def test_a_failed_click_says_what_to_do(monkeypatch, skipped, says):
    from types import SimpleNamespace

    import client_research
    import runner

    told = []
    registry = SimpleNamespace(claim_generate_request=lambda w: {"id": 7, "client_id": "CL-0001"})
    site = SimpleNamespace(client=SimpleNamespace(client_id="CL-0001"), url=SITE, host="x")
    monkeypatch.setattr(runner.GenerateJob, "fail", lambda self, message: told.append(message))
    monkeypatch.setattr(runner, "publish_site_url", lambda s: SITE)
    monkeypatch.setattr(runner, "_plan_site_problem", lambda *a: "")
    monkeypatch.setattr(runner, "_record_blogs", lambda *a: None)
    monkeypatch.setattr(client_research, "refresh_if_changed", lambda *a: None)
    monkeypatch.setattr(tp, "topic_store", lambda *a, **k: None)
    monkeypatch.setattr(tp, "SheetsTopicSink", lambda: None)
    monkeypatch.setattr(tp, "plan_topics", lambda *a, **k: SimpleNamespace(plans=[], queued_rows=[], skipped=skipped))
    assert runner._start_generate_job(registry, "", True, [site], None) is None
    assert says in told[0]
