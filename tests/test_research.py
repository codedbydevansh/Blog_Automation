"""Research pack: settings, topic classes, dates, source filters and the "needs research" stop.

No network: the search API, the page fetch and the LLM are fakes.
"""

import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest
import requests

import research
from reliability import ConfigError, redact
from research import (
    GroundingConfig,
    ResearchError,
    ResearchPack,
    SearchHit,
    build_queries,
    classify_topic,
    extract_facts,
    is_official,
    load_config,
    normalize_url,
    page_dates,
    parse_config,
    parse_date,
    research_topic,
)

TODAY = date(2026, 12, 21)
LONG = ("The Act requires every employer with ten or more employees to set up an Internal Committee. "
        "The penalty for not doing so is up to Rs 50,000. ") * 6


@pytest.fixture(autouse=True)
def _packs_in_tmp(monkeypatch, tmp_path):
    monkeypatch.setenv("RESEARCH_LOG_DIR", str(tmp_path / "research"))


@pytest.fixture()
def cfg():
    return load_config()


# -- settings ---------------------------------------------------------------
def test_shipped_config_loads_with_research_on(cfg):
    assert cfg.provider == "tavily"
    assert cfg.max_age_months == 12
    assert cfg.enabled
    assert "legal" in cfg.sensitive_keywords


def test_bad_settings_are_all_listed():
    with pytest.raises(ConfigError) as err:
        parse_config({"searches_per_topic": 9, "provider": "bing", "keep_undated": "yes", "typo": 1})
    msg = str(err.value)
    for part in ("searches_per_topic", "provider", "keep_undated", "typo"):
        assert part in msg


def test_min_sources_above_max_is_refused():
    with pytest.raises(ConfigError):
        parse_config({"min_sources": 5, "max_sources": 3})


def test_missing_key_is_a_startup_problem_only_when_enabled(monkeypatch, tmp_path):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY", raising=False)
    path = tmp_path / "g.json"
    path.write_text(json.dumps({"enabled": True}), encoding="utf-8")
    monkeypatch.setenv("GROUNDING_CONFIG", str(path))
    assert any("TAVILY_API_KEY" in p for p in research.startup_problems())
    monkeypatch.setenv("TAVILY", "tvly-abc")          # the name already in .env
    assert research.startup_problems() == []
    path.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    monkeypatch.delenv("TAVILY")
    assert research.startup_problems() == []


def test_tavily_keys_are_redacted_in_logs():
    assert "tvly-***" in redact("key tvly-AbCdEf123456 failed")
    assert "AbCdEf123456" not in redact("key tvly-AbCdEf123456 failed")


# -- topics and domains ---------------------------------------------------------
def test_classify_topic(cfg):
    assert "legal" in classify_topic("How to file an FIR under BNSS", cfg)
    assert "tax" in classify_topic("GST rates for restaurants", cfg)
    assert "legal" in classify_topic("What Section 13 of the Hindu Marriage Act says", cfg)
    assert classify_topic("How to brew pour-over coffee at home", cfg) == []
    assert classify_topic("Ways to act on customer feedback", cfg) == []   # "act" the verb is not law


def test_official_sites(cfg):
    assert is_official("incometaxindia.gov.in", cfg)
    assert is_official("ncw.nic.in", cfg)
    assert is_official("rbi.org.in", cfg)
    assert is_official("www.who.int".removeprefix("www."), cfg)
    assert not is_official("taxguru.in", cfg)
    assert not is_official("gov.in.example.com", cfg)


def test_normalize_url_drops_tracking_and_fragment():
    assert normalize_url("https://Site.gov.in/a/?utm_source=x&id=2#top") == "https://site.gov.in/a?id=2"


def test_one_press_release_is_one_source_whatever_its_display_parameters():
    a = normalize_url("https://www.pib.gov.in/PressReleasePage.aspx?PRID=2228130")
    assert normalize_url("https://www.pib.gov.in/PressReleasePage.aspx?PRID=2228130&reg=3&lang=1") == a
    assert normalize_url("https://www.pib.gov.in/PressReleasePage.aspx?PRID=2228131") != a
    # reg is only display-only on PIB; elsewhere it may name the page
    assert normalize_url("https://site.example/p?reg=3") == "https://site.example/p?reg=3"


def test_queries_carry_the_year_and_are_distinct(cfg):
    qs = build_queries("POSH Act compliance", ["posh act", "internal committee"], ["legal"], TODAY, 4)
    assert len(qs) == 4
    assert len({q.lower() for q in qs}) == 4
    assert sum("2026" in q for q in qs) >= 3


