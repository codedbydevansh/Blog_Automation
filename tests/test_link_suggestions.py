"""Link suggestions: which human posts are offered, with which sentence, once only. Never an edit."""

import asyncio
import sys
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import content_index as ci
import link_suggestions as ls
import seo_store
import wp_publisher as wp

HOST, BASE = "client.example", "https://client.example"
NEW = f"{BASE}/anticipatory-bail/"
GOOD = "<p>Arrest can be sudden. Many people then ask about <b>anticipatory bail</b> before the police act. Call us.</p>"


def post(pid, title, own=False, status="publish"):
    return ci.Item(host=HOST, ref=f"post:{pid}", kind="post", title=title, url=f"{BASE}/p{pid}/", post_id=pid, own=own, status=status)


@pytest.fixture
def site(monkeypatch):
    s = SimpleNamespace(items=[post(1, "Bail basics"), post(2, "Arrest rights"), post(3, "Trademark filing")],
                        like={"post:1": 0.9, "post:2": 0.7, "post:3": 0.2}, bodies={1: GOOD, 2: GOOD, 3: GOOD}, read=[])

    def body(base, pid):
        s.read.append(pid)
        return s.bodies.get(pid, "")

    def refuse(*a, **kw):
        raise AssertionError("a human post must never be written")

    monkeypatch.setattr(ci, "items", lambda host, kind="": s.items)
    monkeypatch.setattr(ci, "vectors", lambda host, rows: {
        i.ref: array("f", [1, 0] if i.post_id == 9 else [s.like[i.ref], 0]) for i in rows})
    monkeypatch.setattr(ls, "_body", body)
    monkeypatch.setattr(ls, "page_strength", lambda host: {})
    monkeypatch.setattr(wp, "update_post_content", refuse)
    return s


ROW = {"host": HOST, "post_id": 9, "url": NEW, "title": "Anticipatory Bail in India", "focus_keyword": "anticipatory bail", "client_id": ""}


def run(**kw):
    sent, logged = [], []
    line = ls.run(ROW, BASE, send=sent.append, log=logged.append, **kw)
    return sent, logged, line


def test_related_human_posts_with_the_exact_sentence(site):
    sent, logged, _ = run()
    rows = sent[0]
    assert [r["source_id"] for r in rows] == [1, 2], "post 3 is not related"
    assert rows[0]["sentence"] == "Many people then ask about anticipatory bail before the police act."
    assert rows[0]["anchor"] == "anticipatory bail" and rows[0]["edit_link"] == f"{BASE}/wp-admin/post.php?post=1&action=edit"
    assert logged[0][0][9] == "pending" and 3 not in site.read


def test_own_draft_linked_and_unfitting_posts_are_left_out(site):
    site.items = [post(1, "A", own=True), post(2, "B", status="draft"), post(4, "C"), post(5, "D")]
    site.like = {"post:4": 0.9, "post:5": 0.9}
    site.bodies = {4: f'<p>See <a href="{NEW}">this</a>. Then ask about anticipatory bail today please.</p>',
                   5: "<h2>Anticipatory bail</h2><p>Nothing that fits is here at all.</p>"}
    assert run()[:2] == ([], [])


def test_at_most_three_and_stronger_pages_first(site, monkeypatch):
    site.items = [post(n, f"P{n}") for n in range(1, 6)]
    site.like = {f"post:{n}": 0.7 for n in range(1, 6)}
    site.bodies = dict.fromkeys(range(1, 6), GOOD)
    from cannibalization import _url_key

    monkeypatch.setattr(ls, "page_strength", lambda host: {_url_key(f"{BASE}/p5/"): (1.0, "90 clicks and 900 impressions in 28 days")})
    rows = run()[0][0]
    assert len(rows) == 3 and rows[0]["source_id"] == 5 and "Page strength: 90 clicks" in rows[0]["reason"]


def test_a_dismissed_suggestion_never_comes_back(site, monkeypatch):
    first = run()[0][0][0]
    seen = []
    monkeypatch.setattr("sheets_client.set_link_suggestion_status", lambda *a: seen.append(a))
    assert ls.decide(first["id"], "dismissed", "Asha")["status"] == "dismissed"
    assert ls.decide(first["id"], "done", "Ben") is None and seen == [(first["id"], "dismissed", "Asha")]
    sent, logged, _ = run()
    assert sent == [] and logged == []


def test_a_sheet_that_is_down_does_not_post_to_discord_twice(site):
    sent = []

    def down(rows):
        raise RuntimeError("sheets down")

    with pytest.raises(RuntimeError):
        ls.run(ROW, BASE, send=sent.append, log=down)
    logged = []
    ls.run(ROW, BASE, send=sent.append, log=logged.append)
    assert len(sent) == 1 and len(logged[0]) == 2


def test_a_client_with_discord_off_still_gets_the_sheet_rows(site):
    sent, logged, _ = run(discord=False)
    assert sent == [] and len(logged[0]) == 2


def test_embeddings_down_is_tried_again_later(site, monkeypatch):
    import seo_jobs
    from embeddings import EmbeddingsUnavailable

    def down(*a):
        raise EmbeddingsUnavailable("HTTP 503")

    monkeypatch.setattr(ci, "vectors", down)
    monkeypatch.setattr(ci, "sync_site", lambda *a, **kw: {})
    monkeypatch.setattr(seo_jobs, "sites", lambda: [seo_jobs.Site(HOST, BASE)])
    monkeypatch.setattr(seo_jobs, "AFTER_PUBLISHING", [("links", "link_suggestions", seo_jobs._suggest_links)])
    seo_store.note_published(NEW, 9, "Anticipatory Bail in India")
    assert "not done (try 1)" in seo_jobs.after_publishing(None)[0]
    with seo_store.db() as con:
        assert con.execute("SELECT links_state FROM published_posts").fetchone()[0] == "waiting"


def test_the_message_and_its_buttons(site):
    import discord_approval_bot as bot

    rows = run()[0][0]
    embed = bot.build_link_suggestions_embed(rows)
    assert "anticipatory bail" in embed.fields[0].value and "written by people" in embed.description

    async def ids():
        return [c.custom_id for c in bot.LinkSuggestionView([r["id"] for r in rows]).children]

    got = asyncio.run(ids())
    assert len(got) == 4 and all(bot._LINK_ID_RE.match(i) for i in got)


@pytest.mark.parametrize("html,sentence", [
    ("<li>Ask for (anticipatory bail) when you fear arrest.</li>", "Ask for (anticipatory bail) when you fear arrest."),
    ("<p>Is anticipatory bail a right? No, it is not.</p>", "Is anticipatory bail a right?"),
    ("<p>We offer anticipatory bail, and more help too.</p>", "We offer anticipatory bail, and more help too.")])
def test_the_sentence_is_the_one_on_the_page(html, sentence):
    assert ls.place(html, NEW, ["anticipatory bail"]) == (sentence, "anticipatory bail")
