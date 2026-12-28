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
_CRIMINAL = re.compile(
    r"\b(?:fir|bnss|crpc|charge ?sheet|bail|arrest\w*|police|investigating officer|cognizable)\b", _I)
_TAX = re.compile(r"\b(?:income[- ]?tax|itr|tds|tax year|assessment year|cbdt|tax return)\b", _I)
# Words that say an old law is the old law ("replaced by", "formerly", "repealed", "until 30 June 2024").
_REPLACED = (r"\b(?:replac\w*|repeal\w*|supersed\w*|formerly|former|old|older|earlier|previous\w*|erstwhile|"
             r"no longer|until|before 1 july 2024|pre-2024)\b")
_LEGAL = re.compile(
    r"\b(?:court|tribunal|act,? \d{4}|section \d+|petition|lawyer|advocate|statute|statutory)\b", _I)

# Income tax forms renumbered by the Income-tax Rules, 2026 (new number: old forms), from the department's own list:
# https://www.incometaxindia.gov.in/faqs-and-guidance-notes-on-forms-as-per-income-tax-rules-2026 (read 23 December 2026).
# Only forms whose old number means one thing: "Form 13" and "Form 60" are also forms under other laws.
INCOME_TAX_FORMS = {"145": ("15CA",), "146": ("15CB",), "121": ("15G", "15H"), "130": ("16",), "131": ("16A",),
                    "132": ("16B", "16C", "16D", "16E"), "138": ("24Q",), "140": ("26Q",), "141": ("26QB", "26QC", "26QD", "26QE"),
                    "144": ("27Q",), "168": ("26AS",), "39": ("10E",), "124": ("12BB",), "48": ("3CEB",)}
_OLD_YEAR = r"\b(?:fy|financial year|ay|assessment year|tax year)\s*20(?:1\d|2[0-5])-|\b20(?:1\d|2[0-5])-\d\d\b"


# Central labour laws and the Code that took each one's place on 21 November 2025. Read on 29 December 2026:
# - Industrial Relations Code, section 104 as amended, Gazette: https://egazette.gov.in/WriteReadData/2026/270186.pdf
# - the 29 laws, by Code: https://www.pib.gov.in/PressReleasePage.aspx?PRID=2192524
# - Social Security Code, section 164, items 1, 2 and 4 to 9 in force (Delhi High Court): https://indiankanoon.org/doc/32255130/
#   Item 3, the Employees' Provident Funds Act, 1952, was NOT switched off: it has no rule here.
_LABOUR_CODES = {
    "Industrial Relations Code, 2020": ("industrial_relations", r"industrial disputes act|trade unions act|industrial employment \(?standing orders\)? act"),
    "Code on Wages, 2019": ("wages", r"payment of wages act|minimum wages act|payment of bonus act|equal remuneration act"),
    "Code on Social Security, 2020": ("social_security", (
        r"payment of gratuity act|maternity benefit act|employees?['\u2019]?s?['\u2019]? state insurance act|"
        r"employees?['\u2019]?s?['\u2019]? compensation act|workmen['\u2019]?s compensation act|unorganised workers['\u2019]? social security act")),
    "Occupational Safety, Health and Working Conditions Code, 2020": ("occupational_safety", (
        r"factories act|contract labour (?:\([^)]{0,40}\) )?act|inter-?state migrant work(?:men|ers) [^.]{0,60}?act|"
        r"building and other construction workers \(?regulation[^.]{0,60}?act")),
}


def _labour_rule(code: str, key: str, acts: str) -> Rule:
    short = re.sub(r",? \d{4}$", "", code)
    return Rule(
        f"labour_{key}_as_current", _LEGAL, re.compile(rf"\b(?:{acts})\b", _I),
        re.compile(_REPLACED + rf"|\b{re.escape(short)}\b|\bbefore (?:21 )?november 2025\b", _I), None,
        f"This Act is not the current law: the {code} took its place on 21 November 2025. Give the rule and the section of the Code from "
        "the sources; name the old Act only as the earlier law, or for a dispute that arose before that date, and say so. When no source "
        "gives the Code's rule, leave the rule out.")


