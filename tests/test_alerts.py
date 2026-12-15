"""TK-1529: per-client alerts, deduplicated, stored as notifications and posted to Discord."""
from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alerts  # noqa: E402
import client_registry as cr  # noqa: E402
import notifier as nt  # noqa: E402
from test_client_registry import Resp, registry  # noqa: E402

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
SETTINGS = alerts.Settings(review_hours=48, repeat_hours=24, max_sends=3, max_per_run=10, grace_hours=6)


def _overview(**kw) -> dict:
    row = {"client_id": "CL-0001", "name": "Acme", "client_status": "active", "timezone": "Asia/Kolkata",
           "schedule_period": "week", "blogs_per_period": 2, "period_start": "2026-12-13T18:30:00Z", "period_done": 0,
           "on_track": "on_track", "behind_reason": None, "slots_soon": 2, "slots_soon_without_topic": 0, "queued_topics": 3}
    row.update(kw)
    return row


class FakeRegistry:
    """The tables the alert pass reads, in memory; notifications behave like the real table."""

    def __init__(self, overview=None, blogs=(), slots=(), deliveries=(), notifications=True):
        self.overview = [_overview()] if overview is None else overview
        self.blogs, self.slots, self.deliveries = list(blogs), list(slots), list(deliveries)
        self.rows: list[dict] | None = [] if notifications else None
        self.broken: set[str] = set()

    def client_overview(self, period, grace_hours, queue_days=7):
        if "overview" in self.broken:
            raise cr.RegistryError("Supabase down")
        return self.overview

    def alert_blogs(self, statuses=(), blog_ids=()):
        if "blogs" in self.broken:
            raise cr.RegistryError("Supabase down")
        ids = set(blog_ids)
        return [b for b in self.blogs if (b["blog_id"] in ids if ids else b["status"] in statuses)]

    def missed_slots(self, since):
        return [s for s in self.slots if datetime.fromisoformat(s["planned_at"].replace("Z", "+00:00")) >= since]

    def wordpress_deliveries(self, states):
        return [d for d in self.deliveries if d["state"] in states]

    def open_notifications(self):
        return None if self.rows is None else [dict(r) for r in self.rows if r.get("resolved_at") is None]

    def add_notification(self, row):
        if any(r["dedupe_key"] == row["dedupe_key"] and r.get("resolved_at") is None for r in self.rows):
            return None
        new = {**row, "id": len(self.rows) + 1, "sent_at": None, "times_sent": 0, "read_at": None,
               "resolved_at": None, "last_seen_at": NOW.isoformat()}
        self.rows.append(new)
        return dict(new)

    def update_notification(self, nid, fields):
        next(r for r in self.rows if r["id"] == nid).update(fields)

    def by_kind(self, kind):
        return [r for r in self.rows if r["kind"] == kind]


class FakeNotifier:
    def __init__(self, ok=True):
        self.posts, self.ok = [], ok

    def client_alert(self, title, message, *, client="", blog_id="", next_step=""):
        self.posts.append({"title": title, "message": message, "client": client, "blog_id": blog_id, "next": next_step})
        return self.ok


def _run(reg, note=None, now=NOW, **kw):
    return alerts.run(reg, note or FakeNotifier(), settings=kw.pop("settings", SETTINGS), now=now, **kw)


def _failed_blog(**kw):
    b = {"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "title": "Roof care", "status": "failed",
         "status_changed_at": "2026-12-14T10:00:00Z", "last_error": "content: model returned nothing", "request_id": "req_abcdef123456"}
    b.update(kw)
    return b


