"""No WordPress draft when a blog is written; the blog page's buttons send it (and update the
sheet); Discord notifications switched off per client; panel edits are kept."""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import reliability_harness as h  # noqa: E402

import blog_actions  # noqa: E402
import blog_status  # noqa: E402
import client_wordpress  # noqa: E402
import discord_approval_bot as bot  # noqa: E402
import notifier  # noqa: E402
import runner  # noqa: E402
import wp_publisher as wp  # noqa: E402

PANEL = "https://panel.example/#/blog/CL-0001-tp_0123456789"


class _User:
    id = 1

    def __str__(self):
        return "vikas"


USER = _User()


def _no_draft_env(tmp_path, *, discord=True):
    env = h.Env(tmp_path, [h.make_row()])
    stored: list[tuple[str, int, str]] = []

    def store(path, data, mime):
        stored.append((path, len(data), mime))
        return f"https://store.example/blog-images/{path}"

    base = env.services
    env.services = lambda: dataclasses.replace(
        base(), auto_draft=lambda: False, store_image=store, panel_link=lambda rid: PANEL,
        discord_on=lambda: discord)
    return env, stored


# ---------------------------------------------------------------------------
# The pipeline
# ---------------------------------------------------------------------------
def test_a_blog_is_written_without_a_wordpress_draft(tmp_path):
    env, stored = _no_draft_env(tmp_path)
    [r] = env.run()
    assert r.status == "COMPLETED"
    assert env.wp.posts == {} and env.wp.media == {}, "nothing reaches WordPress"
    assert [s[0].split("/", 1)[1].endswith(".png") for s in stored] == [True], "the featured image is kept in Storage"
    assert stored[0][0].startswith(r.request_id + "/")
    state = env.store.load(r.request_id)
    assert state["wp"] is None and state["media"]["source_url"].startswith("https://store.example/")
    assert env.sheet.get(2, "wp_url") == "" and env.sheet.get(2, "approval_status") in {"PENDING_APPROVAL", "NEEDS_REVIEW"}
    [card] = env.discord.cards
    assert card["wp_post_id"] == 0 and card["preview_url"] == PANEL
    [audit] = env.audit.records.values()
    assert audit["wp_post_id"] == 0 and audit["preview_url"] == PANEL


def test_a_rerun_keeps_the_stored_image_and_makes_no_draft(tmp_path):
    env, stored = _no_draft_env(tmp_path)
    [r] = env.run()
    env.sheet.set(2, "status", "RETRY")
    env.run()
    assert len(stored) == 1 and env.wp.posts == {}


def test_turning_auto_drafts_back_on_uploads_the_images_to_wordpress(tmp_path):
    env, stored = _no_draft_env(tmp_path)
    [r] = env.run()
    base = env.services
    env.services = lambda: dataclasses.replace(base(), auto_draft=lambda: True)
    env.sheet.set(2, "status", "RETRY")
    env.run()
    assert len(env.wp.media) == 1 and len(env.wp.posts) == 1, "the stored image goes to WordPress with the draft"


def test_discord_off_means_no_audit_row_and_no_card(tmp_path):
    env, _ = _no_draft_env(tmp_path, discord=False)
    [r] = env.run()
    assert r.status == "COMPLETED"
    assert env.discord.cards == [] and env.audit.records == {}
    assert "approval_card(Discord off for this client)" in r.notifications
    assert env.sheet.get(2, "approval_status") in {"PENDING_APPROVAL", "NEEDS_REVIEW"}


def test_a_failure_alert_is_not_posted_for_a_client_with_discord_off():
    sent = []
    n = notifier.Notifier(transport=lambda embed, retry: sent.append(embed), attempts=1)
    alert = notifier.Alert(kind="manual_intervention", request_id="req_abc123def456", execution_id="ex", sheet_row=2)
    with notifier.discord_for_client(SimpleNamespace(discord_notifications=False)):
        assert n.send(alert) is False
    assert sent == [] and "req_abc123def456" in n.handled_requests
    with notifier.discord_for_client(SimpleNamespace(discord_notifications=True)):
        assert n.send(alert) is True
    assert len(sent) == 1


