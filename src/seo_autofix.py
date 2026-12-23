"""Mechanical fixes for SEO rules a rewrite sometimes misses.

Some SEO rules are about placement, not writing: the focus keyword must be
in one H2, near the front of the title, and in the first and last words of
the body. When the writer misses them even after revisions, these small edits
fix them, so an otherwise good article is not sent for manual review over a
heading or one missing phrase.

Each fix is minimal (one heading, the title prefix, or one paragraph). The
paragraph fix is a short model rewrite, kept only when the rule then passes
and the paragraph kept its links and figures.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from collections.abc import Callable

import seo
import style
from content_evaluator import (
    ArticleView,
    ContentRequest,
    _split_keywords,
    contains_keyphrase,
    significant_terms,
    words_of,
)
from content_generator import ContentPackage, post_slug
from reliability import env_flag, one_line

_H2_RE = re.compile(r"<h2([^>]*)>(.*?)</h2>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_SKIP_H2_RE = re.compile(r"frequently asked|faq|next step|action plan|key takeaway|conclusion|final thought", re.IGNORECASE)
MAX_HEADING_WORDS = 10
_P_RE = re.compile(r"<p(\s[^>]*)?>(.*?)</p>", re.DOTALL | re.IGNORECASE)
_HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)
_ALLOWED_TAG_RE = re.compile(r"</?(a|strong|em|b|i)(\s[^>]*)?>", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")

logger = logging.getLogger("seo-autofix")

# (paragraph inner HTML, keyword, where) -> rewritten inner HTML, or None
AskFn = Callable[[str, str, str], "str | None"]


def _plain(fragment: str) -> str:
    return " ".join(html_lib.unescape(_TAG_RE.sub("", fragment)).split())


def _cased(keyword: str, like: str) -> str:
    """The keyword in the heading's style: Title Case if the heading uses it, else sentence case."""
    words = [w for w in like.split() if w[:1].isalpha() and len(w) > 3]
    title_case = words and sum(w[0].isupper() for w in words) / len(words) > 0.6
    if title_case:
        return " ".join(w if w.isupper() else w[:1].upper() + w[1:] for w in keyword.split())
    return keyword[:1].upper() + keyword[1:]


def _with_keyword(keyword: str, heading: str) -> str:
    rest = heading.split(":", 1)[1].strip() if ":" in heading else heading
    return f"{_cased(keyword, heading)}: {rest}"


def keyword_heading(html: str, keyword: str) -> tuple[str, str] | None:
    """Put the keyword into one H2 when none has it. Returns (new html, description) or None."""
    terms = significant_terms(keyword)
    heads = list(_H2_RE.finditer(html))
    if not heads or any(contains_keyphrase(keyword, terms, _plain(m.group(2)), 0.5) for m in heads):
        return None
    candidates = [m for m in heads if not _SKIP_H2_RE.search(_plain(m.group(2)))] or heads
    shown = seo.display_keyword(keyword, html)   # "mutual consent divorce India", not "...india"
    options = [(m, _with_keyword(shown, _plain(m.group(2)))) for m in candidates]
    short = [o for o in options if len(o[1].split()) <= MAX_HEADING_WORDS]
    match, new = (short or sorted(options, key=lambda o: len(o[1].split())))[0]
    old = _plain(match.group(2))
    out = html[: match.start()] + f"<h2{match.group(1)}>{html_lib.escape(new, quote=False)}</h2>" + html[match.end():]
    return out, f"H2 '{old}' -> '{new}'"


def keyword_title(title: str, keyword: str) -> str | None:
    """A title with the keyword at the front, within the length limits; None if it already is or cannot fit."""
    if seo.keyword_in_first_words(keyword, title):
        return None
    new = _with_keyword(seo.display_keyword(keyword, title), title)
    if len(new) <= seo.TITLE_MAX_CHARS and len(new.split()) <= seo.TITLE_MAX_WORDS:
        return new
    return None


def prominence(html: str, keyword: str) -> tuple[bool, bool]:
    """(keyword in the first words, keyword in the last words), as the SEO rule counts them."""
    terms = significant_terms(keyword)
    body = words_of(" ".join(b.text for b in ArticleView.from_html(html).body_blocks()))
    return (contains_keyphrase(keyword, terms, " ".join(body[: seo.KEYWORD_FIRST_WORDS])),
            contains_keyphrase(keyword, terms, " ".join(body[-seo.KEYWORD_LAST_WORDS:])))


_PROMINENCE_SYSTEM = (
    "You edit one paragraph of a blog article so it includes the focus keyword phrase word for word, "
    "once, where it reads naturally, with its capital letters exactly as given (\"in India\", never \"in india\"). Change as little as possible. Keep every link (<a href> exactly as "
    "given), every figure and every fact; add no new figures, facts or claims. No em dashes. Return JSON: "
    '{"paragraph": "<the paragraph\'s inner HTML>"}'
)


