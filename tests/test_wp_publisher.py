import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from wp_publisher import external_link_domains, sanitize_post_html


def test_every_published_link_is_listed_on_the_approval_card():
    hidden = [
        "/\\evil.example/x",
        "https:/\\evil.example/x",
        "https:evil.example/x",
        "/relative/path",
        "mailto:a@evil.example",
        " https://evil.example/x",
        "javascript:alert(1)",
    ]
    for href in hidden:
        html = f'<p><a href="{href}">link</a></p>'
        out = sanitize_post_html(html)
        assert "href" not in out, (href, out)
        assert external_link_domains(html) == [], href


def test_plain_links_survive_and_are_listed():
    html = '<p><a href="https://ok.example/a">a</a> <a href="//cdn.example/b">b</a></p>'
    out = sanitize_post_html(html)
    assert 'href="https://ok.example/a"' in out
    assert "cdn.example" not in out  # scheme-relative dropped: no scheme
    assert external_link_domains(html) == ["ok.example"]


class _Resp:
    def __init__(self, status_code, data=None, text=""):
        self.status_code = status_code
        self._data = data
        self.text = text

    def json(self):
        return self._data


def _webp_bytes() -> bytes:
    import io

    import pytest

    pil = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    pil.new("RGB", (64, 36), (10, 120, 200)).save(buf, format="WEBP")
    return buf.getvalue()


def _fake_wp(monkeypatch, responses):
    import wp_publisher as wp

    sent = []

    def fake_post(url, auth=None, headers=None, data=None, timeout=None):
        sent.append(headers["Content-Type"])
        return responses.pop(0)

    monkeypatch.setattr(wp, "_wp_auth_and_url", lambda: ("https://blog.example", None, {}))
    monkeypatch.setattr(wp, "find_media_by_request_id", lambda *a, **k: None)
    monkeypatch.setattr(wp, "_update_media_details", lambda *a, **k: None)
    monkeypatch.setattr(wp, "_backoff", lambda attempt: None)
    monkeypatch.setattr(wp.requests, "post", fake_post)
    return wp, sent


def test_webp_refused_by_wordpress_is_uploaded_as_jpeg(monkeypatch):
    refused = _Resp(500, text='{"code":"rest_upload_sideload_error","message":"Sorry, you are not allowed to upload this file type."}')
    ok = _Resp(201, {"id": 42, "source_url": "https://blog.example/a.jpg"})
    wp, sent = _fake_wp(monkeypatch, [refused, ok])
    media = wp.upload_featured_image(_webp_bytes(), "image/webp", "alt", "Title", "req_abc123", slug="ai-code")
    assert media["media_id"] == 42
    assert sent == ["image/webp", "image/jpeg"]


def test_other_webp_upload_errors_are_not_converted(monkeypatch):
    import pytest

    wp, sent = _fake_wp(monkeypatch, [_Resp(401, text='{"code":"rest_not_logged_in"}')])
    with pytest.raises(wp.WordPressError):
        wp.upload_featured_image(_webp_bytes(), "image/webp", "alt", "Title", "req_abc123")
    assert sent == ["image/webp"]


if __name__ == "__main__":
    test_every_published_link_is_listed_on_the_approval_card()
    test_plain_links_survive_and_are_listed()
    print("ok")
