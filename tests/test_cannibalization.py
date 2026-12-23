"""Content index, vectors and the ALLOW / REVIEW / BLOCK decision. No network."""

import asyncio
import json
import sys
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cannibalization as can
import content_index as ci
import embeddings
import seo_config
import seo_store
import topic_planner as tp

HOST = "client.example"
AXES = ["divorce", "bail", "cheque", "tenant", "property", "custody"]


def fake_vectors(texts):
    """A vector per text from the subject words in it, so similarity is predictable."""
    out = []
    for t in texts:
        v = [float(t.lower().count(a)) for a in AXES] + [0.05]
        out.append(embeddings._unit(v))
    return out


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("SEO_CANNIBALIZATION_ENABLED", "true")
    monkeypatch.setattr(embeddings, "embed", fake_vectors)


def post(n, title, keyword="", **kw):
    return ci.Item(HOST, f"post:{n}", "post", title, url=f"https://{HOST}/p{n}/", post_id=n, focus_keyword=keyword, **kw)


def test_same_keyword_in_another_order_is_blocked_with_the_page_to_update():
    d = can.decide("A new guide", "faridabad tenant eviction", "", [post(1, "Old page", "Tenant eviction in Faridabad")])
    assert d.action == can.BLOCK and d.update_url == f"https://{HOST}/p1/" and "update https://" in d.reason


def test_overlapping_keyword_alone_is_a_review(monkeypatch):
    monkeypatch.setattr(embeddings, "embed", lambda ts: [embeddings._unit([1.0, 0.0] if t.startswith("X") else [0.0, 1.0])
                                                         for t in ts])
    d = can.decide("X", "cheque bounce notice", "", [post(1, "Y", "cheque bounce")])
    assert d.action == can.REVIEW and d.conflicts[0].keyword_score == pytest.approx(0.67)


@pytest.mark.parametrize("score,action", [(0.95, can.BLOCK), (0.80, can.REVIEW), (0.40, can.ALLOW)])
def test_similarity_thresholds(monkeypatch, score, action):
    monkeypatch.setattr(ci, "vectors", lambda host, rows: {r.ref: array("f", [1.0]) for r in rows})
    monkeypatch.setattr(embeddings, "embed", lambda t: [array("f", [1.0])])
    monkeypatch.setattr(embeddings, "similarity", lambda a, b: score)
    assert can.decide("New", "brand new subject", "", [post(1, "Old", "something else")]).action == action


def test_a_page_already_shown_for_the_keyword_is_a_review():
    d = can.decide("Custody", "child custody rules", "", [post(1, "Cheque page", "cheque")], {f"https://www.{HOST}/p1": 40})
    assert d.action == can.REVIEW and d.conflicts[0].impressions == 40


def test_embeddings_down_is_a_review_never_an_allow(monkeypatch):
    def down(texts):
        raise embeddings.EmbeddingsUnavailable("HTTP 503")

    monkeypatch.setattr(embeddings, "embed", down)
    d = can.decide("Custody", "child custody", "", [post(1, "Bail", "bail")])
    assert d.action == can.REVIEW and d.degraded
    # The keyword check still runs, and still blocks.
    assert can.decide("Bail again", "bail", "", [post(1, "Bail", "bail")]).action == can.BLOCK


def test_an_uncalibrated_model_never_allows(monkeypatch):
    monkeypatch.setattr(embeddings, "model_name", lambda: "ollama:other")
    assert can.decide("Custody", "child custody", "", []).action == can.REVIEW


def test_vectors_of_another_model_are_never_compared(monkeypatch):
    rows = [post(1, "Divorce")]
    calls = []
    monkeypatch.setattr(embeddings, "embed", lambda t: calls.append(len(t)) or fake_vectors(t))
    ci.vectors(HOST, rows)
    ci.vectors(HOST, rows)
    assert calls == [1], "a stored vector is used again"
    monkeypatch.setattr(embeddings, "model_name", lambda: "ollama:other")
    ci.vectors(HOST, rows)
    assert calls == [1, 1], "another model makes its own"
    with pytest.raises(ValueError):
        embeddings.similarity(array("f", [1.0]), array("f", [1.0, 0.0]))


