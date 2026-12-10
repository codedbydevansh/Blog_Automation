"""Automatic interlinking: related published posts link to each other, following the SEO link rules."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import interlinker as il  # noqa: E402
import wp_publisher as wp  # noqa: E402

SITE = "https://blog.example"
HOST = "blog.example"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    monkeypatch.setenv("INTERLINK_LOG_PATH", str(tmp_path / "interlinks.jsonl"))
    for name in ("INTERLINK_ENABLED", "INTERLINK_MAX_SOURCES", "INTERLINK_MAX_INTERNAL_LINKS", "INTERLINK_MAX_NEW_PER_POST"):
        monkeypatch.delenv(name, raising=False)


def _post(pid, title, body, slug=None):
    return {"id": pid, "url": f"{SITE}/{slug or f'post-{pid}'}/", "title": title, "content": body}


NEW = il.make_target(
    10, f"{SITE}/posh-training-employees/", "POSH Training for Employees: What Every Staff Member Must Know",
    focus="posh training", long_tail="online posh training for employees", lsi=["sexual harassment training"],
)


# -- anchor phrases -------------------------------------------------------------
def test_anchor_phrases_put_keywords_first_and_skip_weak_phrases():
    phrases = NEW.phrases
    assert phrases[0] == "posh training"
    assert "online posh training for employees" in phrases
    assert "sexual harassment training" in phrases
    lowered = [p.lower() for p in phrases]
    assert "for employees" not in lowered            # starts on a stop word
    assert all(2 <= len(p.split()) <= 6 for p in phrases)
    assert all(p.lower() not in {"click here", "read more"} for p in phrases)


# -- inserting a link ------------------------------------------------------------
def test_wraps_existing_words_in_a_body_paragraph():
    html = "<h2>POSH training basics</h2>\n<p>Every company needs posh training once a year.</p>"
    out, anchor = il.insert_link(html, NEW.url, NEW.phrases)
    assert anchor == "posh training"
    assert out.startswith("<h2>POSH training basics</h2>")  # never in a heading
    assert f'<a href="{NEW.url}">posh training</a> once a year' in out


def test_never_links_inside_tables_figures_code_or_existing_links():
    html = (
        "<table><tr><td><p>posh training</p></td></tr></table>"
        "<figure><figcaption>posh training chart</figcaption></figure>"
        f'<p>See <a href="{SITE}/other/">posh training rules</a> and <code>posh training</code>.</p>'
    )
    assert il.insert_link(html, NEW.url, NEW.phrases) is None


def test_skips_paragraphs_that_already_hold_two_links():
    html = f'<p><a href="{SITE}/a/">A</a> and <a href="{SITE}/b/">B</a> cover posh training.</p>'
    assert il.insert_link(html, NEW.url, NEW.phrases) is None


def test_no_natural_anchor_means_no_link():
    assert il.insert_link("<p>Quarterly budgeting for marketing teams.</p>", NEW.url, NEW.phrases) is None


def test_prefers_an_anchor_not_used_before_for_the_same_target():
    html = "<p>Run posh training and sexual harassment training together.</p>"
    _, anchor = il.insert_link(html, NEW.url, NEW.phrases, avoid={"posh training"})
    assert anchor == "sexual harassment training"
    _, fallback = il.insert_link("<p>Run posh training yearly.</p>", NEW.url, NEW.phrases, avoid={"posh training"})
    assert fallback == "posh training"  # only phrase present: reuse beats no link


# -- planning --------------------------------------------------------------------
def test_only_related_posts_link_and_each_pair_once():
    related = _post(1, "POSH Act Checklist for Employers", "<p>Pair the checklist with posh training for staff.</p>")
    unrelated = _post(2, "Quarterly Budget Planning", "<p>Budgets also fund posh training sometimes.</p>")
    already = _post(3, "POSH Committee Duties", f'<p>Read <a href="{NEW.url}">our guide</a> on posh training.</p>')
    edits = il.plan_links([related, unrelated, already], [NEW], HOST)
    assert [e["source_id"] for e in edits] == [1]
    assert NEW.url in edits[0]["html"]


def test_self_links_and_source_caps(monkeypatch):
    me = _post(10, NEW.title, "<p>This post is about posh training.</p>", slug="posh-training-employees")
    full = _post(4, "POSH Policy Template", "".join(f'<p><a href="{SITE}/p{i}/">x</a></p>' for i in range(10))
                 + "<p>Add posh training to the policy.</p>")
    assert il.plan_links([me, full], [NEW], HOST) == []  # no self-link; full source skipped
    monkeypatch.setenv("INTERLINK_MAX_INTERNAL_LINKS", "20")
    assert [e["source_id"] for e in il.plan_links([me, full], [NEW], HOST)] == [4]


def test_at_most_max_sources_links_into_a_post(monkeypatch):
    monkeypatch.setenv("INTERLINK_MAX_SOURCES", "2")
    posts = [_post(i, f"POSH Topic {i} for Employers", "<p>Schedule posh training early.</p>") for i in range(1, 6)]
    assert len(il.plan_links(posts, [NEW], HOST)) == 2


def test_backfill_links_posts_both_ways_with_per_post_cap(monkeypatch):
    a = _post(1, "POSH Act Training Checklist",
              "<p>Start with posh training, then review the posh act checklist each year.</p>", slug="posh-act-checklist")
    b = _post(2, "POSH Training for Employees", "<p>Training works best next to a posh act checklist.</p>",
              slug="posh-training")
    monkeypatch.setattr(wp, "own_published_posts", lambda: [a, b])
    planned = il.interlink_all(dry_run=True)
    pairs = {(e["source_id"], e["target_id"]) for e in planned}
    assert pairs == {(1, 2), (2, 1)}
    assert not Path(il.log_path()).exists()  # dry run writes nothing


# -- applying --------------------------------------------------------------------
def test_link_new_post_updates_wordpress_and_logs(monkeypatch):
    # No request checkpoint here: keywords come from the title, so the source must share 2+ title words.
    src = _post(1, "POSH Training Checklist for Managers", "<p>Pair it with posh training.</p>")
    me = _post(10, NEW.title, "<p>new</p>", slug="posh-training-employees")
    monkeypatch.setattr(wp, "own_published_posts", lambda: [me, src])
    updates = {}
    monkeypatch.setattr(wp, "update_post_content", lambda pid, html: updates.__setitem__(pid, html))
    links = il.link_new_post(10, NEW.url, NEW.title)
    assert [link["source_id"] for link in links] == [1]
    assert f'<a href="{NEW.url}">posh training</a>' in updates[1]
    rec = json.loads(Path(il.log_path()).read_text(encoding="utf-8").splitlines()[0])
    assert rec["anchor"] == "posh training" and rec["target_url"] == NEW.url
    assert il.used_anchors(NEW.url) == {"posh training"}


def test_failed_update_is_not_logged(monkeypatch):
    src = _post(1, "POSH Act Checklist for Employers", "<p>Pair it with posh training.</p>")
    monkeypatch.setattr(wp, "own_published_posts", lambda: [src])

    def boom(pid, html):
        raise wp.WordPressError("HTTP 403", 403)

    monkeypatch.setattr(wp, "update_post_content", boom)
    assert il.link_new_post(10, NEW.url, NEW.title) == []
    assert not Path(il.log_path()).exists()


def test_disabled_does_nothing(monkeypatch):
    monkeypatch.setenv("INTERLINK_ENABLED", "false")
    monkeypatch.setattr(wp, "own_published_posts", lambda: pytest.fail("must not call WordPress"))
    assert il.link_new_post(10, NEW.url, NEW.title) == []


def test_wordpress_down_never_raises(monkeypatch):
    def down():
        raise wp.WordPressError("timeout")

    monkeypatch.setattr(wp, "own_published_posts", down)
    assert il.link_new_post(10, NEW.url, NEW.title) == []


def test_approval_path_uses_keywords_from_the_request_checkpoint(monkeypatch, tmp_path):
    from request_store import RequestStore

    monkeypatch.setenv("REQUEST_STATE_DIR", str(tmp_path / "requests"))
    store = RequestStore()
    state = store.new_state("req_abc123def4")
    state["content"] = {"package": {"focus_keyword": "posh training", "lsi_keywords": [], "plan": {}}}
    store.save(state)
    # Shares only "posh" with the new title, but that is a focus-keyword word: related.
    src = _post(1, "POSH Act Checklist for Employers", "<p>Pair it with posh training.</p>")
    monkeypatch.setattr(wp, "own_published_posts", lambda: [src])
    monkeypatch.setattr(wp, "update_post_content", lambda pid, html: None)
    links = il.link_new_post(10, NEW.url, NEW.title, request_id="req_abc123def4")
    assert [(link["source_id"], link["anchor"]) for link in links] == [(1, "posh training")]
