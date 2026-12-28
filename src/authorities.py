"""Authorities checklist and scope for legal articles (PLAN.md step 3).

The outline of a legal post lists the statute sections and leading cases the article must cover
(its "authorities checklist") and the scope: which laws, communities and states it covers and which
it leaves out. Both come from the research pack only. The quality gate then checks the article:
every checklist item must appear ("Authorities covered") and the scope must be stated ("Scope stated").

Plain dicts in and out, so saved plans and packs work without the pydantic models.
"""

from __future__ import annotations

import re
from typing import Any

MAX_ITEMS = 10

# Parties too common to identify a case on their own ("Union of India", "State of Kerala").
_GENERIC_PARTY = re.compile(r"^(?:the\s+)?(?:union of india|state of\b|govt\.?\b|government of\b|"
                            r"commissioner\b|ors?\.?$|anr\.?$)", re.IGNORECASE)
_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")
_SCOPE_PHRASE = re.compile(
    r"\b(?:does not|doesn't|do not|don't|will not)\s+(?:cover|apply|deal with|discuss)\b|\bonly\s+(?:covers?|applies|"
    r"deals with)\b|\bnot covered\b|\boutside (?:the )?scope\b|\bthis (?:guide|article|post) (?:covers|explains|"
    r"is about|deals with|focuses on)\b|\b(?:governed|covered) (?:instead )?by\b", re.IGNORECASE)


def _norm(text: str) -> str:
    text = (text or "").replace("’", "'").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip().lower()


def act_name(act: str) -> str:
    """'The Hindu Marriage Act, 1955' -> 'hindu marriage act' (how articles usually name it)."""
    act = re.sub(r"\(.*?\)", " ", act or "")
    act = re.sub(r",?\s*\b(1[89]\d\d|20\d\d)\b", " ", act)
    return _norm(act).removeprefix("the ").strip(" ,.")


def parties(name: str) -> list[str]:
    """The party names that identify a case, generic ones ("Union of India") left out."""
    name = re.sub(r"\(\s*\d{4}\s*\)", " ", name or "")
    sides = re.split(r"\s+(?:v\.?|vs\.?|versus)\s+", name, flags=re.IGNORECASE)
    out = []
    for side in sides[:2]:
        side = re.sub(r"\s*(?:&|and)\s+(?:ors?|anr)\.?$", "", side.strip(" ,."), flags=re.IGNORECASE)
        side = _norm(side)
        if side and len(side) >= 4 and not _GENERIC_PARTY.match(side):
            out.append(side)
    return out


def _case_key(name: str) -> str:
    p = parties(name)
    return p[0] if p else _norm(name)


def _year_of(item: dict) -> str:
    m = _YEAR.search(f"{item.get('cite') or ''} {item.get('name') or ''}")
    return m.group(1) if m else ""


def _source_text(src: dict) -> str:
    facts = " ".join(f"{f.get('fact', '')} {f.get('case', '')}" for f in src.get("facts") or [])
    return _norm(f"{src.get('title', '')} {facts} {src.get('text', '')}")


def _section_ok(text: str, section: str) -> bool:
    # "9 and 10" is two sections; "13(1)" ends in a bracket, so a word boundary after it never matches.
    parts = [p for p in re.split(r"\s*(?:,|&|\band\b)\s*", section.strip().lower()) if p]
    return bool(parts) and all(re.search(
        rf"\b(?:sections?|secs?\.?|s\.)\s*(?:\w+(?:\(\w+\))*\s*(?:,|&|and|or|to)\s*)*{re.escape(p)}(?![\w])", text, re.IGNORECASE) for p in parts)


