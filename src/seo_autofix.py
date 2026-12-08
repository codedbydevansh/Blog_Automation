"""Mechanical fixes for SEO rules a rewrite sometimes misses.

Some SEO rules are about placement, not writing: the focus keyword must be
in one H2 and near the front of the title. When the writer misses them even
after revisions, these small, predictable edits fix them, so an otherwise
good article is not sent for manual review over a heading.

Each fix is minimal (one heading or the title prefix) and is only kept if
the quality gate scores the result at least as well.
"""

from __future__ import annotations

import html as html_lib
import re

import seo
from content_evaluator import ContentRequest, _split_keywords, contains_keyphrase, significant_terms
from content_generator import ContentPackage, post_slug

_H2_RE = re.compile(r"<h2([^>]*)>(.*?)</h2>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_SKIP_H2_RE = re.compile(r"frequently asked|faq|next step|action plan|key takeaway|conclusion|final thought", re.IGNORECASE)
MAX_HEADING_WORDS = 10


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
    options = [(m, _with_keyword(keyword, _plain(m.group(2)))) for m in candidates]
    short = [o for o in options if len(o[1].split()) <= MAX_HEADING_WORDS]
    match, new = (short or sorted(options, key=lambda o: len(o[1].split())))[0]
    old = _plain(match.group(2))
    out = html[: match.start()] + f"<h2{match.group(1)}>{html_lib.escape(new, quote=False)}</h2>" + html[match.end():]
    return out, f"H2 '{old}' -> '{new}'"


def keyword_title(title: str, keyword: str) -> str | None:
    """A title with the keyword at the front, within the length limits; None if it already is or cannot fit."""
    if seo.keyword_in_first_words(keyword, title):
        return None
    new = _with_keyword(keyword, title)
    if len(new) <= seo.TITLE_MAX_CHARS and len(new.split()) <= seo.TITLE_MAX_WORDS:
        return new
    return None


def autofix(pkg: ContentPackage, request: ContentRequest) -> tuple[ContentPackage, list[str]]:
    """Apply the fixes that are needed. Returns the (possibly unchanged) package and what was changed."""
    keyword = _split_keywords(request, pkg)[0].strip()
    if not keyword:
        return pkg, []
    update: dict = {}
    changes: list[str] = []
    fixed = keyword_heading(pkg.blog_html, keyword)
    if fixed:
        update["blog_html"], note = fixed
        changes.append(note)
    title = keyword_title(pkg.blog_title, keyword)
    if title:
        update.update(blog_title=title, slug=post_slug(title))
        changes.append(f"title '{pkg.blog_title}' -> '{title}'")
    return (pkg.model_copy(update=update) if update else pkg), changes
