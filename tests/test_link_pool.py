"""TK-1526: internal linking that works on any client platform."""
from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import blog_library as bl  # noqa: E402
import client_registry as cr  # noqa: E402
import link_pool as lp  # noqa: E402
import seo  # noqa: E402
from site_crawler import CrawlError, PageSummary, SiteSnapshot  # noqa: E402
from test_client_registry import Resp, registry  # noqa: E402

POSH = cr.Client(client_id="CL-0003", name="POSH Workplace", website_url="https://poshworkplace.com", platform="other")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", "https://apt-coral-goat-21.hostingersite.com")
    monkeypatch.setattr(cr, "configured", lambda: True)
    lp._cache.clear()
    lp._failed.clear()
    yield
    lp._cache.clear()
    lp._failed.clear()


def _snapshot() -> SiteSnapshot:
    snap = SiteSnapshot(url="https://poshworkplace.com", host="poshworkplace.com", site_name="POSH Workplace",
                        sources=["sitemap"])
    snap.pages = [PageSummary(url="https://poshworkplace.com/", title="Home"),
                  PageSummary(url="https://poshworkplace.com/posh-training/", title="POSH Training | POSH Workplace",
                              description="Online POSH training for employees and internal committees.")]
    snap.link_targets = [
        {"title": "POSH Training", "url": "https://poshworkplace.com/posh-training/", "kind": "page"},
        {"title": "Internal Committee Guide for POSH Compliance", "url": "https://poshworkplace.com/blog/ic-guide/", "kind": "post"},
        {"title": "Home", "url": "https://poshworkplace.com/", "kind": "page"},                         # home page
        {"title": "Draft", "url": "https://poshworkplace.com/?p=99&preview=true", "kind": "post"},     # a draft
        {"title": "Other client", "url": "https://bakshiandassociates.com/posh/", "kind": "post"},      # another client
        {"title": "Test site", "url": "https://apt-coral-goat-21.hostingersite.com/posh/", "kind": "post"},
    ]
    return snap


# ---------------------------------------------------------------------------
# Building the pool from the client's own site
# ---------------------------------------------------------------------------
def test_pool_keeps_only_the_clients_own_linkable_pages():
    pool = lp.build(POSH, crawl=lambda url, deep: _snapshot())
    urls = [t["url"] for t in pool.targets]
    assert urls == ["https://poshworkplace.com/posh-training/", "https://poshworkplace.com/blog/ic-guide/"]
    page = pool.targets[0]
    assert page["kind"] == "page" and page["title"] == "POSH Training"            # site name cut from the title
    assert "committees" in page["summary"] and "train" in " ".join(page["keywords"])
    assert pool.sources == ["sitemap"] and pool.host == "poshworkplace.com" and pool.refreshed_at
    assert any("4 link target(s) left out" in n for n in pool.notes)


class PoolRegistry:
    def __init__(self, row=None, published=()):
        self.row, self.saved, self.published = row, [], list(published)

    def get_link_pool(self, client_id):
        return self.row

    def save_link_pool(self, row):
        self.saved.append(row)
        self.row = {**(self.row or {}), **row}

    def published_blogs(self, client_id):
        return self.published


def test_a_failed_crawl_keeps_the_saved_pool_and_records_why():
    old = lp.build(POSH, crawl=lambda url, deep: _snapshot()).to_row()
    reg = PoolRegistry(old)

    def down(url, deep):
        raise CrawlError("The home page of https://poshworkplace.com could not be loaded")

    pool = lp.refresh(reg, POSH, crawl=down)
    assert len(pool.targets) == 2 and "could not be loaded" in pool.last_error
    assert set(reg.saved[-1]) == {"client_id", "website_host", "last_error", "attempted_at"}   # targets untouched
    with pytest.raises(CrawlError):
        lp.refresh(PoolRegistry(None), POSH, crawl=down)       # nothing saved before: no pool


def test_a_fresh_saved_pool_is_reused_and_a_stale_one_rebuilt():
    crawls = []

    def crawl(url, deep):
        crawls.append(url)
        return _snapshot()

    fresh = lp.build(POSH, crawl=crawl).to_row()
    crawls.clear()
    assert lp.pool_for(PoolRegistry(fresh), POSH, crawl=crawl) is not None and crawls == []
    lp._cache.clear()
    stale = {**fresh, "refreshed_at": (datetime.now(UTC) - timedelta(hours=30)).isoformat()}
    reg = PoolRegistry(stale)
    lp.pool_for(reg, POSH, crawl=crawl)
    assert crawls == ["https://poshworkplace.com"] and reg.saved[-1]["targets"]