# -- dates ----------------------------------------------------------------------
@pytest.mark.parametrize("raw,want", [
    ("2025-03-11T10:00:00Z", date(2025, 3, 11)),
    ("Tue, 11 Mar 2025 17:00:00 GMT", date(2025, 3, 11)),
    ("11/03/2025", date(2025, 3, 11)),          # Indian government pages: day first
    ("11 March 2025", date(2025, 3, 11)),
    ("March 11, 2025", date(2025, 3, 11)),
    ("31/02/2025", None),
    ("soon", None),
])
def test_parse_date(raw, want):
    assert parse_date(raw) == want


def test_page_dates_from_meta_structured_data_and_text():
    html = '<meta content="2024-01-05" property="article:published_time"><meta name="x">'
    assert page_dates(html, TODAY)[0] == date(2024, 1, 5)
    html = '<script>{"datePublished": "2023-02-01", "dateModified": "2026-06-30"}</script>'
    pub, upd, where = page_dates(html, TODAY)
    assert (pub, upd, where) == (date(2023, 2, 1), date(2026, 6, 30), "structured data")
    html = "<footer>x</footer><p>Last Updated On: 14/11/2025</p>"
    assert page_dates(html, TODAY)[1] == date(2025, 11, 14)
    assert page_dates('<meta property="article:modified_time" content="2031-01-01">', TODAY) == (None, None, "")
    assert page_dates("<p>Posted On: 27 MAR 2026 5:12PM by PIB Delhi</p>", TODAY) == (date(2026, 3, 27), None, '"posted on" text')


# -- facts ----------------------------------------------------------------------
def test_facts_whose_quote_is_not_on_the_page_are_dropped():
    def ask(system, user, schema):
        return json.dumps({"facts": [
            {"fact": "Employers with 10+ staff need an Internal Committee",
             "quote": "every employer with ten or more employees to set up an Internal Committee"},
            {"fact": "The fine is Rs 1 lakh", "quote": "The penalty is Rs 1,00,000"},   # invented
        ]})
    facts, dropped = extract_facts("POSH", "t", LONG, ask, 8)
    assert [f["fact"] for f in facts] == ["Employers with 10+ staff need an Internal Committee"]
    assert dropped == 1


# -- the whole step -------------------------------------------------------------
class FakeSearch:
    name = "fake"

    def __init__(self, hits, fail=None):
        self.hits, self.fail, self.calls, self.credits = hits, fail, [], 0
        self.start_dates = []

    def search(self, query, *, include_domains, max_results, start_date=None):
        self.calls.append((query, include_domains))
        self.start_dates.append(start_date)
        if self.fail:
            raise self.fail
        self.credits += 1
        return [SearchHit(**{**h, "query": query}) for h in self.hits]


def _hit(url, published="", raw=LONG, score=0.5):
    return {"url": url, "title": url.split("/")[2], "content": "snippet", "raw_content": raw,
            "score": score, "published": published}


def quoting_ask(system, user, schema):
    return json.dumps({"facts": [{"fact": "An Internal Committee is required",
                                  "quote": "set up an Internal Committee"}]})


def _cfg(**over):
    base = load_config()
    # Jina Reader off: these tests never reach the network (the reader tests switch it on with a fake).
    return GroundingConfig(**{**base.__dict__, "reader": "none", **over})


def test_sensitive_topic_keeps_only_allowed_sites_and_exempts_old_official_pages():
    hits = [
        _hit("https://wcd.gov.in/posh-act", published="Mon, 09 Dec 2013 00:00:00 GMT"),   # old, official
        _hit("https://www.livelaw.in/posh-ruling", published="2026-10-01"),
        _hit("https://randomblog.com/posh", published="2026-11-01"),                       # not allowed
        _hit("https://www.barandbench.com/old-posh", published="2022-01-01"),              # too old
        _hit("https://ncw.nic.in/posh-faq"),                                               # undated
    ]
    provider = FakeSearch(hits)
    pack = research_topic("POSH Act compliance for employers", ["posh act"], cfg=_cfg(), provider=provider,
                          ask=quoting_ask, fetch=lambda url: None, today=TODAY)
    urls = {s.url for s in pack.sources}
    assert urls == {"https://wcd.gov.in/posh-act", "https://www.livelaw.in/posh-ruling", "https://ncw.nic.in/posh-faq"}
    assert pack.sensitive and "legal" in pack.categories
    reasons = {d["url"]: d["reason"] for d in pack.dropped}
    assert "not an official or trusted site" in reasons["https://randomblog.com/posh"]
    assert reasons["https://www.barandbench.com/old-posh"].startswith("too old")
    undated = next(s for s in pack.sources if s.url.endswith("posh-faq"))
    assert not undated.dated
    assert [s.id for s in pack.sources] == ["S1", "S2", "S3"]
    assert pack.sources[0].facts[0]["id"] == "S1-F1"
    # a legal topic: leading authorities on court and statute sites, current status on official and trusted ones
    assert set(pack.query_sets) == {"authority", "current", "overruling"}
    for q, inc in provider.calls:
        if q in pack.query_sets["authority"]:
            assert "sci.gov.in" in inc and "indiankanoon.org" in inc and "livelaw.in" not in inc
        else:
            assert "gov.in" in inc and "livelaw.in" in inc
    # the pack round-trips through JSON (it becomes a checkpoint)
    assert ResearchPack.from_dict(json.loads(json.dumps(pack.to_dict()))).sources[0].url == pack.sources[0].url


