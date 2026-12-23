"""An approval in Discord covers only the text its card was made from (audit S1, S2)."""
import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_client_registry import Resp, registry

import blog_status
import client_registry
import client_wordpress
import discord_approval_bot as bot

CARD = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
BLOG = {"blog_id": "CL-0001-tp_0123456789", "status": "in_review", "text_version": 3, "generated_at": "2026-12-24T09:50:00+00:00",
        "edited_at": None, "image_edited_at": None, "approval_needs_reason": False}
RID = "req_abc123def456"


class Reg:
    def __init__(self, **blog):
        self.blog = {**BLOG, **blog}

    def approval_state(self, rid):
        return self.blog


def _at(minutes):
    return (CARD + timedelta(minutes=minutes)).isoformat()


def test_the_text_on_the_card_may_be_approved():
    check = blog_status.check_card(RID, CARD, Reg())
    assert check == blog_status.CardCheck("", 3, "CL-0001-tp_0123456789", "in_review")
    assert blog_status.check_card(RID, CARD, Reg(edited_at=_at(-1))).problem == ""
    assert blog_status.check_card(RID, CARD, Reg(generated_at=_at(3))).problem == "", "this computer's clock may be a little ahead"


@pytest.mark.parametrize("changed", [{"edited_at": _at(1)}, {"image_edited_at": _at(1)}, {"generated_at": _at(30)}])
def test_a_later_change_is_not_covered_by_the_card(changed, monkeypatch):
    monkeypatch.setenv("ADMIN_PANEL_URL", "https://panel.example/")
    problem = blog_status.check_card(RID, CARD, Reg(**changed)).problem
    assert "changed after this card" in problem and "https://panel.example/#/blog/CL-0001-tp_0123456789" in problem


def test_failed_checks_need_the_panel_and_an_unknown_answer_is_not_a_yes():
    assert "written reason" in blog_status.check_card(RID, CARD, Reg(approval_needs_reason=True)).problem
    assert "written reason" in blog_status.check_card(RID, CARD, Reg(approval_needs_reason=None)).problem
    assert blog_status.check_card(RID, None, Reg()).problem

    class Down:
        def approval_state(self, rid):
            raise client_registry.RegistryError("down")

    assert "Could not check" in blog_status.check_card(RID, CARD, Down()).problem


def test_a_blog_that_is_not_in_the_library_is_decided_as_before():
    class Empty:
        def approval_state(self, rid):
            return None

    assert blog_status.check_card(RID, CARD, Empty()) == blog_status.CardCheck()


def test_the_registry_sends_the_version_and_reads_the_state():
    reg = registry({("POST", "/rest/v1/rpc/move_blog_status"): Resp(200, {"steps": ["approved"]}), ("GET", "/rest/v1/blogs"): Resp(200, [BLOG])})
    assert reg.approval_state(RID)["text_version"] == 3
    reg.move_blog_status(BLOG["blog_id"], "approved", by="discord:asha (1)", version=3, reason="Read against the Act")
    sent = reg._session.calls[-1].json
    assert sent["p_version"] == 3 and sent["p_reason"] == "Read against the Act"


@pytest.fixture
def run(monkeypatch):
    """Press Approve on a card whose blog is `blog`; what happened, in order."""
    def press(moved=True, finalized=True, **blog):
        log = []
        monkeypatch.setattr(client_registry, "configured", lambda: True)
        monkeypatch.setattr(client_registry, "ClientRegistry", lambda *a, **k: Reg(**blog))
        monkeypatch.setattr(client_wordpress, "target_for_request", lambda rid, registry=None: None)
        monkeypatch.setattr(bot, "record_decision", lambda rid, d, actor, url="", registry=None, version=None: log.append(("move", d, version)) or moved)
        monkeypatch.setattr(bot, "finalize_audit_status", lambda *a: log.append(("audit",)) or finalized)
        monkeypatch.setattr(bot, "withdraw_site_approval", lambda *a: log.append(("withdraw", a[0])) or True)
        monkeypatch.setattr(bot, "_ledger_record", lambda *a: log.append(("ledger",)))
        monkeypatch.setattr(bot, "publish_wordpress_post_by_id", lambda pid: log.append(("PUBLISHED", pid)))

        async def followup(interaction, content, ephemeral=True):
            log.append(("said", content))

        async def validated(interaction):
            return True, {"request_id": RID, "blog_title": "T", "wp_post_id": "0"}

        monkeypatch.setattr(bot, "_safe_followup_send", followup)

        async def go():
            view = bot.ApprovalView("apr_x", 0)
            view._validate_and_lock = validated
            await view._on_approve(SimpleNamespace(message=SimpleNamespace(created_at=CARD, embeds=[]), channel=None, user=SimpleNamespace(id=1)))
            return view

        view = asyncio.run(go())
        assert not any(e[0] == "PUBLISHED" for e in log)
        return log, view
    return press


def test_a_refused_card_records_nothing_and_stays_open(run):
    for blog in ({"edited_at": _at(1)}, {"approval_needs_reason": True}):
        log, view = run(**blog)
        assert [e[0] for e in log] == ["said"] and all(not b.disabled for b in view.children)


def test_the_blog_library_decides_before_the_audit_log(run):
    log, _ = run()
    assert [e[0] for e in log][:3] == ["move", "audit", "ledger"] and log[0] == ("move", "APPROVED_NO_DRAFT", 3)
    log, view = run(moved=False)
    assert [e[0] for e in log] == ["move", "said"] and all(not b.disabled for b in view.children)
    log, _ = run(finalized=False)
    assert [e[0] for e in log] == ["move", "audit", "withdraw", "said"]
    log, _ = run(finalized=False, status="approved")
    assert "withdraw" not in [e[0] for e in log], "it was approved in the panel before this click"
