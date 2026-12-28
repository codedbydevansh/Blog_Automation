"""Take out of an article what its sources do not back, before anybody sees it.

The fact check (src/fact_check.py) labels every claim. Until 29 December 2026 a flagged claim was only reported: ten of the
last twelve articles reached the reviewer with flagged sentences in the text, one of them contradicted by its own source,
and no graphic had ever been checked. clean() is the last step of the quality gate (src/content_reviser.py): revisions try
to correct a flagged claim first, and whatever is still flagged is removed here - the sentence, list item, table row or
graphic that makes it, plus what cannot stand without it (a sentence that starts "It also ...", a question left without an
answer, an empty list).

Removing text adds no claim, so the claims that stay keep the label the fact check gave them. Plain code, no LLM.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import fact_check
import style
import visuals as vis

logger = logging.getLogger("claim-cleanup")

MIN_KEEP_SHARE = 0.5     # below this the article is not trimmed but written again: too little of it has a source
MAX_WRONG_SHARE = 0.4    # so is one where this much of what was checked is wrong or outdated (at least MIN_WRONG claims)
MIN_WRONG = 6
MIN_CLAIM_CHARS = 15
MIN_WORD_SHARE = 0.75    # the checker shortens or joins a sentence: this much of the claim's wording must be in it

_SENTENCE_END = re.compile(
    style.NO_BREAK + r"(?<=[.!?])((?:[\"'\u201d\u2019)\]]|</(?:a|strong|em|b|i)>)*)\s+"
    r"(?=(?:<(?:a|strong|em|b|i)\b[^>]*>)*[A-Z0-9\"'\u201c\u20b9])")
_UNIT = re.compile(r"(<(p|li|tr|figcaption)\b[^>]*>)(.*?)(</\2>)", re.DOTALL | re.IGNORECASE)
_LEANS_BACK = re.compile(
    r"^(?:it|that|this|these|those|they|he|she|its|their|his|her|the same|such|but|so|and|also|however|otherwise|instead|"
    r"then|still|even then|in that case|if not)\b", re.IGNORECASE)
_PLACEHOLDER = r"(?:<p>\s*)?\[\[\s*visual\s*:\s*{id}\s*\]\](?:\s*</p>)?"


@dataclass
class Cleaned:
    package: object
    report: fact_check.FactCheckReport
    sentences: list[str] = field(default_factory=list)
    graphics: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)       # flagged claims that could not be taken out (title, headings)
    too_much: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.sentences or self.graphics)


def _plain(html: str) -> str:
    return fact_check.squash(re.sub(r"\s+([.,;:!?)])", r"\1", vis.html_lib.unescape(re.sub(r"<[^>]+>", " ", html or ""))))


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{4,}|\d+", text))


def _makes(sentence: str, claim: str) -> bool:
    """The (squashed) sentence makes the (squashed) claim: one holds the other, or it has nearly all the claim's words."""
    sentence, claim = sentence.strip(" ."), claim.strip(" .")
    if not sentence or not claim:
        return False
    if claim in sentence or (len(_words(sentence)) >= 5 and sentence in claim):
        return True                      # a few words of the claim ("occupancy certificate") are not the claim
    want = _words(claim)
    return len(want) >= 5 and len(want & _words(sentence)) / len(want) >= MIN_WORD_SHARE


def _parts(claim: str) -> list[str]:
    """The claim and, when it runs over several sentences, each of them: "The father kept custody. The mother got ..."."""
    each = [p.strip(" .") for p in re.split(r"(?<=[.!?])\s+", claim)]
    return [claim, *(p for p in each if len(each) > 1 and len(_words(p)) >= 4)]


def _nearest(html: str, claim: str) -> str:
    """The one sentence a claim in the checker's own words is about: it shares most of its words. '' when none does."""
    want = _words(claim)
    best, share = "", 0.45
    for m in _UNIT.finditer(html):
        for part in _split(m[3]):
            text = _plain(part)
            if m[2].lower() == "tr" or len(text) < 20 or fact_check.not_a_claim(text) or vis.PLACEHOLDER_RE.search(part):
                continue
            got = len(want & _words(text)) / max(1, len(want))
            if got > share:
                best, share = text, got
    return best


def _balanced(fragment: str) -> bool:
    return all(len(re.findall(rf"<{t}\b", fragment, re.IGNORECASE)) == len(re.findall(rf"</{t}>", fragment, re.IGNORECASE))
               for t in ("a", "strong", "em", "b", "i", "ul", "ol"))


