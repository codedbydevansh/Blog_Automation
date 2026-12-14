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


class FakeWP:
    """In-memory WordPress: listing, fresh single-post reads and content updates."""

    def __init__(self, monkeypatch, *posts):
        self.posts = {p["id"]: {**p, "modified": "2026-01-01T00:00:00"} for p in posts}
        self.updates: dict[int, str] = {}
        self.version = 0
        monkeypatch.setattr(wp, "own_published_posts", self.listing)
        monkeypatch.setattr(wp, "get_own_post", lambda pid: dict(self.posts[pid]) if pid in self.posts else None)
        monkeypatch.setattr(wp, "update_post_content", self.update)

    def listing(self):
        return [dict(p) for p in self.posts.values()]

    def update(self, pid, html):
        self.edit(pid, html)
        self.updates[pid] = html

    def edit(self, pid, html):
        self.version += 1
        self.posts[pid] = {**self.posts[pid], "content": html, "modified": f"2026-01-01T00:00:{self.version:02d}"}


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
    updates = FakeWP(monkeypatch, me, src).updates
    links = il.link_new_post(10, NEW.url, NEW.title)
    assert [link["source_id"] for link in links] == [1]
    assert f'<a href="{NEW.url}">posh training</a>' in updates[1]
    rec = json.loads(Path(il.log_path()).read_text(encoding="utf-8").splitlines()[0])
    assert rec["anchor"] == "posh training" and rec["target_url"] == NEW.url
    assert il.used_anchors(NEW.url) == {"posh training"}


def test_failed_update_is_not_logged(monkeypatch):
    src = _post(1, "POSH Act Checklist for Employers", "<p>Pair it with posh training.</p>")
    FakeWP(monkeypatch, src)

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
    FakeWP(monkeypatch, src)
    links = il.link_new_post(10, NEW.url, NEW.title, request_id="req_abc123def4")
    assert [(link["source_id"], link["anchor"]) for link in links] == [(1, "posh training")]


# -- overlapping runs and edits made after the read (issue #23) -------------------
OTHER = il.make_target(
    11, f"{SITE}/posh-committee-guide/", "POSH Committee Guide for Employers",
    focus="internal committee", long_tail="", lsi=[],
)
SHARED = _post(1, "POSH Training and Internal Committee Checklist",
               "<p>Start with posh training for staff.</p><p>Then set up the posh committee guide for employers.</p>")


def test_two_runs_planned_from_the_same_snapshot_keep_both_links(monkeypatch):
    fake = FakeWP(monkeypatch, SHARED)
    snapshot = fake.listing()  # both runs read post 1 before either writes
    monkeypatch.setattr(wp, "own_published_posts", lambda: [dict(p) for p in snapshot])
    first = il.link_new_post(10, NEW.url, NEW.title, request_id="")
    second = il.link_new_post(11, OTHER.url, OTHER.title, request_id="")
    assert [link["source_id"] for link in first] == [1] and [link["source_id"] for link in second] == [1]
    final = fake.posts[1]["content"]
    assert il.links_to(final, NEW.url) and il.links_to(final, OTHER.url)


def test_edit_made_in_wordpress_after_the_read_is_kept(monkeypatch):
    fake = FakeWP(monkeypatch, SHARED)
    stale = fake.listing()
    fake.edit(1, SHARED["content"] + "<p>A paragraph an editor added.</p>")
    monkeypatch.setattr(wp, "own_published_posts", lambda: [dict(p) for p in stale])
    assert il.link_new_post(10, NEW.url, NEW.title)
    final = fake.posts[1]["content"]
    assert "A paragraph an editor added." in final and il.links_to(final, NEW.url)


def test_link_already_added_since_the_read_is_not_written_or_logged_twice(monkeypatch):
    fake = FakeWP(monkeypatch, SHARED)
    stale = fake.listing()
    assert il.link_new_post(10, NEW.url, NEW.title)  # first run links post 1
    monkeypatch.setattr(wp, "own_published_posts", lambda: [dict(p) for p in stale])
    fake.updates.clear()
    assert il.link_new_post(10, NEW.url, NEW.title) == []
    assert fake.updates == {}
    assert len(Path(il.log_path()).read_text(encoding="utf-8").splitlines()) == 1


def test_overlapping_runs_in_threads_never_interleave(monkeypatch):
    import threading
    import time

    fake = FakeWP(monkeypatch, SHARED)
    active, overlaps = [0], []
    real_listing, real_update = fake.listing, fake.update

    def listing():
        active[0] += 1
        if active[0] > 1:
            overlaps.append(True)
        time.sleep(0.05)
        return real_listing()

    def update(pid, html):
        time.sleep(0.05)
        real_update(pid, html)

    monkeypatch.setattr(wp, "own_published_posts", listing)
    monkeypatch.setattr(wp, "update_post_content", update)
    real_link = il._link_new_post

    def counted(*args):
        try:
            return real_link(*args)
        finally:
            active[0] -= 1

    monkeypatch.setattr(il, "_link_new_post", counted)
    runs = [threading.Thread(target=il.link_new_post, args=(10, NEW.url, NEW.title)),
            threading.Thread(target=il.link_new_post, args=(11, OTHER.url, OTHER.title))]
    for t in runs:
        t.start()
    for t in runs:
        t.join()
    assert not overlaps
    final = fake.posts[1]["content"]
    assert il.links_to(final, NEW.url) and il.links_to(final, OTHER.url)


def test_lock_held_elsewhere_skips_without_raising(monkeypatch):
    FakeWP(monkeypatch, SHARED)
    monkeypatch.setattr(il, "LOCK_WAIT_SECONDS", 0.2)
    with il._run_lock():
        result = []
        import threading

        t = threading.Thread(target=lambda: result.append(il.link_new_post(10, NEW.url, NEW.title)))
        t.start()
        t.join()
    assert result == [[]]
