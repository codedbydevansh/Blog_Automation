"""Statements of law the quality gate must never let through.

Each rule is a mistake a reviewer actually found in one of our legal articles (first set:
Bakshi & Associates, "Contested Divorce in India", post 1280, 2026-12-18). A hit fails the
"Legal accuracy" line of the checklist, so the article is revised before anyone sees it,
and the issue quotes the sentence and states the correct position for the reviser.

The rules only run on an article that is about the law they cover (scope). They are
deliberately narrow: a rule fires on the specific wrong claim, and the correct wording
(e.g. "Section 25 ... annulment") switches it off. When a reviewer reports a new mistake,
add a rule here and a test in tests/test_legal_checks.py, so it can never come back.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_I = re.IGNORECASE


@dataclass(frozen=True)
class Rule:
    key: str
    # The article is about this law (whole text).
    scope: re.Pattern
    # The wrong claim, matched per block (paragraph, list item or heading + its answer).
    pattern: re.Pattern
    # The correct position; when the same block says it, the rule is satisfied.
    unless: re.Pattern | None
    # When the whole article says it somewhere, the rule is satisfied too.
    article_unless: re.Pattern | None
    fix: str


_DIVORCE_INDIA = re.compile(
    r"\b(?:hindu marriage act|special marriage act|family courts? act|divorce in india|indian divorce|"
    r"crpc|bnss|family court)\b", _I)
_LEGAL = re.compile(
    r"\b(?:court|tribunal|act,? \d{4}|section \d+|petition|lawyer|advocate|statute|statutory)\b", _I)

RULES: tuple[Rule, ...] = (
    Rule(
        "leprosy_ground", _DIVORCE_INDIA,
        re.compile(r"\bleprosy\b", _I),
        re.compile(r"\b(?:removed|omitted|deleted|no longer|abolished|2019)\b", _I), None,
        "Leprosy is no longer a ground for divorce: the Personal Laws (Amendment) Act, 2019 removed it. "
        "Delete it from the list of grounds.",
    ),
    Rule(
        "sma_consummation", re.compile(r"\bspecial marriage act\b", _I),
        re.compile(r"\b(?:non-?consummation|refus\w* to consummate|consummat\w*)\b", _I),
        re.compile(r"\b(?:annul\w*|nullity|voidable|section 25)\b", _I), None,
        "Under the Special Marriage Act, non-consummation owing to the respondent's wilful refusal makes the "
        "marriage voidable and is a ground for annulment (decree of nullity) under Section 25, not a divorce "
        "ground under Section 27. Say so.",
    ),
    Rule(
        "no_fault_separation", _DIVORCE_INDIA,
        re.compile(r"\bno[- ]fault (?:route|ground|basis|divorce)\b|\bliving (?:apart|separately)\b[^.]{0,120}\b(?:ground|route|divorce)\b", _I),
        re.compile(r"\bjudicial separation\b|13\s*\(\s*1\s*-?A\s*\)|\brestitution\b|\bmutual consent\b|\b13-?B\b",
                   _I), None,
        "Living apart is not, by itself, a ground for divorce. Section 13(1A) of the Hindu Marriage Act lets "
        "either spouse seek divorce when there has been no resumption of cohabitation for one year or more after "
        "a decree of judicial separation, or no restitution of conjugal rights for one year or more after a "
        "decree for restitution. State those conditions instead.",
    ),
    Rule(
        "jurisdiction_residence", _DIVORCE_INDIA,
        re.compile(
            r"\b(?:file|filed|filing|jurisdiction|home court|court)\b[^.]{0,140}"
            r"(?:\bwherever\b|\bwhere (?:you|either (?:spouse|party)) (?:or your spouse )?(?:lives?|resides?)\b|"
            r"\byou or your spouse lives?\b|\byour (?:own )?residence\b|\bwhere either of you lives?\b)", _I),
        re.compile(r"\bsection 19\b|\bwife\b", _I), None,
        "Section 19 of the Hindu Marriage Act fixes where a petition can be filed: where the marriage was "
        "solemnised, where the respondent resides, where the parties last resided together, or, when the wife "
        "is the petitioner, where she resides on the date of filing. Do not say a petitioner can file wherever "
        "they live.",
    ),
    Rule(
        "section19_wife", _DIVORCE_INDIA,
        re.compile(r"\bsection 19\b", _I),
        None,
        re.compile(r"\bwife\b[^.]{0,120}\b(?:resid\w*|lives?|living)\b|\b(?:resid\w*|lives?)\b[^.]{0,60}\bwife\b", _I),
        "Section 19 also lets a wife who is the petitioner file where she resides on the date of filing "
        "(Section 19(iiia)); include it when listing where a petition can be filed.",
    ),
    Rule(
        "section19_moved_away", _DIVORCE_INDIA,
        re.compile(r"\bsection 19\b[^.]*\b(?:moved away|moved out|relocated|left the city)\b", _I),
        None, None,
        "Section 19 lets the petitioner file where they live only when the respondent lives outside the "
        "territories the Act extends to, or has not been heard of as alive for seven years; not because the "
        "respondent moved away.",
    ),
    Rule(
        "section19_any_petitioner", _DIVORCE_INDIA,
        re.compile(r"\bsection 19\b[^.]*\b(?:wife or (?:the|a|any) petitioner|any petitioner|either spouse)\b"
                   r"|\b(?:wife or (?:the|a|any) petitioner|any petitioner)\b[^.]*\bsection 19\b", _I),
        None, None,
        "Only a wife who is the petitioner may file where she resides (Section 19(iiia)). Any other petitioner "
        "can file where they live only if the respondent lives outside the territories the Act extends to or "
        "has not been heard of as alive for seven years. Do not extend the wife's option to every petitioner.",
    ),
    Rule(
        "mediation_compulsory", _LEGAL,
        re.compile(
            # a statement (ends with . or !, not a question) that it is compulsory ...
            r"\b(?:mediation|counsell?ing|conciliation)\b[^.?!]{0,80}\b(?:compulsory|mandatory|required|expected)\b"
            r"[^.?!]*[.!]"
            # ... or a question about it answered "yes"
            r"|\b(?:mediation|counsell?ing)\b[^?]{0,80}\?\s*(?:usually |generally |in most cases,? )?yes\b", _I),
        re.compile(r"\bnot\b|n't\b|\bmay\b|\bwhere appropriate\b|\bcan refer\b", _I), None,
        "Mediation is not compulsory in every contested case. The Family Court may make efforts to settle the "
        "dispute or refer the parties to mediation where it considers that appropriate.",
    ),
    Rule(
        "mental_disorder_test", _DIVORCE_INDIA,
        re.compile(r"\b(?:mental disorder|mental illness|unsound(?:ness)? (?:of )?mind|insanity)\b", _I),
        None, re.compile(r"\breasonably be expected to live\b", _I),
        "Use the statutory test: the respondent has been incurably of unsound mind, or has suffered continuously "
        "or intermittently from mental disorder of such a kind and to such an extent that the petitioner cannot "
        "reasonably be expected to live with the respondent. Add that a diagnosis alone does not prove the ground.",
    ),
    Rule(
        "maintenance_hma", re.compile(r"\bhindu marriage act\b", _I),
        re.compile(r"\bmaintenance\b[^.]{0,160}\b(?:section 125|crpc|section 144|bnss)\b|"
                   r"\b(?:section 125|crpc|section 144|bnss)\b[^.]{0,160}\bmaintenance\b", _I),
        None, re.compile(r"\bsections? 24\b[^.]{0,200}\b25\b", _I),
        "Maintenance in a Hindu Marriage Act case: Section 24 (maintenance pending the case and litigation "
        "expenses) and Section 25 (permanent alimony and maintenance), besides Section 144 of the BNSS (which "
        "replaced Section 125 CrPC from 1 July 2024) for an eligible wife, children and parents. Do not suggest "
        "that every pending proceeding automatically follows the same transition rule.",
    ),
    Rule(
        "desertion_intention", _DIVORCE_INDIA,
        re.compile(r"\bdesert(?:ion|ed)\b[^.]{0,160}\b(?:two|2) years\b", _I),
        re.compile(r"\binten(?:t|d)\w*\b|\banimus\b", _I), None,
        "Desertion needs both separation and the intention to end cohabitation permanently, without reasonable "
        "cause and without the petitioner's consent, for a continuous period of at least two years immediately "
        "before the petition (wilful neglect can also amount to desertion). State those elements.",
    ),
    Rule(
        "evidence_always_rejected", _LEGAL,
        re.compile(
            r"\b(?:courts?|judges?)\b[^.]{0,40}\b(?:reject|exclude|refuse|throw out|will not accept|won't accept|"
            r"never accept|disregard)\w*\b[^.]{0,100}\b(?:snoop\w*|record\w*|hack\w*|spy\w*|illegal\w*|unlawful\w*)", _I),
        re.compile(r"\bdepend\w*\b|\bcase by case\b|\bweight\b|\bmay (?:not )?be (?:admitted|admissible|accepted)\b",
                   _I), None,
        "Do not say such evidence is always rejected. Whether it is admissible, and how much weight it carries, "
        "depends on the applicable law and the circumstances; obtaining it unlawfully can also expose the person "
        "to civil or criminal liability.",
    ),
    Rule(
        "conversion_automatic", _DIVORCE_INDIA,
        re.compile(r"\bconvert\w*\b[^.]{0,80}\bmutual consent\b|\bmutual consent\b[^.]{0,80}\bconvert\w*\b|"
                   r"\bmove to mutual consent\b", _I),
        re.compile(r"\bboth\b[^.]*\b(?:13-?B|requirements?|conditions?|consent of both)\b|"
                   r"\b(?:13-?B|requirements?|conditions?)\b[^.]*\bboth\b", _I), None,
        "Moving from a contested case to divorce by mutual consent needs both spouses' free consent and the "
        "requirements of Section 13B (such as having lived separately for at least a year). It is not automatic.",
    ),
    Rule(
        "timeline_as_fact", _LEGAL,
        re.compile(r"\b\d+\s*(?:to|-|–)\s*\d+\s*years\b", _I),
        re.compile(r"\bestimate\w*\b|\broughly\b|\baround\b|\babout\b|\boften\b|\btypically\b|\bmany\b|\bcan\b|"
                   r"\bmay\b|\bin practice\b|\busually\b|\bno fixed\b|\bnot a (?:legal|statutory)\b|\bvar(?:y|ies)\b",
                   _I), None,
        "Present the timeline as a practical estimate that varies by court and case, not as a fixed or "
        "statutory period.",
    ),
)


@dataclass(frozen=True)
class Finding:
    key: str
    quote: str
    fix: str

    def line(self) -> str:
        return f'"{self.quote}" -> {self.fix}'


def _quote(text: str, match: re.Match, width: int = 140) -> str:
    start = max(0, match.start() - 30)
    piece = " ".join(text[start: start + width].split())
    return ("..." if start else "") + piece + ("..." if start + width < len(text) else "")


def check(blocks: list[str]) -> list[Finding]:
    """Wrong statements of law in an article, given as plain-text blocks in reading order.

    A question heading is joined to the paragraph that answers it, so "Is mediation
    compulsory? Usually yes" is read as one claim. One finding per rule (the first place).
    """
    whole = " ".join(blocks)
    units: list[str] = []
    for i, b in enumerate(blocks):
        if b.rstrip().endswith("?") and i + 1 < len(blocks):
            units.append(f"{b} {blocks[i + 1]}")
        else:
            units.append(b)
    found: list[Finding] = []
    for rule in RULES:
        if not rule.scope.search(whole):
            continue
        if rule.article_unless is not None and rule.article_unless.search(whole):
            continue
        for unit in units:
            m = rule.pattern.search(unit)
            if not m:
                continue
            if rule.unless is not None and rule.unless.search(unit):
                continue
            found.append(Finding(rule.key, _quote(unit, m), rule.fix))
            break
    return found


WRITING_RULES = (
    "LEGAL ACCURACY (the article is about the law; a lawyer will check every sentence):\n"
    "- Use the current law only. Never list a repealed or omitted provision (e.g. leprosy was removed as a "
    "divorce ground in 2019).\n"
    "- State each legal test in the statute's own terms, with the section number; do not paraphrase it loosely.\n"
    "- Keep remedies apart: annulment of a void or voidable marriage is not divorce (e.g. Special Marriage Act "
    "Section 25 vs Section 27).\n"
    "- Where a case can be filed: give the exact statutory venues (e.g. Hindu Marriage Act Section 19), never "
    "'wherever you live'.\n"
    "- Procedure the court MAY order (mediation, counselling, settlement efforts) is never described as "
    "compulsory in every case.\n"
    "- No absolutes about evidence (admissibility and weight depend on the law and the facts), and nothing is "
    "'automatic' when it needs both parties' consent or statutory conditions.\n"
    "- Durations are practical estimates that vary by court and case, never fixed or statutory periods, unless "
    "the statute sets them.\n"
    "- When citing maintenance, name every relevant provision (e.g. HMA Sections 24 and 25 and BNSS Section 144).\n"
    "- Each paragraph and FAQ stays on its section's subject; an unrelated question goes elsewhere or out.\n"
    "- Link a legal provision to the Act's own official page, never to a site's home page."
)


# Official pages of the laws our legal articles cite, checked against India Code's own API
# (2026-12-18). India Code moved to indiacode.gov.in and renumbered its pages; old
# indiacode.nic.in links now land on the home page, so only these are offered.
OFFICIAL_SOURCES: tuple[tuple[re.Pattern, str, str], ...] = (
    (re.compile(r"\b(?:hindu marriage|divorce|alimony|restitution of conjugal|judicial separation)\b", _I),
     "The Hindu Marriage Act, 1955", "https://indiacode.gov.in/handle/123456789/496388"),
    (re.compile(r"\b(?:special marriage|inter-?faith|inter-?religio\w*|court marriage|divorce)\b", _I),
     "The Special Marriage Act, 1954", "https://indiacode.gov.in/handle/123456789/496400"),
    (re.compile(r"\b(?:bnss|nagarik suraksha|crpc|maintenance|bail|fir)\b", _I),
     "The Bharatiya Nagarik Suraksha Sanhita, 2023", "https://indiacode.gov.in/handle/123456789/496550"),
    (re.compile(r"\b(?:family courts?|mediation|custody|divorce)\b", _I),
     "The Family Courts Act, 1984", "https://indiacode.gov.in/handle/123456789/496477"),
)
# Hosts whose old deep links no longer reach the page they name.
MOVED_HOSTS = {"indiacode.nic.in": "India Code moved to indiacode.gov.in; old indiacode.nic.in links open its home page"}


# Hosts whose pages we have checked: a link there must be one of OFFICIAL_SOURCES. A writer
# that guesses a page number (a test article linked handle 20323, which does not exist) fails.
VERIFIED_HOSTS = {"indiacode.gov.in"}


def official_sources(text: str) -> list[tuple[str, str]]:
    """(name, url) of every checked official page when the topic touches any of them: an
    article often cites an Act its topic does not name, and must not guess that page."""
    if any(scope.search(text or "") for scope, _, _ in OFFICIAL_SOURCES):
        return [(name, url) for _, name, url in OFFICIAL_SOURCES]
    return []


def is_verified_url(url: str) -> bool:
    return any(url.rstrip("/").split("?")[0] == u for _, _, u in OFFICIAL_SOURCES)


def writing_rules(text: str) -> str:
    """The legal writing rules, with the official pages to link, for a legal topic; else ""."""
    if not is_legal(text):
        return ""
    sources = official_sources(text)
    if not sources:
        return WRITING_RULES
    return (WRITING_RULES + "\n- Official pages you may link for the law (verified; use these exact URLs):\n"
            + "\n".join(f"  - {name}: {url}" for name, url in sources))


def is_legal(text: str) -> bool:
    """The topic or article is about the law (the writing rules then apply)."""
    return bool(re.search(r"\b(?:law|legal|lawyer|advocate|court|divorce|act,? \d{4}|section \d+|statut\w*|"
                          r"litigation|petition|alimony|custody|bail|fir)\b", text or "", _I))