def test_an_unreadable_site_is_not_crawled_again_for_every_article():
    crawls = []

    def down(url, deep):
        crawls.append(url)
        raise CrawlError("timeout")

    reg = PoolRegistry(None)
    assert lp.pool_for(reg, POSH, crawl=down) is None and lp.pool_for(reg, POSH, crawl=down) is None
    assert len(crawls) == 1


def test_hand_published_blogs_join_the_pool_but_not_ones_on_the_test_site():
    reg = PoolRegistry(lp.build(POSH, crawl=lambda u, deep: _snapshot()).to_row(), published=[
        {"blog_id": "CL-0003-tp_aaaaaaaaaa", "title": "POSH Policy Template for Small Teams",
         "published_url": "https://poshworkplace.com/blog/posh-policy-template/"},
        {"blog_id": "CL-0003-tp_bbbbbbbbbb", "title": "POSH on the test site",
         "published_url": "https://apt-coral-goat-21.hostingersite.com/posh-test/"},
    ])
    urls = [t["url"] for t in lp.all_targets(reg, POSH)]
    assert urls[0] == "https://poshworkplace.com/blog/posh-policy-template/"
    assert not any("hostingersite" in u for u in urls) and len(urls) == 3


# ---------------------------------------------------------------------------
# Choosing related links
# ---------------------------------------------------------------------------
TARGETS = [
    {"title": "Internal Committee Guide for POSH Compliance", "url": "https://poshworkplace.com/blog/ic-guide/", "kind": "post"},
    {"title": "POSH Training", "url": "https://poshworkplace.com/posh-training/", "kind": "page", "keywords": ["employe", "train"]},
    {"title": "Contact Us", "url": "https://poshworkplace.com/contact/", "kind": "page"},
    {"title": "Why India's History Matters", "url": "https://poshworkplace.com/blog/india-history/", "kind": "post"},
    {"title": "POSH Act Compliance Checklist", "url": "https://poshworkplace.com/blog/posh-act-compliance-checklist/", "kind": "post"},
    {"title": "Services", "url": "https://poshworkplace.com/services/", "kind": "page", "keywords": ["posh", "complianc", "audit", "workplac"]},
]


def test_choose_keeps_related_posts_and_service_pages_never_the_article_or_off_topic_pages():
    picked = lp.choose(TARGETS, title="POSH Act Compliance Checklist", focus="posh compliance",
                       secondary=["internal committee"], pillar="Workplace compliance in India")
    urls = [p["url"] for p in picked]
    assert "https://poshworkplace.com/blog/posh-act-compliance-checklist/" not in urls   # the article itself
    assert "https://poshworkplace.com/blog/ic-guide/" in urls
    assert "https://poshworkplace.com/contact/" not in urls                              # not a business page
    assert "https://poshworkplace.com/services/" in urls                                 # related service page
    # "India" alone (a pillar word) is one incidental word: not related enough to link.
    assert "https://poshworkplace.com/blog/india-history/" not in urls


def test_choose_excludes_the_articles_own_url():
    picked = lp.choose(TARGETS, title="Running an Internal Committee", focus="internal committee",
                       exclude=["https://poshworkplace.com/blog/ic-guide"])
    assert all("ic-guide" not in p["url"] for p in picked)


def test_verify_offers_only_pages_answering_200_on_the_clients_host():
    def fetch(url):
        if "gone" in url:
            return SimpleNamespace(status=404, url=url)
        if "moved" in url:
            return SimpleNamespace(status=200, url="https://elsewhere.example/landing")
        if "down" in url:
            raise CrawlError("refused")
        return SimpleNamespace(status=200, url=url)

    cands = [{"title": t, "url": f"https://poshworkplace.com/{t}/"} for t in ("ok", "gone", "moved", "down")]
    assert [c["title"] for c in lp.verify(cands, "poshworkplace.com", fetch)] == ["ok"]


# ---------------------------------------------------------------------------
# While a client's article is written
# ---------------------------------------------------------------------------
def test_without_a_client_nothing_changes():
    assert lp.candidates_for_article(title="POSH Act Compliance Checklist") is None
    assert seo.link_host() == "apt-coral-goat-21.hostingersite.com"


def test_a_clients_article_links_to_its_own_site(monkeypatch):
    reg = PoolRegistry(lp.build(POSH, crawl=lambda u, deep: _snapshot()).to_row())
    ok = lambda url: SimpleNamespace(status=200, url=url)   # noqa: E731
    with lp.for_client(reg, POSH):
        assert seo.link_host() == "poshworkplace.com"
        cands = lp.candidates_for_article(title="POSH Training for Internal Committee Members",
                                          focus="posh training", fetch=ok)
        assert {c["url"] for c in cands} == {"https://poshworkplace.com/posh-training/",
                                             "https://poshworkplace.com/blog/ic-guide/"}
    assert seo.link_host() == "apt-coral-goat-21.hostingersite.com"     # back to the WordPress site after


