"""On-page SEO standard: the rules every generated post follows.

docs/seo-standard.md is the human-readable version of these rules; the
numbers here are the single source both the generator prompts and the
quality gate use, so the two never drift apart.
"""

from __future__ import annotations

import os
import re
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit

# -- URL -----------------------------------------------------------------------
URL_MAX_CHARS = 115          # full URL, scheme included
# Short, durable slugs (Rank Math flags long permalinks): at most 5 words / 45 characters,
# no year (a post's URL outlives the year) and no filler such as "guide" or "complete".
SLUG_MAX_WORDS = 5
SLUG_MAX_CHARS = 45
SLUG_FILLER_WORDS = frozenset(
    ["guide", "guides", "complete", "ultimate", "definitive", "step", "steps", "explained", "everything", "know"]
)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
# Stop words dropped from slugs ("the", "and", "or", "of", "a", "an", "to", "for", ...).
SLUG_STOP_WORDS = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "does", "for", "from", "how", "i", "in", "into", "is", "it", "its", "of", "on", "or", "our", "should", "so", "than", "that", "the", "their", "them", "then", "there", "these", "this", "those", "to", "too", "vs", "was", "we", "what", "when", "where", "which", "who", "why", "will", "with", "you", "your"]
)

# -- title & meta --------------------------------------------------------------
TITLE_MAX_CHARS = 65
TITLE_MAX_WORDS = 10
TITLE_KEYWORD_WITHIN_WORDS = 5
META_MAX_CHARS = 155
META_MIN_CHARS = 70
TITLE_MODIFIERS = (
    "best", "guide", "checklist", "review", "tips", "how to", "step-by-step", "complete",
    "ultimate", "proven", "essential", "practical", "beginner", "examples", "mistakes", "vs",
)

# -- headings & keywords -------------------------------------------------------
MIN_H2 = 2
KEYWORD_FIRST_WORDS = 100
KEYWORD_LAST_WORDS = 50
MIN_KEYWORD_VARIATIONS = 5
DENSITY_MIN = 0.005          # 0.5 %
DENSITY_MAX = 0.025          # 2.5 %

# -- links ---------------------------------------------------------------------
MIN_CONTEXTUAL_LINKS = 3
INTERNAL_LINKS = (2, 5)
EXTERNAL_LINKS = (1, 2)
MAX_LINKS_PER_BLOCK = 2
GENERIC_ANCHORS = frozenset(
    {"click here", "here", "read more", "this", "this link", "link", "learn more", "more", "this article", "website"}
)


def required_links(internal_available: int) -> int:
    """Minimum contextual links: 3 normally; when the site has fewer related posts
    than that, the posts it has plus at least one trusted external source."""
    return min(MIN_CONTEXTUAL_LINKS, internal_available + EXTERNAL_LINKS[0])


def current_year() -> int:
    return datetime.now(timezone.utc).year


def _ascii_words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", unescape(text or "")).encode("ascii", "ignore").decode()
    # "shouldn't" -> "shouldnt", not "shouldn-t"
    folded = re.sub(r"(?<=[A-Za-z])['’](?=[A-Za-z])", "", folded.replace("’", "'"))
    return re.findall(r"[a-z0-9]+", folded.lower())


# Words too generic to show two articles are about the same thing.
_GENERIC_TERMS = frozenset(
    ["about", "after", "all", "also", "any", "best", "better", "complete", "does", "don", "every", "get", "guide", "guides", "help", "how", "just", "know", "make", "matters", "more", "most", "need", "new", "not", "now", "really", "should", "shouldnt", "still", "tips", "today", "top", "use", "using", "ways", "what", "why", "work", "works", "year", "years", "actually", "right", "one", "two", "three", "five", "seven", "ten", "vs", "your", "you"]
)


def topic_terms(text: str) -> set[str]:
    """Meaningful, lightly stemmed words of a title or keyword, for relevance matching."""
    out = set()
    for w in _ascii_words(text):
        if w in SLUG_STOP_WORDS or w in _GENERIC_TERMS or w.isdigit() or len(w) < 2:
            continue
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return out


def make_slug(text: str, max_chars: int = SLUG_MAX_CHARS, max_words: int = SLUG_MAX_WORDS) -> str:
    """lowercase-hyphenated slug: no stop words, years, filler or repeated words, cut at a word boundary."""
    words: list[str] = []
    for w in _ascii_words(text):
        if w in SLUG_STOP_WORDS or w in SLUG_FILLER_WORDS or _YEAR_RE.match(w) or w in words:
            continue
        words.append(w)
    if not words:  # a title made only of stop words still needs a slug
        words = list(dict.fromkeys(_ascii_words(text)))
    out = ""
    for w in words[:max_words]:
        candidate = f"{out}-{w}" if out else w
        if len(candidate) > max_chars:
            break
        out = candidate
    return out or (words[0][:max_chars] if words else "")


