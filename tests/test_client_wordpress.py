"""TK-1527: optional WordPress publishing for WordPress clients."""
from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import blog_status  # noqa: E402
import client_wordpress as cw  # noqa: E402
import wp_publisher as wp  # noqa: E402

PW = "abcdEFGH1234ijklMNOP5678"
# Kept ahead of the real clock: wp_publisher refuses a scheduled post less than 5 minutes ahead of
# the real time, so a fixed past date makes the scheduling tests fail once that date has gone by.
NOW = (datetime.now(UTC) + timedelta(days=30)).replace(hour=10, minute=0, second=0, microsecond=0)


def _gmt(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S")
CLIENT_SITE = "https://bakshiandassociates.com"
TEST_IMG = "https://test-site.example/wp-content/uploads/featured-gst.webp"
FIG_IMG = "https://test-site.example/wp-content/uploads/chart.png"


# ---------------------------------------------------------------------------
# A WordPress site in memory
# ---------------------------------------------------------------------------
class Resp:
    def __init__(self, status: int, data=None, headers=None):
        self.status_code = status
        self._data = data
        self.text = json.dumps(data) if data is not None else ""
        self.headers = headers or {}
        self.url = ""

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeWP:
    """Posts and media of one site, as the agent's user (id 7) sees them through the REST API."""

    def __init__(self, base=CLIENT_SITE, user="agent", password=PW, caps=None):
        self.base, self.user, self.password = base, user, password
        self.caps = caps if caps is not None else {"edit_posts": True, "publish_posts": True, "upload_files": True}
        self.posts: dict[int, dict] = {}
        self.media: dict[int, dict] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.next_id = 100
        self.fail_next: list[int] = []
        self.publish_on_save = False

    # -- helpers
    def _auth_ok(self, auth) -> bool:
        return auth == (self.user, self.password)

    def _path(self, url: str) -> str:
        assert url.startswith(self.base), f"request to {url}, not {self.base}"
        return url[len(self.base):]

    def _post_json(self, p: dict) -> dict:
        return {"id": p["id"], "status": p["status"], "date_gmt": p.get("date_gmt", ""), "author": 7,
                "link": f"{self.base}/?p={p['id']}" if p["status"] != "publish" else f"{self.base}/{p.get('slug', 'post')}/",
                "content": {"raw": p.get("content", "")}, "title": {"raw": p.get("title", "")},
                "modified_gmt": _gmt(NOW)}

    # -- the REST API
    def get(self, url, auth=None, headers=None, params=None, timeout=None, **kw):
        path = self._path(url)
        self.calls.append(("GET", path, dict(params or {})))
        if not self._auth_ok(auth):
            return Resp(401, {"code": "invalid_username"})
        if path == "/wp-json/wp/v2/users/me":
            return Resp(200, {"id": 7, "username": self.user, "roles": ["author"], "capabilities": self.caps})
        if path == "/wp-json/wp/v2/posts":
            wanted = set(str((params or {}).get("status", "publish")).split(","))
            term = str((params or {}).get("search", ""))
            return Resp(200, [self._post_json(p) for p in self.posts.values()
                              if p["status"] in wanted and term in p.get("content", "")])
        m = re.fullmatch(r"/wp-json/wp/v2/posts/(\d+)", path)
        if m:
            p = self.posts.get(int(m.group(1)))
            return Resp(200, self._post_json(p)) if p else Resp(404, {"code": "rest_post_invalid_id"})
        if path == "/wp-json/wp/v2/media":
            term = str((params or {}).get("search", ""))
            return Resp(200, [{"id": i, "author": 7, "source_url": m_["url"], "title": {"raw": m_["title"]},
                               "description": {"raw": m_.get("description", "")}}
                              for i, m_ in self.media.items() if term in m_["title"] or term in m_.get("description", "")])
        return Resp(404, {})

    def post(self, url, auth=None, headers=None, json=None, data=None, timeout=None, **kw):  # noqa: A002
        path = self._path(url)
        self.calls.append(("POST", path, dict(json or {})))
        if not self._auth_ok(auth):
            return Resp(401, {"code": "invalid_username"})
        if self.fail_next:
            return Resp(self.fail_next.pop(0), {"code": "boom"})
        if path == "/wp-json/wp/v2/media":
            mid = self.next_id
            self.next_id += 1
            name = re.search(r'filename="([^"]+)"', headers["Content-Disposition"]).group(1)
            self.media[mid] = {"url": f"{self.base}/wp-content/uploads/{name}", "title": name.rsplit(".", 1)[0], "bytes": data}
            return Resp(201, {"id": mid, "source_url": self.media[mid]["url"]})
        m = re.fullmatch(r"/wp-json/wp/v2/media/(\d+)", path)
        if m:
            self.media[int(m.group(1))].update({k: v for k, v in (json or {}).items()})
            return Resp(200, {"id": int(m.group(1))})
        if path == "/wp-json/wp/v2/posts":
            pid = self.next_id
            self.next_id += 1
            self.posts[pid] = {"id": pid, **(json or {})}
            if self.publish_on_save:
                self.posts[pid]["status"] = "publish"
            return Resp(201, self._post_json(self.posts[pid]))
        m = re.fullmatch(r"/wp-json/wp/v2/posts/(\d+)", path)
        if m:
            p = self.posts.get(int(m.group(1)))
            if not p:
                return Resp(404, {"code": "rest_post_invalid_id"})
            p.update(json or {})
            return Resp(200, self._post_json(p))
        return Resp(404, {})


class FakeRegistry:
    def __init__(self, *, platform="wordpress", login=True, blog_status_="approved", scheduled_for=None):
        self.client = SimpleNamespace(client_id="CL-0001", platform=platform, host="bakshiandassociates.com")
        self.login = {"client_id": "CL-0001", "site_url": CLIENT_SITE, "username": "agent", "app_password": PW} if login else None
        self.blog = {
            "blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "request_id": "req_abc123def456",
            "status": blog_status_, "title": "GST Audit Checklist", "slug": "gst-audit-checklist",
            "meta_description": "What a GST audit checks.", "scheduled_for": scheduled_for, "published_url": None,
            "content_html": (f'<h2>Steps</h2><p>Read our <a href="https://bakshiandassociates.com/services/">services</a>.</p>'
                             f'<figure><img src="{FIG_IMG}" alt="GST audit chart"></figure>'),
            "featured_image_url": TEST_IMG, "featured_image_alt": "GST audit checklist on a desk",
        }
        self.delivery = {"blog_id": self.blog["blog_id"], "client_id": "CL-0001", "state": "pending", "attempts": 0,
                         "post_id": None, "wp_status": "", "wp_date": None, "wp_link": "", "updated_at": NOW.isoformat()}
        self.moves: list[tuple[str, dict]] = []
        self.tests: list[tuple[bool, str]] = []
        self.test_ok: bool | None = True   # "Test connection" in the panel passed

    def blog_by_request(self, request_id):
        return self.blog if request_id == self.blog["request_id"] else None

    def get_client(self, client_id):
        return self.client if client_id == "CL-0001" else None

    def wordpress_login(self, client_id):
        return dict(self.login) if self.login else None

    def wordpress_login_status(self, client_id):
        if not self.login:
            return None
        return {"client_id": client_id, "site_url": self.login["site_url"], "username": self.login["username"],
                "test_ok": self.test_ok}

    def get_blog(self, blog_id, select="*"):
        return dict(self.blog) if blog_id == self.blog["blog_id"] else None

    def wordpress_deliveries(self, states, blog_id=""):
        d = self.delivery
        return [dict(d)] if d and d["state"] in states and (not blog_id or blog_id == d["blog_id"]) else []

    def claim_wordpress_delivery(self, blog_id):
        # As claim_wordpress_delivery() in the database: pending or failed -> sending, atomically.
        d = self.delivery
        if not d or d["blog_id"] != blog_id or d["state"] not in ("pending", "failed"):
            return None
        d["state"] = "sending"
        return dict(d)

    def update_wordpress_delivery(self, blog_id, fields):
        self.delivery.update(fields)

    def move_blog_status(self, blog_id, status, **kw):
        self.moves.append((status, kw))
        self.blog["status"] = status
        if kw.get("scheduled_for"):
            self.blog["scheduled_for"] = kw["scheduled_for"]
        if kw.get("live_url"):
            self.blog["published_url"] = kw["live_url"]
        return {}

    def record_wordpress_test(self, client_id, ok, message):
        self.tests.append((ok, message))


@pytest.fixture
def site(monkeypatch):
    fake = FakeWP()
    monkeypatch.setattr(wp, "_http", lambda: fake)
    monkeypatch.setattr(cw, "_sheet", lambda *a, **k: None)
    monkeypatch.setattr(wp, "_backoff", lambda attempt: None)
    monkeypatch.setenv("WP_SITE_URL", "https://test-site.example")
    monkeypatch.setenv("WP_USERNAME", "test-user")
    monkeypatch.setenv("WP_APP_PASSWORD", "test pass word")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    return fake


def fetch(url):
    return (b"PNGDATA-" + url.encode(), "image/png")


# ---------------------------------------------------------------------------
# Which blogs go to a client's site
# ---------------------------------------------------------------------------
def test_only_a_wordpress_client_with_a_login_is_a_target(site):
    assert cw.target_for_request("req_abc123def456", FakeRegistry()) is not None
    assert cw.target_for_request("req_abc123def456", FakeRegistry(platform="webflow")) is None
    assert cw.target_for_request("req_abc123def456", FakeRegistry(login=False)) is None
    assert cw.target_for_request("req_unknown12345", FakeRegistry()) is None


@pytest.mark.parametrize("broken", ["blog_by_request", "get_client", "wordpress_login"])
def test_a_registry_error_is_not_no_client_site(site, broken):
    """#31: a failed lookup raises, so the approval never falls back to the test site."""
    import client_registry

    reg = FakeRegistry()

    def fail(*a, **k):
        raise client_registry.RegistryError("Supabase timed out")

    setattr(reg, broken, fail)
    with pytest.raises(cw.TargetLookupError):
        cw.target_for_request("req_abc123def456", reg)


def test_a_library_blog_whose_client_is_missing_is_a_lookup_error(site):
    reg = FakeRegistry()
    reg.get_client = lambda client_id: None
    with pytest.raises(cw.TargetLookupError):
        cw.target_for_request("req_abc123def456", reg)


def test_no_client_registry_in_use_means_the_test_site(site, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY")
    assert cw.target_for_request("req_abc123def456") is None


def test_the_password_never_shows_in_a_repr_or_an_error():
    s = wp.WPSite(CLIENT_SITE, "agent", PW, "CL-0001")
    t = cw.Target(blog={}, client=None, login={"app_password": PW})
    assert PW not in repr(s) and PW not in repr(t)
    assert cw._redact(f"boom {PW} and abcd EFGH", {"app_password": PW}) == "boom [password removed] and abcd EFGH"


def test_an_http_client_url_is_refused_before_any_request(site):
    with wp.using_site(wp.WPSite("http://bakshiandassociates.com", "agent", PW, "CL-0001")):
        with pytest.raises(wp.WordPressError, match="https://"):
            wp.post_state(1)
    assert site.calls == []


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
def test_an_approved_blog_goes_to_the_clients_site_as_a_draft_with_its_images(site):
    reg = FakeRegistry()
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "sent" and res.status == "draft" and res.host == "bakshiandassociates.com"
    (post,) = site.posts.values()
    assert post["status"] == "draft" and post["title"] == "GST Audit Checklist" and post["slug"] == "gst-audit-checklist"
    assert "<!-- content-agent:request=req_abc123def456 -->" in post["content"]
    assert "test-site.example" not in post["content"], "images must not stay on the test site"
    assert f"{CLIENT_SITE}/wp-content/uploads/" in post["content"]
    assert 'href="https://bakshiandassociates.com/services/"' in post["content"] and "nofollow" not in post["content"]
    featured = site.media[post["featured_media"]]
    assert featured["alt_text"] == "GST audit checklist on a desk"
    d = reg.delivery
    assert d["state"] == "sent" and d["post_id"] == post["id"] and d["wp_status"] == "draft" and d["attempts"] == 1
    assert all(c[2].get("status") != "publish" for c in site.calls)


def test_a_scheduled_blog_goes_as_a_scheduled_post(site):
    when = NOW + timedelta(days=2)
    reg = FakeRegistry(blog_status_="scheduled", scheduled_for=when.isoformat())
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    (post,) = site.posts.values()
    assert res.status == "future" and post["status"] == "future" and post["date_gmt"] == _gmt(when)
    assert f"scheduled on bakshiandassociates.com for {when:%Y-%m-%d} 10:00 UTC" in res.summary()


def test_a_schedule_already_past_is_sent_as_a_draft_and_says_so(site):
    reg = FakeRegistry(blog_status_="scheduled", scheduled_for=(NOW + timedelta(minutes=1)).isoformat())
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.status == "draft" and "scheduled time has passed" in reg.delivery["last_error"]


def test_sending_again_updates_the_same_post(site):
    reg = FakeRegistry()
    cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    reg.delivery.update(state="pending")
    reg.blog["title"] = "GST Audit Checklist (revised)"
    cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert len(site.posts) == 1 and next(iter(site.posts.values()))["title"] == "GST Audit Checklist (revised)"
    assert len(site.media) == 2, "the same images are reused, not uploaded twice"


def test_a_lost_delivery_record_finds_the_post_by_its_marker_instead_of_duplicating(site):
    reg = FakeRegistry()
    cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    reg.delivery.update(state="pending", post_id=None, wp_status="")
    cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert len(site.posts) == 1


def test_a_post_deleted_on_the_site_is_sent_again_as_a_new_post(site):
    reg = FakeRegistry()
    cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    site.posts.clear()
    reg.delivery.update(state="pending", wp_status="deleted")
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "sent" and len(site.posts) == 1


def test_a_wrong_password_is_recorded_as_failed_without_the_password(site):
    site.password = "someOtherPassword1234567"
    reg = FakeRegistry()
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "failed" and reg.delivery["state"] == "failed" and reg.delivery["attempts"] == 1
    assert "401" in reg.delivery["last_error"] and PW not in reg.delivery["last_error"]
    assert "failed" in res.summary()


@pytest.mark.parametrize("change, why", [
    (lambda r: r.blog.update(status="in_review"), "not approved"),
    (lambda r: setattr(r.client, "platform", "shopify"), "no longer on WordPress"),
    (lambda r: setattr(r, "login", None), "no WordPress login"),
])
def test_a_blog_that_should_not_go_is_cancelled(site, change, why):
    reg = FakeRegistry()
    change(reg)
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "cancelled" and why in res.error and reg.delivery["state"] == "cancelled"
    assert site.posts == {}


def test_a_plugin_that_publishes_on_save_is_caught(site):
    site.publish_on_save = True
    reg = FakeRegistry()
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "failed" and "instead of 'draft'" in res.error


def test_send_post_never_publishes(site):
    with wp.using_site(wp.WPSite(CLIENT_SITE, "agent", PW)):
        with pytest.raises(wp.WordPressError, match="Refusing"):
            wp.send_post("T", "<p>x</p>", request_id="req_abc123def456", status="publish")
        with pytest.raises(wp.WordPressError, match="5 minutes ahead"):
            wp.send_post("T", "<p>x</p>", request_id="req_abc123def456", status="future",
                          publish_at=datetime.now(UTC) + timedelta(minutes=1))


def test_failed_sends_are_retried_with_growing_gaps_then_given_up():
    row = {"state": "failed", "attempts": 2, "updated_at": (NOW - timedelta(minutes=20)).isoformat()}
    assert not cw._due(row, NOW)
    assert cw._due({**row, "updated_at": (NOW - timedelta(minutes=31)).isoformat()}, NOW)
    assert not cw._due({**row, "attempts": cw.MAX_ATTEMPTS, "updated_at": (NOW - timedelta(days=1)).isoformat()}, NOW)
    assert cw._due({"state": "pending"}, NOW)


# ---------------------------------------------------------------------------
# Keeping both sides in step
# ---------------------------------------------------------------------------
def _sent(site) -> tuple[FakeRegistry, dict]:
    reg = FakeRegistry()
    cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    return reg, next(iter(site.posts.values()))


def test_two_senders_of_the_same_row_post_it_once(site, monkeypatch):
    """#32: the approve path and the sync loop deliver the same pending row at once."""
    reg = FakeRegistry()
    second: list = []
    real_send = wp.send_post

    def send_while_another_sender_runs(*args, **kwargs):
        if not second:   # the other sender starts while this one is posting
            second.append(cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch))
        return real_send(*args, **kwargs)

    monkeypatch.setattr(wp, "send_post", send_while_another_sender_runs)
    first = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert first.state == "sent" and second[0].state == "sending"
    assert len(site.posts) == 1 and reg.delivery["state"] == "sent" and reg.delivery["attempts"] == 1
    assert "already being sent" in second[0].summary()


def test_a_row_already_sent_is_reported_not_sent_again(site):
    reg, _ = _sent(site)
    site.calls.clear()
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "sent" and "already on the client's site" in res.summary()
    assert site.calls == [] and len(site.posts) == 1


def test_a_sender_that_crashes_releases_its_claim(site):
    reg = FakeRegistry()

    def broken(*a, **k):
        raise RuntimeError("registry went away")

    reg.get_blog = broken
    with pytest.raises(RuntimeError):
        cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert reg.delivery["state"] == "failed" and reg.delivery["attempts"] == 1
    assert "interrupted: RuntimeError" in reg.delivery["last_error"]


def test_a_post_sent_to_the_old_site_is_not_updated_by_id_on_the_new_one(site):
    """#29: a post ID from the client's old host means nothing on the new one."""
    reg = FakeRegistry()
    reg.delivery.update(state="pending", post_id=999, wp_status="draft", site_url="https://old-site.example")
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "sent" and len(site.posts) == 1 and 999 not in site.posts
    assert not any(c[0] in ("POST", "PUT", "PATCH") and "/posts/999" in str(c[1]) for c in site.calls)
    assert reg.delivery["site_url"] == CLIENT_SITE and reg.delivery["post_id"] != 999


def test_a_post_on_the_old_site_is_not_synced_against_the_new_one(site):
    """#29: after the login moves to another host, posts sent to the old one are left alone."""
    reg, _ = _sent(site)
    reg.delivery["site_url"] = "https://old-site.example"
    site.calls.clear()
    assert cw.sync(reg, now=NOW) == []
    assert site.calls == [] and reg.moves == []


def test_published_in_wordpress_marks_the_blog_published_with_its_live_url(site):
    reg, post = _sent(site)
    post.update(status="publish")
    out = cw.sync(reg, now=NOW)
    assert reg.moves[-1][0] == "published" and reg.moves[-1][1]["live_url"] == f"{CLIENT_SITE}/gst-audit-checklist/"
    assert reg.moves[-1][1]["by"] == "wordpress:bakshiandassociates.com"
    assert reg.delivery["wp_status"] == "publish" and out == ["CL-0001-tp_0123456789: published"]


def test_scheduled_and_rescheduled_in_wordpress_are_followed(site):
    reg, post = _sent(site)
    first, second = _gmt(NOW + timedelta(days=6, minutes=-30)), _gmt(NOW + timedelta(days=8, minutes=-30))
    post.update(status="future", date_gmt=first)
    cw.sync(reg, now=NOW)
    assert reg.moves[-1][0] == "scheduled" and reg.moves[-1][1]["scheduled_for"].startswith(first[:16])
    post.update(date_gmt=second)
    cw.sync(reg, now=NOW)
    assert reg.moves[-1][1]["scheduled_for"].startswith(second[:16])
    post.update(status="draft", date_gmt="")
    cw.sync(reg, now=NOW)
    assert reg.moves[-1][0] == "approved" and "Unscheduled in WordPress" in reg.moves[-1][1]["note"]


@pytest.mark.parametrize("remove", ["trash", "delete"])
def test_deleted_in_wordpress_sends_the_blog_back_to_review(site, remove):
    reg, post = _sent(site)
    if remove == "trash":
        post.update(status="trash")
    else:
        site.posts.clear()
    cw.sync(reg, now=NOW)
    assert reg.moves[-1][0] == "in_review" and "Deleted in WordPress" in reg.moves[-1][1]["note"]
    assert reg.delivery["wp_status"] == ("trash" if remove == "trash" else "deleted")


def test_scheduling_in_the_panel_schedules_the_post(site):
    reg, post = _sent(site)
    when = NOW + timedelta(days=3)
    reg.blog.update(status="scheduled", scheduled_for=when.isoformat())
    out = cw.sync(reg, now=NOW)
    assert post["status"] == "future" and post["date_gmt"] == _gmt(when)
    assert reg.moves == [] and "post scheduled" in out[0]
    reg.blog.update(status="approved", scheduled_for=None)
    cw.sync(reg, now=NOW)
    assert post["status"] == "draft"


def test_a_withdrawn_approval_never_goes_live_by_itself(site):
    reg, post = _sent(site)
    post.update(status="future", date_gmt=_gmt(NOW + timedelta(days=6, minutes=-30)))
    cw.sync(reg, now=NOW)
    reg.blog.update(status="in_review", scheduled_for=None)   # approval withdrawn in the panel
    cw.sync(reg, now=NOW)
    assert post["status"] == "draft"


def test_nothing_changed_means_no_requests_but_the_read(site):
    reg, _ = _sent(site)
    site.calls.clear()
    assert cw.sync(reg, now=NOW) == []
    assert [c[0] for c in site.calls] == ["GET"]


def test_a_sync_error_is_recorded_and_others_go_on(site):
    reg, _ = _sent(site)
    site.password = "changedPassword123456789"
    out = cw.sync(reg, now=NOW)
    assert "sync failed" in out[0] and reg.delivery["last_error"].startswith("sync:")
    assert PW not in reg.delivery["last_error"]


# ---------------------------------------------------------------------------
# Connection test
# ---------------------------------------------------------------------------
def test_connection_test_reports_success_and_records_it(site):
    reg = FakeRegistry()
    ok, msg = cw.test_connection("CL-0001", reg)
    assert ok and "Connected as agent (author)" in msg and reg.tests == [(True, msg)]


@pytest.mark.parametrize("setup, expect", [
    (lambda s: setattr(s, "password", "wrongPassword12345678901"), "refused the user name or application password"),
    (lambda s: s.caps.update(publish_posts=False), "cannot schedule posts"),
])
def test_connection_test_explains_what_is_wrong(site, setup, expect):
    setup(site)
    ok, msg = cw.test_connection("CL-0001", FakeRegistry())
    assert not ok and expect in msg


def test_connection_test_without_a_login():
    ok, msg = cw.test_connection("CL-0001", FakeRegistry(login=False))
    assert not ok and "No WordPress login" in msg


def test_a_redirect_is_not_followed_with_the_password(site, monkeypatch):
    monkeypatch.setattr(site, "get", lambda *a, **k: Resp(301, None, {"Location": "https://www.bakshiandassociates.com/wp-json/"}))
    ok, msg = cw.test_connection("CL-0001", FakeRegistry())
    assert not ok and "redirects to https://www.bakshiandassociates.com" in msg


# ---------------------------------------------------------------------------
# Status flow and the sheet
# ---------------------------------------------------------------------------
def test_sheet_values_for_a_blog_on_the_clients_site():
    assert blog_status.from_sheet("COMPLETED", "SENT_TO_SITE") == ("approved", "")
    assert blog_status.from_sheet("COMPLETED", "SCHEDULED") == ("scheduled", "")
    assert blog_status.sheet_label("COMPLETED", "SENT_TO_SITE") == "Approved"


def test_a_discord_approval_for_a_client_site_stops_at_approved():
    reg = FakeRegistry(blog_status_="in_review")
    assert blog_status.record_decision("req_abc123def456", "APPROVED_FOR_SITE", "vikas", registry=reg)
    assert reg.moves == [("approved", {"by": "discord:vikas", "note": "Approved in Discord: sent to the client's WordPress site"})]


def test_the_test_site_is_still_the_default(site, monkeypatch):
    calls = []
    monkeypatch.setattr(wp, "_http", lambda: SimpleNamespace(get=lambda url, **k: calls.append(url) or Resp(404, {})))
    assert wp.post_state(5) is None
    assert calls == ["https://test-site.example/wp-json/wp/v2/posts/5"]


def test_image_copies_send_a_named_user_agent(monkeypatch):
    """Found in the live test: Wikimedia (and some CDNs) refuse the library's default User-Agent."""
    import safe_http

    seen = {}

    class Resp:
        status_code = 200
        headers = {"Content-Type": "image/png"}

        def iter_content(self, _size):
            yield b"\x89PNG data"

        def close(self):
            pass

    def fake_get(url, **kwargs):
        seen.update(kwargs)
        return Resp()

    monkeypatch.setattr(safe_http, "get", fake_get)
    data, mime = cw._download_image("https://images.example.org/a.png")
    assert (data, mime) == (b"\x89PNG data", "image/png")
    assert seen["headers"]["User-Agent"].startswith("ContentAgent/")
    assert seen["allow_redirects"] is False


# ---------------------------------------------------------------------------
# Review drafts on the client's own site (once its login passed the connection test)
# ---------------------------------------------------------------------------
def test_a_tested_login_moves_the_review_drafts_to_the_clients_site(site):
    reg = FakeRegistry()
    assert cw.draft_site(reg, reg.client).host == "bakshiandassociates.com"


@pytest.mark.parametrize("change", ["untested", "failed_test", "no_login", "not_wordpress", "switched_off", "no_registry"])
def test_otherwise_review_drafts_stay_on_the_test_site(site, monkeypatch, change):
    reg = FakeRegistry(platform="webflow" if change == "not_wordpress" else "wordpress", login=change != "no_login")
    reg.test_ok = {"untested": None, "failed_test": False}.get(change, True)
    if change == "switched_off":
        monkeypatch.setenv("WP_CLIENT_DRAFTS", "off")
    assert cw.draft_site(None if change == "no_registry" else reg, reg.client) is None


def test_a_login_lookup_error_drafts_on_the_test_site(site):
    reg = FakeRegistry()

    def fail(*a, **k):
        raise RuntimeError("Supabase timed out")

    reg.wordpress_login_status = fail
    assert cw.draft_site(reg, reg.client) is None


def test_a_login_changed_after_its_test_is_not_used(site):
    reg = FakeRegistry()
    status = reg.wordpress_login_status("CL-0001")
    reg.wordpress_login_status = lambda client_id: {**status, "site_url": "https://old-site.example"}
    assert cw.draft_site(reg, reg.client) is None


def test_the_review_draft_is_made_on_the_clients_site_and_approval_updates_it(site):
    """The draft, its images and its internal links are on the client's site; approval sends
    the same post again as a draft: no second post, no second featured image, never published."""
    reg = FakeRegistry(blog_status_="in_review")
    html = '<h2>Steps</h2><p>Read our <a href="https://bakshiandassociates.com/services/">services</a>.</p>'
    with cw.drafts_on_client_site(reg, reg.client) as used:
        assert used is not None and wp.active_site().host == "bakshiandassociates.com"
        media = wp.upload_featured_image(b"PNGDATA", "image/png", "GST audit checklist on a desk",
                                         "GST Audit Checklist", "req_abc123def456", "gst-audit-checklist")
        draft = wp.create_wordpress_draft("GST Audit Checklist", html, request_id="req_abc123def456",
                                          featured_media=media["media_id"], slug="gst-audit-checklist")
    assert wp.active_site() is None
    (post,) = site.posts.values()
    assert post["status"] == "draft" and draft["post_id"] == post["id"]
    assert 'href="https://bakshiandassociates.com/services/"' in post["content"] and "nofollow" not in post["content"]
    uploads = len(site.media)

    reg.blog.update(status="approved", content_html=html, featured_image_url=media["source_url"])
    res = cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch)
    assert res.state == "sent" and res.status == "draft"
    assert list(site.posts) == [post["id"]] and site.posts[post["id"]]["status"] == "draft"
    assert len(site.media) == uploads and site.posts[post["id"]]["featured_media"] == media["media_id"]
    assert all(c[2].get("status") != "publish" for c in site.calls)


