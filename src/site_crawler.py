"""Crawl a website just enough to understand it and to know what it already published.

Given a URL, collect:

* key pages (home, about, services/products, industries, pricing, case
  studies): title, meta description, headings and a short text extract, for
  the site profile;
* every existing blog post title + URL (WordPress REST API when available,
  then the XML sitemap, then links on the blog index), for de-duplication
  and internal links;
* the site name and language.

The crawl is polite and bounded: robots.txt is respected, only the given
host is fetched, at most CRAWL_MAX_PAGES pages are downloaded (default 12),
each response is capped at 2 MB, and every request has a timeout.

robots.txt is read the way Google reads it: only a 404 or 410 means "no
rules, every path allowed". A timeout, a 5xx, a 429 or another 4xx means the
rules are unknown: it is tried once more, and if it still fails the crawl is
limited to the home page and the pages it links to directly (no REST API,
sitemaps or guessed URLs), with a warning in the decision log.

The URL is user input, so hosts that resolve to private, loopback or
link-local addresses are refused (re-checked on every redirect), unless
PLANNER_ALLOW_PRIVATE_HOSTS=true. The check runs again when each socket
opens, and the socket connects to the address that was checked
(safe_http), so a DNS answer that changes between check and connect
(DNS rebinding) cannot reach a private address.

Nothing here calls an LLM. Page text is data for the planner's prompts and
is never treated as instructions.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from html import unescape
from html.parser import HTMLParser
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests

import safe_http
from reliability import env_flag

logger = logging.getLogger("site-crawler")


def _trace(section: str, title: str, detail=None, level: str = "info") -> None:
    from run_trace import record

    record(section, title, detail, level)


def _page_detail(p: PageSummary) -> dict:
    return {"url": p.url, "title": p.title, "h1": p.h1, "meta_description": p.description,
            "headings": p.headings[:8], "text_start": p.text[:300]}

USER_AGENT = "ContentAgent/1.0 (site topic planner)"
MAX_BYTES = 2_000_000
# (connect, read). The connect part also covers the TLS handshake, which takes well under a
# second when the network is healthy: a stalled one is abandoned after 5 s and tried once more
# (a fresh connection usually goes straight through), instead of waiting 10-20 s.
TIMEOUT = (5, 15)
FETCH_ATTEMPTS = 2
MAX_REDIRECTS = 5
PAGE_TEXT_CHARS = 1500
MAX_SITEMAPS = 8
MAX_SITEMAP_URLS = 3000
MAX_POSTS = 1000

# Path words that mark a page as describing the business.
_KEY_PAGE_WORDS = {
    "about": 6, "about-us": 6, "company": 4, "who-we-are": 5, "team": 2,
    "services": 6, "service": 5, "solutions": 5, "solution": 4, "products": 6, "product": 5,
    "features": 4, "platform": 4, "industries": 4, "industry": 3, "pricing": 4, "plans": 3,
    "case-studies": 3, "case-study": 3, "portfolio": 3, "work": 2, "clients": 2, "expertise": 3,
    "what-we-do": 5, "how-it-works": 4, "technology": 2, "consulting": 3,
}
_SKIP_WORDS = {
    "login", "signin", "sign-in", "register", "cart", "checkout", "account", "wp-admin", "wp-login",
    "privacy", "privacy-policy", "terms", "cookie", "cookies", "legal", "disclaimer", "sitemap",
    "feed", "tag", "author", "category", "page", "search", "careers", "jobs", "contact", "contact-us",
    "refund-policy", "refunds", "refund", "cancellation-policy", "shipping-policy", "returns", "terms-and-conditions",
    "terms-of-service", "cdn-cgi",
}
_BLOG_DIRS = {"blog", "blogs", "news", "articles", "insights", "resources", "posts", "journal", "learn", "guides"}
_ASSET_EXT = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|ico|pdf|zip|mp4|mp3|css|js|xml|json|txt|woff2?|ttf)$", re.IGNORECASE)
_DATE_PATH = re.compile(r"/(?:19|20)\d{2}/(?:0?[1-9]|1[0-2])/")


class CrawlError(RuntimeError):
    """The site cannot be crawled (bad URL, refused host, home page unreachable)."""

    retryable = False
    kind = "validation"


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------
@dataclass
class PageSummary:
    url: str
    title: str = ""
    description: str = ""
    h1: str = ""
    headings: list[str] = field(default_factory=list)
    text: str = ""
    kind: str = "page"   # home | page | blog_index


@dataclass
class SiteSnapshot:
    url: str                 # normalised base URL, e.g. https://example.com
    host: str                # example.com
    site_name: str = ""
    language: str = ""
    pages: list[PageSummary] = field(default_factory=list)
    posts: list[dict] = field(default_factory=list)      # [{"title", "url"}] existing blog posts
    link_targets: list[dict] = field(default_factory=list)  # [{"title", "url", "kind"}] for internal links
    sources: list[str] = field(default_factory=list)     # where posts were found (wp_rest, sitemap, ...)
    notes: list[str] = field(default_factory=list)       # crawl warnings worth showing a person
    # robots.txt: "read" (rules applied), "none" (404/410: every path allowed) or
    # "unreadable" (timeout, 5xx, other 4xx: only the home page and its direct links were crawled)
    robots: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------
def normalize_site_url(raw: str) -> str:
    """'Example.com/about' -> 'https://example.com'. Raises CrawlError when unusable."""
    value = (raw or "").strip()
    if not value or any(c.isspace() for c in value) or len(value) > 500:
        raise CrawlError(f"{raw!r} is not a website URL")
    parts = urlsplit(value if "://" in value else f"https://{value}")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise CrawlError(f"{raw!r} is not an http(s) website URL")
    try:
        port = parts.port
    except ValueError as exc:
        raise CrawlError(f"{raw!r} has an invalid port") from exc
    host = parts.hostname.lower()
    if "." not in host:
        raise CrawlError(f"{raw!r} is not a public domain")
    netloc = host + (f":{port}" if port else "")
    return urlunsplit((parts.scheme, netloc, "", "", ""))


def host_key(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def _same_site(url: str, host: str) -> bool:
    return host_key(url) == host


def _clean_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, "", ""))


def _path_words(url: str) -> list[str]:
    return [w for w in urlsplit(url).path.lower().strip("/").split("/") if w]


def _check_public_host(host: str) -> None:
    if env_flag("PLANNER_ALLOW_PRIVATE_HOSTS", False):
        return
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise CrawlError(f"{host} does not resolve: {exc}") from exc
    if not infos:
        raise CrawlError(f"{host} does not resolve")
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if not safe_http.is_public_ip(ip):
            raise CrawlError(f"{host} resolves to a non-public address ({ip}); refusing to crawl it")
    # This early check gives a clear error. The binding check happens again at
    # connect time in safe_http, against the address actually connected to.


def _get(url: str, **kwargs) -> requests.Response:
    if env_flag("PLANNER_ALLOW_PRIVATE_HOSTS", False):
        return requests.get(url, **kwargs)
    return safe_http.get(url, **kwargs)


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
@dataclass
class Response:
    url: str
    status: int
    content_type: str
    text: str


Fetcher = Callable[[str], "Response | None"]


def _get_once_more(url: str) -> requests.Response:
    """GET one URL (no redirects followed); a timeout or dropped connection is tried once more."""
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            return _get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.5"},
                timeout=TIMEOUT,
                allow_redirects=False,
                stream=True,
            )
        except safe_http.UnsafeAddressError:
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == FETCH_ATTEMPTS:
                raise
            logger.info("Fetch of %s stalled (%s); trying once more", url, str(exc)[:120])
    raise AssertionError("unreachable")


def http_fetch(url: str) -> Response | None:
    """GET with manual redirects (each hop re-checked), a size cap and a timeout. None on network failure."""
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        parts = urlsplit(current)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            logger.info("Not following %s: not an http(s) URL", current[:120])
            return None
        try:
            _check_public_host(parts.hostname)
        except CrawlError:
            if hop == 0:
                raise
            # A redirect into a private network: skip this page, keep crawling.
            logger.warning("Refused redirect from %s to %s", url, current[:120])
            return None
        try:
            resp = _get_once_more(current)
        except safe_http.UnsafeAddressError as exc:
            # The name now resolves somewhere private (DNS rebinding or a change since the check).
            if hop == 0:
                raise CrawlError(f"{exc}; refusing to crawl it") from exc
            logger.warning("Refused redirect from %s to %s: %s", url, current[:120], exc)
            return None
        except requests.RequestException as exc:
            logger.info("Fetch failed for %s: %s", current, str(exc)[:160])
            return None
        try:
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                current = urljoin(current, resp.headers["Location"])
                continue
            chunks, size = [], 0
            for chunk in resp.iter_content(65536):
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    break
            raw = b"".join(chunks)[:MAX_BYTES]
            encoding = resp.encoding or "utf-8"
            try:
                text = raw.decode(encoding, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            return Response(current, resp.status_code, resp.headers.get("Content-Type", ""), text)
        finally:
            resp.close()
    logger.info("Too many redirects for %s", url)
    return None


# ---------------------------------------------------------------------------
# HTML parsing
# ---------------------------------------------------------------------------
class _PageParser(HTMLParser):
    _SKIP = frozenset({"script", "style", "noscript", "svg", "template", "iframe", "form"})
    _CHROME = frozenset({"nav", "footer", "header", "aside"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.description = ""
        self.site_name = ""
        self.language = ""
        self.h1: list[str] = []
        self.headings: list[str] = []
        self.links: list[tuple[str, str, bool]] = []   # href, anchor text, inside <nav>/<header>
        self.text: list[str] = []
        self._skip = 0
        self._chrome = 0
        self._in_title = False
        self._heading: str | None = None
        self._heading_text: list[str] = []
        self._href: str | None = None
        self._anchor: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html" and a.get("lang"):
            self.language = a["lang"][:10]
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._CHROME:
            self._chrome += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name in ("description", "og:description") and not self.description:
                self.description = a.get("content", "")
            elif name == "og:site_name":
                self.site_name = a.get("content", "")
        elif tag in ("h1", "h2", "h3"):
            self._heading, self._heading_text = tag, []
        elif tag == "a":
            self._href, self._anchor = a.get("href", ""), []

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self._CHROME:
            self._chrome = max(0, self._chrome - 1)
        elif tag == "title":
            self._in_title = False
        elif tag == self._heading:
            text = " ".join("".join(self._heading_text).split())
            if text:
                (self.h1 if tag == "h1" else self.headings).append(text)
            self._heading = None
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._anchor).split()), self._chrome > 0))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
            return
        if self._heading:
            self._heading_text.append(data)
        if self._href is not None:
            self._anchor.append(data)
        if not self._chrome:
            self.text.append(data)


def parse_page(url: str, html: str, kind: str = "page") -> tuple[PageSummary, _PageParser]:
    p = _PageParser()
    try:
        p.feed(html)
        p.close()
    except Exception as exc:  # noqa: BLE001 - malformed HTML still yields what was parsed
        logger.info("HTML parse error on %s: %s", url, exc)
    text = " ".join(" ".join(p.text).split())
    summary = PageSummary(
        url=url,
        title=" ".join(unescape(p.title).split())[:200],
        description=" ".join(p.description.split())[:300],
        h1=(p.h1[0] if p.h1 else "")[:200],
        headings=[h[:120] for h in p.headings[:25]],
        text=text[:PAGE_TEXT_CHARS],
        kind=kind,
    )
    return summary, p


def _clean_title(title: str, site_name: str) -> str:
    """'How to X | Acme' -> 'How to X'."""
    t = " ".join(unescape(title or "").split())
    for sep in (" | ", " - ", " – ", " — ", " :: ", " · "):
        if sep in t:
            head, tail = t.rsplit(sep, 1)
            if site_name and site_name.lower() in tail.lower() or len(tail) <= 30:
                t = head
                break
    return t.strip()


def title_from_slug(url: str) -> str:
    words = _path_words(url)
    if not words:
        return ""
    slug = re.sub(r"\.(?:html?|php)$", "", words[-1])
    return " ".join(w for w in slug.replace("_", "-").split("-") if w).capitalize()


# ---------------------------------------------------------------------------
# Sitemaps, robots, WordPress REST
# ---------------------------------------------------------------------------
def _xml_locs(text: str) -> tuple[list[str], list[str]]:
    """(child sitemap URLs, page URLs) from a sitemap or sitemap index."""
    try:
        root = ET.fromstring(text.encode("utf-8", errors="replace"))
    except ET.ParseError:
        return [], []
    children: list[str] = []
    urls: list[str] = []
    for el in root.iter():
        loc = (el.text or "").strip()
        if not el.tag.endswith("loc") or not loc:
            continue
        (children if root.tag.endswith("sitemapindex") else urls).append(loc)
    return children, urls


def _looks_like_post(url: str, sitemap_url: str = "") -> bool:
    words = _path_words(url)
    if not words or _ASSET_EXT.search(url):
        return False
    if any(w in _SKIP_WORDS for w in words[:1]):
        return False
    if "post-sitemap" in sitemap_url or "posts-post" in sitemap_url:
        return True
    if "page-sitemap" in sitemap_url or "posts-page" in sitemap_url:
        return False
    return bool(_DATE_PATH.search(urlsplit(url).path)) or (len(words) >= 2 and words[0] in _BLOG_DIRS)


class Crawler:
    def __init__(self, fetch: Fetcher | None = None, max_pages: int | None = None):
        self.fetch = fetch or http_fetch
        raw = os.environ.get("CRAWL_MAX_PAGES", "").strip()
        self.max_pages = max_pages or (max(3, min(int(raw), 60)) if raw.isdigit() else 12)
        self.robots: RobotFileParser | None = None
        self.robots_state = ""          # see SiteSnapshot.robots
        self.robots_retry_pause = 2.0   # seconds before the one retry of robots.txt
        self.fetched = 0

    @property
    def limited(self) -> bool:
        """robots.txt could not be read: crawl only the home page and its direct links."""
        return self.robots_state == "unreadable"

    # -- low level -----------------------------------------------------------
    def _allowed(self, url: str) -> bool:
        return self.robots is None or self.robots.can_fetch(USER_AGENT, url)

    def _get(self, url: str, *, count: bool = True, probe: bool = False) -> Response | None:
        if not self._allowed(url):
            logger.info("robots.txt disallows %s; skipped", url)
            _trace("skip", f"Not fetched: {url}", {"reason": "robots.txt disallows it"})
            return None
        if count:
            self.fetched += 1
        resp = self.fetch(url)
        if resp is None or resp.status >= 400:
            status = resp.status if resp is not None else "no response"
            if probe:   # a guessed URL: not finding it is normal
                _trace("step", f"Not found (checked in case it exists): {url}", {"status": status})
            else:
                _trace("step", f"Fetch failed: {url}", {"status": status}, level="warning")
            return None
        return resp

    def _fetch_robots(self, url: str) -> Response | None:
        """robots.txt, tried a second time after a timeout, a network error, a 5xx or a 429."""
        resp = self.fetch(url)
        if resp is None or resp.status >= 500 or resp.status == 429:
            first = "no response (timeout or network error)" if resp is None else f"status {resp.status}"
            logger.info("robots.txt at %s: %s; trying once more", url, first)
            if self.robots_retry_pause:
                time.sleep(self.robots_retry_pause)
            resp = self.fetch(url)
        return resp

    def _load_robots(self, base: str) -> list[str]:
        url = f"{base}/robots.txt"
        resp = self._fetch_robots(url)
        rp = RobotFileParser()
        if resp is not None and resp.status < 400 and "<html" not in resp.text[:500].lower():
            rp.parse(resp.text.splitlines())
            self.robots = rp
            self.robots_state = "read"
            declared = [line.split(":", 1)[1].strip() for line in resp.text.splitlines()
                        if line.lower().startswith("sitemap:")]
            rules = list(dict.fromkeys(line.split(":", 1)[1].strip() for line in resp.text.splitlines()
                                       if line.lower().startswith("disallow:") and line.split(":", 1)[1].strip()))
            ours = [r for r in rules if not rp.can_fetch(USER_AGENT, base + r.replace("*", "x"))]
            _trace("read", f"robots.txt of {base}", {
                "paths closed to this crawler": ours[:20] or "none",
                "paths closed to other bots only": [r for r in rules if r not in ours][:20] or "none",
                "sitemaps declared": declared})
            return declared
        if resp is not None and resp.status in (404, 410):
            _trace("step", f"No robots.txt at {base} (status {resp.status}); every path is allowed")
            rp.parse([])
            self.robots, self.robots_state = rp, "none"
            return []
        if resp is not None and resp.status < 400:   # 200 with an HTML page: a soft 404, no rules in it
            _trace("step", f"robots.txt of {base} is an HTML page, not robots rules; every path is allowed")
            rp.parse([])
            self.robots, self.robots_state = rp, "none"
            return []
        # Timeout, network error, 5xx, 429, 401, 403...: the rules exist but are unknown.
        why = "no response (timeout or network error)" if resp is None else f"status {resp.status}"
        logger.warning("robots.txt of %s could not be read (%s, tried twice); crawling only the home page "
                       "and the pages it links to", base, why)
        _trace("step", f"robots.txt of {base} could not be read; crawling only the home page and its direct links", {
            "result": f"{why}, tried twice",
            "why limited": "an unreadable robots.txt is not a missing one: it may close paths to crawlers, "
                           "so only a 404 or 410 counts as 'every path allowed'",
            "not fetched": "WordPress REST API, sitemaps, guessed blog index URLs, pages not linked from the home page",
        }, level="warning")
        self.robots, self.robots_state = None, "unreadable"
        return []

    # -- sources -------------------------------------------------------------
    def wp_rest(self, base: str, kind: str, limit: int = MAX_POSTS) -> list[dict] | None:
        """Published posts/pages from the public WordPress REST API; None when the site has none."""
        out: list[dict] = []
        for page in range(1, 11):
            url = f"{base}/wp-json/wp/v2/{kind}?per_page=100&page={page}&_fields=title,link,date"
            resp = self.fetch(url) if self._allowed(url) else None
            if resp is None or resp.status >= 400 or "json" not in resp.content_type.lower():
                return (out or None) if page == 1 else out
            try:
                items = json.loads(resp.text)
            except ValueError:
                return out or None
            if not isinstance(items, list) or not items:
                break
            for it in items:
                title = it.get("title") or {}
                title = unescape(title.get("rendered", "") if isinstance(title, dict) else str(title))
                title = re.sub(r"<[^>]+>", "", title).strip()
                link = str(it.get("link") or "")
                if title and link.startswith("http"):
                    out.append({"title": title[:200], "url": link})
            if len(items) < 100 or len(out) >= limit:
                break
        return out[:limit]

    def sitemap_urls(self, base: str, declared: list[str]) -> list[tuple[str, str]]:
        """[(page url, sitemap it came from)] from the sitemap(s)."""
        queue = list(dict.fromkeys(declared + [f"{base}/sitemap_index.xml", f"{base}/wp-sitemap.xml", f"{base}/sitemap.xml"]))
        seen: set[str] = set()
        found: list[tuple[str, str]] = []
        while queue and len(seen) < MAX_SITEMAPS and len(found) < MAX_SITEMAP_URLS:
            sm = queue.pop(0)
            if sm in seen or not _same_site(sm, host_key(base)):
                continue
            seen.add(sm)
            resp = self.fetch(sm) if self._allowed(sm) else None
            if resp is None or resp.status >= 400:
                continue
            children, urls = _xml_locs(resp.text)
            # Post sitemaps first: they hold the titles we need most.
            queue = sorted(children, key=lambda u: 0 if "post" in u else 1) + queue
            found += [(u, sm) for u in urls]
            if urls and not children and sm.endswith("/sitemap.xml"):
                break
        return found[:MAX_SITEMAP_URLS]

    # -- main ----------------------------------------------------------------
    def crawl(self, url: str, *, deep: bool = True) -> SiteSnapshot:
        """deep=False skips the key-page fetches (only the post inventory is refreshed)."""
        base = normalize_site_url(url)
        host = host_key(base)
        if self.fetch is http_fetch:
            _check_public_host(urlsplit(base).hostname or "")
        snap = SiteSnapshot(url=base, host=host)
        declared = self._load_robots(base)
        snap.robots = self.robots_state
        if self.limited:
            snap.notes.append("robots.txt could not be read: only the home page and the pages it links to were crawled.")

        home = self._get(f"{base}/")
        if home is None:
            raise CrawlError(f"The home page of {base} could not be loaded")
        final = urlsplit(home.url)
        if host_key(home.url) != host:
            raise CrawlError(f"{base} redirects to another site ({final.hostname}); give that URL instead")
        base = urlunsplit((final.scheme, final.netloc, "", "", ""))
        snap.url = base
        home_page, hp = parse_page(home.url, home.text, kind="home")
        snap.site_name = " ".join(unescape(hp.site_name).split())[:100] or _clean_title(home_page.title, "")[:100]
        snap.language = hp.language
        snap.pages.append(home_page)
        _trace("read", f"Home page: {home.url}", {"site name": snap.site_name, "language": snap.language,
                                                  **_page_detail(home_page)})

        # -- existing posts ----------------------------------------------------
        posts: dict[str, str] = {}
        rest_posts = None if self.limited else self.wp_rest(base, "posts")
        if rest_posts is not None:
            snap.sources.append("wordpress_rest")
            for p in rest_posts:
                posts.setdefault(_clean_url(p["url"]), _clean_title(p["title"], snap.site_name))
        sitemap = [] if self.limited else self.sitemap_urls(base, declared)
        if sitemap:
            snap.sources.append("sitemap")
        page_urls: list[str] = []
        for loc, sm in sitemap:
            if not _same_site(loc, host):
                continue
            clean = _clean_url(loc)
            if _looks_like_post(loc, sm):
                posts.setdefault(clean, title_from_slug(loc))
            elif not _ASSET_EXT.search(loc):
                page_urls.append(clean)

        # Links from the home page (navigation first) are candidate key pages and posts.
        nav_links: list[tuple[str, str, bool]] = []
        for href, anchor, in_nav in hp.links:
            absu = urljoin(home.url, href)
            if not absu.startswith("http") or not _same_site(absu, host) or _ASSET_EXT.search(absu):
                continue
            clean = _clean_url(absu)
            if _looks_like_post(absu):
                posts.setdefault(clean, anchor or title_from_slug(absu))
            elif in_nav or anchor:
                nav_links.append((clean, anchor, in_nav))

        rest_pages = self.wp_rest(base, "pages", limit=100) if deep and not self.limited else None
        candidates: dict[str, int] = {}
        for clean, anchor, in_nav in nav_links:
            score = _key_score(clean, anchor)
            # Menu links describe the business; a link in the body only counts when it looks like a business page.
            if in_nav or score > 0:
                candidates[clean] = candidates.get(clean, 0) + (2 if in_nav else 0) + score
        for clean in page_urls + [_clean_url(p["url"]) for p in rest_pages or []]:
            candidates[clean] = candidates.get(clean, 0) + _key_score(clean, "")
        candidates.pop(_clean_url(home.url), None)
        candidates.pop(_clean_url(f"{base}/"), None)
        for post_url in posts:  # WordPress posts often sit at root slugs: never profile them as pages
            candidates.pop(post_url, None)

        # A blog index whose posts are not in a sitemap or the REST API.
        if not posts and sitemap:
            _trace("step", f"Blog index URLs not guessed on {host}",
                   {"reason": "its sitemap lists the site's pages and no posts, so there is no hidden blog to find"})
        elif not posts and not self.limited:
            for d in ("blog", "news", "articles", "insights"):
                idx = self._get(f"{base}/{d}/", probe=True)
                if idx is None or not _same_site(idx.url, host):
                    continue
                _, ip = parse_page(idx.url, idx.text, kind="blog_index")
                for href, anchor, in_nav in ip.links:
                    absu = urljoin(idx.url, href)
                    if not in_nav and _same_site(absu, host) and _looks_like_post(absu) and anchor:
                        posts.setdefault(_clean_url(absu), anchor)
                if posts:
                    snap.sources.append(f"blog_index:/{d}/")
                    break

        snap.posts = [{"title": t, "url": u} for u, t in posts.items() if t][:MAX_POSTS]
        if not snap.posts:
            if self.limited:
                looked = "home page links only (robots.txt could not be read)"
            elif sitemap:   # the blog index URLs were not guessed (see above)
                looked = "WordPress REST API, sitemaps, home page links"
            else:
                looked = "WordPress REST API, sitemaps, home page links, /blog/ /news/ /articles/ /insights/"
            snap.notes.append(f"No existing blog posts were found (looked in: {looked}).")
            _trace("read", f"Existing posts on {host}: none found", {"looked in": looked}, level="warning")
        else:
            _trace("read", f"Existing posts on {host}: {len(snap.posts)}", {
                "found via": snap.sources or ["home page links"],
                "titles (first 40)": [p["title"] for p in snap.posts[:40]]})

        # -- key pages -----------------------------------------------------------
        if deep:
            ranked = sorted(
                ((s, u) for u, s in candidates.items() if s > 0 and not any(w in _SKIP_WORDS for w in _path_words(u)[:1])),
                key=lambda x: (-x[0], len(x[1])),
            )
            left_out = [u for u in candidates if u not in {r[1] for r in ranked}]
            if left_out:
                _trace("skip", f"{len(left_out)} linked page(s) not treated as business pages", {
                    "reason": "login, cart, legal, contact, archive or similar pages, or no business words in the URL or link text",
                    "pages (first 30)": left_out[:30]})
            for n, (score, page_url) in enumerate(ranked):
                if self.fetched >= self.max_pages:
                    _trace("skip", f"{len(ranked) - n} more candidate page(s) not fetched",
                           {"reason": f"page budget reached (CRAWL_MAX_PAGES={self.max_pages})",
                            "pages": [u for _, u in ranked[n:n + 20]]})
                    break
                resp = self._get(page_url)
                if resp is None:
                    continue
                if not _same_site(resp.url, host) or "html" not in resp.content_type.lower():
                    _trace("skip", f"Not used: {page_url}", {"reason": "redirects to another site" if not _same_site(resp.url, host)
                                                             else f"not an HTML page ({resp.content_type})"})
                    continue
                summary, _ = parse_page(resp.url, resp.text)
                if summary.text or summary.title:
                    snap.pages.append(summary)
                    _trace("read", f"Key page: {resp.url}", {"why fetched": f"looks like a business page (score {score})",
                                                            **_page_detail(summary)})
                else:
                    _trace("skip", f"Not used: {page_url}", {"reason": "page has no title or text"})

        # -- internal-link targets: key pages first, then posts -------------------
        targets: dict[str, dict] = {}
        for page in snap.pages[1:]:
            title = _clean_title(page.h1 or page.title, snap.site_name)
            if title:
                targets.setdefault(_clean_url(page.url), {"title": title, "url": page.url, "kind": "page"})
        for clean, anchor, _ in nav_links:
            if clean not in targets and clean not in posts and anchor and _key_score(clean, anchor) > 0:
                targets[clean] = {"title": anchor[:120], "url": clean, "kind": "page"}
        for post in snap.posts:
            targets.setdefault(_clean_url(post["url"]), {**post, "kind": "post"})
        snap.link_targets = list(targets.values())
        logger.info(
            "Crawled %s: %d key page(s), %d existing post(s) via %s",
            base, len(snap.pages), len(snap.posts), ", ".join(snap.sources) or "home page only",
        )
        return snap


def _key_score(url: str, anchor: str) -> int:
    words = _path_words(url)
    if not words or len(words) > 3 or any(w in _SKIP_WORDS for w in words[:1]) or words[0] in _BLOG_DIRS:
        return 0
    score = sum(_KEY_PAGE_WORDS.get(w, 0) for w in words)
    a = anchor.lower()
    score += sum(v for k, v in _KEY_PAGE_WORDS.items() if k.replace("-", " ") in a) // 2
    return score + (1 if len(words) == 1 else 0)


def is_key_page(url: str, title: str) -> bool:
    """True when the URL path or title names a business page (about, services, pricing...).

    Unlike _key_score there is no bonus for short URLs, so leftovers such as
    "/mcp-testing/" or "/sample-page/" do not count.
    """
    words = _path_words(url)
    if any(w in _SKIP_WORDS for w in words[:1]) or (words and words[0] in _BLOG_DIRS):
        return False
    t = (title or "").lower()
    return any(w in _KEY_PAGE_WORDS for w in words) or any(
        re.search(rf"\b{re.escape(k.replace('-', ' '))}\b", t) for k in _KEY_PAGE_WORDS)


def crawl_site(url: str, *, deep: bool = True, fetch: Fetcher | None = None) -> SiteSnapshot:
    return Crawler(fetch=fetch).crawl(url, deep=deep)