def test_ordinary_topic_searches_the_open_web_and_drops_old_pages():
    hits = [
        _hit("https://a.com/x", published="2026-09-01"),
        _hit("https://b.com/y", published="2026-01-01"),
        _hit("https://d.com/w", published="2026-12-01"),
        _hit("https://c.com/z", published="2024-01-01"),
        _hit("https://www.reddit.com/r/x", published="2026-12-01"),
    ]
    provider = FakeSearch(hits)
    pack = research_topic("Remote team productivity tips", cfg=_cfg(), provider=provider, ask=quoting_ask,
                          fetch=lambda url: None, today=TODAY)
    assert {s.domain for s in pack.sources} == {"a.com", "b.com", "d.com"}
    assert any(d["url"] == "https://c.com/z" and d["reason"].startswith("too old") for d in pack.dropped)
    assert all(inc is None for _, inc in provider.calls)
    assert not pack.sensitive


def test_historical_topic_keeps_old_sources():
    hits = [_hit(f"https://site{i}.com/p", published="2015-05-05") for i in range(3)]
    pack = research_topic("The history of the printing press", cfg=_cfg(), provider=FakeSearch(hits),
                          ask=quoting_ask, fetch=lambda url: None, today=TODAY)
    assert pack.historical and len(pack.sources) == 3


def test_date_read_from_the_page_when_the_search_has_none():
    hits = [_hit(f"https://site{i}.com/p") for i in range(3)]
    page = '<meta property="article:modified_time" content="2020-01-01">'
    with pytest.raises(ResearchError) as err:
        research_topic("Remote team productivity tips", cfg=_cfg(), provider=FakeSearch(hits), ask=quoting_ask,
                       fetch=lambda url: (page, "text/html"), today=TODAY)
    assert "only 0 usable source(s)" in str(err.value)   # all three dated 2020 on the page itself


def test_too_few_sources_stops_with_needs_research_and_keeps_the_pack(tmp_path):
    hits = [_hit("https://a.com/x", published="2026-09-01")]
    with pytest.raises(ResearchError) as err:
        research_topic("Remote team productivity tips", cfg=_cfg(), provider=FakeSearch(hits), ask=quoting_ask,
                       fetch=lambda url: None, today=TODAY)
    assert err.value.kind == "research" and not err.value.retryable
    assert "Needs research" in str(err.value)
    saved = list((tmp_path / "research").rglob("*.json"))
    assert len(saved) == 1 and json.loads(saved[0].read_text(encoding="utf-8"))["sources"][0]["url"] == "https://a.com/x"


def test_sensitive_topic_without_an_official_source_needs_research():
    hits = [_hit("https://www.livelaw.in/a", published="2026-10-01"),
            _hit("https://www.barandbench.com/b", published="2026-10-01"),
            _hit("https://www.taxmann.com/c", published="2026-10-01")]
    with pytest.raises(ResearchError) as err:
        research_topic("GST on restaurant bills", cfg=_cfg(), provider=FakeSearch(hits), ask=quoting_ask,
                       fetch=lambda url: None, today=TODAY)
    assert "official source" in str(err.value)


def test_search_outage_is_retryable(monkeypatch):
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    resp = requests.Response()
    resp.status_code = 503
    fail = requests.HTTPError("Tavily search HTTP 503", response=resp)
    with pytest.raises(ResearchError) as err:
        research_topic("Remote team tips", cfg=_cfg(), provider=FakeSearch([], fail=fail), ask=quoting_ask,
                       fetch=lambda url: None, today=TODAY, retry_attempts=2)
    assert err.value.retryable