def _form_rule(new: str, old: tuple[str, ...]) -> Rule:
    names = "|".join(old)
    # A plain number ("Form 16") is a form under other laws too: only in a sentence about income tax.
    about = r"(?=.*\b(?:tds|income[- ]?tax|salary|employer|itr|tax return)\b)" if old == ("16",) else ""
    return Rule(
        f"income_tax_form_{new}", re.compile(r"\bforms?\b", _I),
        re.compile(rf"{'^' + about + '.*?' if about else ''}\bforms?(?:\s+nos?\.?)?\s*(?:\w+\s*(?:,|/|&|and|or)\s*(?:form\s*)?){{0,3}}(?:{names})\b", _I | re.DOTALL),
        re.compile(rf"\b(?:form(?:\s+nos?\.?)?\s*|and |or |/\s*){new}\b|\b(?:formerly|earlier|previously|old)\s+(?:called\s+|known as\s+)?forms?\b|{_OLD_YEAR}", _I), None,
        f"The Income-tax Rules, 2026 renumbered this form from 1 April 2026: Form {'/'.join(old)} is now Form No. {new}. Write "
        f"\"Form No. {new} (formerly Form {'/'.join(old)})\"; use the old number alone only for income of 2025-26 and earlier, and say so. "
        "When no source gives the new form, leave the form number out.",
    )


