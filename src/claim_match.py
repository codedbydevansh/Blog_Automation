"""Does the quoted evidence say what the claim says? Plain code, no model.

The fact checker quotes a source for every claim it supports, and the quote is checked against the
page. That proves the page contains the words, not that they back the claim: "file within 60 days"
was accepted on a quote that says 30 days (audit A1). mismatch() compares the parts a reader acts on:

* amounts with a unit (30 days, 6 months, 12%, Rs 50 lakh), number words included;
* section, rule and article numbers, and years, which must appear in the sources;
* the court, which the quoted source must mention, and case names, which some source must;
* "not", and may against must, when claim and quote are otherwise nearly the same sentence.

It is deliberately narrow. A figure the quote leaves out counts when the page states it close by:
checkers quote half a sentence. Only the site's own words are compared, never outside knowledge.
"""

from __future__ import annotations

import difflib
import re
from typing import NamedTuple

from style import NO_BREAK

_WORDS = {w: n for n, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"])} | {w: n for n, w in zip(
        range(20, 100, 10), ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], strict=True)}
_WORD_NUM = rf"(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[- ](?:one|two|three|four|five|six|seven|eight|nine)|{'|'.join(_WORDS)})"
_NUM = rf"(?:\d[\d,]*(?:\.\d+)?|\b{_WORD_NUM}\b)"
_SCALE = {"hundred": 1e2, "thousand": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7,
          "million": 1e6, "billion": 1e9, "k": 1e3, "m": 1e6}
_UNIT = {"day": "day", "week": "week", "month": "month", "year": "year", "hour": "hour", "hr": "hour", "minute": "minute", "min": "minute",
         "%": "percent", "percent": "percent", "per cent": "percent"}
_CURRENCY = r"(?:₹|\$|€|£|\brs\.?|\binr|\busd|\brupees?)"
_QTY_RE = re.compile(
    rf"(?P<cur>{_CURRENCY})?\s*(?P<num>{_NUM})(?:\s*(?:-|–|to|or|and)\s*(?P<cur2>{_CURRENCY})?\s*(?P<num2>{_NUM}))?"
    rf"[-\s]*(?P<scale>hundred|thousand|lakhs?|lacs?|crores?|million|billion|[km]\b)?[-\s]*"
    rf"(?P<unit>(?:calendar |working |business )?(?:days?|weeks?|months?|years?|hours?|hrs?|minutes?|mins?)\b|%|per\s?cent\b|rupees\b|/-)?",
    re.IGNORECASE)
_REF_RE = re.compile(r"\b(?:sections?|sec\.|rules?|articles?|clauses?|regulations?)\s+(\d+[a-z]{0,2})\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<![\d.,/-])(1[89]\d\d|20\d\d)(?![\d/]|[.,]\d)")


class Quantity(NamedTuple):
    value: float
    unit: str        # day, week, month, year, hour, minute, percent or money


def _value(raw: str) -> float | None:
    raw = raw.lower().strip()
    if raw[:1].isdigit():
        try:
            return float(raw.replace(",", "").rstrip("."))
        except ValueError:
            return None
    parts = re.split(r"[- ]", raw)
    return float(sum(_WORDS[p] for p in parts)) if all(p in _WORDS for p in parts) else None


_SENTENCE_RE = re.compile(NO_BREAK + r"(?<=[.!?])\s+(?=[\"'(“‘A-Z0-9])")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.split(text or "") if s.strip()]


def quantities(text: str) -> set[Quantity]:
    """Every number in the text that carries a unit: "six to eighteen months" is 6 months and 18 months."""
    out: set[Quantity] = set()
    for m in _QTY_RE.finditer((text or "").replace("\u00a0", " ")):
        unit_raw = re.sub(r"\s+", " ", (m["unit"] or "").lower())
        unit_raw = re.sub(r"^(?:calendar|working|business) ", "", unit_raw)
        money = bool(m["cur"] or m["cur2"]) or unit_raw in ("rupees", "/-")
        unit = "money" if money else _UNIT.get(unit_raw) or _UNIT.get(unit_raw.rstrip("s")) or ""
        if not unit:
            continue
        scale = _SCALE.get((m["scale"] or "").lower(), 1.0) if money else 1.0
        for raw in (m["num"], m["num2"]):
            value = _value(raw) if raw else None
            if value is not None:
                out.add(Quantity(value * scale, unit))
    return out