def test_bad_key_is_not_retried(monkeypatch):
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    resp = requests.Response()
    resp.status_code = 401
    provider = FakeSearch([], fail=requests.HTTPError("Tavily search HTTP 401", response=resp))
    with pytest.raises(ResearchError) as err:
        research_topic("Remote team tips", cfg=_cfg(), provider=provider, ask=quoting_ask,
                       fetch=lambda url: None, today=TODAY, retry_attempts=3)
    assert not err.value.retryable
    assert len(provider.calls) == 4          # one call per search, no retries of a 401


def test_one_failed_search_does_not_sink_the_rest(monkeypatch):
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    hits = [_hit(f"https://site{i}.com/p", published="2026-11-01") for i in range(3)]

    class Flaky(FakeSearch):
        def search(self, query, **kw):
            if not self.calls:
                self.calls.append((query, None))
                resp = requests.Response()
                resp.status_code = 400
                raise requests.HTTPError("HTTP 400", response=resp)
            return super().search(query, **kw)

    pack = research_topic("Remote team productivity tips", cfg=_cfg(), provider=Flaky(hits), ask=quoting_ask,
                          fetch=lambda url: None, today=TODAY)
    assert len(pack.sources) == 3


def test_tavily_request_shape(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"results": [{"url": "https://a.gov.in/x", "title": "A", "content": "c", "raw_content": "r",
                                 "score": 0.9, "published_date": "Tue, 11 Mar 2025 17:00:00 GMT"},
                                {"url": "javascript:alert(1)", "title": "bad"}],
                    "usage": {"credits": 1}}

    def post(url, json=None, timeout=None, headers=None):
        sent.update(url=url, body=json, headers=headers)
        return Resp()

    monkeypatch.setattr(research.requests, "post", post)
    p = research.TavilyProvider("tvly-test", depth="basic")
    hits = p.search("q", include_domains=["gov.in"], max_results=5)
    assert sent["url"] == research.TAVILY_URL
    assert sent["headers"]["Authorization"] == "Bearer tvly-test"
    assert sent["body"]["include_published_date"] is True
    assert sent["body"]["include_domains"] == ["gov.in"]
    assert [h.url for h in hits] == ["https://a.gov.in/x"]
    assert p.credits == 1


def test_date_from_the_url_path():
    from research import url_date

    assert url_date("https://cdn.ncw.gov.in/wp-content/uploads/2026/07/Handbook.pdf", TODAY) == date(2026, 7, 1)
    assert url_date("https://a.com/news/2025-11/x", TODAY) == date(2025, 11, 1)
    assert url_date("https://mcrhrdi.gov.in/2026/deputycollectors/x.pdf", TODAY) is None   # year only: too vague
    assert url_date("https://a.com/2027/05/x", TODAY) is None                              # in the future
    assert url_date("https://a.com/item/2026/13/x", TODAY) is None


def test_pdfs_are_not_downloaded_and_take_their_date_from_the_url():
    fetched = []
    hits = [_hit(f"https://site{i}.gov.in/uploads/2026/0{i + 1}/act.pdf") for i in range(3)]

    def fetch(url):
        fetched.append(url)

    pack = research_topic("Remote team productivity tips", cfg=_cfg(), provider=FakeSearch(hits), ask=quoting_ask,
                          fetch=fetch, today=TODAY)
    assert fetched == []
    assert all(s.dated and s.date_found_in == "URL (month)" for s in pack.sources)
    assert {s.published_date for s in pack.sources} == {"2026-01-01", "2026-02-01", "2026-03-01"}


def test_asp_net_pages_wrapped_in_a_form_keep_their_text():
    from research import html_to_text

    html = '<form id="aspnetForm"><nav>menu</nav><p>Posted On: 01 APR 2026 by PIB Delhi</p><p>Body.</p></form>'
    text = html_to_text(html)
    assert "Body." in text and "menu" not in text
    assert page_dates(html, TODAY)[0] == date(2026, 4, 1)


# -- Jina Reader for PDFs and unreadable pages, and the Exa backup ---------------------------
def test_reader_reply_is_reduced_to_the_text():
    from research import _reader_body
    raw = "Title: TDS\nURL Source: https://a.gov.in/x.pdf\nNumber of Pages: 3\n\nMarkdown Content:\nSection 393 applies."
    assert _reader_body(raw) == "Section 393 applies."
    assert _reader_body("Title: T\nURL Source: u\nBody text") == "Body text"