RULES: tuple[Rule, ...] = (
    *(_form_rule(new, old) for new, old in INCOME_TAX_FORMS.items()),
    *(_labour_rule(code, key, acts) for code, (key, acts) in _LABOUR_CODES.items()),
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
                   r"\bmay\b|\bin practice\b|\busually\b|\bno fixed\b|\bnot a (?:legal|statutory)\b|\bvar(?:y|ies)\b|"
                   # How far back a search or certificate goes is no court timeline.
                   r"\bencumbrance\b|\bcertificate\b|\btrace\w*\b|\bback\b|\brecords?\b|\btitle\b|\bchain\b|\bpast\b",
                   _I), None,
        "Present the timeline as a practical estimate that varies by court and case, not as a fixed or "
        "statutory period.",
    ),
    # Criminal procedure: reviewer findings on Bakshi post 1340 ("What Happens After FIR Is
    # Filed", 2026-12-21).
    Rule(
        "investigation_deadline", _CRIMINAL,
        re.compile(
            r"\b(?:complete|finish|conclude)\w*\b[^.]{0,40}\binvestigation\b[^.]{0,40}\bwithin\s+(?:60|90|sixty|ninety)\b"
            r"|\binvestigation\b[^.]{0,60}\bwithin\s+(?:60|90|sixty|ninety)\s+days\b"
            r"|\b(?:60|90|sixty|ninety) days\b[^.]{0,40}\b(?:from|of|after)\b[^.]{0,30}\b(?:fir|registration|registered)\b"
            r"|\bsection 193\b[^.]{0,100}\b(?:60|90|sixty|ninety)\s+days\b", _I),
        re.compile(r"\brape\b|\bpocso\b|\bsexual\b|\bprogress\w*\b|\binform\w*\b", _I), None,
        "There is no general 60/90-day deadline for an investigation: Section 193 of the BNSS only requires it to "
        "be completed without unnecessary delay (two months for rape and certain child sexual offences, Section "
        "193(2)). The 60 and 90 days are the custody limits in Section 187(3): counted from the first remand, not "
        "from the FIR, after which an accused in custody gets default bail if no charge sheet is filed.",
    ),
    Rule(
        "adultery_offence", _LEGAL,
        re.compile(r"\badultery\b[^.]{0,120}\b(?:compound\w*|offences?|crim\w*|section 359|section 320)\b"
                   r"|\b(?:compound\w*|offences?|section 359|section 320)\b[^.]{0,120}\badultery\b", _I),
        re.compile(r"\bdecriminali\w*|\bstruck down\b|\bjoseph shine\b|\bno longer\b|\bnot an offence\b", _I), None,
        "Adultery is no longer an offence: the Supreme Court struck down Section 497 IPC in Joseph Shine (2018) "
        "and the BNS does not have it. Never list it as a compoundable offence (defamation and criminal "
        "trespass are correct examples).",
    ),
    Rule(
        "fir_copy_accused", _CRIMINAL,
        re.compile(r"\baccused\b[^.]{0,40}\b(?:gets?|receives?|is given|can get|obtains?)\b[^.]{0,40}"
                   r"\b(?:only )?(?:after|when|once|on|until)\b[^.]{0,30}\b(?:arrest\w*|summon\w*)", _I),
        re.compile(r"\bwebsite\b|\bonline\b|\bapply\b|\bcertified\b|\byouth bar\b|\b24 hours\b", _I), None,
        "The accused does not have to wait for arrest or summons to see the FIR: FIRs are generally uploaded "
        "online within 24 hours unless sensitive (Youth Bar Association of India, 2016) and the accused can apply "
        "to the Magistrate for a certified copy. Section 230 of the BNSS then requires the Magistrate to supply "
        "the FIR and the prosecution documents free, within 14 days of production or appearance.",
    ),
    Rule(
        "section230_supply", _CRIMINAL,
        re.compile(r"\baccused\b[^.]{0,80}\b(?:copy|copies)\b[^.]{0,60}\b(?:fir|charge ?sheet|police report|documents?)\b"
                   r"|\b(?:copy|copies) of the (?:fir|charge ?sheet|police report)\b[^.]{0,80}\baccused\b", _I),
        None,
        re.compile(r"^(?=[\s\S]*\bsection 230\b)"
                   r"(?=[\s\S]*\b(?:14|fourteen) days\b[^.]{0,80}\b(?:production|appearance|appears?|produced)\b)"
                   r"(?=[\s\S]*\bvictim\b[^.]{0,80}\b(?:advocate|lawyer)\b)", _I),
        "Explain the statutory document supply: under Section 230 of the BNSS the Magistrate, without delay and in "
        "no case beyond 14 days from the production or appearance of the accused, gives the accused free copies of "
        "the police report, the FIR recorded under Section 173, statements under Section 180(3), confessions and "
        "statements under Section 183 and other documents forwarded with the report; the victim gets them too if "
        "represented by an advocate.",
    ),
    Rule(
        "police_statement_use", _CRIMINAL,
        re.compile(r"\b(?:section 180|section 161|witness statements?|police statements?)\b[\s\S]{0,250}?"
                   r"\bused\b[^.]{0,40}\b(?:verify|prove|as evidence|corroborat\w*|establish)", _I),
        re.compile(r"\bcontradict\w*\b|\bsection 181\b", _I), None,
        "Statements recorded by the police under Section 180 of the BNSS are not evidence at trial: under "
        "Section 181 they can be used only to contradict the witness. Do not say they verify or prove facts.",
    ),
    Rule(
        "witness_statement_copy", _CRIMINAL,
        re.compile(r"\bwitness\b[^.]{0,60}\b(?:ask|apply|request)\w*\b[^.]{0,20}\bcopy of (?:your|their|his|her|the) "
                   r"statement\b", _I),
        re.compile(r"\bno right\b|\bnot entitled\b|\bcan't\b|\bcannot\b", _I), None,
        "A witness has no right to a copy of their police statement; the accused receives copies with the "
        "police report under Section 230 of the BNSS.",
    ),
    Rule(
        "magistrate_site_visit", _CRIMINAL,
        re.compile(r"\bmagistrate\b[^.]{0,60}\b(?:visit|inspect)\w*\b[^.]{0,40}\b(?:site|scene)\b", _I),
        re.compile(r"\bsection 176\b|\bforensic (?:expert|team)s?\b[^.]{0,60}\b(?:visit|scene)", _I), None,
        "Under Section 176(3) of the BNSS, for offences punishable with seven years or more, a forensic expert "
        "must visit the crime scene to collect evidence and the process is video-recorded. Do not describe a "
        "routine magistrate site visit.",
    ),
    Rule(
        "fir_refusal_order", _CRIMINAL,
        re.compile(r"\b(?:section 173\s*\(4\)|superintendent of police|\bSP\b)[^.]{0,200}\bor\b[^.]{0,80}"
                   r"\b(?:section 175\s*\(3\)|magistrate)\b", _I),
        re.compile(r"\bthen\b|\bafter\b|\bfirst\b|\baffidavit\b", _I), None,
        "When the police refuse to register an FIR, the informant first applies to the Superintendent of Police "
        "under Section 173(4) of the BNSS and only then to the Magistrate under Section 175(3), with an affidavit "
        "and a copy of the SP application. They are steps in order, not alternatives.",
    ),
    Rule(
        "section35_seven_years", _CRIMINAL,
        re.compile(r"\b(?:less than|below|under) (?:7|seven) years\b", _I),
        re.compile(r"\bup to\b|\bextend\w* to\b|\bor (?:7|seven) years\b", _I), None,
        "Section 35 of the BNSS covers offences punishable with imprisonment for less than seven years or "
        "extending to seven years (i.e. up to seven years). Say 'up to seven years'.",
    ),
    Rule(
        "lawyer_present_throughout", _CRIMINAL,
        re.compile(r"\b(?:won't|will not|refuse to|hold off)\s+answer\w*[^.]{0,60}\buntil\b[^.]{0,30}\blawyer\b"
                   r"[^.]{0,20}\bpresent\b|\bsay nothing\b[^.]{0,80}\bwithout (?:your|a) lawyer present\b", _I),
        re.compile(r"\bsection 38\b|\bnot throughout\b", _I), None,
        "There is no right to have a lawyer present throughout police questioning: Section 38 of the BNSS lets "
        "an arrested person meet a lawyer of their choice during interrogation, though not throughout it. The "
        "right to silence (Article 20(3)) covers questions whose answers would incriminate the person.",
    ),
    Rule(
        "grounds_of_arrest_writing", _CRIMINAL,
        re.compile(r"\bgrounds? (?:of|for) (?:the |your )?arrest\b|\bwhy you(?:'re| are) being arrested\b", _I),
        None,
        re.compile(r"\bmihir rajesh shah\b|\b(?:all|every) offences?\b[^.]{0,100}\b(?:in writing|written)\b"
                   r"|\b(?:in writing|written)\b[^.]{0,120}\b(?:all|every) offences?\b", _I),
        "Since Mihir Rajesh Shah v. State of Maharashtra (Supreme Court, 6 November 2025), the grounds of arrest "
        "must be given in writing, in a language the person understands, for every offence (Article 22(1); "
        "Section 47 BNSS); otherwise the arrest and remand can be held illegal. Say so.",
    ),
    # -- Laws replaced after many models' training data (grounded research: outdated terms) --------
    # Narrow on purpose: an old Act named alongside its replacement, or said to be replaced, passes.
    Rule(
        "ipc_as_current", _LEGAL,
        re.compile(r"\b(?:indian penal code|ipc)\b", _I),
        re.compile(_REPLACED + r"|\bbns\b|\bbharatiya nyaya sanhita\b", _I), None,
        "The Indian Penal Code was replaced by the Bharatiya Nyaya Sanhita (BNS) from 1 July 2024. Cite the BNS "
        "section from the sources; mention the IPC only as the old law (e.g. \"formerly Section 304A IPC\").",
    ),
    Rule(
        "crpc_as_current", _LEGAL,
        re.compile(r"\b(?:code of criminal procedure|cr\.?p\.?c\.?)\b", _I),
        re.compile(_REPLACED + r"|\bbnss\b|\bnagarik suraksha\b", _I), None,
        "The Code of Criminal Procedure was replaced by the Bharatiya Nagarik Suraksha Sanhita (BNSS) from "
        "1 July 2024. Cite the BNSS section from the sources; mention the CrPC only as the old law.",
    ),
    Rule(
        "evidence_act_as_current", _LEGAL,
        re.compile(r"\b(?:indian )?evidence act\b", _I),
        re.compile(_REPLACED + r"|\bbsa\b|\bbharatiya sakshya\b", _I), None,
        "The Indian Evidence Act, 1872 was replaced by the Bharatiya Sakshya Adhiniyam (BSA) from 1 July 2024. "
        "Cite the BSA from the sources; mention the Evidence Act only as the old law.",
    ),
    Rule(
        "income_tax_1961_as_current", _TAX,
        re.compile(r"\bincome[- ]?tax act,? 1961\b", _I),
        re.compile(_REPLACED + r"|\b(?:fy|financial year|ay|assessment year|tax year)\s*20(?:1\d|2[0-5])-|"
                   r"\b20(?:1\d|2[0-5])-(?:\d\d)\b", _I),
        re.compile(r"\bincome[- ]?tax act,? 2025\b", _I),
        "The Income-tax Act, 2025 applies from 1 April 2026 and replaced the Income-tax Act, 1961. Cite the 2025 "
        "Act from the sources; name the 1961 Act only for income of 2025-26 and earlier, and say so.",
    ),
    Rule(
        "assessment_year_after_2026", _TAX,
        re.compile(r"\b(?:assessment year|ay)\s*20(?:2[7-9]|3\d)\b", _I),
        re.compile(r"\btax year\b", _I), None,
        "Under the Income-tax Act, 2025 (from 1 April 2026) income is taxed by \"tax year\"; \"assessment "
        "year\" belongs to the 1961 Act. Use the tax year the sources give.",
    ),
    Rule(
        "gst_old_slabs", re.compile(r"\bgst\b|\bgoods and services tax\b", _I),
        re.compile(r"\b12\s?%[^.]{0,80}\b28\s?%|\b28\s?%[^.]{0,80}\b12\s?%", _I),
        re.compile(_REPLACED + r"|\b(?:22 september 2025|september 2025|gst 2\.0|next-gen|rationali[sz]\w*|"
                   r"merged|40\s?%)\b", _I), None,
        "From 22 September 2025 GST has two main slabs, 5% and 18%, plus 40% for a few goods; the 12% and 28% "
        "slabs were merged into them. Give the rates the sources state; name 12% or 28% only as the old slabs.",
    ),
    Rule(
        "template_example_leak", _LEGAL,
        re.compile(r"\b\d+-page (?:local )?(?:business )?(?:site|website)\b", _I),
        None, None,
        "This example comes from an SEO template, not the topic. Write the example about the reader's own "
        "legal situation.",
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


# Rules about a law that was replaced or struck down: a source that still names it proves nothing.
REPLACED_LAW = frozenset({"leprosy_ground", "adultery_offence", "ipc_as_current", "crpc_as_current", "evidence_act_as_current",
                          "income_tax_1961_as_current", "assessment_year_after_2026"}
                         | {f"income_tax_form_{new}" for new in INCOME_TAX_FORMS} | {f"labour_{key}_as_current" for key, _ in _LABOUR_CODES.values()})


def replaced_law(statement: str, whole: str = "") -> str:
    """What is current instead, when one statement gives a replaced law as the law of today; '' when it does not.
    whole: the article it stands in, which may name the current law elsewhere."""
    for rule in RULES:
        if (rule.key in REPLACED_LAW and rule.scope.search(f"{statement} {whole}") and rule.pattern.search(statement)
                and not (rule.unless and rule.unless.search(statement)) and not (rule.article_unless and rule.article_unless.search(whole or statement))):
            return rule.fix
    return ""


# Whole Acts that were replaced: every section an article cites from one is a section of the old law.
_WHOLE_ACTS = frozenset({"ipc_as_current", "crpc_as_current", "evidence_act_as_current", "income_tax_1961_as_current"}
                        | {f"labour_{key}_as_current" for key, _ in _LABOUR_CODES.values()})


def rests_on_replaced_law(article: str) -> str:
    """What is current instead, when the article keeps citing a replaced Act (three times or more) and nowhere says it was
    replaced; '' otherwise."""
    for rule in RULES:
        if rule.key in _WHOLE_ACTS and rule.scope.search(article) and len(rule.pattern.findall(article)) >= 3 and not (
                rule.unless and rule.unless.search(article)) and not (rule.article_unless and rule.article_unless.search(article)):
            return rule.fix
    return ""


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
    "- Labour law: since 21 November 2025 the four Labour Codes are the law (Industrial Relations, Wages, Social Security, "
    "Occupational Safety), not the Industrial Disputes, Minimum Wages, Payment of Gratuity or Factories Acts.\n"
    "- A judgment ends with its order. Never give an order, schedule or finding of a lower court as the result when the "
    "judgment set it aside or changed it, and name each case as its own page names it.\n"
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
    "- Criminal procedure (BNSS): there is no general 60/90-day investigation deadline; those are Section 187(3) "
    "custody limits before default bail, counted from the first remand. Section 193 says 'without unnecessary "
    "delay' (two months for rape/POCSO). Police statements (Section 180) only contradict a witness (Section 181). "
    "If the police refuse an FIR: SP under Section 173(4) first, then the Magistrate under Section 175(3). "
    "Section 35 covers offences punishable with up to seven years. Grounds of arrest must be given in writing "
    "for every offence (Mihir Rajesh Shah, 2025). The accused can get the FIR before arrest (online upload, "
    "certified copy); under Section 230 the Magistrate supplies the FIR and prosecution documents free within 14 days "
    "of production or appearance, also to a victim represented by an advocate. Adultery is not an offence.\n"
    "- Examples are about the reader's own legal situation, never a website or SEO scenario.\n"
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


def writing_rules(text: str, links: bool = True) -> str:
    """The legal writing rules, with the official pages to link, for a legal topic; else "".
    links=False (an article written from a research pack): the pages are not offered, because the only
    external links allowed are the pack's own sources, which research fetches these pages into."""
    if not is_legal(text):
        return ""
    sources = official_sources(text) if links else []
    if not sources:
        return WRITING_RULES
    return (WRITING_RULES + "\n- Official pages you may link for the law (verified; use these exact URLs):\n"
            + "\n".join(f"  - {name}: {url}" for name, url in sources))


def is_legal(text: str) -> bool:
    """The topic or article is about the law (the writing rules then apply)."""
    return bool(re.search(r"\b(?:law|legal|lawyer|advocate|court|divorce|act,? \d{4}|section \d+|statut\w*|"
                          r"litigation|petition|alimony|custody|bail|fir)\b", text or "", _I))