def test_per_client_alerts_skip_clients_with_discord_off():
    import alerts

    class Reg:
        def list_clients(self):
            return [SimpleNamespace(client_id="CL-0001", discord_notifications=False),
                    SimpleNamespace(client_id="CL-0002", discord_notifications=True)]

    assert alerts._discord_off_clients(Reg()) == {"CL-0001"}

    class Broken:
        def list_clients(self):
            raise RuntimeError("down")

    assert alerts._discord_off_clients(Broken()) == set(), "unknown means on"


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------
def test_only_blogs_in_the_library_wait_for_the_button(monkeypatch):
    monkeypatch.setattr(runner.client_registry, "configured", lambda: True)
    monkeypatch.setattr(runner.blog_library, "enabled", lambda: True)
    monkeypatch.delenv("WP_AUTO_DRAFT", raising=False)
    client = SimpleNamespace(client_id="CL-0001")
    assert runner._auto_draft() is True, "a row of a site that is no client still gets its draft"
    with runner._filing(client, SimpleNamespace(client_id="CL-0001", plan_id="tp_0123456789")):
        assert runner._auto_draft() is False
        monkeypatch.setenv("WP_AUTO_DRAFT", "true")
        assert runner._auto_draft() is False, "never on a test site: only with the client's own WordPress"
        monkeypatch.setattr(wp, "active_site", lambda: SimpleNamespace(host="client.example"))
        assert runner._auto_draft() is True


def test_the_card_links_to_the_blog_page(monkeypatch):
    monkeypatch.setenv("ADMIN_PANEL_URL", "https://panel.example/")
    with runner._filing(SimpleNamespace(client_id="CL-0001"), SimpleNamespace(client_id="CL-0001", plan_id="tp_0123456789")):
        assert runner._panel_link("req_abc123def456") == PANEL
    with runner._filing(SimpleNamespace(client_id="CL-0001"), None):
        assert runner._panel_link("req_abc123def456") == "https://panel.example/#/blog/CL-0001-req_abc123def456"
    monkeypatch.setenv("ADMIN_PANEL_URL", "javascript:alert(1)")
    with runner._filing(SimpleNamespace(client_id="CL-0001"), None):
        assert runner._panel_link("req_abc123def456") == ""


def test_a_rerun_keeps_text_edited_in_the_panel():
    class Reg:
        def __init__(self, edited):
            self.edited = edited

        def get_blog(self, blog_id, select="*"):
            return {"edited_at": self.edited}

    def record():
        return {"title": "Run title", "content_html": "<p>run</p>", "meta_description": "m", "word_count": 1,
                "internal_links": [], "seo_title": "S", "slug": "s"}

    state = {"content": {"generated_at": "2026-12-16T10:00:00+00:00"}}
    blog = record()
    runner._keep_panel_edits(Reg("2026-12-16T11:00:00+00:00"), "B", blog, state)
    assert "content_html" not in blog and "title" not in blog and blog["seo_title"] == "S"
    blog = record()
    runner._keep_panel_edits(Reg("2026-12-16T09:00:00+00:00"), "B", blog, state)
    assert blog["content_html"] == "<p>run</p>", "a newer article replaces the edit"
    blog = record()
    runner._keep_panel_edits(Reg(None), "B", blog, state)
    assert blog["title"] == "Run title"


# ---------------------------------------------------------------------------
# The blog page's buttons
# ---------------------------------------------------------------------------
BLOG = {"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "status": "in_review", "title": "GST guide",
        "request_id": "req_abc123def456", "content_html": '<h2>A</h2><p>x</p>', "slug": "gst-guide",
        "meta_description": "About GST", "featured_image_url": ""}


class Reg:
    def __init__(self, blog=None, deliveries=()):
        self.blog = dict(BLOG, **(blog or {}))
        self.deliveries = list(deliveries)
        self.updates: list[dict] = []
        self.finished: list[tuple] = []
        self.queue: list[dict] = []

    def get_blog(self, blog_id, select="*"):
        return dict(self.blog)

    def get_client(self, client_id):
        return SimpleNamespace(client_id=client_id, platform="wordpress", show_toc=True)

    def wordpress_deliveries(self, states, blog_id=""):
        return self.deliveries

    def wordpress_login(self, client_id):
        return None

    def update_blog(self, blog_id, fields):
        self.updates.append(fields)

    def release_blog_actions(self, worker):
        return 0

    def has_queued_blog_action(self):
        return bool(self.queue)

    def claim_blog_action(self, worker=""):
        return self.queue.pop(0) if self.queue else None

    def finish_blog_action(self, action_id, status, message, *, result_url="", site_host="", result=None):
        self.finished.append((action_id, status, message, result_url, site_host))


