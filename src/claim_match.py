"""Does the quoted evidence say what the claim says? Plain code, no model.

The fact checker quotes a source for every claim it supports, and the quote is checked against the
page. That proves the page contains the words, not that they back the claim: "file within 60 days"
was accepted on a quote that says 30 days (audit A1). mismatch() compares the parts a reader acts on:

* amounts with a unit (30 days, 6 months, 12%, Rs 50 lakh), number words included;
* counts without a unit (20 or more employees), full dates, and sub-sections (13B(2));
* section, rule and article numbers, and years, which must appear in the sources;
* the court, which the quoted source must mention, and case names, which some source must;
* "not", and may against must, when claim and quote are otherwise nearly the same sentence.

It is deliberately narrow. A figure the quote leaves out counts when the page states it close by, or
where the page talks about the same thing: checkers quote half a sentence. Only the site's own words are compared, never outside knowledge.
"""

from __future__ import annotations

import difflib
import re
from functools import lru_cache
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
    rf"[-\s]{{0,3}}(?P<scale>hundred|thousand|lakhs?|lacs?|crores?|million|billion|[km]\b)?[-\s]{{0,3}}"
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


_SCALE_WORD = {"hundred": 100, "thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
               "crore": 10_000_000, "crores": 10_000_000, "million": 1_000_000, "billion": 1_000_000_000}
_NUMBER_RUN_RE = re.compile(rf"\b(?:a|{'|'.join(_WORDS)})(?:(?:[ -]| and )(?:{'|'.join([*_WORDS, *_SCALE_WORD])})\b){{1,14}}", re.IGNORECASE)


def _run_value(words: list[str]) -> int | None:
    """["one", "lakh", "fifty", "thousand"] is 150000. None when the words are not one number ("five six")."""
    total = part = 0
    last = 10**12                                # each scale must be smaller than the one before it
    for w in words:
        if w in _WORDS or w == "a":
            n = _WORDS.get(w, 1)
            if part % 100 and not (part % 100 >= 20 and part % 10 == 0 and 0 < n < 10):
                return None
            part += n
        elif w == "hundred":
            if not 0 < part < 100:
                return None
            part *= 100
        else:
            if not part or _SCALE_WORD[w] >= last:
                return None
            last = _SCALE_WORD[w]
            total, part = total + part * last, 0
    return total + part


@lru_cache(maxsize=64)
def _norm(text: str) -> str:
    """One space between words, and "one hundred and eighty" or "one lakh fifty thousand" in digits: read word
    by word they were 80 and 50,000. "Ten lakh" and "twenty-one" are read where they stand."""
    def digits(m: re.Match) -> str:
        words = [w for w in re.split(r"[ -]", m[0].lower()) if w != "and"]
        scales = [w for w in words if w in _SCALE_WORD]
        if not scales or (words[-1] == scales[0] != "hundred" and len(scales) == 1):
            return m[0]
        value = _run_value(words)
        return m[0] if value is None else str(value)
    return _NUMBER_RUN_RE.sub(digits, " ".join((text or "").split()))


@lru_cache(maxsize=64)
def _found(text: str) -> tuple[tuple[int, int, Quantity], ...]:
    """(start, end, quantity) of every number with a unit in _norm(text)."""
    out: list[tuple[int, int, Quantity]] = []
    for m in _QTY_RE.finditer(_norm(text)):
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
                out.append((m.start(), m.end(), Quantity(value * scale, unit)))
    return tuple(out)


def quantities(text: str) -> set[Quantity]:
    """Every number in the text that carries a unit: "six to eighteen months" is 6 months and 18 months."""
    return {q for _, _, q in _found(text or "")}


_MONTHS = {m: n for n, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
          r"nov(?:ember)?|dec(?:ember)?)")
