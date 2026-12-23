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
    "back to draft": lambda: wp.revert_wordpress_post_to_draft(77),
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