def site_url() -> str:
    """WP_SITE_URL as configured (quotes stripped). The one place the setting is read."""
    return os.environ.get("WP_SITE_URL", "").strip().strip('"').strip("'")


def _base(site: str) -> str:
    base = (site or "").strip().rstrip("/")
    return f"https://{base}" if base and "://" not in base else base


def site_host(site: str | None = None) -> str:
    """'https://www.Example.com/blog' -> 'example.com' (from WP_SITE_URL by default)."""
    base = _base(site_url() if site is None else site)
    return host_of(base) if base else ""


_link_host: ContextVar[str] = ContextVar("seo_link_host", default="")


def link_host() -> str:
    """The site whose pages count as internal links for the article being written.

    The client's own website while a registry client's article is written (TK-1526:
    links go to the client's site, wherever the draft is stored); otherwise the
    WordPress site (WP_SITE_URL).
    """
    return _link_host.get() or site_host()


@contextmanager
def links_on(host: str):
    """Treat `host` as "this site" for internal links inside this block ('' = WP_SITE_URL)."""
    token = _link_host.set((host or "").lower().removeprefix("www."))
    try:
        yield
    finally:
        _link_host.reset(token)


def post_url_length(slug: str, site: str | None = None) -> int:
    """Length of site + "/" + slug + "/" (WordPress pretty permalinks end with a slash)."""
    return len(_base(site_url() if site is None else site)) + len(slug) + 2


def slug_budget(site_url: str) -> int:
    """Characters left for the slug so the full post URL stays under URL_MAX_CHARS."""
    return max(20, min(SLUG_MAX_CHARS, URL_MAX_CHARS - post_url_length("", site_url)))


def media_stem(slug: str, request_id: str = "", digest: str = "") -> str:
    """Image file name: the post's keywords only, hyphen-separated, no underscores
    (e.g. contested-divorce-india-grounds-court-process).

    No request id or hash in the name: the upload carries the request marker in its
    description instead (wp_publisher.upload_featured_image), which is how a retry finds it.
    """
    return make_slug(slug, max_chars=50, max_words=6) or "featured"


def keyword_in_first_words(keyword: str, text: str, n: int = TITLE_KEYWORD_WITHIN_WORDS) -> bool:
    """True when the keyword's first significant word starts within the first n words of text."""
    kw = [w for w in _ascii_words(keyword) if w not in SLUG_STOP_WORDS] or _ascii_words(keyword)
    words = _ascii_words(text)
    if not kw or not words:
        return False
    span = len(_ascii_words(keyword)) + 2  # stop words inside the phrase still take up room
    for i in range(min(n, len(words))):
        window = words[i : i + span]
        if all(any(t.startswith(k[:5]) or k.startswith(t[:5]) for t in window) for k in kw):
            return True
    return False


def has_modifier(title: str) -> bool:
    low = title.lower()
    return str(current_year()) in low or any(re.search(rf"\b{re.escape(m)}\b", low) for m in TITLE_MODIFIERS)