# -- embeddings client -------------------------------------------------------
class Resp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text, self.headers = status, data, text or json.dumps(data), {}

    def json(self):
        if self._data is None:
            raise ValueError
        return self._data


@pytest.mark.parametrize("answers,ok", [
    ([Resp(429), Resp(200, {"data": [{"index": 1, "embedding": [0, 2]}, {"index": 0, "embedding": [3, 0]}]})], True),
    ([Resp(401)], False),
    ([Resp(200, {"data": [{"index": 0, "embedding": [1, 0]}]})], False),          # one vector for two texts
    ([Resp(200, {"data": [{"index": 0}, {"index": 1}]})], False),
    ([Resp(200)] * 3, False),
])
def test_openrouter_vectors(monkeypatch, answers, ok):
    monkeypatch.undo()
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    queue = list(answers)
    monkeypatch.setattr(embeddings.requests, "post", lambda *a, **k: queue.pop(0))
    if ok:
        assert [list(v) for v in embeddings.embed(["a", "b"])] == [[1, 0], [0, 1]]
    else:
        with pytest.raises(embeddings.EmbeddingsUnavailable):
            embeddings.embed(["a", "b"])


# -- index -------------------------------------------------------------------
def row(n, title, modified, status="publish"):
    return {"id": n, "link": f"https://{HOST}/p{n}/", "title": {"rendered": title}, "excerpt": {"rendered": ""},
            "content": {"rendered": f"<p>About {title}.</p><h2>First &amp; last</h2>"}, "author": 2, "status": status,
            "modified_gmt": modified}


PAGE = ('<script type="application/ld+json" class="rank-math-schema">{"@graph":[{"@type":"BlogPosting",'
        '"keywords":"tenant rights,other","description":"What tenants can do."}]}</script>')


def test_sync_is_incremental_and_notices_deletions(monkeypatch):
    posts = {1: row(1, "Tenant", "2026-12-01T10:00:00"), 2: row(2, "Bail", "2026-12-02T10:00:00")}
    asked = []

    def get(url, params=None, auth=None, headers=None, timeout=None):
        if "/wp-json/" not in url:
            asked.append(url)
            return Resp(200, None, PAGE)
        rows = [p for p in posts.values() if p["modified_gmt"] >= str((params or {}).get("modified_after", ""))[:19]]
        asked.append(params.get("modified_after", "all"))
        return Resp(200, rows)

    monkeypatch.setattr(ci.safe_http, "get", get)
    first = ci.sync_site(f"https://{HOST}")
    item = ci.items(HOST)[0]
    assert first["changed"] == 2 and item.focus_keyword == "tenant rights" and item.h2s == ["First & last"]
    assert item.summary == "What tenants can do." and item.author_id == 2 and not item.own
    assert ci.sync_site(f"https://{HOST}")["fresh"], "not read again within max_age_hours"

    with seo_store.db() as con:
        con.execute("UPDATE index_sync SET synced_at='2026-01-01T00:00:00+00:00'")
    posts.pop(1)
    posts[3] = row(3, "Custody", "2026-12-05T10:00:00")
    asked.clear()
    second = ci.sync_site(f"https://{HOST}")
    assert (second["changed"], second["removed"], second["total"]) == (1, 1, 2)
    assert asked[0] == "2026-12-01T10:00:00Z", "only what changed since the last sync, with a day's overlap"
    assert asked.count(f"https://{HOST}/p2/") == 0, "an unchanged page is not opened again"


def test_a_failed_read_keeps_the_old_index(monkeypatch):
    ci.set_planned(HOST, [ci.Item(HOST, "plan:a", "plan", "Kept")])
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    monkeypatch.setattr(ci.safe_http, "get", lambda *a, **k: Resp(503, {}))
    with pytest.raises(ci.IndexUnavailable):
        ci.sync_site(f"https://{HOST}", force=True)
    assert [i.title for i in ci.items(HOST)] == ["Kept"]