def test_links_to_the_test_site_and_invented_client_pages_are_removed():
    from content_generator import finalize_links

    html = ('<p><a href="https://poshworkplace.com/posh-training/">POSH training</a>, '
            '<a href="https://poshworkplace.com/made-up/">invented page</a>, '
            '<a href="https://apt-coral-goat-21.hostingersite.com/x/">test site</a>, '
            '<a href="https://www.indiacode.nic.in/">the POSH Act</a></p>')
    with seo.links_on("poshworkplace.com"):
        out = finalize_links(html, [{"title": "POSH Training", "url": "https://poshworkplace.com/posh-training/"}])
    assert 'href="https://poshworkplace.com/posh-training/"' in out and "indiacode" in out
    assert "made-up" not in out and "hostingersite" not in out and "invented page" in out   # words stay


def test_a_real_page_outside_the_shortlist_is_kept():
    """Audit row 96: /contact/ was in the client's pool but not in the prompt's shortlist, and was cut."""
    from content_generator import finalize_links

    reg = PoolRegistry(lp.build(POSH, crawl=lambda u, deep: _snapshot()).to_row())
    html = ('<p><a href="https://poshworkplace.com/posh-training/">training</a>, '
            '<a href="https://poshworkplace.com/">home</a>, '
            '<a href="https://poshworkplace.com/pricing-calculator/">calculator</a></p>')
    with lp.for_client(reg, POSH):
        out = finalize_links(html, [])
    assert 'href="https://poshworkplace.com/posh-training/"' in out and 'href="https://poshworkplace.com/"' in out
    assert "pricing-calculator" not in out and "calculator" in out     # made-up page still removed


def test_quality_gate_counts_links_to_the_clients_site_as_internal():
    html = '<p><a href="https://poshworkplace.com/a/">x</a> <a href="https://www.indiacode.nic.in/">y</a></p>'
    with seo.links_on("poshworkplace.com"):
        internal, external = seo.split_links(html, seo.link_host())
    assert [link["href"] for link in internal] == ["https://poshworkplace.com/a/"] and len(external) == 1


def test_generation_uses_the_client_pool_instead_of_the_wordpress_site(monkeypatch):
    import runner

    seen = {}
    monkeypatch.setattr(runner, "related_posts", lambda *a, **k: pytest.fail("WordPress posts must not be used"))
    monkeypatch.setattr(lp, "candidates_for_article", lambda **k: seen.update(k) or [
        {"title": "POSH Training", "url": "https://poshworkplace.com/posh-training/"}])

    def gen(**k):
        seen["internal_links"] = k["internal_links"]
        raise RuntimeError("stop here")

    monkeypatch.setattr(runner, "generate_content_package", gen)
    req = SimpleNamespace(keywords=("posh training",), title="POSH Training Guide", plan_id="", row=2, audience="",
                          tone="", experience="")
    with pytest.raises(RuntimeError, match="stop here"):
        runner._generate(req)
    assert seen["focus"] == "posh training" and seen["internal_links"][0]["url"].startswith("https://poshworkplace.com/")


# ---------------------------------------------------------------------------
# Back-links for the team, and the library row
# ---------------------------------------------------------------------------
def test_backlink_suggestions_list_related_older_posts_with_anchors():
    out = lp.backlink_suggestions(TARGETS, title="POSH Compliance Audit for Internal Committees",
                                  focus="posh compliance audit", lsi=["workplace harassment audit"])
    assert [b["source_url"] for b in out] == ["https://poshworkplace.com/blog/ic-guide/",
                                              "https://poshworkplace.com/blog/posh-act-compliance-checklist/"]
    assert out[0]["anchors"] and all(isinstance(a, str) for a in out[0]["anchors"])
    assert all(t["kind"] == "post" for t in TARGETS if t["url"] in {b["source_url"] for b in out})


def test_library_row_lists_suggested_backlinks():
    row = dict(zip(bl.HEADERS, bl.sheet_row({"blog_id": "CL-0003-tp_0123456789", "status": "in_review",
                                             "backlink_suggestions": [{"source_url": "https://poshworkplace.com/blog/ic-guide/",
                                                                       "anchors": ["posh compliance audit"]}]})))
    assert row["Suggested Back-links"] == 'https://poshworkplace.com/blog/ic-guide/  (anchor: "posh compliance audit")'