@pytest.fixture
def fake_wp(monkeypatch):
    calls = {"sent": [], "existing": None, "recorded": []}
    monkeypatch.setenv("WP_SITE_URL", "https://test.example")
    site = SimpleNamespace(host="client.example", site_url="https://client.example")
    monkeypatch.setattr(client_wordpress, "draft_site", lambda reg, client: calls["site"])
    monkeypatch.setattr(wp, "using_site", lambda s: contextlib.nullcontext())
    calls["site"] = site
    monkeypatch.setattr(wp, "find_post_by_request_id", lambda rid, statuses=("draft",): calls["existing"])
    monkeypatch.setattr(client_wordpress, "prepare", lambda blog, host, fetch=None: (blog["content_html"], 55))

    def send_post(title, html, **kw):
        calls["sent"].append((title, html, kw))
        return {"post_id": kw.get("post_id") or 301, "status": "draft", "link": "https://client.example/?p=301",
                "created": not kw.get("post_id")}

    monkeypatch.setattr(wp, "send_post", send_post)
    monkeypatch.setattr(blog_actions, "_record_in_sheets", lambda rid, pid, link: calls["recorded"].append((rid, pid)))
    return calls


def test_the_button_sends_a_draft_to_the_clients_own_site(fake_wp):
    reg = Reg()
    out = blog_actions.send_draft(reg, BLOG["blog_id"])
    assert out.ok and "Draft created" in out.message and "Nothing was published" in out.message
    [(title, html, kw)] = fake_wp["sent"]
    assert kw["status"] == "draft" and kw["featured_media"] == 55 and kw["request_id"] == BLOG["request_id"]
    assert kw["excerpt"] == "About GST" and title == "GST guide"
    assert reg.updates == [{"draft_url": "https://client.example/?p=301", "wp_post_id": 301}]
    assert out.url == "https://client.example/wp-admin/post.php?post=301&action=edit" and out.host == "client.example"
    assert fake_wp["recorded"] == [(BLOG["request_id"], 301)], "Sheet1 and the Audit_Log follow"


def test_a_second_click_updates_the_same_post(fake_wp):
    fake_wp["existing"] = {"post_id": 301, "status": "draft"}
    out = blog_actions.send_draft(Reg(), BLOG["blog_id"])
    assert out.ok and "updated" in out.message and fake_wp["sent"][0][2]["post_id"] == 301


@pytest.mark.parametrize("live", ["publish", "future"])
def test_a_live_or_scheduled_post_is_never_touched(fake_wp, live):
    fake_wp["existing"] = {"post_id": 301, "status": live}
    out = blog_actions.send_draft(Reg(), BLOG["blog_id"])
    assert not out.ok and live in out.message and fake_wp["sent"] == []


@pytest.mark.parametrize("blog,deliveries,why", [
    ({"status": "published"}, (), "published"),
    ({"status": "generating"}, (), "generating"),
    ({"content_html": ""}, (), "no article"),
    ({"status": "approved"}, ({"state": "sent"},), "client's site"),
])
def test_blogs_that_cannot_be_sent(fake_wp, blog, deliveries, why):
    out = blog_actions.send_draft(Reg(blog, deliveries), BLOG["blog_id"])
    assert not out.ok and why in out.message and fake_wp["sent"] == []


def test_an_approved_blog_not_yet_delivered_can_be_sent(fake_wp):
    assert blog_actions.send_draft(Reg({"status": "approved"}), BLOG["blog_id"]).ok


def test_without_a_tested_client_login_nothing_goes_to_the_test_site(fake_wp):
    fake_wp["site"] = None
    out = blog_actions.send_draft(Reg(), BLOG["blog_id"])
    assert not out.ok and "not set up" in out.message and "Test connection" in out.message
    assert fake_wp["sent"] == [], "WP_SITE_URL is set, but no draft goes there"


def test_a_client_not_on_wordpress_is_told_to_copy_the_article(fake_wp):
    reg = Reg()
    reg.get_client = lambda client_id: SimpleNamespace(client_id=client_id, platform="webflow", show_toc=True)
    out = blog_actions.send_draft(reg, BLOG["blog_id"])
    assert not out.ok and "not on WordPress" in out.message and fake_wp["sent"] == []