def test_a_mistyped_setting_falls_back(monkeypatch, tmp_path):
    p = tmp_path / "seo.json"
    p.write_text('{"cannibalization": {"enabled": "no", "similarity_block": "high", "similarity_review": 0.7}}', encoding="utf-8")
    monkeypatch.setenv("SEO_CONFIG_PATH", str(p))
    monkeypatch.delenv("SEO_CANNIBALIZATION_ENABLED")
    s = seo_config.section("cannibalization")
    assert s["enabled"] is True and s["similarity_block"] == 0.86 and s["similarity_review"] == 0.7


# -- planner and Discord -----------------------------------------------------
class Reg(tp.TopicRegistry):
    pass


def plan(monkeypatch, tmp_path, ideas, count=1, dry_run=False, sent=None):
    from test_topic_planner import FakeLLM, MemorySink, crawl_fn

    monkeypatch.setattr(ci, "sync_site", lambda *a, **k: {})
    import discord_approval_bot as bot

    monkeypatch.setattr(bot, "send_topic_review", (sent if sent is not None else []).append)
    sink = MemorySink()
    res = tp.plan_topics("https://acme-crm.example", count, ask=FakeLLM(ideas), sink=sink, registry=Reg(tmp_path / "plans"),
                         crawl=crawl_fn, dry_run=dry_run, max_rounds=1)
    return res, sink


def test_a_review_topic_is_held_sent_and_used_after_approval(monkeypatch, tmp_path):
    from test_topic_planner import idea

    seen = {"action": can.REVIEW}
    monkeypatch.setattr(can, "decide", lambda *a, **k: can.Decision(seen["action"], "close topic", [can.Conflict("Old page", "https://acme-crm.example/old")]))
    sent: list = []
    ideas = [[idea("Quarterly Forecast Reviews That Work", "forecast review")]]
    res, _ = plan(monkeypatch, tmp_path, ideas, sent=sent)
    assert res.plans == [] and "held for review" in res.skipped[-1]["reason"]
    assert len(sent) == 1 and sent[0]["conflicts"][0]["url"] == "https://acme-crm.example/old"

    again, _ = plan(monkeypatch, tmp_path, ideas, sent=sent)
    assert again.plans == [] and len(sent) == 1, "one message per topic, not one per run"

    assert can.decide_review(sent[0]["id"], "approved", "Asha (1)")[0]
    assert not can.decide_review(sent[0]["id"], "dropped", "Someone (2)")[0], "decided once"
    used, _ = plan(monkeypatch, tmp_path, [[]], sent=sent)
    assert [p.title for p in used.plans] == ["Quarterly Forecast Reviews That Work"]
    assert can.get_review(sent[0]["id"])["state"] == "queued"


def test_a_blocked_topic_is_not_queued_and_names_the_page(monkeypatch, tmp_path):
    from test_topic_planner import idea

    monkeypatch.setattr(can, "decide", lambda *a, **k: can.Decision(can.BLOCK, "same focus keyword as 'Old': update https://x instead",
                                                                    [can.Conflict("Old", "https://x")]))
    sent: list = []
    res, _ = plan(monkeypatch, tmp_path, [[idea("Quarterly Forecast Reviews That Work", "forecast review")]], sent=sent)
    assert res.plans == [] and "update https://x instead" in res.skipped[-1]["reason"] and sent == []


def test_a_crash_in_the_check_holds_the_topic(monkeypatch, tmp_path):
    from test_topic_planner import idea

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(can, "decide", boom)
    res, _ = plan(monkeypatch, tmp_path, [[idea("Quarterly Forecast Reviews That Work", "forecast review")]])
    assert res.plans == []


def test_a_dry_run_holds_and_sends_nothing(monkeypatch, tmp_path):
    from test_topic_planner import idea

    monkeypatch.setattr(can, "decide", lambda *a, **k: can.Decision(can.REVIEW, "close", []))
    sent: list = []
    plan(monkeypatch, tmp_path, [[idea("Quarterly Forecast Reviews That Work", "forecast review")]], dry_run=True, sent=sent)
    assert sent == [] and can.get_review(1) is None