def complete_checklist(items: list[dict], pack: dict | None) -> list[dict]:
    """The outline's checklist, kept to what the research pack holds, plus every Supreme Court judgment
    the pack found that the outline left out. An item the pack does not support is dropped."""
    from research import case_from_title  # lazy: research imports heavy modules

    sources = {s.get("id"): s for s in (pack or {}).get("sources") or []}
    texts = {sid: _source_text(s) for sid, s in sources.items()}
    out: list[dict] = []
    seen: set[str] = set()

    def keep(item: dict) -> None:
        key = (_case_key(item["name"]) if item["kind"] == "case"
               else f"{act_name(item['name'])} {item.get('cite', '').lower()}")
        if key and key not in seen and len(out) < MAX_ITEMS:
            seen.add(key)
            out.append(item)

    for raw in items or []:
        item = {k: " ".join(str(raw.get(k) or "").split())[:200] for k in ("kind", "name", "cite", "point", "source_id")}
        item["kind"] = item["kind"].lower()
        if item["kind"] not in ("case", "statute") or not item["name"]:
            continue
        if item["kind"] == "case":
            names = parties(item["name"])
            found = [sid for sid, t in texts.items() if names and any(p in t for p in names)]
        else:
            act = act_name(item["name"])
            found = [sid for sid, t in texts.items() if act and act in t]
        if not found:
            continue          # not in the pack: the article may not rely on it
        if item["source_id"] not in found:
            item["source_id"] = found[0]
        keep(item)
    for sid, src in sources.items():
        if src.get("authority") != "supreme_court":
            continue
        holdings = [f for f in src.get("facts") or [] if f.get("kind") in ("holding", "procedure")]
        name = case_from_title(src.get("title", "")) or next((f["case"] for f in holdings if f.get("case")), "")
        if not name:
            continue
        year = _YEAR.search(name) or _YEAR.search(next((f.get("year", "") for f in holdings), ""))
        name = re.sub(r"\s*\(\d{4}\)$", "", name)
        keep({"kind": "case", "name": name, "cite": year.group(1) if year else "",
              "point": (holdings[0]["fact"] if holdings else "")[:200], "source_id": sid})
    return out


def missing_authorities(article_text: str, items: list[dict]) -> list[str]:
    """Checklist items the article does not name: a case needs a party's name and its year, a statute its
    Act and section."""
    text = _norm(article_text)
    out = []
    for item in items or []:
        if item.get("kind") == "case":
            names = parties(item.get("name", ""))
            year = _year_of(item)
            if not (names and any(p in text for p in names) and (not year or year in text)):
                out.append(f"{item.get('name')}{f' ({year})' if year else ''}")
        elif item.get("kind") == "statute":
            act, section = act_name(item.get("name", "")), str(item.get("cite") or "").strip()
            section = re.sub(r"^(?:section|sec\.?|s\.)\s*", "", section, flags=re.IGNORECASE)
            if not (act and act in text and (not section or _section_ok(text, section))):
                out.append(f"{item.get('name')}{f', Section {section}' if section else ''}")
    return out


def _named(text: str, label: str) -> bool:
    name = act_name(label) or _norm(label)
    return bool(name) and name in text


def scope_problems(article_text: str, scope: dict | Any) -> list[str]:
    """What the article does not say about its scope: a covered law it never names, or no plain statement
    of what it leaves out."""
    if not scope:
        return []
    text = _norm(article_text)
    out = [f"never names {c}" for c in scope.get("covers") or [] if c.strip() and not _named(text, c)]
    not_covered = [n for n in scope.get("not_covered") or [] if n.strip()]
    if not_covered and not (any(_named(text, n) for n in not_covered) or _SCOPE_PHRASE.search(text)):
        out.append("does not say what it leaves out (" + "; ".join(not_covered[:4]) + ")")
    return out


def checklist_lines(items: list[dict], scope: dict | None) -> list[str]:
    """The checklist and scope for the outline the draft and revisions follow."""
    lines = []
    if items:
        lines.append("AUTHORITIES CHECKLIST (name every item in the article, credited correctly: a rule a court "
                     "laid down to that case, by name and year; a rule in an Act to its section. Never credit a "
                     "court's rule to the Act):")
        for it in items:
            ref = f" [{it['source_id']}]" if it.get("source_id") else ""
            cite = f", {it['cite']}" if it.get("cite") else ""
            lines.append(f"- {it['kind'].title()}: {it['name']}{cite}{ref}" + (f": {it['point']}" if it.get("point") else ""))
    if scope:
        parts = [("Covers", scope.get("covers")), ("Communities", scope.get("communities")),
                 ("States", scope.get("states")), ("Not covered", scope.get("not_covered"))]
        lines.append("SCOPE: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in parts if v))
        if scope.get("statement"):
            lines.append(f"- Say this plainly near the start: {scope['statement']}")
    return lines
