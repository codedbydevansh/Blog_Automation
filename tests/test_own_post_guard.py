"""The agent never changes a post its own WordPress user did not write."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wp_publisher as wp

ME, HUMAN = 5, 2


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data, self.text, self.headers, self.url = status, data, str(data), {}, ""

    def json(self):
        return self._data


class Site:
    RequestException = wp.requests.RequestException

    def __init__(self, author):
        self.author, self.writes = author, []

    def get(self, url, **kw):
        if url.endswith("/users/me"):
            return Resp(data={"id": ME})
        if self.author is None:
            return Resp(404, {})
        return Resp(data={"id": 77, "status": "draft", "author": self.author, "link": "https://blog.example/x"})

    def post(self, url, json=None, **kw):
        self.writes.append((url, json))
        return Resp(data={"id": 77, "status": (json or {}).get("status", "draft"), "link": "https://blog.example/x"})


@pytest.fixture
def site(monkeypatch):
    def make(author):
        s = Site(author)
        monkeypatch.setattr(wp, "requests", s)
        monkeypatch.setattr(wp, "_own_user_id", {})
        monkeypatch.setattr(wp, "_wp_auth_and_url", lambda: ("https://blog.example", ("agent", "x"), {}))
        return s
    return make


SOON = datetime.now(UTC) + timedelta(days=2)
UPDATES = {
    "content": lambda: wp.update_post_content(77, "<p>new</p>"),
    "featured image": lambda: wp.set_post_featured_media(77, 9),
    "publish": lambda: wp.publish_wordpress_post_by_id(77),
    "back to draft": lambda: wp.schedule_post(77, "draft"),
    "schedule": lambda: wp.schedule_post(77, "future", SOON),
    "re-send": lambda: wp.send_post("T", "<p>body</p>", request_id="req_abcdef123456", post_id=77),
}


@pytest.mark.parametrize("name", UPDATES)
def test_a_human_post_is_never_changed(site, name):
    s = site(HUMAN)
    with pytest.raises(wp.NotOwnPostError, match="author is user 2"):
        UPDATES[name]()
    assert s.writes == []


def test_seo_fields_of_a_human_post_are_never_changed(site):
    s = site(HUMAN)
    assert wp.set_seo_meta(77, "Title", "Description") is False
    assert s.writes == []


@pytest.mark.parametrize("name", UPDATES)
def test_the_agents_own_post_can_be_changed(site, name):
    s = site(ME)
    try:
        UPDATES[name]()
    except wp.NotOwnPostError:
        pytest.fail("refused its own post")
    except wp.WordPressError:
        pass        # the small fake does not play every status change back
    assert s.writes


def test_a_deleted_post_is_not_written_to(site):
    s = site(None)
    with pytest.raises(wp.WordPressError, match="no longer exists"):
        wp.update_post_content(77, "<p>x</p>")
    assert s.writes == []


def test_sending_an_approved_blog_never_takes_a_live_post_offline(site, monkeypatch):
    """A person published the draft, then the queued send ran: it used to set the post back to draft."""
    s = site(ME)
    real = s.get
    s.get = lambda url, **kw: real(url, **kw) if url.endswith("/users/me") else Resp(
        data={"id": 77, "status": "publish", "author": ME, "link": "https://blog.example/x"})
    with pytest.raises(wp.WordPressError, match="already published"):
        wp.send_post("T", "<p>x</p>", request_id="req_abcdef123456", post_id=77)
    assert s.writes == []


# -- a live post is never taken offline, and "could not look" is never "there is none" (audit R1-R3) ----
def _with_status(s, status):
    plain = s.get
    s.get = lambda url, **kw: (Resp(data={"id": 77, "status": status, "author": ME, "link": "https://blog.example/x"})
                               if url.endswith("/posts/77") else plain(url, **kw))
    return s


@pytest.mark.parametrize("change", ["draft", "future"])
def test_a_post_that_went_live_is_not_moved_back_by_a_schedule_change(site, change):
    s = _with_status(site(ME), "publish")
    with pytest.raises(wp.WordPressError, match="already published"):
        wp.schedule_post(77, change, SOON)
    assert s.writes == []


def test_there_is_no_way_left_to_set_a_live_post_to_draft():
    assert not hasattr(wp, "revert_wordpress_post_to_draft")


REQ = "req_abcdef123456"


class RefusesSearch(Site):
    """A security plugin that answers HTTP 400 to every search query."""

    def __init__(self, items, listing=200):
        super().__init__(ME)
        self.items, self.listing, self.asked = items, listing, []

    def get(self, url, params=None, **kw):
        if url.endswith(("/posts", "/media")):
            self.asked.append(params)
            if "search" in params:
                return Resp(400, {})
            page = int(params["page"])
            return Resp(self.listing, self.items[(page - 1) * 100: page * 100]) if page <= 2 else Resp(400, {})
        return super().get(url, **kw)


def _use(monkeypatch, s):
    monkeypatch.setattr(wp, "requests", s)
    monkeypatch.setattr(wp, "_own_user_id", {})
    monkeypatch.setattr(wp, "_wp_auth_and_url", lambda: ("https://blog.example", ("agent", "x"), {}))
    monkeypatch.setenv("WP_RETRY_ATTEMPTS", "1")
    return s


def _post(n, marked=False, status="draft"):
    return {"id": n, "status": status, "author": ME, "link": f"https://blog.example/{n}",
            "content": {"raw": "text" + (wp.request_marker(REQ) if marked else "")}}


def test_a_retry_finds_its_draft_when_the_site_refuses_searches(monkeypatch):
    s = _use(monkeypatch, RefusesSearch([_post(n) for n in range(1, 130)] + [_post(500, True)]))
    out = wp.create_wordpress_draft("T", "<p>body</p>", REQ, seo_title="S")
    assert out["post_id"] == 500 and out["reused"]
    assert not [w for w in s.writes if w[0].endswith("/posts")], "no second article"


@pytest.mark.parametrize("status", ["draft", "future", "publish"])
def test_the_send_button_finds_its_post_in_any_status_without_a_search(monkeypatch, status):
    s = _use(monkeypatch, RefusesSearch([_post(500, True, status)]))
    found = wp.find_post_by_request_id(REQ, wp._ANY_OWN_STATUS)
    assert found["post_id"] == 500 and found["status"] == status and s.writes == []


def test_nothing_is_created_when_the_site_cannot_be_searched_at_all(monkeypatch):
    s = _use(monkeypatch, RefusesSearch([], listing=403))
    for call in (lambda: wp.create_wordpress_draft("T", "<p>body</p>", REQ),
                 lambda: wp.send_post("T", "<p>body</p>", request_id=REQ),
                 lambda: wp.upload_featured_image(b"img", "image/webp", "alt", "T", REQ)):
        with pytest.raises(wp.WordPressError):
            call()
    assert s.writes == []
