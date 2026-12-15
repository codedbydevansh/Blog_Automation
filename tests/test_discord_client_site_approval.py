"""Discord approval of a WordPress client's blog: the Supabase move comes first (#30), and a
failed client lookup never publishes on the test site (#31)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import blog_status  # noqa: E402
import client_wordpress  # noqa: E402
import discord_approval_bot as bot  # noqa: E402

REC = {"request_id": "req_abc123def456", "blog_title": "GST Audit Checklist", "status": "PENDING"}


class Calls:
    def __init__(self, *, moved=True, finalized=True, withdrawn=True, status="in_review"):
        self.moved, self.finalized, self.withdrawn = moved, finalized, withdrawn
        self.status = status
        self.log: list[tuple] = []
        self.messages: list[str] = []


@pytest.fixture
def calls(monkeypatch):
    c = Calls()

    def record_decision(request_id, decision, actor, live_url="", registry=None):
        c.log.append(("record_decision", decision))
        return c.moved

    def finalize(approval_id, status, actor, url="", approval=""):
        c.log.append(("finalize", status, approval))
        return c.finalized

    def withdraw(blog_id, actor, registry=None):
        c.log.append(("withdraw", blog_id))
        return c.withdrawn

    async def followup(interaction, content, ephemeral=True):
        c.messages.append(content)

    monkeypatch.setattr(bot, "record_decision", record_decision)
    monkeypatch.setattr(bot, "finalize_audit_status", finalize)
    monkeypatch.setattr(bot, "withdraw_site_approval", withdraw)
    monkeypatch.setattr(bot, "_ledger_record", lambda *a: c.log.append(("ledger",) + a[1:2]))
    monkeypatch.setattr(bot, "_safe_followup_send", followup)
    monkeypatch.setattr(client_wordpress, "deliver", lambda blog_id: (
        c.log.append(("deliver", blog_id)) or client_wordpress.Result(blog_id, "sent", host="bakshiandassociates.com",
                                                                        status="draft")))
    return c


def _approve(c: Calls) -> bot.ApprovalView:
    target = client_wordpress.Target(
        blog={"blog_id": "CL-0001-tp_0123456789", "status": c.status},
        client=SimpleNamespace(client_id="CL-0001", platform="wordpress"),
        login={"site_url": "https://bakshiandassociates.com", "username": "agent", "app_password": "x" * 24})
    interaction = SimpleNamespace(message=None, channel=None)

    async def run():
        view = bot.ApprovalView("apr_abc", 812)
        await view._approve_for_client_site(interaction, REC, target, REC["blog_title"], "vikas (1)")
        return view

    return asyncio.run(run())


def _buttons_enabled(view) -> bool:
    return all(not b.disabled for b in view.children)


def test_a_failed_status_move_finalizes_nothing_and_keeps_the_card(calls):
    calls.moved = False
    view = _approve(calls)
    assert calls.log == [("record_decision", "APPROVED_FOR_SITE")], "no sheet, ledger or delivery after a failed move"
    assert _buttons_enabled(view)
    assert len(calls.messages) == 1 and "Could not mark the blog **Approved**" in calls.messages[0]
    assert "try again" in calls.messages[0]


def test_the_move_comes_before_the_sheet_and_the_ledger(calls):
    view = _approve(calls)
    assert [entry[0] for entry in calls.log] == ["record_decision", "finalize", "ledger", "deliver"]
    assert ("finalize", "APPROVED", "SENT_TO_SITE") in calls.log
    assert not _buttons_enabled(view)


def test_a_failed_audit_log_update_withdraws_the_approval(calls):
    calls.finalized = False
    view = _approve(calls)
    assert [entry[0] for entry in calls.log] == ["record_decision", "finalize", "withdraw"]
    assert ("withdraw", "CL-0001-tp_0123456789") in calls.log
    assert "Nothing was sent" in calls.messages[0] and _buttons_enabled(view)


def test_a_blog_already_approved_in_the_panel_is_not_withdrawn(calls):
    calls.finalized, calls.status = False, "approved"
    _approve(calls)
    assert [entry[0] for entry in calls.log] == ["record_decision", "finalize"]


def test_a_withdrawal_that_fails_says_so_loudly(calls):
    calls.finalized, calls.withdrawn = False, False
    _approve(calls)
    assert "still Approved in the blog library" in calls.messages[0]


def test_withdraw_site_approval_moves_the_blog_back_to_review():
    moves = []

    class Reg:
        def move_blog_status(self, blog_id, status, **kw):
            moves.append((blog_id, status, kw["by"]))

    assert blog_status.withdraw_site_approval("CL-0001-tp_0123456789", "vikas (1)", registry=Reg())
    assert moves == [("CL-0001-tp_0123456789", "in_review", "discord:vikas (1)")]


def test_a_registry_error_never_publishes_on_the_test_site(calls, monkeypatch):
    """#31: the lookup failed, so nobody knows where the blog goes: refuse, keep the card."""
    published = []

    def lookup_fails(request_id, registry=None):
        raise client_wordpress.TargetLookupError("client registry lookup failed: RegistryError")

    async def validated(interaction):
        return True, dict(REC, wp_post_id="812")

    monkeypatch.setattr(client_wordpress, "target_for_request", lookup_fails)
    monkeypatch.setattr(bot, "publish_wordpress_post_by_id", lambda post_id: published.append(post_id) or "https://test")
    interaction = SimpleNamespace(message=None, channel=None, user=SimpleNamespace(id=1))

    async def run():
        view = bot.ApprovalView("apr_abc", 812)
        monkeypatch.setattr(view, "_validate_and_lock", validated)
        await view._on_approve(interaction)
        return view

    view = asyncio.run(run())
    assert published == [], "nothing goes live on WP_SITE_URL"
    assert calls.log == [], "nothing is recorded in the sheet, the ledger or Supabase"
    assert _buttons_enabled(view)
    assert len(calls.messages) == 1 and "client registry error" in calls.messages[0] and "try again" in calls.messages[0]


def test_a_draft_on_a_clients_site_is_never_published_from_the_test_site_path(calls, monkeypatch):
    """The client's login was removed after its review draft was made on its own site: the
    post ID means another post on the test site, so nothing is published or recorded."""
    published = []

    async def validated(interaction):
        return True, dict(REC, wp_post_id="812", preview_url="https://bakshiandassociates.com/?p=812")

    monkeypatch.setenv("WP_SITE_URL", "https://test-site.example")
    monkeypatch.setattr(client_wordpress, "target_for_request", lambda request_id, registry=None: None)
    monkeypatch.setattr(bot, "publish_wordpress_post_by_id", lambda post_id: published.append(post_id) or "https://test")
    interaction = SimpleNamespace(message=None, channel=None, user=SimpleNamespace(id=1))

    async def run():
        view = bot.ApprovalView("apr_abc", 812)
        monkeypatch.setattr(view, "_validate_and_lock", validated)
        await view._on_approve(interaction)
        return view

    view = asyncio.run(run())
    assert published == [] and calls.log == [] and _buttons_enabled(view)
    assert len(calls.messages) == 1 and "client's own WordPress site" in calls.messages[0]


@pytest.mark.parametrize("url,on_test_site", [
    ("https://test-site.example/?p=5", True), ("https://www.test-site.example/?p=5", True), ("", True),
    ("https://bakshiandassociates.com/?p=5", False)])
def test_which_drafts_are_on_the_test_site(monkeypatch, url, on_test_site):
    monkeypatch.setenv("WP_SITE_URL", "https://test-site.example")
    assert bot._draft_on_test_site(url) is on_test_site