_DMY_RE = re.compile(rf"(?<![\d.,/-])(\d{{1,2}})(?:st|nd|rd|th)?(?: day)?(?: of)? {_MONTH}\b\.?(?:,? ((?:19|20)\d\d)\b)?", re.IGNORECASE)
_MDY_RE = re.compile(rf"\b{_MONTH}\.? (\d{{1,2}})(?:st|nd|rd|th)?(?![\d%])(?:,? ((?:19|20)\d\d)\b)?", re.IGNORECASE)
_MY_RE = re.compile(rf"\b{_MONTH}\.?,? ((?:19|20)\d\d)\b", re.IGNORECASE)
_NUM_DATE_RE = re.compile(r"(?<![\d./-])(?:(\d{1,2})[./-](\d{1,2})[./-]((?:19|20)\d\d)|((?:19|20)\d\d)-(\d\d)-(\d\d))(?![\d/-])")


_DATE_LEAD_RE = re.compile(r"\b(?:on|by|from|before|until|till|since|after|of|dated|and|to) $", re.IGNORECASE)
_DATE_TAIL_RE = re.compile(r"\s*(?:$|[.,;:)?!]|(?:is|was|and|or|to|for|each|every|at|in|if|every|onwards)\b)", re.IGNORECASE)   # "7 May.", not "7 may order"
_BARE_MONTH_RE = re.compile(rf"\b(?:in|of|by|from|until|till|since|before|after|early|late|mid) {_MONTH}\b(?!\.?,? ?\d)", re.IGNORECASE)


def _date_spans(text: str) -> list[tuple[int, int, int, int, int]]:
    """(start, end, day, month, year) in _norm(text); 0 for a part that is not given."""
    text, out = _norm(text), []
    for m in _NUM_DATE_RE.finditer(text):
        d, mo, y = (int(m[1]), int(m[2]), int(m[3])) if m[1] else (int(m[6]), int(m[5]), int(m[4]))
        out.append((m.start(), m.end(), d, mo, y))
    for m in _DMY_RE.finditer(text):
        before = text[max(0, m.start() - 14): m.start()]
        if _LABEL_RE.search(before) or (m[2].lower() == "may" and not m[3] and not _DATE_LEAD_RE.search(before)
                                          and not _DATE_TAIL_RE.match(text, m.end())):
            continue                                  # "a court under Section 24 may order"
        out.append((m.start(), m.end(), int(m[1]), _MONTHS[m[2][:3].lower()], int(m[3] or 0)))
    for m in _MDY_RE.finditer(text):
        if m[3] or m[1].lower() != "may":             # "may 10 persons" is no date
            out.append((m.start(), m.end(), int(m[2]), _MONTHS[m[1][:3].lower()], int(m[3] or 0)))
    for m in _MY_RE.finditer(text):
        out.append((m.start(), m.end(), 0, _MONTHS[m[1][:3].lower()], int(m[2])))
    return [x for x in out if x[2] <= 31 and 1 <= x[3] <= 12]


def dates(text: str) -> set[tuple[str, int, int]]:
    """The dates a text gives, as ("day", 31, 7) for 31 July and ("month", 7, 2026) for July 2026: "31 July
    2026" gives both, however it is written."""
    out = set()
    for _, _, d, mo, y in _date_spans(text or ""):
        if d:
            out.add(("day", d, mo))
        if y:
            out.add(("month", mo, y))
    return out


_COUNT_RE = re.compile(rf"(?<![\w.,/:-])(\d+(?:,\d+)*(?:\.\d+)?)(?:([km])\b)?(?![\w/]|[.,:-]\d)|\b({_WORD_NUM})\b", re.IGNORECASE)
_COUNT_SCALE_RE = re.compile(r" (thousand|lakhs?|lacs?|crores?|million|billion)\b", re.IGNORECASE)
_LABEL_RE = re.compile(r"(?:\b(?:no|nos|number|form|rule|order|chapter|part|schedule|step|page|para|paragraph|class|day|week|month|year|s|sec|section|sections|"
                       r"article|articles|clause|regulation|bns|bnss|bsa|ipc|crpc|cpc|version|phase)\.? ?)$", re.IGNORECASE)
# "20 or more employees", "at least four members": the number and what it counts.
_COUNTED_RE = re.compile(rf"(?<![\w.,/:-])(\d+(?:,\d+)*|{_WORD_NUM})(?: or more| or fewer| or less| other| such| of the| full| different| separate)? "
                         r"([a-z]{4,})\b", re.IGNORECASE)
_VERSION_RE = re.compile(r"(?:\w\.\w+|[a-z,] [A-Z]\w+) $")          # "Next.js 15", "on Windows 11"
SMALL_WORD = 10           # "two motions", "one of": number words under ten are left alone