def test_a_thin_pdf_is_read_in_full_by_the_reader():
    long_text = LONG * 3
    hits = [{"url": "https://labour.gov.in/posh.pdf", "title": "POSH rules", "content": "", "raw_content": "POSH rules (scan)",
                 "score": 0.9, "published": "2026-11-01"},
            {"url": "https://wcd.gov.in/a", "title": "A", "content": "", "raw_content": long_text, "score": 0.8,
                 "published": "2026-11-01"},
            {"url": "https://pib.gov.in/b", "title": "B", "content": "", "raw_content": long_text, "score": 0.7,
                 "published": "2026-11-01"}]
    read_urls = []

    def read(url):
        read_urls.append(url)
        return long_text

    pack = research_topic("POSH Act compliance for employers", ["posh act"], cfg=_cfg(reader="jina"),
                          provider=FakeSearch(hits), ask=quoting_ask, fetch=lambda u: None, read=read,
                          today=date(2026, 12, 21))
    assert read_urls == ["https://labour.gov.in/posh.pdf"]          # the full pages were not sent
    assert any(s.url.endswith("posh.pdf") and len(s.text) > 1000 for s in pack.sources)


def test_reader_off_reads_nothing():
    assert parse_config({"reader": "none"}).reader == "none"
    with pytest.raises(ConfigError):
        parse_config({"reader": "browser"})
    with pytest.raises(ConfigError):
        parse_config({"fallback_provider": "tavily"})


def test_when_every_tavily_search_fails_the_backup_searches():
    class Down:
        name = "tavily"

        def search(self, *a, **k):
            raise requests.ConnectionError("down")

    good = LONG * 2
    hits = [{"url": f"https://site{i}.example/p", "title": f"P{i}", "content": "", "raw_content": good, "score": 0.8,
                 "published": "2026-11-01"} for i in range(4)]
    backup = FakeSearch(hits)
    backup.name = "exa"
    pack = research_topic("Remote team productivity tips", cfg=_cfg(), provider=Down(), fallback=backup,
                          ask=quoting_ask, fetch=lambda u: None, today=date(2026, 12, 21), retry_attempts=1)
    assert pack.provider == "exa" and len(pack.sources) >= 3


# -- a legal check that could not run holds the article (audit A7) ---------------
LEGAL_HITS = [
    _hit("https://www.sci.gov.in/a", published="2026-11-01"), _hit("https://wcd.gov.in/b", published="2026-11-01"),
    _hit("https://www.livelaw.in/c", published="2026-11-01"), _hit("https://ncw.nic.in/d", published="2026-11-01"),
]


def _planned_case_ask(system, user, schema):
    if system == research.LEGAL_PLAN_SYSTEM:
        return json.dumps({"statutes": [], "cases": [{"name": "Vishaka v. State of Rajasthan", "year": "1997"}]})
    return quoting_ask(system, user, schema)


class FailsFor(FakeSearch):
    def __init__(self, words, name="fake"):
        super().__init__(LEGAL_HITS)
        self.words, self.name = words, name

    def search(self, query, **kw):
        if any(w in query for w in self.words):
            raise requests.ConnectionError("down")
        return super().search(query, **kw)


def _legal(provider, fallback=None):
    return research_topic("POSH Act compliance for employers", ["posh act"], cfg=_cfg(), provider=provider, fallback=fallback,
                          ask=_planned_case_ask, fetch=lambda url: None, today=TODAY, retry_attempts=1)


@pytest.mark.parametrize(("words", "what"), [(["overruled OR"], "overruled"), (["amendment 2026"], "current")])
def test_a_failed_legal_check_stops_the_article_and_is_tried_again_later(words, what):
    with pytest.raises(ResearchError, match=what) as err:
        _legal(FailsFor(words))
    assert err.value.retryable


def test_the_backup_search_can_finish_a_failed_legal_check():
    backup = FailsFor([], name="backup")
    pack = _legal(FailsFor(["overruled OR"]), fallback=backup)
    assert pack.legal_plan["checked_for_overruling"] and all("overruled OR" in q for q, _ in backup.calls)


def test_a_failed_search_on_an_ordinary_topic_still_does_not_stop_it():
    pack = research_topic("Remote team productivity tips", cfg=_cfg(), provider=FailsFor(["guide 2026"]), ask=quoting_ask,
                          fetch=lambda url: None, today=TODAY, retry_attempts=1)
    assert len(pack.sources) >= 3


def test_a_backup_search_without_its_key_is_reported(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "")
    assert "EXA_API_KEY" in research.startup_warnings()[0]
    monkeypatch.setenv("EXA_API_KEY", "x")
    assert research.startup_warnings() == []