def _ask_model(inner: str, keyword: str, where: str) -> str | None:
    from content_generator import _ask_ollama, ollama_settings

    cfg = ollama_settings()
    schema = {"title": "KeywordParagraph", "type": "object",
              "properties": {"paragraph": {"type": "string"}}, "required": ["paragraph"]}
    raw = _ask_ollama(
        model=cfg["model"], system=_PROMINENCE_SYSTEM,
        user=f"Focus keyword: {keyword}\nThis is the article's {where} paragraph.\n\nParagraph:\n{inner}",
        schema=schema, opts={"num_ctx": cfg["num_ctx"], "num_predict": 600, "temperature": 0.3},
    )
    text = raw or ""
    start, end = text.find("{"), text.rfind("}")
    try:
        return str(json.loads(text[start:end + 1]).get("paragraph") or "").strip() or None
    except ValueError:
        return None


def _paragraph_ok(old: str, new: str, keyword: str) -> bool:
    plain_old, plain_new = _plain(old), _plain(new)
    if keyword.lower() not in plain_new.lower():
        return False
    n_old, n_new = len(plain_old.split()), len(plain_new.split())
    if not (0.7 * n_old - 2 <= n_new <= 1.5 * n_old + 10):
        return False
    if set(_NUM_RE.findall(plain_new)) - set(_NUM_RE.findall(plain_old)):
        return False                       # no new figures
    if sorted(_HREF_RE.findall(new)) != sorted(_HREF_RE.findall(old)):
        return False                       # same links, none dropped or invented
    if "\u2014" in new and "\u2014" not in old:
        return False
    tags = re.findall(r"<[^>]+>", new)
    return all(_ALLOWED_TAG_RE.fullmatch(tag) for tag in tags)


def keyword_prominence(html: str, keyword: str, ask: AskFn | None = None) -> tuple[str, list[str]]:
    """Put the keyword into the opening or closing paragraph when the rule misses it there.
    Returns (html, what changed); the html is unchanged when no rewrite passes the checks."""
    first_ok, last_ok = prominence(html, keyword)
    if first_ok and last_ok:
        return html, []
    if ask is None:
        if not env_flag("SEO_KEYWORD_REWRITE", True):
            return html, []
        ask = _ask_model
    if not any(_plain(m.group(2)) for m in _P_RE.finditer(html)):
        return html, []
    changes: list[str] = []
    for where, needed, pick in (("opening", not first_ok, 0), ("closing", not last_ok, -1)):
        if not needed:
            continue
        match = [m for m in _P_RE.finditer(html) if _plain(m.group(2))][pick]
        old = match.group(2)
        try:
            # The proper nouns in their usual case: the paragraph says "in India", not "in india".
            new = ask(old, seo.display_keyword(keyword, html), where)
        except Exception as exc:  # noqa: BLE001 - a failed rewrite leaves the article as it was
            logger.warning("Keyword rewrite of the %s paragraph failed: %s", where, one_line(exc, 160))
            continue
        if not new or not _paragraph_ok(old, new, keyword):
            logger.info("Keyword rewrite of the %s paragraph not kept (it changed links, figures or length, "
                        "or left the keyword out)", where)
            continue
        candidate = html[: match.start(2)] + new + html[match.end(2):]
        if prominence(candidate, keyword)[0 if where == "opening" else 1]:
            html = candidate
            changes.append(f"focus keyword worked into the {where} paragraph")
        else:
            logger.info("Keyword rewrite of the %s paragraph still misses the rule; not kept", where)
    return html, changes


_TEXT_RE = re.compile(r">([^<>]+)<")
_AS_WRITTEN_RE = re.compile(r"(<(pre|code|table|svg|script|style)\b.*?</\2>)", re.IGNORECASE | re.DOTALL)


def without_stutters(html: str) -> str:
    """Phrases that stand twice in a row within one piece of text kept once. A repeat with a link or bold in one
    copy is left for the quality gate, which cannot be sure which copy to keep. Code and tables may repeat."""
    def fix(m: re.Match) -> str:
        return f">{style.collapse_stutters(m.group(1))}<" if style.stutters(m.group(1)) else m.group(0)
    kept: list[str] = []

    def hide(m: re.Match) -> str:
        kept.append(m.group(1))
        return f"<kept-{len(kept) - 1}>"
    out = _TEXT_RE.sub(fix, _AS_WRITTEN_RE.sub(hide, html))
    return re.sub(r"<kept-(\d+)>", lambda m: kept[int(m.group(1))], out)


def autofix(pkg: ContentPackage, request: ContentRequest,
            ask: AskFn | None = None) -> tuple[ContentPackage, list[str]]:
    """Apply the fixes that are needed. Returns the (possibly unchanged) package and what was changed."""
    keyword = _split_keywords(request, pkg)[0].strip()
    changes: list[str] = []
    once = without_stutters(pkg.blog_html)
    if once != pkg.blog_html:
        pkg = pkg.model_copy(update={"blog_html": once})
        changes.append("a phrase written twice in a row kept once")
    if not keyword:
        return pkg, changes
    update: dict = {}
    fixed = keyword_heading(pkg.blog_html, keyword)
    if fixed:
        update["blog_html"], note = fixed
        changes.append(note)
    html, placed = keyword_prominence(update.get("blog_html", pkg.blog_html), keyword, ask)
    if placed:
        update["blog_html"] = html
        changes.extend(placed)
    title = keyword_title(pkg.blog_title, keyword)
    if title:
        update.update(blog_title=title, slug=post_slug(title))
        changes.append(f"title '{pkg.blog_title}' -> '{title}'")
    return (pkg.model_copy(update=update) if update else pkg), changes
