"""The JSON-LD validator, the check after publishing, and the note on the approval card."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import content_index as ci
import seo_jobs
import seo_store
import structured_data as sd

HOST = "client.example"
URL = f"https://{HOST}/post/"


def graph(**change):
    """The shape Rank Math prints: entities joined by @id."""
    article = {"@type": "BlogPosting", "headline": "Bail &amp;amp; Bonds", "datePublished": "2026-10-01T10:00:00+05:30",
               "dateModified": "2026-10-02T10:00:00+05:30", "author": {"@id": "#author"}, "publisher": {"@id": "#org"},
               "image": {"@id": "#img"}, "@id": "#post", **change.pop("article", {})}
    author = {"@type": "Person", "@id": "#author", "name": "Asha", "url": f"https://{HOST}/author/asha/", **change.pop("author", {})}
    crumbs = {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": "1", "item": {"@id": f"https://{HOST}", "name": "Home"}},
        {"@type": "ListItem", "position": "2", "item": {"@id": URL, "name": "Bail"}}]}
    return [{"@type": ["Organization"], "@id": "#org", "name": "Firm"},
            {"@type": "ImageObject", "@id": "#img", "url": f"https://{HOST}/i.webp", "width": "1200", "height": "675"},
            crumbs, author, article]


def page(nodes, body="", title="Bail & Bonds - Firm"):
    ld = json.dumps({"@context": "https://schema.org", "@graph": nodes})
    return f'<html><head><title>{title}</title><script type="application/ld+json">{ld}</script></head><body>{body}</body></html>'


def test_a_correct_page_has_no_problems_even_with_escaped_names():
    assert sd.validate(page(graph()), lambda url: True) == []


@pytest.mark.parametrize("change,problem", [
    ({"article": {"headline": ""}}, "no headline"),
    ({"article": {"headline": "Something else"}}, "matches neither"),
    ({"article": {"datePublished": "soon"}}, "datePublished"),
    ({"article": {"dateModified": "2026-09-01T10:00:00+05:30"}}, "before datePublished"),
    ({"article": {"image": None}}, "no image"),
    ({"article": {"image": {"url": f"https://{HOST}/s.png", "width": 100, "height": 100}}}, "too small"),
    ({"article": {"publisher": None}}, "no publisher"),
    ({"author": {"url": ""}}, "no URL"),
    ({"author": {"sameAs": ["http://localhost/site"]}}, "localhost"),
])
def test_required_fields(change, problem):
    found = sd.validate(page(graph(**change)))
    assert len(found) == 1 and problem in found[0]


def test_duplicates_missing_types_and_broken_json():
    twice = graph() + [{"@type": "Article", "headline": "Bail"}, graph()[2]]
    found = " ".join(sd.validate(page(twice)))
    assert "2 article entities" in found and "2 BreadcrumbList" in found
    none = " ".join(sd.validate('<script type="application/ld+json">{oops</script>'))
    assert "not valid JSON" in none and "no article markup" in none and "no BreadcrumbList" in none


def test_addresses_that_do_not_open():
    found = sd.validate(page(graph()), lambda url: False)
    assert len(found) == 2 and "image does not open" in found[0] and "author page does not open" in found[1]


def test_faq_markup_must_match_what_readers_see():
    faq = {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Is bail a right?",
           "acceptedAnswer": {"@type": "Answer", "text": "<p>Sometimes, for bailable offences.</p>"}}]}
    ok = "<h3>Is bail a right?</h3><p>Sometimes, for bailable <b>offences</b>.</p>"
    assert sd.validate(page(graph() + [faq], ok)) == []
    assert "answer differs" in sd.validate(page(graph() + [faq], "<h3>Is bail a right?</h3><p>No.</p>"))[0]
    assert "not visible" in sd.validate(page(graph() + [faq], "<p>Nothing</p>"))[0]


def noted():
    with seo_store.db() as con:
        return dict(con.execute("SELECT * FROM published_posts").fetchone())


def test_a_published_post_is_checked_once_and_a_problem_is_posted(monkeypatch):
    twice = page(graph() + [graph()[4]])
    monkeypatch.setattr(ci, "_get", lambda url, **kw: SimpleNamespace(status_code=200, text=twice))
    monkeypatch.setattr(seo_jobs, "AFTER_PUBLISHING", [("schema", "structured_data", seo_jobs._check_schema)])
    posted = []
    notifier = SimpleNamespace(client_alert=lambda title, msg, **kw: posted.append(msg) or True)
    seo_store.note_published(URL, 5, "Bail")
    seo_store.note_published(URL, 5, "Bail")
    seo_jobs.after_publishing(notifier)
    seo_jobs.after_publishing(notifier)
    assert len(posted) == 1 and "2 article entities" in posted[0] and noted()["schema_state"] == "done"


def test_a_page_that_does_not_answer_is_tried_again_then_reported(monkeypatch):
    monkeypatch.setattr(ci, "_get", lambda url, **kw: SimpleNamespace(status_code=503, text=""))
    monkeypatch.setattr(seo_jobs, "AFTER_PUBLISHING", [("schema", "structured_data", seo_jobs._check_schema)])
    posted = []
    notifier = SimpleNamespace(client_alert=lambda title, msg, **kw: posted.append(msg) or True)
    seo_store.note_published(URL, 5, "Bail")
    for _ in range(11):
        seo_jobs.after_publishing(notifier)
    assert posted == [] and noted()["schema_state"] == "waiting"
    seo_jobs.after_publishing(notifier)
    assert len(posted) == 1 and noted()["schema_state"] == "failed"


def test_before_approval():
    assert sd.article_problems(HOST, "T", "D", "<p>x</p>", (1200, 675)) == []
    bad = " ".join(sd.article_problems(HOST, "", "", '<script type="application/ld+json">{}</script>', None))
    assert all(w in bad for w in ("no title", "no meta description", "no featured image", "its own JSON-LD"))
    with seo_store.db() as con:
        con.execute("INSERT INTO notes VALUES (?,?)", (f"schema:{HOST}", '["no BreadcrumbList"]'))
    assert sd.article_problems(HOST, "T", "D", "", (1200, 675)) == ["on the site's live posts: no BreadcrumbList"]