@lru_cache(maxsize=64)
def _count_spans(text: str) -> tuple[tuple[int, int, Quantity], ...]:
    clean = _norm(text)
    taken = [(a, b) for a, b, _ in _found(text)] + [(a, b) for a, b, *_ in _date_spans(text)]
    out = []
    for m in _COUNT_RE.finditer(clean):
        value = _value(m[1] or m[3])
        bracketed = clean[max(0, m.start() - 1): m.end() + 1] == f"({m[0]})"             # "(2)" is a sub-section or a list mark
        if (value is None or (m[3] and value < SMALL_WORD) or bracketed or _YEAR_RE.fullmatch(m[0]) or any(a <= m.start() < b for a, b in taken)
                or _LABEL_RE.search(clean[max(0, m.start() - 14): m.start()])
                or (value < 100 and _VERSION_RE.search(clean[max(0, m.start() - 30): m.start()]))):
            continue
        scale = _COUNT_SCALE_RE.match(clean, m.end())
        word = m[2] or (scale[1] if scale else "")
        out.append((m.start(), m.end(), Quantity(value * (_SCALE[word.lower()] if word else 1.0), "")))
    return tuple(out)


def counts(text: str) -> set[Quantity]:
    """Numbers without a unit that say how many or how much ("20 or more employees", "the fee is 500"). Years,
    dates, section and form numbers are not counts."""
    return {q for _, _, q in _count_spans(text or "")}


def _values(text: str) -> set[float]:
    """Every number in the text, whatever it counts."""
    text = _norm(text)
    return ({q.value for q in quantities(text) | counts(text)}
            | {_value(n) or 0.0 for n in re.findall(rf"\d[\d,]*(?:\.\d+)?|\b{_WORD_NUM}\b", text, re.IGNORECASE)})


def _counted(text: str) -> dict[str, set[float]]:
    """{"member": {4.0}} for "at least four members"."""
    out: dict[str, set[float]] = {}
    clean = _norm(text)
    for m in _COUNTED_RE.finditer(clean):
        noun, value = m[2].lower().rstrip("s"), _value(m[1])
        if (value is not None and not _YEAR_RE.fullmatch(m[1]) and noun not in _UNIT and m[2].lower() not in _SCALE_WORD and not _DMY_WORD_RE.fullmatch(m[2])
                and not _LABEL_RE.search(clean[max(0, m.start() - 14): m.start()])):
            out.setdefault(noun, set()).add(value)
    return out


_DMY_WORD_RE = re.compile(_MONTH, re.IGNORECASE)
_MONEY_RE = re.compile(rf"(?P<cur>{_CURRENCY}) ?(?P<num>\d[\d,]*(?:\.\d+)?)|(?P<num2>\d[\d,]*(?:\.\d+)?)[a-z ]{{0,9}} (?P<cur2>rupees|dollars|euros|pounds)\b",
                       re.IGNORECASE)


def _currencies(text: str) -> dict[float, set[str]]:
    out: dict[float, set[str]] = {}
    for m in _MONEY_RE.finditer(_norm(text)):
        cur = (m["cur"] or m["cur2"]).lower()
        kind = next(k for k, names in (("$", ("$", "usd", "dollars")), ("€", ("€", "euros")), ("£", ("£", "pounds")), ("rs", ("",)))
                    if any(cur.startswith(n) for n in names))
        out.setdefault(_value(m["num"] or m["num2"]) or 0.0, set()).add(kind)
    return out


_BASE = {"year": (12, "month"), "month": (1, "month"), "week": (168, "hour"), "day": (24, "hour"), "hour": (1, "hour"), "minute": (1 / 60, "hour")}


def _same(q: Quantity) -> tuple[float, str]:
    """One year is twelve months and one day is 24 hours. 90 days is not three months: the law counts them apart."""
    times, base = _BASE.get(q.unit, (1, q.unit))
    return round(q.value * times, 4), base


_SUB_RE = re.compile(r"\b(\d+[a-z]{0,2})((?: ?(?:, |and |or |to )?\([\da-z]{1,4}\)){1,6})", re.IGNORECASE)