def references(text: str) -> set[str]:
    return {m.lower() for m in _REF_RE.findall(text or "")}


def years(text: str) -> set[str]:
    return set(_YEAR_RE.findall(text or ""))


def _tokens(text: str) -> list[str]:
    text = (text or "").lower().replace("’", "'")
    text = re.sub(r"\bnos?\.\s*(?=[\da-z])", "number ", text)          # "Notification No. 36", "page no. 6"
    text = re.sub(r"\bcan(?:not|'t)\b", "can not", text)
    text = re.sub(r"\bwon't\b", "will not", text)
    return re.findall(r"[a-z0-9]+", re.sub(r"n't\b", " not", text))


_NEG = frozenset(["not", "no", "never", "without", "neither", "nor"])
_MUST = frozenset(["must", "shall", "mandatory", "compulsory", "required"])
_MAY = frozenset(["may", "can", "could", "directory", "optional", "discretionary"])


def _turned(claim: str, evidence: str) -> str:
    """Claim and quote are the same sentence but for a "not", or for may against must. Only a change with
    the same words on both sides counts: a clause added at the end says something else."""
    a, b = _tokens(claim), _tokens(evidence)
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if matcher.ratio() < SAME_SENTENCE:
        return ""
    ops = matcher.get_opcodes()
    for n, (op, a1, a2, b1, b2) in enumerate(ops):
        if op == "equal" or n == 0 or n == len(ops) - 1:
            continue
        x, y = a[a1:a2], b[b1:b2]
        if min(len(x), len(y)) > 1 or max(len(x), len(y)) > 3:
            continue
        if bool(_NEG & set(x)) != bool(_NEG & set(y)):
            return "one of them says \"not\" and the other does not"
        if _MUST & set(x) and _MAY & set(y):
            return "the claim says it is required, the source says it is optional"
        if _MAY & set(x) and _MUST & set(y):
            return "the claim says it is optional, the source says it is required"
    return ""


_ANY_COURT = frozenset(["the", "this", "that", "a", "any", "each", "every", "one", "several", "many", "some", "other", "recent", "most", "different", "various", "state"])
_COURT_RE = re.compile(r"\b(supreme court|(?:[A-Z][a-z]+(?: (?:and|&) [A-Z][a-z]+)? )high court|high court of [A-Z][a-z]+)\b", re.IGNORECASE)
_CASE_RE = re.compile(r"\b([A-Z][\w.'-]*(?: (?:[A-Z][\w.'-]*|of|and|&|the)){0,5}) (?:v\.?|vs\.?|versus) ([A-Z][\w.'-]*)")


def _names(claim: str, page: str, everywhere: str) -> str:
    """A court the quoted source never mentions, or a case no source names."""
    page_l, all_l = page.lower(), everywhere.lower()
    for m in _COURT_RE.finditer(claim):
        words = [w for w in re.findall(r"[a-z]+", m.group(1).lower()) if w not in ("high", "court", "of", "and", "the", "supreme")]
        court = "supreme court" if "supreme" in m.group(1).lower() else "high court"
        if court not in page_l or (court == "high court" and words and words[-1] not in page_l
                                   and words[-1] not in _ANY_COURT):
            return f"the quoted source does not mention the {m.group(1)}"
    for m in _CASE_RE.finditer(claim):
        first = m.group(1).split()[-1].lower().strip(".")
        if first not in all_l or m.group(2).lower().strip(".") not in all_l:
            return f"no source names the case {m.group(0)}"
    return ""


SAME_SENTENCE = 0.6       # word-order similarity that makes claim and quote "the same sentence"
NEAR = 400                # characters around the quote that count as its context


def _nearby(evidence: str, page: str) -> str:
    """The page around the quote ('' when it is not there word for word: an OCR page)."""
    at = page.find(evidence)
    return page[max(0, at - NEAR): at + len(evidence) + NEAR] if at >= 0 else ""