def test_registry_reads_and_writes_pools_by_client_id():
    reg = registry({("GET", "/rest/v1/client_link_pools"): Resp(200, [{"client_id": "CL-0003", "targets": []}]),
                    ("POST", "/rest/v1/client_link_pools"): Resp(201),
                    ("GET", "/rest/v1/blogs"): Resp(200, [{"blog_id": "CL-0003-tp_0123456789"}])})
    assert reg.get_link_pool("CL-0003")["client_id"] == "CL-0003"
    reg.save_link_pool({"client_id": "CL-0003", "targets": []})
    reg.published_blogs("CL-0003")
    get_pool, post, blogs = reg._session.calls
    assert get_pool.params["client_id"] == "eq.CL-0003"
    assert post.params == {"on_conflict": "client_id"} and "merge-duplicates" in post.headers["Prefer"]
    assert blogs.params["status"] == "eq.published" and blogs.params["client_id"] == "eq.CL-0003"
    with pytest.raises(cr.RegistryError):
        reg.get_link_pool("CL-0003,status.eq.x")


# A law firm's own site: "lawyer" and "faridabad" are in most titles (seen live on CL-0001).
LAW_SITE = [
    {"url": f"https://law.example/blog/{slug}/", "title": title, "kind": "post"}
    for slug, title in [
        ("mact", "MACT Lawyer in Faridabad: Accident Claim Guide"),
        ("bail", "Anticipatory Bail Lawyer in Faridabad"),
        ("cheque", "Cheque Bounce Lawyer in Faridabad"),
        ("cheque-remedies", "Legal Remedies in a Cheque Bounce Case"),
        ("dowry", "Dowry Death Lawyer in Faridabad: Section 80 BNS"),
        ("notice", "How a Husband or Wife Sends a Legal Notice Under Section 9"),
        ("marriage", "Court Marriage Lawyer in Faridabad"),
        ("family", "How to Choose a Family Lawyer in Faridabad"),
    ]
] + [{"url": "https://law.example/practice/dv/", "title": "Domestic Violence Lawyer in Faridabad",
      "kind": "page", "keywords": ["domestic", "violence", "case"]}]


def test_words_common_across_the_clients_site_do_not_make_a_page_related():
    assert {"faridabad", "lawy"} <= lp.site_words(LAW_SITE)
    urls = [p["url"] for p in lp.choose(LAW_SITE, title="How Cheque Bounce Cases Work Under Section 138",
                                        focus="cheque bounce lawyer", pillar="Criminal Law")]
    assert set(urls) == {"https://law.example/blog/cheque/", "https://law.example/blog/cheque-remedies/"}
    # Shares only "lawyer"/"faridabad" with the article, or "under" + "section": not linked.
    urls = [p["url"] for p in lp.choose(LAW_SITE, title="Domestic Violence Protection Orders in Faridabad",
                                        focus="domestic violence lawyer faridabad", pillar="Family Law")]
    assert urls == ["https://law.example/practice/dv/"]


def test_a_service_page_matched_only_by_its_keywords_is_not_linked():
    urls = [p["url"] for p in lp.choose(LAW_SITE, title="Cheque Bounce Case Timeline", focus="cheque bounce case")]
    assert "https://law.example/practice/dv/" not in urls


def test_backlink_suggestions_ignore_the_sites_common_words():
    out = lp.backlink_suggestions(LAW_SITE, title="Cheque Bounce Notice Under Section 138",
                                  focus="cheque bounce notice")
    assert {b["source_url"] for b in out} == {"https://law.example/blog/cheque/",
                                              "https://law.example/blog/cheque-remedies/",
                                              "https://law.example/blog/notice/"}


@pytest.mark.parametrize("path", ["/blog/tag/divorce/", "/category/family-law/", "/author/admin/",
                                  "/blog/page/2/", "/blog/feed/"])
def test_archive_pages_are_never_link_targets(path):
    assert not lp._linkable(f"https://law.example{path}", "law.example")
    assert lp._linkable("https://law.example/blog/divorce-tag-guide/", "law.example")


def test_a_published_url_on_plain_http_is_not_linked():
    """#33: live URLs are typed in by people; only https:// ones go into a post."""
    reg = PoolRegistry(None, published=[
        {"blog_id": "CL-0003-tp_aaaaaaaaaa", "title": "POSH Policy Template for Small Teams",
         "published_url": "http://poshworkplace.com/blog/posh-policy-template/"},
        {"blog_id": "CL-0003-tp_cccccccccc", "title": "POSH Committee Guide",
         "published_url": "https://poshworkplace.com/blog/posh-committee/"},
    ])
    urls = [t["url"] for t in lp.published_targets(reg, POSH)]
    assert urls == ["https://poshworkplace.com/blog/posh-committee/"]