def subsections(text: str) -> dict[str, list[tuple[str, ...]]]:
    """{"13": [("1", "ia"), ("1", "ib")]} for "section 13(1)(ia) and (ib)"."""
    out: dict[str, list[tuple[str, ...]]] = {}
    for m in _SUB_RE.finditer(_norm(text or "")):
        paths = out.setdefault(m[1].lower(), [])
        before: tuple[str, ...] = ()
        for n, part in enumerate(re.split(r" ?(?:, |and |or |to )", m[2].lower())):
            path = tuple(re.findall(r"\(([\da-z]+)\)", part))
            if path and n and len(before) > len(path):
                path = before[: len(before) - len(path)] + path
            if path:
                paths.append(path)
                before = path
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


_ANY_COURT = frozenset(["the", "this", "that", "a", "any", "each", "every", "one", "several", "many", "some", "other", "recent", "most", "different", "various", "state", "your", "his", "her", "their", "its", "our", "concerned", "jurisdictional", "relevant", "respective", "appropriate", "competent", "local", "same", "indian", "in", "by", "before", "to", "and", "or", "for", "from", "under", "if", "when", "as", "then", "but", "with", "only", "no", "which", "what", "whether", "at", "on"])
_CASE_RE = re.compile(r"(?<![\w.'-])([A-Z][\w.'-]{0,40}(?: (?:[A-Z][\w.'-]{0,40}|of|and|&|the)){0,5}) (v\.|v|vs\.?|versus) ([A-Z][\w.'-]{0,40})")
_CASE_CONTEXT_RE = re.compile(r"\b(?:[Cc]ourt|[Tt]ribunal|[Bb]ench|[Jj]udge?ment|SCC|AIR|INSC|SCR|State of|Union of|Ltd|Limited|Commissioner|Singh|Kumar|Sharma|Kaur|Devi|"
                              r"Gupta|Verma|Khan|Reddy|Rao|Patel|Yadav|Jain|Bano|Begum)\b|\((?:19|20)\d\d\)")
_NO_PARTY = frozenset(["court", "courts", "divorce", "bail", "act", "law", "notice", "fact", "facts", "reality", "supreme", "high", "district", "civil",
                       "criminal", "mutual", "contested", "tribunal", "lawyer", "arbitration", "mediation", "litigation", "parole", "llp", "opc", "partnership", "trademark", "copyright",
                       "judicial", "separation", "annulment", "will", "lease", "licence", "license", "section", "alimony", "maintenance"])
_HIGH_COURTS = frozenset(["allahabad", "andhra", "pradesh", "bombay", "mumbai", "calcutta", "kolkata", "chhattisgarh", "delhi", "gauhati", "guwahati", "gujarat", "himachal", "jammu",
                          "kashmir", "ladakh", "jharkhand", "karnataka", "kerala", "madhya", "madras", "chennai", "manipur", "meghalaya", "orissa", "odisha", "patna", "punjab",
                          "haryana", "rajasthan", "sikkim", "telangana", "tripura", "uttarakhand"])
_HC_NAMES = (r"(?:(?:andhra|madhya|himachal) pradesh|jammu(?: (?:and|&) kashmir)?(?: and ladakh)?|punjab(?: (?:and|&) haryana)?|"
             + "|".join(sorted(_HIGH_COURTS - {"andhra", "pradesh", "madhya", "himachal", "jammu", "kashmir", "ladakh", "punjab"})) + ")")
_COURT_RE = re.compile(rf"\b(supreme court|{_HC_NAMES} high court|high court of (?:judicature at )?(?:the )?[a-z]+(?: (?:and|&) [a-z]+| pradesh)?|(?:[a-z]+ )?high court)\b", re.IGNORECASE)


def cases(text: str, legal: bool = False) -> list[re.Match]:
    """The court cases a text names (group 1 and 3: the parties). "X v. Y" is one; "X vs Y" only beside a court, a
    year in brackets or a party's name: "Next.js vs Remix" and "Mutual vs Contested Divorce" compare things.
    legal: the checker calls the claim a legal authority, so every "X vs Y" in it is a case."""
    out = []
    for m in _CASE_RE.finditer(text or ""):
        around = text[max(0, m.start() - 80): m.end() + 80]
        sides = {m[1].split()[-1].lower().strip("."), m[1].split()[0].lower(), m[3].lower().strip(".")}
        if m[2] == "v." or ((legal or _CASE_CONTEXT_RE.search(around)) and not sides & _NO_PARTY):
            out.append(m)
    return out