def _say(q: Quantity) -> str:
    n = f"{q.value:,.0f}" if q.value.is_integer() else f"{q.value:g}"
    return f"Rs/$ {n}" if q.unit == "money" else f"{n}%" if q.unit == "percent" else f"{n} {q.unit}{'' if q.value == 1 else 's'}"


def names(text: str) -> set[str]:
    """The courts and cases a text names, in one spelling: "court:delhi high court", "case:singh v harveen"."""
    out = set()
    for m in _COURT_RE.finditer(text or ""):
        words = m.group(1).lower().split()
        out.add("court:" + " ".join(w for w in words if w not in _ANY_COURT))
    for m in _CASE_RE.finditer(text or ""):
        out.add(f"case:{m.group(1).split()[-1].lower()} v {m.group(2).lower().strip('.')}")
    return out


_PARTIES = frozenset(["husband", "wife", "petitioner", "respondent", "plaintiff", "defendant", "appellant", "complainant", "accused", "landlord", "tenant", "lessor", "lessee", "buyer", "seller", "employer", "employee", "lender", "borrower", "insurer", "insured", "mother", "father"])


def meaning_changed(original: str, rewrite: str) -> str:
    """For a rewrite that may change words but never facts: why its meaning differs, '' when it seems not to.
    Numbers, sections and Acts are compared elsewhere (fact_check.same_facts)."""
    if names(original) != names(rewrite):
        return "a court or case name changed"
    a, b = _tokens(original), _tokens(rewrite)
    who, now = _PARTIES & {w.rstrip("s") for w in a}, _PARTIES & {w.rstrip("s") for w in b}
    if now - who or (who and not now):
        return "the person it is about changed"
    if not (_NEG | _NO) & set(b):
        # "annulment, not divorce" may become "annulment", never "annulment and divorce".
        denied = {a[i + k] for i, w in enumerate(a) if w in ("not", "no", "never") for k in (1, 2, 3) if i + k < len(a) and len(a[i + k]) > 3}
        if denied & set(b) - _FILLER:
            return "a \"not\" was lost"
    if bool(_MUST & set(a)) != bool(_MUST & set(b)) and bool(_MAY & set(a)) != bool(_MAY & set(b)):
        return "may and must were swapped"
    return _turned(rewrite, original)


_NO = frozenset(["zero", "none", "nothing", "nobody", "instead", "rather", "avoid", "stop", "skip", "refuse", "refuses", "refused", "unless", "except", "lack", "lacks"])
_FILLER = frozenset(["only", "just", "that", "this", "with", "your", "have", "been", "they", "them", "from", "more", "than", "when", "what", "will", "need", "want", "does"])


def mismatch(claim: str, evidence: str, page: str = "", everywhere: str = "", ignore_years: frozenset[str] = frozenset()) -> str:
    """Why the evidence does not back the claim, '' when it does. page: the source's text; everywhere: every
    source's text (an Act's year or a section number may stand in another source). ignore_years: the
    current year, which an article may name on its own."""
    mine, theirs = quantities(claim), quantities(evidence)
    near = quantities(_nearby(evidence, page)) if page else set()
    for q in sorted(mine - theirs):
        same_unit = {t for t in theirs if t.unit == q.unit}
        if q in near and (not same_unit or same_unit & mine):
            continue                      # the quote is half of the sentence that states it
        if same_unit and not same_unit & mine:
            return f"the claim says {_say(q)}, the quoted source says {' and '.join(_say(t) for t in sorted(same_unit))}"
        if q not in quantities(page or evidence):
            return f"the source does not state {_say(q)}"
    pool = f"{evidence}\n{page}\n{everywhere}"
    lost = sorted(references(claim) - {t.lower() for t in re.findall(r"\b\d+[a-z]{0,2}\b", pool.lower())})
    if lost:
        return f"no source mentions {', '.join(lost)}"
    lost = sorted(years(claim) - set(re.findall(r"\d{4}", pool)) - ignore_years)
    if lost:
        return f"no source mentions {', '.join(lost)}"
    return (_names(claim, f"{page}\n{evidence}", pool) if page else "") or _turned(claim, evidence)