def test_a_wordpress_error_is_reported_not_raised(fake_wp, monkeypatch):
    def boom(*a, **kw):
        raise wp.WordPressError("WordPress HTTP 500: down")

    monkeypatch.setattr(wp, "send_post", boom)
    out = blog_actions.send_draft(Reg(), BLOG["blog_id"])
    assert not out.ok and "Sending to" in out.message and "HTTP 500" in out.message


def test_the_watch_answers_every_waiting_click(fake_wp, monkeypatch):
    reg = Reg()
    reg.queue = [{"id": 1, "kind": "wordpress_draft", "blog_id": BLOG["blog_id"]},
                 {"id": 2, "kind": "nonsense", "blog_id": BLOG["blog_id"]}]
    watch = blog_actions.BlogActionWatch(registry_factory=lambda: reg, worker="vps-1")
    assert watch.poll() == 2
    assert reg.finished[0][:2] == (1, "done") and reg.finished[0][3].endswith("action=edit")
    assert reg.finished[1][:3] == (2, "failed", "Unknown action.")


def test_a_leftover_update_google_sheet_request_is_answered_not_left_waiting():
    # The Google Sheet blog library was removed on 2026-12-17.
    out = blog_actions.handle(Reg({}), {"id": 9, "kind": "sheet_sync", "blog_id": BLOG["blog_id"]})
    assert not out.ok and "removed" in out.message


# ---------------------------------------------------------------------------
# Discord: a card posted before the draft existed
# ---------------------------------------------------------------------------
def test_the_card_of_a_blog_without_a_draft_says_so():
    embed = bot.build_approval_embed(approval_id="apr_x", blog_title="T", source_url="", preview_url=PANEL,
                                     seo_title="S", meta_description="M", ai_cost="$0", has_draft=False)
    fields = {f.name: f.value for f in embed.fields}
    assert "WordPress Preview URL" not in fields and PANEL in fields["Blog in the Admin Panel"]
    assert bot.ApprovalView("apr_x", 0).children[0].label == "Approve"
    assert bot.ApprovalView("apr_x", 812).children[0].label == "Approve & Publish"


def test_approving_without_a_draft_publishes_nothing(monkeypatch):
    log = []
    monkeypatch.setattr(bot, "finalize_audit_status", lambda *a: log.append(("finalize",) + a[1:]) or True)
    monkeypatch.setattr(bot, "record_decision", lambda rid, d, actor, url="", registry=None: log.append(("decision", d)) or True)
    monkeypatch.setattr(bot, "_ledger_record", lambda *a: log.append(("ledger",)))
    monkeypatch.setattr(bot, "publish_wordpress_post_by_id", lambda pid: log.append(("PUBLISHED", pid)))
    monkeypatch.setattr(client_wordpress, "target_for_request", lambda rid, registry=None: None)
    messages = []

    async def followup(interaction, content, ephemeral=True):
        messages.append(content)

    async def validated(interaction):
        return True, {"request_id": "req_abc123def456", "blog_title": "T", "wp_post_id": "0", "preview_url": PANEL}

    monkeypatch.setattr(bot, "_safe_followup_send", followup)
    interaction = SimpleNamespace(message=None, channel=None, user=USER)

    async def run():
        view = bot.ApprovalView("apr_x", 0)
        view._validate_and_lock = validated
        await view._on_approve(interaction)

    asyncio.run(run())
    assert ("finalize", "APPROVED", "vikas (1)", "", "APPROVED") in log and ("decision", "APPROVED_NO_DRAFT") in log
    assert not any(e[0] == "PUBLISHED" for e in log)
    assert "Nothing was published" in messages[0]