def test_each_kind_names_the_client_and_blog():
    reg = FakeRegistry(
        overview=[_overview(on_track="behind", behind_reason="1 slot(s) missed this week", slots_soon_without_topic=1)],
        blogs=[_failed_blog(),
               _failed_blog(blog_id="CL-0001-tp_aaaaaaaaaa", status="in_review", title="Gutters",
                            status_changed_at="2026-12-11T12:00:00Z")],
        slots=[{"slot_id": 7, "client_id": "CL-0001", "planned_at": "2026-12-13T04:30:00Z", "slot_at": "2026-12-13T04:30:00Z",
                "note": "not filled within 6 h"}],
        deliveries=[{"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "state": "failed", "attempts": 5,
                     "last_error": "HTTP 401 from the site"}])
    note = FakeNotifier()
    result = _run(reg, note)
    kinds = sorted(r["kind"] for r in reg.rows)
    assert kinds == sorted(alerts.KINDS) and result.posted == 5 and result.opened == 5
    by = {r["kind"]: r for r in reg.rows}
    assert "Acme (CL-0001)" in by["behind"]["message"] and "1 slot(s) missed this week" in by["behind"]["message"]
    assert "Sun 13 Dec 10:00 IST" in by["missed_slot"]["message"]
    assert "CL-0001-tp_0123456789" in by["generation_failed"]["message"] and "model returned nothing" in by["generation_failed"]["message"]
    assert "waited for approval for 3.0 days" in by["review_waiting"]["message"] and by["review_waiting"]["blog_id"] == "CL-0001-tp_aaaaaaaaaa"
    assert "after 5 attempt(s) (no more automatic retries): HTTP 401" in by["publish_failed"]["message"]
    assert "Roof care" in by["publish_failed"]["message"]
    assert all(p["client"] == "Acme (CL-0001)" and p["next"] for p in note.posts)
    assert {p["blog_id"] for p in note.posts} >= {"CL-0001-tp_0123456789", "CL-0001-tp_aaaaaaaaaa"}


def test_a_short_review_and_an_on_track_client_raise_nothing():
    reg = FakeRegistry(blogs=[_failed_blog(status="in_review", status_changed_at="2026-12-13T12:00:00Z")])
    assert _run(reg).found == 0 and reg.rows == []


def test_an_issue_is_posted_once_then_again_only_after_the_interval_and_a_set_number_of_times():
    reg = FakeRegistry(blogs=[_failed_blog()])
    note = FakeNotifier()
    _run(reg, note)
    _run(reg, note, now=NOW + timedelta(hours=1))
    assert len(note.posts) == 1 and len(reg.rows) == 1          # no repeat within ALERT_REPEAT_HOURS
    reg.rows[0]["read_at"] = "2026-12-14T13:00:00Z"              # the team read it
    _run(reg, note, now=NOW + timedelta(hours=25))
    assert len(note.posts) == 2 and reg.rows[0]["times_sent"] == 2 and reg.rows[0]["read_at"] is None
    _run(reg, note, now=NOW + timedelta(hours=50))
    _run(reg, note, now=NOW + timedelta(hours=75))
    _run(reg, note, now=NOW + timedelta(days=30))
    assert len(note.posts) == 3 and len(reg.rows) == 1          # ALERT_MAX_SENDS, never endless


def test_a_missed_slot_is_posted_once_and_resolved_when_it_leaves_the_lookback():
    slot = {"slot_id": 7, "client_id": "CL-0001", "planned_at": "2026-12-13T04:30:00Z", "slot_at": "2026-12-13T04:30:00Z", "note": ""}
    reg = FakeRegistry(slots=[slot])
    note = FakeNotifier()
    _run(reg, note)
    _run(reg, note, now=NOW + timedelta(days=2))
    assert len(note.posts) == 1
    assert _run(reg, note, now=NOW + timedelta(days=8)).resolved == 1 and reg.rows[0]["resolved_at"]


def test_a_fixed_issue_is_resolved_and_can_open_again():
    reg = FakeRegistry(blogs=[_failed_blog()])
    note = FakeNotifier()
    _run(reg, note)
    reg.blogs[0]["status"] = "draft"                              # retried and generated
    assert _run(reg, note, now=NOW + timedelta(hours=1)).resolved == 1
    reg.blogs[0]["status"] = "failed"
    _run(reg, note, now=NOW + timedelta(hours=2))
    assert len(reg.rows) == 2 and len(note.posts) == 2


