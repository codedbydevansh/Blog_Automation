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


if __name__ == "__main__":
    test_every_published_link_is_listed_on_the_approval_card()
    test_plain_links_survive_and_are_listed()
    print("ok")