def test_a_test_site_draft_is_published_only_without_the_client_registry(monkeypatch):
    published = []
    monkeypatch.setattr(client_wordpress, "target_for_request", lambda rid, registry=None: None)
    monkeypatch.setattr(bot, "publish_wordpress_post_by_id", lambda pid: published.append(pid) or "https://test.example/p")
    monkeypatch.setattr(bot, "finalize_audit_status", lambda *a: True)
    monkeypatch.setattr(bot, "record_decision", lambda *a, **k: True)
    monkeypatch.setattr(bot, "_ledger_record", lambda *a: None)
    monkeypatch.setattr(bot, "_draft_on_test_site", lambda url: True)

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(bot, "_safe_followup_send", noop)

    async def validated(interaction):
        return True, {"request_id": "req_abc123def456", "blog_title": "T", "wp_post_id": "301",
                      "preview_url": "https://test.example/?p=301"}

    async def run():
        view = bot.ApprovalView("apr_x", 0)
        view._validate_and_lock = validated
        view._interlink = noop
        await view._on_approve(SimpleNamespace(message=None, channel=None, user=USER))

    import client_registry
    monkeypatch.setattr(client_registry, "configured", lambda: False)
    asyncio.run(run())
    assert published == [301], "only without the client registry (the old sheet-only setup)"

    # With the client registry there is no test site: an old test-site draft is not published.
    monkeypatch.setattr(client_registry, "configured", lambda: True)
    published.clear()
    asyncio.run(run())
    assert published == []


def test_approved_no_draft_moves_the_blog_to_approved():
    moves = []

    class R:
        def blog_by_request(self, rid):
            return {"blog_id": "CL-0001-tp_0123456789"}

        def move_blog_status(self, blog_id, status, **kw):
            moves.append((status, kw.get("note")))

    assert blog_status.record_decision("req_abc123def456", "APPROVED_NO_DRAFT", "vikas", registry=R())
    assert moves == [("approved", "Approved in Discord (no WordPress draft yet)")]


def test_discord_is_off_for_a_client_that_never_switched_it_on():
    import client_registry as cr

    assert cr.Client(client_id="CL-0099", name="New", website_url="https://new.example").discord_notifications is False
    with notifier.discord_for_client(SimpleNamespace()) as on:                         # unset counts as off
        assert on is False
    with notifier.discord_for_client(None) as on:                                      # the shared site stays on
        assert on is True


# ---------------------------------------------------------------------------
# No test site for clients: planning and row checks use the client's own website
# ---------------------------------------------------------------------------
def test_a_clients_blogs_are_planned_for_its_own_site(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", "https://test.example")
    client_site = runner.ResearchSite("https://client.example", 0, 0, client=SimpleNamespace(client_id="CL-0001"))
    sheet_site = runner.ResearchSite("https://other.example", 0, 0)
    assert runner.publish_site_url(client_site) == "https://client.example"
    assert runner.publish_site_url(sheet_site) == "https://test.example"
    assert runner.publish_site_url() == "https://test.example"


def test_a_planned_row_may_name_the_clients_site():
    import validation
    from validation import parse_row

    settings = validation.ValidationSettings(wp_site_host="test.example")
    typed = parse_row(2, h.make_row(website="https://client.example"))
    planned = dataclasses.replace(typed, plan_id="tp_0123456789")
    assert not any("does not match" in e for e in validation.validate_request(planned, settings))
    assert any("does not match" in e for e in validation.validate_request(typed, settings)), "a typed-in row is still checked"


def test_a_live_post_stays_live_when_its_approval_could_not_be_recorded(monkeypatch):
    """Audit R2: the agent never takes a live post offline; it tells the approver instead."""
    import client_registry

    said = []
    monkeypatch.setattr(client_wordpress, "target_for_request", lambda rid, registry=None: None)
    monkeypatch.setattr(client_registry, "configured", lambda: False)
    monkeypatch.setattr(bot, "_draft_on_test_site", lambda url: True)
    monkeypatch.setattr(bot, "publish_wordpress_post_by_id", lambda pid: "https://test.example/p")
    monkeypatch.setattr(bot, "finalize_audit_status", lambda *a: False)
    import wp_publisher
    monkeypatch.setattr(wp_publisher, "_set_wordpress_post_status", lambda *a: said.append("STATUS CHANGED"))

    async def followup(interaction, content, ephemeral=True):
        said.append(content)

    async def validated(interaction):
        return True, {"request_id": "req_abc123def456", "blog_title": "T", "wp_post_id": "301", "preview_url": "x"}

    monkeypatch.setattr(bot, "_safe_followup_send", followup)

    async def run():
        view = bot.ApprovalView("apr_x", 301)
        view._validate_and_lock = validated
        await view._on_approve(SimpleNamespace(message=None, channel=None, user=USER))

    asyncio.run(run())
    assert len(said) == 1 and "Post #301 is live" in said[0] and "https://test.example/p" in said[0]
