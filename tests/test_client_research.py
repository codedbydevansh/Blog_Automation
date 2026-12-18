"""Site research runs once per client and is saved (client_research)."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import client_research  # noqa: E402
import image_style  # noqa: E402
import topic_planner as tp  # noqa: E402
from client_registry import Client  # noqa: E402
from site_crawler import SiteSnapshot  # noqa: E402

PROFILE = {"site_name": "Law", "business_purpose": "A law firm.", "target_audience": "Families", "brand_tone": "Plain",
           "niche": "Family law", "content_pillars": ["Divorce (process and costs)"]}
STYLE = {"style": "Editorial photo, navy and gold palette, warm wood desk, gavel and law books.", "mode": "photo",
         "text_on_image": True, "layout": "headline left, subject right", "samples": ["https://law.example/a.png"],
         "colors": ["#0b1d3a", "#d4af37"], "font": "serif", "version": image_style.STYLE_VERSION}


class FakeRegistry:
    def __init__(self, rows=None, clients=()):
        self.rows = dict(rows or {})
        self.saves: list[tuple[str, dict]] = []
        self.clients = list(clients)

    def get_site_profile(self, cid):
        return self.rows.get(cid)

    def save_site_profile(self, cid, fields):
        self.saves.append((cid, fields))
        self.rows.setdefault(cid, {}).update(fields)

    def active_clients(self):
        return [c for c in self.clients if c.active]


def client(cid="CL-0001", **kw):
    return Client(client_id=cid, name="Law", website_url="https://law.example", **kw)


def fakes(calls):
    def crawl(url, deep=True):
        calls.append(("crawl", url))
        return SiteSnapshot(url=url, host="law.example", site_name="Law", language="en")

    def ask(system, user, schema, opts):
        calls.append(("ask",))
        import json
        return json.dumps(PROFILE)

    def logo(site):
        calls.append(("logo", site))
        return b"png", "https://law.example/logo.png"

    def style(site):
        calls.append(("style", site))
        return dict(STYLE)

    return dict(crawl=crawl, ask=ask, find_logo=logo, find_style=style)


def test_new_client_is_researched_and_saved():
    calls, reg = [], FakeRegistry()
    out = client_research.research(client(), reg, **fakes(calls))
    assert out.error == "" and out.profile == "saved" and out.logo == "found"
    row = reg.rows["CL-0001"]
    assert row["profile"]["niche"] == "Family law" and row["profile_version"] == tp.PROFILE_VERSION
    assert row["logo_url"] == "https://law.example/logo.png" and row["logo_checked_at"]
    assert row["crawl_cache"]["publish_host"] == "law.example"
    assert row["image_style"]["style"].startswith("Editorial photo") and row["image_style_checked_at"]
    assert out.image_style == "found"
    assert [c[0] for c in calls] == ["crawl", "ask", "logo", "style"]


def test_saved_research_is_not_repeated():
    calls = []
    reg = FakeRegistry({"CL-0001": {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION,
                                    "logo_url": "https://law.example/logo.png", "image_style": STYLE}})
    out = client_research.research(client(), reg, **fakes(calls))
    assert calls == [] and reg.saves == [] and out.profile == "kept" and out.logo == "kept"
    assert out.image_style == "kept"


def test_refresh_researches_again():
    calls = []
    reg = FakeRegistry({"CL-0001": {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "logo_url": "https://x.example/a.png"}})
    out = client_research.research(client(), reg, refresh=True, **fakes(calls))
    assert out.profile == "saved" and out.logo == "found" and out.image_style == "found" and len(calls) == 4


def test_panel_logo_wins_and_is_not_searched():
    calls, reg = [], FakeRegistry()
    out = client_research.research(client(logo_url="https://cdn.example/mine.png"), reg, **fakes(calls))
    assert out.logo == "skipped" and ("logo", "https://law.example") not in calls


def test_no_logo_found_is_remembered_for_a_week():
    now = datetime.now(timezone.utc)
    recent = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "logo_url": "", "logo_checked_at": now.isoformat()}
    old = {**recent, "logo_checked_at": (now - timedelta(days=8)).isoformat()}
    assert not client_research.logo_missing(recent) and client_research.logo_missing(old)
    calls, reg = [], FakeRegistry()
    f = fakes(calls)
    f["find_logo"] = lambda site: None
    out = client_research.research(client(), reg, **f)
    assert out.logo == "none found" and reg.rows["CL-0001"]["logo_url"] == ""


def test_unsafe_logo_link_is_not_saved():
    calls, reg = [], FakeRegistry()
    f = fakes(calls)
    f["find_logo"] = lambda site: (b"png", 'https://law.example/a.png"><script>')
    client_research.research(client(), reg, **f)
    assert reg.rows["CL-0001"]["logo_url"] == ""


def test_a_failing_site_is_reported_not_raised():
    reg = FakeRegistry()

    def crawl(url, deep=True):
        raise RuntimeError("site down")

    out = client_research.research(client(), reg, crawl=crawl, ask=lambda *a: "{}", find_logo=lambda s: None,
                                   find_style=lambda s: {})
    assert "site down" in out.error and out.profile == ""


def test_batch_researches_only_new_active_clients(monkeypatch):
    done = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "logo_url": "https://law.example/logo.png",
            "image_style": STYLE}
    clients = [client("CL-0001"), client("CL-0002"), client("CL-0003", status="paused")]
    reg = FakeRegistry({"CL-0001": done}, clients)
    seen = []
    monkeypatch.setattr(client_research, "research", lambda c, r, **kw: seen.append(c.client_id) or client_research.Outcome(c.client_id, "saved"))
    client_research._failed_at.clear()
    client_research.research_new_clients(reg)
    assert seen == ["CL-0002"]
    monkeypatch.setenv("CLIENT_RESEARCH_AUTO", "false")
    assert client_research.research_new_clients(reg) == []


def test_saved_profile_no_longer_expires(monkeypatch):
    old = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION,
           "profile_updated_at": (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()}
    monkeypatch.delenv("TOPIC_PLANNER_PROFILE_DAYS", raising=False)
    assert tp._profile_is_fresh(old)
    monkeypatch.setenv("TOPIC_PLANNER_PROFILE_DAYS", "14")
    assert not tp._profile_is_fresh(old)
    monkeypatch.setenv("TOPIC_PLANNER_PROFILE_DAYS", "0")
    assert not tp._profile_is_fresh({**old, "profile_updated_at": datetime.now(timezone.utc).isoformat()})


def test_blog_without_images_is_looked_at_again_after_a_month():
    now = datetime.now(timezone.utc)
    base = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "logo_url": "https://law.example/logo.png"}
    assert client_research.image_style_missing(base)        # never looked at
    recent = {**base, "image_style": {}, "image_style_checked_at": now.isoformat()}
    assert not client_research.image_style_missing(recent)
    old = {**recent, "image_style_checked_at": (now - timedelta(days=31)).isoformat()}
    assert client_research.image_style_missing(old)
    calls, reg = [], FakeRegistry({"CL-0001": dict(base)})
    f = fakes(calls)
    f["find_style"] = lambda site: {}
    out = client_research.research(client(), reg, **f)
    assert out.image_style == "none found" and reg.rows["CL-0001"]["image_style"] == {}
    assert out.profile == "kept" and ("crawl", "https://law.example") not in calls   # only the missing part runs


def test_existing_client_gets_only_its_image_style_in_the_batch(monkeypatch):
    done = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "logo_url": "https://law.example/logo.png"}
    reg = FakeRegistry({"CL-0001": done}, [client("CL-0001")])
    seen = []
    monkeypatch.setattr(client_research, "research", lambda c, r, **kw: seen.append(c.client_id) or client_research.Outcome(c.client_id, "kept"))
    client_research._failed_at.clear()
    client_research.research_new_clients(reg)
    assert seen == ["CL-0001"]
    monkeypatch.setenv("IMAGE_STYLE_RESEARCH", "false")
    seen.clear()
    client_research.research_new_clients(reg)
    assert seen == []


def test_image_style_failure_is_reported_and_retried():
    calls, reg = [], FakeRegistry()
    f = fakes(calls)

    def broken(site):
        raise RuntimeError("vision model HTTP 503")

    f["find_style"] = broken
    out = client_research.research(client(), reg, **f)
    assert "image style: vision model HTTP 503" in out.error and out.image_style == ""
    assert "image_style_checked_at" not in reg.rows["CL-0001"]   # tried again on a later run


def test_style_saved_before_brand_colours_is_researched_again():
    old = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "logo_url": "https://law.example/logo.png",
           "image_style": {k: v for k, v in STYLE.items() if k not in ("colors", "font", "version")}}
    assert client_research.image_style_missing(old)
    assert not client_research.image_style_missing({**old, "image_style": STYLE})


# -- A content profile edited in the admin panel is researched again with the edits ---------------
SAVED = {"profile": PROFILE, "profile_version": tp.PROFILE_VERSION, "profile_updated_at": "2026-12-17T10:00:00+00:00",
         "logo_url": "https://law.example/logo.png", "image_style": STYLE,
         "crawl_cache": {"publish_host": "law.example"}}


def test_an_edited_profile_is_researched_again_with_the_teams_settings():
    calls, prompts = [], []
    reg = FakeRegistry({"CL-0001": dict(SAVED)})
    edited = client(tone_of_voice="Formal and reassuring", content_pillars=("Divorce", "Property"),
                    profile_changed_at="2026-12-18T07:01:00+00:00")
    f = fakes(calls)
    ask = f.pop("ask")
    f["ask"] = lambda system, user, schema, opts: (prompts.append(user), ask(system, user, schema, opts))[1]
    out = client_research.research(edited, reg, **f)
    assert out.error == "" and out.profile == "updated with the new settings"
    assert out.logo == "kept" and out.image_style == "kept"          # only the profile is redone
    assert "SETTINGS OUR TEAM SET" in prompts[0] and "Tone of voice: Formal and reassuring" in prompts[0]
    assert "Content pillars: Divorce; Property" in prompts[0]
    assert not client_research.profile_outdated(reg.rows["CL-0001"], edited)   # answered: not again


def test_a_slow_clock_here_never_makes_the_new_profile_look_outdated(monkeypatch):
    reg = FakeRegistry({"CL-0001": dict(SAVED)})
    edited = client(niche="Family law", profile_changed_at="2026-12-18T07:01:00.250000+00:00")
    monkeypatch.setattr(client_research, "_now", lambda: datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc))
    client_research.research(edited, reg, **fakes([]))
    assert not client_research.profile_outdated(reg.rows["CL-0001"], edited)


def test_a_profile_built_after_the_edit_is_kept():
    reg = FakeRegistry({"CL-0001": dict(SAVED)})
    older_edit = client(niche="Family law", profile_changed_at="2026-12-16T07:00:00+00:00")
    assert client_research.refresh_if_changed(older_edit, reg) is None and reg.saves == []
    assert client_research.refresh_if_changed(client(), reg) is None    # never edited


def test_a_changed_website_is_researched_again_in_full():
    calls = []
    reg = FakeRegistry({"CL-0001": {**SAVED, "crawl_cache": {"publish_host": "old-site.example"}}})
    moved = client(profile_changed_at="2026-12-18T07:01:00+00:00")
    out = client_research.research(moved, reg, **fakes(calls))
    assert out.profile == "saved" and out.logo == "found" and out.image_style == "found"
    assert [c[0] for c in calls] == ["crawl", "ask", "logo", "style"]


def test_the_batch_researches_an_edited_profile_first():
    calls = []
    edited = client(niche="Property law", profile_changed_at="2026-12-18T07:01:00+00:00")
    reg = FakeRegistry({"CL-0001": dict(SAVED)}, clients=[edited])
    import client_research as cr

    original = cr.research
    try:
        cr.research = lambda c, r, **kw: original(c, r, **fakes(calls))
        outcomes = cr.research_new_clients(reg)
    finally:
        cr.research = original
    assert [o.profile for o in outcomes] == ["updated with the new settings"]