def _split(inner: str) -> list[str]:
    parts = _SENTENCE_END.sub(lambda s: s.group(1) + "\x00", inner).split("\x00")
    out: list[str] = []
    for p in parts:                      # a link or bold run over two sentences: the pieces belong together
        if out and not _balanced(out[-1]):
            out[-1] += " " + p
        else:
            out.append(p)
    return out


def _trim_text(html: str, claims: list[str]) -> tuple[str, list[str], set[str]]:
    """html without the sentences, list items and table rows that make a flagged claim; what went; the claims found."""
    cut: list[str] = []
    found: set[str] = set()

    def hits(text: str) -> list[str]:
        return [c for c in claims if any(_makes(text, p) for p in _parts(c))]

    def unit(m: re.Match) -> str:
        opening, tag, inner, closing = m.groups()
        tag = tag.lower()
        whole = _plain(inner)
        if vis.PLACEHOLDER_RE.search(inner) or fact_check.not_a_claim(whole):
            return m.group(0)
        if tag == "tr":
            hit = hits(whole) if "<th" not in inner.lower() else []
            hit += [c for c in claims if c not in hit and any(len(cell := _plain(x)) >= 20 and _makes(cell, c)
                                                              for x in re.findall(r"<td\b[^>]*>(.*?)</td>", inner, re.DOTALL | re.IGNORECASE))]
            if not hit:
                return m.group(0)
            found.update(hit)
            cut.append(vis.html_lib.unescape(" | ".join(_text(x) for x in re.findall(r"<td\b[^>]*>(.*?)</td>", inner, re.DOTALL | re.IGNORECASE))))
            return ""
        parts, keep, gone_before = _split(inner), [], False
        for part in parts:
            text = _plain(part)
            hit = [] if fact_check.not_a_claim(text) else hits(text)
            if hit or (gone_before and _LEANS_BACK.match(text)):
                found.update(hit)
                cut.append(_text(part))
                gone_before = True
            else:
                keep.append(part)
                gone_before = False
        if len(keep) == len(parts):
            return m.group(0)
        left = " ".join(keep).strip()
        # A list item left with its bold label only says nothing.
        if not _plain(left) or (tag == "li" and re.fullmatch(r"\s*<(strong|b)\b[^>]*>.*?</\1>\s*:?\s*", left, re.DOTALL | re.IGNORECASE)):
            if left:
                cut.append(_text(left))
            return ""
        return f"{opening}{left}{closing}"

    return _UNIT.sub(unit, html), cut, found