# -- links ---------------------------------------------------------------------
class _LinkParser(HTMLParser):
    """Collects <a href> links with their anchor text and the block they sit in."""

    _BLOCKS = frozenset({"p", "li", "h2", "h3", "h4"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._block = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._BLOCKS:
            self._block += 1
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._text = []

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append(
                {"href": self._href.strip(), "anchor": " ".join("".join(self._text).split()), "block": self._block}
            )
            self._href = None

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)


def extract_links(html: str) -> list[dict]:
    parser = _LinkParser()
    parser.feed(html or "")
    return parser.links


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def normalize_url(url: str) -> str:
    parts = urlsplit((url or "").strip())
    return f"{host_of(url)}{parts.path.rstrip('/')}".lower()


def split_links(html: str, site_host: str) -> tuple[list[dict], list[dict]]:
    """(internal, external) links; internal = same host as the WordPress site."""
    site = (site_host or "").lower().removeprefix("www.")
    internal: list[dict] = []
    external: list[dict] = []
    for link in extract_links(html):
        host = host_of(link["href"])
        if not host:
            continue
        (internal if site and host == site else external).append(link)
    return internal, external


_A_RE = re.compile(r"<a\b[^>]*\bhref\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)


def unwrap_links(html: str, keep) -> tuple[str, list[str]]:
    """Replace <a> tags whose href fails keep(href) with their anchor text.

    Returns (html, removed hrefs). The words stay; only the link goes.
    """
    removed: list[str] = []

    def repl(m: re.Match) -> str:
        href = unescape(m.group(2)).strip()
        if keep(href):
            return m.group(0)
        removed.append(href)
        return m.group(3)

    return _A_RE.sub(repl, html or ""), removed


# ---------------------------------------------------------------------------
# Keyword case (PLAN.md step 8): a sheet keyword is lower case ("mutual consent divorce india"), but the
# article writes its proper nouns as a person would ("in India", "Section 13B", "Supreme Court").
# ---------------------------------------------------------------------------
_STATES = ("andhra pradesh|arunachal pradesh|assam|bihar|chhattisgarh|goa|gujarat|haryana|himachal pradesh|"
           "jharkhand|karnataka|kerala|madhya pradesh|maharashtra|manipur|meghalaya|mizoram|nagaland|odisha|"
           "punjab|rajasthan|sikkim|tamil nadu|telangana|tripura|uttar pradesh|uttarakhand|west bengal|delhi|"
           "jammu|kashmir|ladakh|puducherry|chandigarh|mumbai|bengaluru|bangalore|chennai|kolkata|hyderabad|pune|"
           "gurugram|gurgaon|noida|faridabad|ahmedabad|lucknow|jaipur")
# Words that are always capitalised. Checked in article text by the quality gate too.
PROPER_WORDS = frozenset(
    ["india", "indian", "indians", "hindu", "hindus", "muslim", "muslims", "christian", "christians", "parsi",
     "parsis", "sikh", "sikhs", "jain", "jains", "buddhist", "buddhists", "islam", "islamic", "sharia"]
    + [w for state in _STATES.split("|") for w in state.split()])
# Acronyms written in capitals. Ones that are also ordinary words (posh, fir, pan) are fixed in the keyword
# only, never flagged in the text.
ACRONYMS = frozenset(["gst", "tds", "itr", "bns", "bnss", "ipc", "crpc", "cpc", "rbi", "sebi", "epf", "ppf", "nri",
                      "uae", "usa", "uk", "ucc"])
_KEYWORD_ONLY_ACRONYMS = frozenset(["posh", "fir"])
# Capitalised after a proper noun or acronym ("Hindu Marriage Act", "Supreme Court", "Section 13B").
_TITLE_AFTER = {"court": ("supreme", "high", "family"), "act": None, "code": None, "sanhita": None, "rules": None}
_SECTION_WORDS = frozenset({"section", "article", "rule", "order"})
_CAP_IN_TEXT = re.compile(r"(?<=[a-z,;] )([A-Z][a-z]+)\b")   # a capitalised word mid-sentence


def _cap(word: str) -> str:
    return word[:1].upper() + word[1:]


def display_keyword(keyword: str, text: str = "") -> str:
    """The keyword as the article should write it: proper nouns, acronyms and section numbers in their
    usual case ("mutual consent divorce india" -> "mutual consent divorce India", "section 13b" ->
    "Section 13B"). text: the article; a keyword word it only ever writes capitalised mid-sentence is
    treated as a name too ("faridabad" -> "Faridabad"). The rest of the keyword stays as given."""
    plain = re.sub(r"<[^>]+>", " ", text or "")
    capped = {m.group(1).lower() for m in _CAP_IN_TEXT.finditer(plain)}
    lower = set(re.findall(r"\b[a-z][a-z]+\b", plain))
    words = keyword.split()
    out: list[str] = []
    for i, word in enumerate(words):
        low = word.lower()
        prev = words[i - 1].lower() if i else ""
        nxt = words[i + 1].lower() if i + 1 < len(words) else ""
        if low in ACRONYMS or low in _KEYWORD_ONLY_ACRONYMS:
            out.append(word.upper())
        elif low in PROPER_WORDS or (low in capped and low not in lower):
            out.append(_cap(low))
        elif re.fullmatch(r"\d+[a-z]{1,2}", low) and prev in _SECTION_WORDS:
            out.append(word.upper())                                   # 13b -> 13B
        elif low in _SECTION_WORDS and re.fullmatch(r"\d+[a-z]{0,2}", nxt):
            out.append(_cap(low))                                      # section 13b -> Section 13B
        elif low in _TITLE_AFTER and prev and (
                (_TITLE_AFTER[low] and prev in _TITLE_AFTER[low])
                or (_TITLE_AFTER[low] is None and out and out[-1][:1].isupper())):
            if _TITLE_AFTER[low] and out:
                out[-1] = _cap(out[-1])                                # supreme court -> Supreme Court
            out.append(_cap(low))
        elif low == "marriage" and nxt == "act" and out and out[-1][:1].isupper():
            out.append(_cap(low))                                      # Hindu marriage act -> Hindu Marriage Act
        else:
            out.append(word)
    return " ".join(out)


def lowercase_proper_nouns(text: str, keyword: str = "") -> list[str]:
    """Proper nouns and acronyms written in lower case in the article text ("in india", "under the gst"),
    including the keyword's own ones. Each is listed once, as found."""
    wanted = set(PROPER_WORDS) | set(ACRONYMS)
    shown = display_keyword(keyword, text).split() if keyword else []
    wanted |= {w.lower() for w, raw in zip(shown, keyword.split(), strict=False) if w != raw and w[:1].isupper()}
    found: list[str] = []
    for m in re.finditer(r"\b[a-z]+\b", re.sub(r"<[^>]+>", " ", text or "")):
        if m.group(0) in wanted and m.group(0) not in found:
            found.append(m.group(0))
    return found