def test_only_an_approver_can_decide_in_discord(monkeypatch):
    import discord_approval_bot as bot

    monkeypatch.setenv("DISCORD_APPROVAL_CHANNEL_ID", "10")
    monkeypatch.delenv("DISCORD_ALERT_CHANNEL_ID", raising=False)
    monkeypatch.setenv("DISCORD_APPROVER_IDS", "1")
    said, saved = [], []

    async def say(interaction, text):
        said.append(text)

    monkeypatch.setattr(bot, "_safe_followup_send", say)
    monkeypatch.setattr(can, "decide_review", lambda i, s, a: saved.append((i, s)) or (True, {"state": s, "decided_by": a}))

    def press(user, channel=10):
        it = SimpleNamespace(user=SimpleNamespace(id=user), channel_id=channel, message=None)
        asyncio.run(bot.handle_topic_review(it, "queue", 4))

    press(2)
    press(1, channel=99)
    assert saved == [] and "not authorized" in said[0]
    press(1)
    assert saved == [(4, "approved")]
    embed = bot.build_topic_review_embed({"id": 4, "title": "T", "focus_keyword": "k", "host": HOST, "reason": "close",
                                          "conflicts": [{"title": "Old", "url": "https://x.example/a", "keyword_score": 0.5,
                                                         "similarity": 0.8}]})
    assert "https://x.example/a" in embed.fields[0].value and "Similarity: 0.80" in embed.fields[0].value


def test_a_hand_typed_topic_gets_a_note_not_a_block():
    ci.set_planned(HOST, [ci.Item(HOST, "sheet:row 4", "plan", "Tenant Rights", focus_keyword="tenant rights")])
    note = can.overlap_note(f"https://{HOST}", "Tenant Rights Guide", "tenant rights")
    assert note.startswith("BLOCK") and "Tenant Rights" in note
    assert can.overlap_note(f"https://{HOST}", "Tenant Rights Guide", "tenant rights", exclude=("sheet:row 4",)) == ""


# -- a site that cannot be read (audit A8) -------------------------------------
def _refused(monkeypatch):
    def refuse(*a, **k):
        raise ci.IndexUnavailable(f"{HOST} post list HTTP 403")

    monkeypatch.setattr(ci, "sync_site", refuse)
    monkeypatch.setattr(can, "_wordpress_site", lambda *a: None)


def _read_at(hours):
    from datetime import UTC, datetime, timedelta

    with seo_store.db() as con:
        ci._write(con, [post(1, "Bail guide", "bail")])
        con.execute("INSERT OR REPLACE INTO index_sync (host, last_modified, synced_at, signed_in) VALUES (?,?,?,0)",
                    (HOST, "", (datetime.now(UTC) - timedelta(hours=hours)).isoformat()))


def _decide(known=()):
    return can.Guard(f"https://{HOST}", known, dry_run=True).check("Cheque bounce", "cheque bounce", "", {})


def test_a_site_that_was_never_read_holds_every_topic(monkeypatch):
    _refused(monkeypatch)
    d = _decide()
    assert d.action == can.REVIEW and d.degraded and "HTTP 403" in d.reason


@pytest.mark.parametrize(("hours", "action"), [(5, can.ALLOW), (24 * 10, can.REVIEW)])
def test_a_recent_index_stands_in_and_an_old_one_does_not(monkeypatch, hours, action):
    _refused(monkeypatch)
    _read_at(hours)
    assert _decide().action == action


def test_the_crawls_list_of_posts_is_enough_for_a_site_without_the_wordpress_api(monkeypatch):
    _refused(monkeypatch)
    known = [SimpleNamespace(source="site_post", ref=f"https://{HOST}/bail", title="Bail guide", focus_keyword="")]
    assert _decide(known).action == can.ALLOW


def test_a_person_can_still_let_a_held_topic_through(monkeypatch):
    _refused(monkeypatch)
    g = can.Guard(f"https://{HOST}", [])
    assert g.check("Cheque bounce", "cheque bounce", "", {"idea": {}}).action == can.REVIEW
    with seo_store.db() as con:
        held = con.execute("SELECT id FROM topic_reviews WHERE host=?", (HOST,)).fetchone()["id"]
    can.decide_review(held, "approved", "Asha")
    assert g.check("Cheque bounce", "cheque bounce", "", {}).action == can.ALLOW