def _text(html: str) -> str:
    return " ".join(vis.html_lib.unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _tidy(html: str) -> str:
    """Take out what lost its content: empty lists and tables, the line that introduced them, questions without an answer."""
    before = None
    while before != html:
        before = html
        html = re.sub(r"(?:<p\b[^>]*>(?:(?!</p>).)*:\s*(?:</\w+>\s*)*</p>\s*)?<(ul|ol)\b[^>]*>\s*</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r"<table\b[^>]*>(?:(?!</table>).)*</table>", lambda m: m.group(0) if re.search(r"<td\b", m.group(0), re.IGNORECASE) else "",
                      html, flags=re.DOTALL | re.IGNORECASE)
        # <h3> with nothing below it before the next heading (or the end); an <h2> only before another <h2>.
        html = re.sub(r"<h3\b[^>]*>(?:(?!</h3>).)*</h3>\s*(?=<h[23]\b|$)", "", html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r"<h2\b[^>]*>(?:(?!</h2>).)*</h2>\s*(?=<h2\b|$)", "", html, flags=re.DOTALL | re.IGNORECASE)
    return re.sub(r"\n{3,}", "\n\n", html).strip()


def _tidy_new(before: str, after: str) -> str:
    return _tidy(after) if after != before else before


def _in_fields(claim: str, pkg) -> bool:
    """The claim is the title's, the meta description's or the image text's, not a sentence of the article."""
    return any(_makes(fact_check.squash(x), claim) for x in (pkg.blog_title, pkg.meta_description, getattr(pkg, "image_alt", "") or "") if x)


def _meta(meta: str, claims: list[str], html: str, keyword: str) -> str:
    """The meta description without its flagged sentences; when too little is left, sentences of the checked article."""
    from content_generator import cut_meta
    from seo import META_MIN_CHARS

    keep = [s for s in _split(meta) if not any(_makes(_plain(s), c) for c in claims)]
    left = " ".join(keep).strip()
    if left == meta.strip() or len(left) >= META_MIN_CHARS:
        return left
    sentences = [_text(s) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", html, re.DOTALL | re.IGNORECASE) for s in _split(p)]
    usable = [s for s in sentences if len(s) >= 40 and not fact_check.not_a_claim(fact_check.squash(s)) and "[[" not in s]
    with_keyword = [s for s in usable if keyword and keyword.lower() in s.lower()]
    out = left
    for s in with_keyword + [s for s in usable if s not in with_keyword]:
        out = f"{out} {s}".strip()
        if len(out) >= META_MIN_CHARS:
            break
    return cut_meta(out) or meta


def clean(pkg, report: fact_check.FactCheckReport) -> Cleaned:
    """pkg without its flagged claims, and the fact check of what is left. An article in which more than half of the text
    goes is returned as it was (too_much): it needs new research, not a trim."""
    from content_generator import count_words, settle_visuals

    same = Cleaned(pkg, report)
    flagged = [c for c in report.flagged()] if report is not None and report.checked else []
    keys = {k: c for c in flagged if len(k := fact_check.squash(c.claim).strip(" .")) >= MIN_CLAIM_CHARS}
    if not keys:
        return same
    html = pkg.blog_html
    claims = list(keys)
    wrong = report.wrong()
    if wrong >= MIN_WRONG and wrong / len(report.claims) >= MAX_WRONG_SHARE:
        same.too_much = True
        same.left = [c.claim for c in flagged]
        return same

    graphics: list[str] = []
    in_graphic: set[str] = set()
    for spec in vis.usable_specs(getattr(pkg, "visuals", None)):
        lines = [fact_check.squash(x) for x in vis.spoken_lines(spec)]
        hit = [k for k, c in keys.items() if c.where.lower().strip(" []").startswith(f"graphic {spec.id}")
               or any(len(line) >= MIN_CLAIM_CHARS and _makes(line, k) for line in lines)]
        if hit:
            graphics.append(spec.id)
            in_graphic.update(hit)
            html = re.sub(_PLACEHOLDER.format(id=re.escape(spec.id)), "", html, flags=re.IGNORECASE)

    trimmed, cut, found = _trim_text(html, claims)
    for k in [k for k in claims if k not in found and k not in in_graphic and not _in_fields(k, pkg)]:
        near = _nearest(trimmed, k)
        if near:
            trimmed, more, _ = _trim_text(trimmed, [near])
            cut += more
            found.add(k)
    trimmed = _tidy_new(pkg.blog_html, trimmed)
    if count_words(trimmed) < MIN_KEEP_SHARE * count_words(pkg.blog_html):
        same.too_much = True
        same.left = [c.claim for c in flagged]
        return same

    update: dict = {}
    if trimmed != pkg.blog_html:
        trimmed, specs = settle_visuals(trimmed, getattr(pkg, "visuals", None) or [])
        kept = {s["id"] for s in specs}
        graphics += [s.id for s in vis.usable_specs(getattr(pkg, "visuals", None)) if s.id not in kept and s.id not in graphics]
        update.update(blog_html=trimmed, visuals=specs)
    keyword = getattr(pkg, "focus_keyword", "") or ""
    meta = _meta(pkg.meta_description, claims, trimmed, keyword)
    if meta != pkg.meta_description:
        cut.append(f"(meta description) {pkg.meta_description}")
        update["meta_description"] = meta
    alt = getattr(pkg, "image_alt", "") or ""
    if alt and any(_makes(fact_check.squash(alt), k) for k in claims):
        update["image_alt"] = pkg.blog_title[:125]
        cut.append(f"(image text) {alt}")
    if not update:
        same.left = [c.claim for c in flagged]
        return same

    out = pkg.model_copy(update=update)
    where_now = fact_check.squash(" ".join([out.blog_title, out.meta_description, getattr(out, "image_alt", "") or "", _plain(out.blog_html),
                                            *(x for s in vis.usable_specs(out.visuals) for x in vis.spoken_lines(s))]))
    stays, left = [], []
    for c in report.claims:
        k = fact_check.squash(c.claim).strip(" .")
        if c.verdict == "supported":
            if fact_check.in_article(k, where_now):
                stays.append(c)
        elif k in where_now or (k not in found and k not in in_graphic and fact_check.in_article(k, where_now)):
            stays.append(c)
            left.append(c.claim)
    new_report = report.model_copy(update={"claims": stays, "sources": fact_check.recite(report.sources, out.blog_html),
                                           "removed": [*report.removed, *cut, *(f"(graphic) {g}" for g in graphics)][:40]})
    return Cleaned(out, new_report, cut, graphics, left)