def test_an_open_alert_of_a_retired_kind_is_resolved():
    reg = FakeRegistry()
    reg.rows.append({"id": 1, "kind": "low_queue", "dedupe_key": "low_queue:CL-0001", "message": "old",
                     "sent_at": NOW.isoformat(), "times_sent": 1, "read_at": None, "resolved_at": None})
    reg.broken.add("overview")      # even when nothing else could be checked
    result = _run(reg)
    assert reg.by_kind("low_queue")[0]["resolved_at"] == NOW.isoformat() and result.resolved == 1


def test_an_unreadable_source_resolves_nothing_of_its_kind():
    reg = FakeRegistry(blogs=[_failed_blog()])
    _run(reg)
    reg.broken.add("blogs")
    result = _run(reg, now=NOW + timedelta(hours=1))
    assert result.resolved == 0 and reg.rows[0]["resolved_at"] is None and "blogs: Supabase down" in str(result)


def test_a_failure_the_runs_own_alert_covered_is_recorded_not_posted_again():
    reg = FakeRegistry(blogs=[_failed_blog()])
    note = FakeNotifier()
    result = _run(reg, note, handled_requests={"req_abcdef123456"})
    assert note.posts == [] and result.recorded == 1 and reg.rows[0]["times_sent"] == 1
    _run(reg, note, now=NOW + timedelta(hours=25), handled_requests=set())
    assert len(note.posts) == 1                                  # still failed a day later: posted


def test_a_discord_outage_leaves_the_alert_due():
    reg = FakeRegistry(blogs=[_failed_blog()])
    _run(reg, FakeNotifier(ok=False))
    assert reg.rows[0]["sent_at"] is None
    note = FakeNotifier()
    _run(reg, note, now=NOW + timedelta(minutes=5))
    assert len(note.posts) == 1 and reg.rows[0]["times_sent"] == 1


def test_posts_per_run_are_capped_and_the_rest_wait():
    blogs = [_failed_blog(blog_id=f"CL-0001-tp_00000000{i:02d}", request_id="") for i in range(5)]
    reg = FakeRegistry(blogs=blogs)
    note = FakeNotifier()
    settings = alerts.Settings(max_per_run=2)
    assert _run(reg, note, settings=settings).waiting == 3 and len(note.posts) == 2
    _run(reg, note, settings=settings, now=NOW + timedelta(minutes=5))
    _run(reg, note, settings=settings, now=NOW + timedelta(minutes=10))
    assert len(note.posts) == 5


def test_no_secret_reaches_a_notification_or_discord():
    reg = FakeRegistry(blogs=[_failed_blog(last_error="401 with Authorization: Bearer abcdef0123456789 api_key=sk-or-v1-0123456789abcdef")],
                       deliveries=[{"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "state": "failed", "attempts": 1,
                                    "last_error": "login failed for https://admin:hunter2pass@client.example/wp-json"}])
    note = FakeNotifier()
    _run(reg, note)
    text = " ".join(r["message"] for r in reg.rows) + " ".join(p["message"] for p in note.posts)
    assert "abcdef0123456789" not in text and "sk-or-v1" not in text and "hunter2pass" not in text
    assert "retried automatically, up to 5 attempts" in text


def test_a_missing_notifications_table_posts_nothing():
    reg = FakeRegistry(blogs=[_failed_blog()], notifications=False)
    note = FakeNotifier()
    result = _run(reg, note)
    assert note.posts == [] and "apply the TK-1529 migration" in str(result)


def test_paused_clients_raise_no_schedule_alerts():
    reg = FakeRegistry(overview=[_overview(client_status="paused", on_track="paused", slots_soon_without_topic=2)])
    assert _run(reg).found == 0


