"""Planning runs overlap independent work and fail fast on network stalls."""
import json
import logging
import sys
import threading
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_trace  # noqa: E402
import safe_http  # noqa: E402
import site_crawler as sc  # noqa: E402
import topic_planner as tp  # noqa: E402
from test_topic_planner import PUB, SITE, FakeLLM, MemorySink, idea, two_site_crawl  # noqa: E402


def _events(result):
    path = Path(result.log_path).with_suffix(".jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class PrefetchSink(MemorySink):
    def __init__(self):
        super().__init__()
        self.prefetch_threads = []

    def prefetch(self):
        self.prefetch_threads.append(threading.current_thread())


def _plan(tmp_path, crawl, sink=None):
    return tp.plan_topics(SITE, 1, ask=FakeLLM([[idea("CRM Setup Checklist for Small Sales Teams", "crm setup checklist")]]),
                          sink=sink or MemorySink(), registry=tp.TopicRegistry(tmp_path), crawl=crawl,
                          max_rounds=1, publish_url=PUB, dry_run=True)


def test_both_sites_are_crawled_at_the_same_time_and_the_sheet_read_meanwhile(tmp_path):
    both_running = threading.Barrier(2, timeout=5)   # breaks if the crawls ran one after the other

    def crawl(url, deep=True):
        both_running.wait()
        return two_site_crawl(url, deep)

    sink = PrefetchSink()
    result = _plan(tmp_path, crawl, sink)
    assert [p.title for p in result.plans] == ["CRM Setup Checklist for Small Sales Teams"]
    assert sink.prefetch_threads == [threading.main_thread()]   # its client is reused for the writes


def test_decision_log_keeps_each_site_together_in_order(tmp_path):
    publish_done = threading.Event()

    def crawl(url, deep=True):
        if not url.startswith(PUB):
            assert publish_done.wait(5)     # the publishing site finishes first...
        snap = two_site_crawl(url, deep)
        if url.startswith(PUB):
            publish_done.set()
        return snap

    result = _plan(tmp_path, crawl)
    reads = [e["title"] for e in _events(result) if e["section"] == "read"]
    first_pub = next(i for i, t in enumerate(reads) if "publisher.example" in t)
    assert any("acme-crm.example" in t for t in reads[:first_pub])
    assert not any("acme-crm.example" in t and "robots" in t for t in reads[first_pub:])   # ...but is logged second
    assert "Time by phase" in Path(result.log_path).read_text(encoding="utf-8")
    assert {"crawl (both sites at once)", "sheet read (during the crawl)", "topic ideas"} <= set(result.timings)


def test_a_failed_publishing_crawl_still_stops_the_run(tmp_path):
    def crawl(url, deep=True):
        if url.startswith(PUB):
            raise sc.CrawlError("The home page of the publishing site could not be loaded")
        return two_site_crawl(url, deep)

    with pytest.raises(sc.CrawlError, match="publishing site"):
        _plan(tmp_path, crawl)


def test_worker_log_lines_reach_the_trace_in_one_block(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_RUN_LOG_DIR", str(tmp_path))
    log = logging.getLogger("site-crawler")
    with run_trace.RunTrace("https://acme-crm.example") as trace:
        def work():
            run_trace.record("read", "from the worker")
            log.warning("logged in the worker")
            return 42

        result = []
        job = run_trace.in_worker(work)      # wrapped on the run's thread, run on another
        t = threading.Thread(target=lambda: result.append(job()))
        t.start()
        t.join()
        trace.add("step", "main thread, meanwhile")
        value, error, events = result[0]
        run_trace.replay(events)
    titles = [e["title"] for e in trace.events]
    assert value == 42 and error is None
    assert titles.index("main thread, meanwhile") < titles.index("from the worker") < titles.index("logged in the worker")


def test_worker_error_is_handed_back():
    def boom():
        raise sc.CrawlError("nope")

    value, error, events = run_trace.in_worker(boom)()
    assert value is None and isinstance(error, sc.CrawlError) and events == []


class _Resp:
    status_code = 200
    headers = {"Content-Type": "text/html"}
    url = "https://acme-crm.example/"
    encoding = "utf-8"

    def iter_content(self, n):
        yield b"<html><title>ok</title></html>"

    def close(self):
        pass


def test_a_stalled_fetch_is_tried_once_more(monkeypatch):
    monkeypatch.setattr(sc, "_check_public_host", lambda h: None)
    calls = []

    def get(url, **kw):
        calls.append(kw["timeout"])
        if len(calls) == 1:
            raise requests.ConnectTimeout("handshake stalled")
        return _Resp()

    monkeypatch.setattr(sc, "_get", get)
    resp = sc.http_fetch("https://acme-crm.example/")
    assert resp is not None and resp.status == 200
    assert calls == [sc.TIMEOUT, sc.TIMEOUT] and sc.TIMEOUT[0] <= 5


def test_two_stalls_give_up_and_unsafe_addresses_are_never_retried(monkeypatch):
    monkeypatch.setattr(sc, "_check_public_host", lambda h: None)
    calls = []

    def stalls(url, **kw):
        calls.append(url)
        raise requests.ReadTimeout("stalled")

    monkeypatch.setattr(sc, "_get", stalls)
    assert sc.http_fetch("https://acme-crm.example/") is None and len(calls) == sc.FETCH_ATTEMPTS

    def unsafe(url, **kw):
        calls.append(url)
        raise safe_http.UnsafeAddressError("resolves to 10.0.0.1")

    calls.clear()
    monkeypatch.setattr(sc, "_get", unsafe)
    with pytest.raises(sc.CrawlError):
        sc.http_fetch("https://acme-crm.example/")
    assert len(calls) == 1


def test_blog_index_is_not_guessed_when_the_sitemap_lists_pages_only():
    site = "https://pages-only.example"
    pages = {
        f"{site}/robots.txt": ("text/plain", "User-agent: *\n"),
        f"{site}/": ("text/html", "<html><head><title>Pages only</title></head><body><nav><a href='/about'>About</a></nav></body></html>"),
        f"{site}/sitemap.xml": ("application/xml", '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                                                   f"<url><loc>{site}/about</loc></url></urlset>"),
    }
    log = []

    def fetch(url):
        log.append(url)
        if url in pages:
            return sc.Response(url, 200, pages[url][0], pages[url][1])
        return sc.Response(url, 404, "text/html", "")

    snap = sc.Crawler(fetch=fetch).crawl(site)
    assert snap.posts == []
    assert not any(url.endswith(("/blog/", "/news/", "/articles/", "/insights/")) for url in log)
    # The note says where it really looked: not the blog index URLs it skipped.
    assert "No existing blog posts were found (looked in: WordPress REST API, sitemaps, home page links)." in snap.notes


def test_no_posts_note_lists_the_blog_index_urls_when_they_were_tried():
    site = "https://no-sitemap.example"
    home = "<html><head><title>No sitemap</title></head><body><nav><a href='/about'>About</a></nav></body></html>"

    def fetch(url):
        if url == f"{site}/robots.txt":
            return sc.Response(url, 200, "text/plain", "User-agent: *\n")
        if url == f"{site}/":
            return sc.Response(url, 200, "text/html", home)
        return sc.Response(url, 404, "text/html", "")

    snap = sc.Crawler(fetch=fetch).crawl(site)
    assert any("/blog/ /news/ /articles/ /insights/" in n for n in snap.notes)