def _names(claim: str, page: str, everywhere: str, legal: bool = False) -> str:
    """A court the quoted source never mentions, or a case no source names."""
    page_l, all_l = page.lower(), everywhere.lower()
    for m in _COURT_RE.finditer(claim):
        words = [w for w in re.findall(r"[a-z]+", m.group(1).lower()) if w not in ("high", "court", "of", "and", "the", "supreme")]
        court = "supreme court" if "supreme" in m.group(1).lower() else "high court"
        # The court's name must stand on the page; "the jurisdictional High Court" names none, "Faridabad High Court" does.
        # A capital at the start of a sentence says nothing ("After High Court approval").
        first = not claim[:m.start()].strip() or claim[:m.start()].rstrip()[-1] in ".!?:"
        spelt = [w for w in re.findall(r"[A-Za-z]+", m.group(1)) if w.lower() in words and (not first or w.lower() in _HIGH_COURTS)]
        named = [w.lower() for w in spelt if w.lower() in _HIGH_COURTS or (w[0].isupper() and w.lower() not in _ANY_COURT and w.lower() != "judicature")]
        known = court in page_l or (court == "supreme court" and "apex court" in page_l)
        if not known or not all(w in page_l for w in named):
            return f"the quoted source does not mention the {m.group(1)}"
    for m in cases(claim, legal):
        first = m.group(1).split()[-1].lower().strip(".")
        if first not in all_l or m.group(3).lower().strip(".") not in all_l:
            return f"no source names the case {m.group(0)}"
    return ""


SAME_SENTENCE = 0.6       # word-order similarity that makes claim and quote "the same sentence"
NEAR = 400                # characters around the quote that count as its context
AROUND = 250              # characters around a figure that show what it is about


def _nearby(evidence: str, page: str) -> str:
    """The page around the quote ('' when it is not there word for word: an OCR page)."""
    at = page.find(evidence)
    return page[max(0, at - NEAR): at + len(evidence) + NEAR] if at >= 0 else ""


def _say(q: Quantity) -> str:
    n = f"{q.value:,.0f}" if q.value.is_integer() else f"{q.value:g}"
    return n if not q.unit else f"Rs/$ {n}" if q.unit == "money" else f"{n}%" if q.unit == "percent" else f"{n} {q.unit}{'' if q.value == 1 else 's'}"


def names(text: str) -> set[str]:
    """The courts and cases a text names, in one spelling: "court:delhi high court", "case:singh v harveen"."""
    out = set()
    for m in _COURT_RE.finditer(text or ""):
        words = m.group(1).lower().split()
        out.add("court:" + " ".join(w for w in words if w not in _ANY_COURT))
    for m in _CASE_RE.finditer(text or ""):
        out.add(f"case:{m.group(1).split()[-1].lower()} v {m.group(3).lower().strip('.')}")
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


def _topic(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 3 and w not in _FILLER and w not in _UNIT}


def _stated(q: Quantity, claim: str, page: str, spans: tuple[tuple[int, int, Quantity], ...]) -> bool:
    """The page gives this figure where it talks about what the claim is about: "Rs 50,000" further down, for
    something else, backs nothing."""
    text, said = _norm(page), _norm(claim)
    # A claim may join two facts: only its words around this figure count.
    words = set().union(*(_topic(said[max(0, a - 80): b + 80]) for a, b, found in (*_found(claim), *_count_spans(claim)) if found == q))
    return any(found == q and (not words or len(words & _topic(text[max(0, a - AROUND): b + AROUND])) / len(words) >= 0.34)
               for a, b, found in spans)


