"""WordPress categories for a client's drafts (wp_categories): the client's own, never Uncategorized."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import wp_categories as wc  # noqa: E402
import wp_publisher as wp  # noqa: E402

# Bakshi's site on 2026-12-18 (ids as on bakshiandassociates.com)
CATS = [{"id": 11, "name": "Law &amp; Policy", "slug": "law-policy", "count": 54},
        {"id": 12, "name": "Legal Advices", "slug": "legal-advices", "count": 57},
        {"id": 13, "name": "Legal News", "slug": "legal-news", "count": 40},
        {"id": 14, "name": "Legal Procedures", "slug": "legal-procedures", "count": 53},
        {"id": 15, "name": "Miscelleneous", "slug": "miscelleneous", "count": 33},
        {"id": 1, "name": "Uncategorized", "slug": "uncategorized", "count": 0}]
POSTS = [{"title": {"rendered": "Wife&#8217;s Rights in Divorce in Faridabad: Maintenance, Alimony"}, "categories": [11, 13, 14]},
         {"title": {"rendered": "How to Check Mutual Consent Divorce Case Status Online in India"}, "categories": [13, 12, 14]},
         {"title": {"rendered": "MACT Lawyer in Faridabad: Accident Claim Guide 2026"}, "categories": [11, 14]},
         {"title": {"rendered": "Anticipatory Bail in Faridabad: Process, Eligibility"}, "categories": [12, 11]},
         {"title": {"rendered": "Contested Divorce Lawyer in Faridabad"}, "categories": [12, 14]}]


@pytest.fixture
def site(monkeypatch):
    def get(path, params):
        if path == "categories":
            return CATS
        if path == "settings":
            return {"default_category": 1}
        if path == "posts":
            return POSTS
        raise AssertionError(path)

    monkeypatch.setattr(wc, "_get", get)


class Reg:
    def __init__(self):
        self.updates = []

    def update_blog(self, blog_id, fields):
        self.updates.append((blog_id, fields))


def test_the_sites_own_categories_without_uncategorized(site):
    cats = wc.site_categories()
    assert [c["id"] for c in cats] == [12, 11, 14, 13, 15]          # most used first
    assert cats[1]["name"] == "Law & Policy"                         # entities decoded


def test_a_divorce_guide_is_filed_like_the_clients_divorce_posts(site):
    blog = {"blog_id": "CL-0001-tp_x", "title": "Contested Divorce in India: 2026 Grounds and Court Process Guide",
            "focus_keyword": "contested divorce in india", "secondary_keywords": ["divorce grounds"]}
    reg = Reg()
    ids = wc.for_blog(reg, blog)
    assert ids and 14 in ids and 1 not in ids and len(ids) <= wc.MAX_CATEGORIES
    saved = reg.updates[0][1]
    assert saved["wp_categories_set_by"] == "auto" and [c["id"] for c in saved["wp_categories"]] == ids
    assert {c["id"] for c in saved["wp_category_options"]} == {11, 12, 13, 14, 15}


def test_the_teams_choice_wins(site):
    blog = {"blog_id": "CL-0001-tp_x", "title": "Contested Divorce", "wp_categories_set_by": "team",
            "wp_categories": [{"id": 15, "name": "Miscelleneous"}, {"id": 99, "name": "Deleted since"}]}
    reg = Reg()
    assert wc.for_blog(reg, blog) == [15]                            # a category deleted on the site is left out
    assert reg.updates[0][1]["wp_categories_set_by"] == "team"


def test_with_no_similar_post_a_matching_name_then_the_most_used(site):
    options = wc.site_categories()
    assert wc.choose("Legal News roundup for December", [], options, []) == [13]
    assert wc.choose("Quarterly office update", [], options, []) == [12]


def test_unreadable_categories_never_stop_the_send(monkeypatch):
    monkeypatch.setattr(wc, "_get", lambda path, params: (_ for _ in ()).throw(wp.WordPressError("HTTP 500", 500)))
    reg = Reg()
    assert wc.for_blog(reg, {"blog_id": "CL-0001-tp_x", "title": "T"}) is None and reg.updates == []


def test_send_post_sets_the_categories_and_stays_a_draft(monkeypatch):
    sent = {}
    monkeypatch.setenv("WP_SITE_URL", "https://wp.example")
    monkeypatch.setenv("WP_USERNAME", "agent")
    monkeypatch.setenv("WP_APP_PASSWORD", "x x x x")
    monkeypatch.setattr(wp, "find_post_by_request_id", lambda *a, **k: None)

    def save(endpoint, payload, what, retry_lookup=None):
        sent.update(payload)
        return {"id": 7, "status": payload["status"], "link": "https://wp.example/?p=7"}

    monkeypatch.setattr(wp, "_save", save)
    monkeypatch.setattr(wp, "_save_result", lambda data, created: {"post_id": 7, "status": data["status"],
                                                                   "link": data["link"], "created": created}, raising=False)
    try:
        wp.send_post("Contested Divorce", "<p>Body text here.</p>", request_id="req_abcdef123456", categories=[14, 12])
    except Exception:  # noqa: BLE001 - only the payload matters here
        pass
    assert sent["categories"] == [14, 12] and sent["status"] == "draft"