# ---------------------------------------------------------------------------
# Registry calls
# ---------------------------------------------------------------------------
def test_registry_calls_for_alerts():
    reg = registry({("POST", "/rest/v1/rpc/client_overview"): [Resp(200, [_overview()]), Resp(404, {"message": "not found"})],
                    ("GET", "/rest/v1/notifications"): [Resp(200, []), Resp(404, {"message": "missing"})],
                    ("POST", "/rest/v1/notifications"): [Resp(201, [{"id": 1}]), Resp(409, {"message": "duplicate key"})],
                    ("PATCH", "/rest/v1/notifications"): Resp(204),
                    ("GET", "/rest/v1/blogs"): Resp(200, []),
                    ("GET", "/rest/v1/schedule_slots"): Resp(200, [])})
    assert reg.client_overview("month", grace_hours=6, queue_days=7)[0]["client_id"] == "CL-0001"
    assert reg._session.calls[-1].json == {"p_period": "month", "p_grace_hours": 6, "p_queue_days": 7}
    assert reg.client_overview() is None                          # not migrated
    with pytest.raises(cr.RegistryError):
        reg.client_overview("year")
    assert reg.open_notifications() == [] and reg._session.calls[-1].params["resolved_at"] == "is.null"
    assert reg.open_notifications() is None
    assert reg.add_notification({"kind": "behind"}) == {"id": 1}
    assert reg.add_notification({"kind": "behind"}) is None    # already open (another run)
    reg.update_notification(5, {"resolved_at": "x"})
    assert reg._session.calls[-1].params == {"id": "eq.5"}
    reg.alert_blogs(("failed", "in_review"))
    params = reg._session.calls[-1].params
    assert params["status"] == "in.(failed,in_review)" and "content_html" not in params["select"]
    reg.alert_blogs(blog_ids=["CL-0001-tp_0123456789"])
    assert reg._session.calls[-1].params["blog_id"] == "in.(CL-0001-tp_0123456789)"
    with pytest.raises(cr.RegistryError):
        reg.alert_blogs(blog_ids=["x),status.eq.(y"])
    assert reg.alert_blogs() == []
    reg.missed_slots(NOW)
    assert reg._session.calls[-1].params["status"] == "eq.missed"


# ---------------------------------------------------------------------------
# Discord
# ---------------------------------------------------------------------------
def test_client_alert_embed_and_handled_requests():
    sent = []
    n = nt.Notifier(transport=lambda embed, retry: sent.append((embed, retry)), attempts=1)
    assert n.client_alert("Blog failed", "Acme: token=abc123secret broke", client="Acme (CL-0001)",
                          blog_id="CL-0001-tp_0123456789", next_step="Fix it")
    embed, retry = sent[0]
    fields = {f.name: f.value for f in embed.fields}
    assert retry is None and fields["Client"] == "Acme (CL-0001)"
    assert "CL-0001-tp_0123456789" in fields["Blog ID"] and "abc123secret" not in embed.description
    # A request alert marks its request handled; so does one deliberately not posted.
    n.send(nt.Alert(kind="manual_intervention", request_id="req_abcdef123456", execution_id="e", sheet_row=2))
    quiet = nt.Notifier(transport=lambda e, r: None, attempts=1, notify_retries=False)
    quiet.send(nt.Alert(kind="retry_scheduled", request_id="req_quiet0000001", execution_id="e", sheet_row=2))
    assert "req_abcdef123456" in n.handled_requests and "req_quiet0000001" in quiet.handled_requests
    assert not nt.Notifier(transport=lambda e, r: None, enabled=False).client_alert("t", "m")


def test_the_batch_never_fails_on_the_alert_check(monkeypatch):
    import runner

    monkeypatch.setattr(alerts, "enabled", lambda: True)
    monkeypatch.setattr(alerts, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    runner._raise_alerts(object(), nt.Notifier(transport=lambda e, r: None))