def _wrong_figure(claim: str, evidence: str, near: str, page: str) -> str:
    for mine, theirs, close, spans in (
            (quantities(claim), quantities(evidence), quantities(near), _found(page)),
            (counts(claim), counts(evidence), counts(near), _count_spans(page))):
        shared = {_same(q) for q in mine} & {_same(t) for t in theirs}
        for q in sorted(mine - theirs):
            if _same(q) in shared or (not q.unit and q.value in _values(evidence)):
                continue                      # "one year" on "twelve months", "the fee is 500" on "a fee of Rs 500"
            same_unit = {t for t in theirs if _same(t)[1] == _same(q)[1]}
            if q in close and (not same_unit or shared):
                continue                      # the quote is half of the sentence that states it
            if same_unit and not shared:
                return f"the claim says {_say(q)}, the quoted source says {' and '.join(_say(t) for t in sorted(same_unit))}"
            if not _stated(q, claim, page, spans) and not (not q.unit and q.value in _values(near)):
                return f"the source does not state {_say(q)}"
    theirs_by_noun, close_by_noun = _counted(evidence), _counted(near)
    for noun, values in _counted(claim).items():
        found = theirs_by_noun.get(noun, set()) - {1.0}          # "one motion after the other" sets no number
        if found and not values & found and not values & close_by_noun.get(noun, set()) and values != {1.0}:
            return f"the claim says {min(values):g} {noun}s, the quoted source says {min(found):g}"
    paid = _currencies(evidence)
    for value, cur in _currencies(claim).items():
        if paid.get(value) and not cur & paid[value]:
            return f"the claim gives {value:g} in another currency than the source"
    return ""


def _wrong_date(claim: str, evidence: str, near: str, pool: str) -> str:
    mine, theirs, close = dates(claim), dates(evidence), dates(near)
    for d in sorted(mine - theirs):
        same = {t for t in theirs if t[0] == d[0]}
        shown = f"{d[1]}/{d[2]}"
        if same and not same & mine and d not in close:
            return f"the claim gives the date {shown}, the quoted source {' and '.join(f'{t[1]}/{t[2]}' for t in sorted(same))}"
        if d not in close and d not in dates(pool):
            return f"no source gives the date {shown}"
    said, given = _bare_months(claim), _bare_months(evidence)
    if said and given and not said & (given | _bare_months(near) | {d[2] if d[0] == "day" else d[1] for d in theirs}):
        return "the claim names another month than the quoted source"
    return ""


def _bare_months(text: str) -> set[int]:
    """Months named without a day or year: "by the end of March"."""
    return {_MONTHS[m[:3].lower()] for m in _BARE_MONTH_RE.findall(_norm(text))}


def _wrong_subsection(claim: str, evidence: str, near: str) -> str:
    theirs, close = subsections(evidence), subsections(near)
    for base, paths in subsections(claim).items():
        found = theirs.get(base)
        for path in paths if found else []:
            # 13(1) and 13(1)(ia) fit each other; 13(1)(ib) and 13(1)(ia) do not.
            if not any(path[: len(p)] == p[: len(path)] for p in [*found, *close.get(base, [])]):
                return f"the claim cites {base}({')('.join(path)}), the quoted source {base}({')('.join(found[0])})"
    return ""


def mismatch(claim: str, evidence: str, page: str = "", everywhere: str = "", ignore_years: frozenset[str] = frozenset(),
             legal: bool = False) -> str:
    """Why the evidence does not back the claim, '' when it does. page: the source's text; everywhere: every
    source's text (an Act's year or a section number may stand in another source). ignore_years: the
    current year, which an article may name on its own. legal: the claim is a legal authority (see cases)."""
    near = _nearby(evidence, page) if page else ""
    pool = f"{evidence}\n{page}\n{everywhere}"
    wrong = (_wrong_figure(claim, evidence, near, page or evidence) or _wrong_date(claim, evidence, near, pool)
             or _wrong_subsection(claim, evidence, near))
    if wrong:
        return wrong
    lost = sorted(references(claim) - {t.lower() for t in re.findall(r"\b\d+[a-z]{0,2}\b", pool.lower())})
    if lost:
        return f"no source mentions {', '.join(lost)}"
    lost = sorted(years(claim) - set(re.findall(r"\d{4}", pool)) - ignore_years)
    if lost:
        return f"no source mentions {', '.join(lost)}"
    return (_names(claim, f"{page}\n{evidence}", pool, legal) if page else "") or _turned(claim, evidence)