def test_a_client_without_the_contents_box_never_gets_it_on_a_re_send(site):
    reg = FakeRegistry()
    reg.client.show_toc = False
    reg.blog["content_html"] = "".join(f"<h2>Section {i}</h2><p>Text {i}.</p>" for i in range(1, 6))
    assert cw.deliver(reg.blog["blog_id"], reg, now=NOW, fetch=fetch).state == "sent"
    (post,) = site.posts.values()
    assert "In this article" not in post["content"] and "Section 5" in post["content"]


def test_a_draft_with_an_image_without_address_is_refused():
    blog = {"content_html": '<p>Text</p><figure><img alt="chart" width="900"></figure>', "featured_image_url": ""}
    with pytest.raises(cw.wp.WordPressError, match="no address"):
        cw.prepare(blog, "client.example", fetch=lambda *a, **k: None)


@pytest.mark.parametrize(("admin", "warned"), [(True, True), (False, False)])
def test_the_connection_test_warns_about_an_administrator_login(monkeypatch, admin, warned):
    import wp_publisher as wp

    class Reply:
        status_code, headers = 200, {}

        def json(self):
            return {"username": "agent", "roles": ["administrator" if admin else "author"], "capabilities": {
                "edit_posts": True, "publish_posts": True, "upload_files": True, "manage_options": admin}}

    monkeypatch.setattr(wp, "_http", lambda: type("H", (), {"get": staticmethod(lambda *a, **k: Reply())}))
    with wp.using_site(wp.WPSite("https://client.example", "agent", "abcd efgh ijkl mnop qrst uvwx")):
        ok, message = wp.check_login()
    assert ok and ("administrator account" in message) is warned
