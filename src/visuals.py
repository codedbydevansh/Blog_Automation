"""In-article visuals: tables and rendered graphics.

Tables are written by the model as plain HTML inside the article. Graphics
are described by the model as a small spec (VisualSpec) and drawn here (one
drawing gives an SVG and a WebP: svg_graphics.py), so they are exact, cheap, text-sharp and never contain invented data:

- "flow":       a numbered sequence of 3-7 steps (processes, workflows)
- "timeline":   3-7 phases or time slots, each with what happens
- "checklist":  3-8 items to tick off, each with a short why
- "comparison": 2-7 paired rows under two headings (before/after, myth/fact, do/don't)
- "cards":      2-6 key points as a grid of cards
- "rating":     2-8 items scored 1-5 (editorial ratings such as risk or effort;
                labelled as a rating, never presented as measured data)
- "bar":        2-8 amounts compared as a bar chart (fees, durations, limits...)
- "donut":      2-6 shares of a whole as a donut chart with a legend
- "stats":      2-4 key figures shown big, each with what it means

Data graphics (bar, donut, stats) are only kept when every number they show
is also stated in the article text (data_backed), so a chart can never carry
a figure the reader cannot find, and check, in the article itself.

Graphics are designed 680 px wide with no text under 25 px, and exported at twice
that. A content column is 650-760 px wide on a desktop and about 328 px on a 360 px
phone, where the smallest text still shows at 12 px.

Colours and layouts come from the article's design (design.py), so posts
in a row look different from each other.

The model marks where each graphic goes with a placeholder paragraph,
[[visual:<id>]]. The pipeline renders each spec, uploads it to the Media
Library with an SEO file name, alt text, title and caption, and swaps the
placeholder for a <figure>. A graphic that cannot be rendered or uploaded is
skipped (its placeholder removed); the article still ships.
"""

from __future__ import annotations

import html as html_lib
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from svg_graphics import SCALE, Canvas, Font

MIN_VISUALS = 2      # tables or graphics per article (about one for every second section)
MAX_GRAPHICS = 5
ALT_MAX = 125

PLACEHOLDER_RE = re.compile(r"\[\[\s*visual\s*:\s*([A-Za-z0-9_-]{1,40})\s*\]\]", re.IGNORECASE)
_PLACEHOLDER_BLOCK_RE = re.compile(
    r"<p>\s*\[\[\s*visual\s*:\s*([A-Za-z0-9_-]{1,40})\s*\]\]\s*</p>|\[\[\s*visual\s*:\s*([A-Za-z0-9_-]{1,40})\s*\]\]",
    re.IGNORECASE,
)
_TABLE_RE = re.compile(r"<table\b.*?</table>", re.IGNORECASE | re.DOTALL)


KIND_HELP = (
    "'flow' (3-7 ordered steps), 'timeline' (3-7 phases or time slots), 'checklist' (3-8 items to tick off), "
    "'comparison' (2-7 paired rows under two column headings), 'cards' (2-6 key points) or "
    "'rating' (2-8 items scored 1-5), 'bar' (2-8 amounts compared, value + unit), "
    "'donut' (2-6 shares of a whole) or 'stats' (2-4 key figures)"
)
ITEM_RANGE = {"flow": (3, 7), "timeline": (3, 7), "checklist": (3, 8), "comparison": (2, 7), "cards": (2, 6),
              "rating": (2, 8), "bar": (2, 8), "donut": (2, 6), "stats": (2, 4)}
SUFFIX = {"flow": "diagram", "timeline": "timeline", "checklist": "checklist", "comparison": "comparison",
          "cards": "infographic", "rating": "chart", "bar": "bar-chart", "donut": "chart", "stats": "key-figures"}
DATA_KINDS = {"bar", "donut", "stats"}
_CURRENCY = {"₹", "$", "€", "£", "Rs", "Rs.", "INR", "USD"}


class VisualItem(BaseModel):
    label: str = Field(..., description="Step, phase, item or point, 1-5 words (comparison: the left cell; "
                       "stats: the figure itself as written in the article, e.g. '60 days')")
    detail: str = Field(default="", description="One short line (comparison: the right cell; stats: what the figure means)")
    value: float | None = Field(default=None, description="rating: score from 1 to 5; bar/donut: the amount, "
                                "exactly as stated in the article")


class VisualSpec(BaseModel):
    id: str = Field(..., description="Short id used in the [[visual:id]] placeholder, e.g. review-flow")
    kind: Literal["flow", "rating", "checklist", "timeline", "comparison", "cards", "bar", "donut", "stats"] = Field(
        ..., description=KIND_HELP)
    title: str = Field(..., description="Heading drawn on the graphic, under 60 characters")
    purpose: str = Field(default="", description="Why this visual helps the reader (not shown)")
    filename: str = Field(default="", description="3-6 descriptive keywords for the file name, focus keyword first")
    alt_text: str = Field(..., description="What the graphic shows, under 125 characters, no keyword stuffing")
    caption: str = Field(default="", description="One short caption shown under the graphic")
    scale_label: str = Field(default="", description="rating: what the score means, e.g. 'Risk (1 = low, 5 = high)'")
    columns: list[str] = Field(default_factory=list, description="comparison: the two headings, e.g. ['Myth', 'Fact']")
    unit: str = Field(default="", description="bar/donut: unit of the values, e.g. '%', 'days', '₹'")
    source: str = Field(default="", description="bar/donut/stats: where the figures come from, e.g. 'Section 125 CrPC'")
    items: list[VisualItem] = Field(default_factory=list)
    # Set by the pipeline from the article's design, not by the writer.
    theme: str = ""
    layout: str = ""

    @field_validator("id")
    @classmethod
    def clean_id(cls, v: str) -> str:
        v = re.sub(r"[^a-z0-9_-]+", "-", v.strip().lower()).strip("-")[:40]
        if not v:
            raise ValueError("visual id cannot be empty")
        return v


class VisualDraft(BaseModel):
    """What the writer returns for a graphic. Deliberately lenient: one bad
    graphic must never make the whole article fail to parse. usable_specs()
    turns drafts into VisualSpecs and drops what cannot be drawn honestly."""

    id: str = Field(default="", description="Short id used in the [[visual:id]] placeholder, e.g. review-flow")
    kind: str = Field(default="", description=KIND_HELP)
    title: str = Field(default="", description="Heading drawn on the graphic, under 60 characters")
    purpose: str = Field(default="", description="Why this graphic makes the point easier to grasp")
    filename: str = Field(default="", description="3-6 descriptive words for the file name, focus keyword first")
    alt_text: str = Field(default="", description="What the graphic shows, under 125 characters")
    caption: str = Field(default="", description="One short caption shown under the graphic")
    scale_label: str = Field(default="", description="rating only: what the score means, e.g. 'Risk (1 = low, 5 = high)'")
    columns: list[str] = Field(default_factory=list, description="comparison only: the two column headings")
    unit: str = Field(default="", description="bar/donut only: unit of the values, e.g. '%', 'days', '₹'")
    source: str = Field(default="", description="bar/donut/stats only: where the figures come from")
    items: list[VisualItem] = Field(default_factory=list, description="label + detail; rating: label + value 1-5; "
                                    "bar/donut: label + value; stats: label = the figure, detail = its meaning")


# Graphic kinds the current client does not want (clients.hidden_graphics), set per article.
_skipped: ContextVar[frozenset[str]] = ContextVar("skipped_graphic_kinds", default=frozenset())


@contextmanager
def skipping(kinds):
    """Inside it, graphics of these kinds are never planned (design.variety_block) or drawn."""
    token = _skipped.set(frozenset(str(k).strip().lower() for k in (kinds or ()) if str(k).strip()))
    try:
        yield
    finally:
        _skipped.reset(token)


# A rating shows the AI's own scores ("how badly each red flag hurts", 1 to 5). On a legal, medical, tax or money
# topic a reader takes them for facts, and no source backs them.
OPINION_KINDS = frozenset({"rating"})
_sensitive: ContextVar[bool] = ContextVar("sensitive_topic_graphics", default=False)


@contextmanager
def for_topic(*, sensitive: bool):
    """Inside it, a sensitive topic gets no graphic that shows the AI's own opinion as figures."""
    token = _sensitive.set(bool(sensitive))
    try:
        yield
    finally:
        _sensitive.reset(token)


def skipped_kinds() -> frozenset[str]:
    return _skipped.get() | (OPINION_KINDS if _sensitive.get() else frozenset())


_RATE_RE = re.compile(r"\b(?:a|an|per|each|every)\s+(hour|day|week|month|quarter|year)\b|\b(hourly|daily|weekly|monthly|quarterly|yearly|annual)", re.IGNORECASE)
_RATE_WORD = {"hourly": "hour", "daily": "day", "weekly": "week", "monthly": "month", "quarterly": "quarter", "yearly": "year", "annual": "year"}


def rate_units(items) -> set[str]:
    """The periods the items of a chart are counted in ("a week", "per month")."""
    found = [_RATE_RE.search(f"{i.label} {i.detail}") for i in items]
    return {(m[1] or _RATE_WORD[m[2].lower()]).lower() for m in found if m}


LIMIT_CONTEXT = 0.4


def limits_in_context(spec: VisualSpec, article_html: str) -> bool:
    """On a sensitive topic, every time limit a graphic shows is shown for the thing the article states it for. A timeline on
    enforcing visits had a step "Sixty-day disposal target"; the article gave those sixty days to maintenance applications.
    The best sentence with that limit must share enough of its words with the graphic, or the graphic goes."""
    if not _sensitive.get():
        return True
    around = _label_words(f"{spec.title} {spec.caption}")
    for item in spec.items:
        limits = _periods(f"{item.label} . {item.detail}")
        if not limits:
            continue
        mine = {w[:5] for w in around | _label_words(f"{item.label} {item.detail}")}
        best = 0.0
        for s in _sentences(article_html):
            theirs = {w[:5] for w in _label_words(s)}
            if theirs and limits & _periods(s):
                best = max(best, len(theirs & mine) / len(theirs))
        if best < LIMIT_CONTEXT:
            return False
    return True


def spoken_lines(spec: VisualSpec) -> list[str]:
    """What a graphic tells the reader, line by line: its title, each item, caption and alt text."""
    sep = " | " if spec.kind == "comparison" else ": "
    items = [i.label.strip() + (f"{sep}{i.detail.strip()}" if i.detail.strip() else "")
             + (f" ({i.value:g}{' ' + spec.unit if spec.unit else ''})" if i.value is not None else "") for i in spec.items]
    return [x for x in (spec.title.strip(), *items, spec.caption.strip(), spec.alt_text.strip()) if x]


def usable_specs(specs) -> list[VisualSpec]:
    """Specs that can be drawn honestly; malformed ones are dropped, not guessed at, and so
    are kinds the client does not want (skipping()): their placeholders are then removed."""
    out: list[VisualSpec] = []
    seen: set[str] = set()
    skipped = skipped_kinds()
    for raw in specs or []:
        try:
            if isinstance(raw, VisualSpec):
                spec = raw
            else:
                data = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
                data["kind"] = str(data.get("kind", "")).strip().lower()
                spec = VisualSpec.model_validate(data)
        except (ValueError, TypeError):
            continue
        items = [i for i in spec.items if i.label.strip()]
        if spec.kind in skipped:
            continue
        if spec.id in seen or not spec.title.strip() or not spec.alt_text.strip():
            continue
        low, high = ITEM_RANGE[spec.kind]
        if not low <= len(items) <= high:
            continue
        if spec.kind == "comparison" and (
            len([c for c in spec.columns if c.strip()]) != 2 or any(not i.detail.strip() for i in items)
        ):
            continue
        if spec.kind == "rating" and any(i.value is None or not 1 <= i.value <= 5 for i in items):
            continue
        if spec.kind in ("bar", "donut") and any(i.value is None or i.value <= 0 for i in items):
            continue
        if spec.kind == "stats" and not all(re.search(r"\d", i.label) for i in items):
            continue
        if spec.kind in ("bar", "donut") and len(rate_units(items)) > 1:
            continue        # "once a month" (1) drawn beside "three days a week" (3): the bars compare nothing
        seen.add(spec.id)
        out.append(spec.model_copy(update={"items": items, "alt_text": _cut(spec.alt_text, ALT_MAX)}))
        if len(out) >= MAX_GRAPHICS:
            break
    return out


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[float]:
    out = set()
    for m in _NUM_RE.findall(text or ""):
        try:
            out.add(float(m.replace(",", "")))
        except ValueError:
            continue
    return out


def spec_numbers(spec: VisualSpec) -> set[float]:
    """The numbers a data graphic shows (values, and the figures in stats labels)."""
    if spec.kind in ("bar", "donut"):
        return {float(i.value) for i in spec.items if i.value is not None}
    if spec.kind == "stats":
        return set().union(*(_numbers(i.label) for i in spec.items))
    return set()


_WORD_N = {w: n for n, w in enumerate(["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"], 1)} | {
    "fifteen": 15, "eighteen": 18, "twenty": 20, "thirty": 30, "forty-five": 45, "sixty": 60, "ninety": 90}
_N = rf"(\d{{1,4}}|{'|'.join(sorted(_WORD_N, key=len, reverse=True))})"
_TO = r"\s*(?:-|–|to|or|and)\s*"
_LONG_RE = re.compile(rf"\b{_N}(?:{_TO}{_N})?[\s-]*(day|week|month|year|hour|minute)s?\b", re.IGNORECASE)     # "2 to 3 weeks", "six-month"
_NTH_RE = re.compile(rf"\b(day|week|month|year)s?\s+{_N}(?:{_TO}{_N})?\b", re.IGNORECASE)                       # "Days 6-10", "Day 90"


def _periods(text: str) -> set[tuple[int, str]]:
    out: set[tuple[int, str]] = set()

    def add(unit: str, *numbers: str | None) -> None:
        out.update((_WORD_N.get(n.lower()) or int(n), unit.lower()) for n in numbers if n)
    for m in _LONG_RE.finditer(text):
        add(m[3], m[1], m[2])
    for m in _NTH_RE.finditer(text):
        if m[3] or (m[2].isdigit() and int(m[2]) >= 10):
            add(m[1], m[2], m[3])
    return out


def data_backed(spec: VisualSpec, article_text: str) -> bool:
    """True unless a data graphic shows a number the article text never states.

    Donut percentages are worked out from the values, so only the values themselves
    are checked. In a text graphic the periods are ("Days 6-10", "3 weeks"); "Week 1" and "Step 3" are only steps.
    """
    if spec.kind not in DATA_KINDS:
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", article_text or ""))
        return _periods(" . ".join([spec.title, *(f"{i.label} . {i.detail}" for i in spec.items)])) <= _periods(text)
    stated = _numbers(html_lib.unescape(re.sub(r"<[^>]+>", " ", article_text or "")))
    return spec_numbers(spec) <= stated


_BLOCK_END_RE = re.compile(r"</(p|li|h[1-6]|td|th|tr|figcaption|blockquote)>|<br\s*/?>", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_LABEL_WORD_RE = re.compile(r"[a-z][a-z0-9-]{2,}")
_STOP = {"the", "and", "for", "with", "per", "of", "a", "an", "to", "in", "on", "or", "your", "you", "its", "are"}


def _sentences(html: str) -> list[str]:
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", _BLOCK_END_RE.sub("\n", html or "")))
    return [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()]


def _label_words(text: str) -> set[str]:
    return {w.rstrip("s") for w in _LABEL_WORD_RE.findall(text.lower()) if w not in _STOP}


def _unit_numbers(sentence: str, unit: str) -> set[float]:
    """Numbers in a sentence written with `unit` ('%', a currency sign or a word such as 'days');
    with no unit, every number that is not a year."""
    unit = (unit or "").strip()
    found: set[float] = set()
    for m in _NUM_RE.finditer(sentence):
        try:
            value = float(m.group().replace(",", ""))
        except ValueError:
            continue
        before, after = sentence[: m.start()].rstrip(), sentence[m.end():].lstrip()
        if not unit:
            ok = not (1900 <= value <= 2100 and float(value).is_integer())
        elif unit in ("%", "percent"):
            ok = after.startswith("%") or after.lower().startswith(("percent", "per cent"))
        elif unit in _CURRENCY:
            ok = any(before.endswith(c) for c in _CURRENCY)
        else:
            word = unit.lower().rstrip("s")
            ok = after.lower().startswith(word)
        if ok:
            found.add(value)
    return found


def rederive(spec: VisualSpec, article_html: str) -> VisualSpec | None:
    """A data graphic whose numbers the article no longer states (a revision changed them),
    with each wrong number replaced by the one the article now gives for that item.

    An item's number is taken only when the sentences naming that item hold exactly one
    number in the graphic's unit; otherwise None (the graphic is dropped as before)."""
    if spec.kind not in DATA_KINDS:
        return None
    stated = _numbers(html_lib.unescape(re.sub(r"<[^>]+>", " ", article_html or "")))
    sentences = _sentences(article_html)

    def candidates(about: str, unit: str) -> set[float]:
        words = _label_words(about)
        if not words:
            return set()
        need = max(1, (len(words) + 1) // 2)
        hits = [s for s in sentences if len(words & _label_words(s)) >= need]
        return set().union(*(_unit_numbers(s, unit) for s in hits)) if hits else set()

    items: list[VisualItem] = []
    for item in spec.items:
        if spec.kind in ("bar", "donut"):
            if item.value is not None and float(item.value) in stated:
                items.append(item)
                continue
            found = candidates(item.label, spec.unit)
            if len(found) != 1:
                return None
            items.append(item.model_copy(update={"value": found.pop()}))
        else:   # stats: the figure is the label ("60 days"), its meaning the detail
            if _numbers(item.label) <= stated:
                items.append(item)
                continue
            m = _NUM_RE.search(item.label)
            if not m:
                return None
            rest = item.label[m.end():].strip()
            prefix = item.label[: m.start()].strip()
            unit = prefix if prefix in _CURRENCY else (rest.split()[0] if rest else "")
            found = candidates(item.detail, unit)
            if len(found) != 1:
                return None
            new = found.pop()
            text = f"{int(new):,}" if float(new).is_integer() else f"{new:g}"
            items.append(item.model_copy(update={"label": item.label[: m.start()] + text + item.label[m.end():]}))
    fixed = spec.model_copy(update={"items": items})
    return fixed if data_backed(fixed, article_html) else None


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit + 1].rsplit(" ", 1)[0].rstrip(",;:-")


def placeholder_ids(html: str) -> list[str]:
    return [m.lower() for m in PLACEHOLDER_RE.findall(html or "")]


def strip_placeholders(html: str) -> str:
    return _PLACEHOLDER_BLOCK_RE.sub("", html or "")


def table_count(html: str) -> int:
    return len(_TABLE_RE.findall(html or ""))


def tables_without_header(html: str) -> int:
    return sum(1 for t in _TABLE_RE.findall(html or "") if "<th" not in t.lower())


def figure_html(url: str, alt: str, caption: str, width: int, height: int, media_id: int | None = None) -> str:
    """media_id: WordPress reads it from the class wp-image-N to add srcset, width and height."""
    esc = html_lib.escape
    known = f' class="wp-image-{int(media_id)}"' if media_id else ""
    cap = f"<figcaption>{esc(caption)}</figcaption>" if caption.strip() else ""
    return (
        f'<figure><img src="{esc(url, quote=True)}" alt="{esc(alt, quote=True)}" '
        f'width="{int(width)}" height="{int(height)}"{known} loading="lazy" />{cap}</figure>'
    )


def insert_figures(html: str, figures: dict[str, str]) -> str:
    """Swap each placeholder for its <figure>; placeholders without one are removed."""

    def repl(m: re.Match) -> str:
        vid = (m.group(1) or m.group(2) or "").lower()
        return figures.get(vid, "")

    return _PLACEHOLDER_BLOCK_RE.sub(repl, html or "")


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
WIDTH = 680        # see the module docstring
MIN_TEXT = 25      # 25 px of 680 is 12 px in the 328 px column of a 360 px phone
_M = 30            # side margin
_BG = (255, 255, 255)
_INK = (31, 41, 55)
_MUTED = (71, 85, 105)   # darker than before: detail text must read at a glance
_TRACK = (226, 232, 240)
_WHITE = (255, 255, 255)
_TITLE_SIZE, _TITLE_LINE = 38, 48


def _palette(spec: VisualSpec) -> dict:
    from design import theme

    return theme(spec.theme)


def _font(size: int, bold: bool = False) -> Font:
    return Font(max(size, MIN_TEXT), bold)


def _wrap(draw, text: str, font, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    line = ""
    for w in words:
        trial = f"{line} {w}".strip()
        if draw.textlength(trial, font=font) <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines or [""]


def _canvas(height: int) -> Canvas:
    return Canvas(WIDTH, height, _BG)


def _probe() -> type[Canvas]:
    """For measuring text before the height is known."""
    return Canvas


def _title_height(title: str) -> int:
    return _TITLE_LINE * len(_wrap(_probe(), title, _font(_TITLE_SIZE, bold=True), WIDTH - 2 * _M)) + 40


def _title_block(draw, title: str, y: int, pal: dict) -> int:
    f = _font(_TITLE_SIZE, bold=True)
    for line in _wrap(draw, title, f, WIDTH - 2 * _M):
        draw.text((_M, y), line, font=f, fill=_INK)
        y += _TITLE_LINE
    draw.rounded_rectangle((_M, y + 4, _M + 80, y + 12), radius=4, fill=pal["accent"])
    return y + 40


def _text_lines(draw, x: int, y: int, lines: list[str], font, fill, step: int) -> int:
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += step
    return y


def _check(draw, cx: int, cy: int, r: int, fill) -> None:
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill)
    w = max(3, r // 5)
    draw.line((cx - r * 0.45, cy + r * 0.02, cx - r * 0.1, cy + r * 0.38, cx + r * 0.5, cy - r * 0.35), fill=_WHITE, width=w, joint="curve")


def _arrow_down(draw, x: int, top: int, bottom: int, color) -> None:
    draw.line((x, top, x, bottom - 12), fill=color, width=4)
    draw.polygon(((x - 12, bottom - 14), (x + 12, bottom - 14), (x, bottom)), fill=color)


def render_flow(spec: VisualSpec) -> Canvas:
    """Numbered steps with arrows: boxes, or full-width bands."""
    if spec.layout == "horizontal":
        return _render_flow_banded(spec)
    pal = _palette(spec)
    label_f, detail_f, num_f = _font(30, bold=True), _font(26), _font(28, bold=True)
    pdraw = _probe()
    box_x, box_w = 100, WIDTH - 100 - _M
    blocks = []
    for item in spec.items:
        label = _wrap(pdraw, item.label, label_f, box_w - 48)
        detail = _wrap(pdraw, item.detail, detail_f, box_w - 48) if item.detail.strip() else []
        blocks.append((label, detail, 36 + 38 * len(label) + 34 * len(detail) + 20))
    gap = 56
    height = 50 + _title_height(spec.title) + sum(b[2] for b in blocks) + gap * (len(blocks) - 1) + 50
    draw = _canvas(height)
    y = _title_block(draw, spec.title, 50, pal)
    for n, (label, detail, h) in enumerate(blocks, 1):
        draw.rounded_rectangle((box_x, y, box_x + box_w, y + h), radius=18, fill=pal["soft"], outline=pal["accent"], width=3)
        cx, cy = _M + 30, y + h // 2
        draw.ellipse((cx - 30, cy - 30, cx + 30, cy + 30), fill=pal["accent"])
        draw.text((cx, cy), str(n), font=num_f, fill=_WHITE, anchor="mm")
        ty = _text_lines(draw, box_x + 24, y + 22, label, label_f, _INK, 38)
        _text_lines(draw, box_x + 24, ty + 4, detail, detail_f, _MUTED, 34)
        if n < len(blocks):
            _arrow_down(draw, box_x + box_w // 2, y + h + 8, y + h + gap - 8, pal["accent"])
        y += h + gap
    return draw


def _render_flow_banded(spec: VisualSpec) -> Canvas:
    """The second look for a flow: full-width steps, each under a numbered band. (Boxes side by
    side would be about 100 px wide on a phone.)"""
    pal = _palette(spec)
    label_f, detail_f = _font(28, bold=True), _font(26)
    pdraw = _probe()
    inner = WIDTH - 2 * _M - 40
    rows = []
    for n, item in enumerate(spec.items, 1):
        label = _wrap(pdraw, f"{n}. {item.label}", label_f, inner)
        detail = _wrap(pdraw, item.detail, detail_f, inner) if item.detail.strip() else []
        head = 24 + 36 * len(label)
        rows.append((label, detail, head, head + (34 * len(detail) + 28 if detail else 0)))
    gap = 40
    height = 50 + _title_height(spec.title) + sum(r[3] for r in rows) + gap * (len(rows) - 1) + 50
    draw = _canvas(height)
    y = _title_block(draw, spec.title, 50, pal)
    for n, (label, detail, head, h) in enumerate(rows, 1):
        draw.rounded_rectangle((_M, y, WIDTH - _M, y + h), radius=14, fill=pal["soft"])
        draw.rounded_rectangle((_M, y, WIDTH - _M, y + head), radius=14, fill=pal["accent"])
        _text_lines(draw, _M + 20, y + 12, label, label_f, _WHITE, 36)
        _text_lines(draw, _M + 20, y + head + 12, detail, detail_f, _INK, 34)
        if n < len(rows):
            _arrow_down(draw, WIDTH // 2, y + h + 6, y + h + gap - 6, pal["accent"])
        y += h + gap
    return draw


def render_timeline(spec: VisualSpec) -> Canvas:
    """Phases down a vertical line: time/phase on the left, what happens on the right."""
    pal = _palette(spec)
    label_f, detail_f = _font(26, bold=True), _font(26)
    pdraw = _probe()
    line_x, label_w, text_x = 204, 144, 238
    rows = []
    for item in spec.items:
        label = _wrap(pdraw, item.label, label_f, label_w)
        detail = _wrap(pdraw, item.detail, detail_f, WIDTH - text_x - _M) if item.detail.strip() else []
        rows.append((label, detail, max(36 * len(label), 35 * len(detail)) + 48))
    top = 50 + _title_height(spec.title)
    height = top + sum(r[2] for r in rows) + 40
    draw = _canvas(height)
    _title_block(draw, spec.title, 50, pal)
    y = top
    first_dot = y + 18
    last_dot = first_dot + sum(r[2] for r in rows[:-1])
    draw.line((line_x, first_dot, line_x, last_dot), fill=pal["soft"], width=8)
    for label, detail, h in rows:
        ly = y + 4
        for line in label:
            draw.text((line_x - 28, ly), line, font=label_f, fill=pal["accent"], anchor="ra")
            ly += 36
        draw.ellipse((line_x - 16, y + 2, line_x + 16, y + 34), fill=pal["accent"], outline=_WHITE, width=5)
        _text_lines(draw, text_x, y + 4, detail, detail_f, _INK, 35)
        y += h
    return draw


def render_checklist(spec: VisualSpec) -> Canvas:
    """Items to tick off, each with a check mark and a short why."""
    pal = _palette(spec)
    label_f, detail_f = _font(30, bold=True), _font(26)
    pdraw = _probe()
    text_x, text_w = 100, WIDTH - 100 - _M - 20
    rows = []
    for item in spec.items:
        label = _wrap(pdraw, item.label, label_f, text_w)
        detail = _wrap(pdraw, item.detail, detail_f, text_w) if item.detail.strip() else []
        rows.append((label, detail, 40 + 38 * len(label) + 34 * len(detail)))
    gap = 14
    top = 50 + _title_height(spec.title)
    height = top + sum(r[2] for r in rows) + gap * (len(rows) - 1) + 50
    draw = _canvas(height)
    _title_block(draw, spec.title, 50, pal)
    y = top
    for n, (label, detail, h) in enumerate(rows):
        if n % 2 == 0:
            draw.rounded_rectangle((_M, y, WIDTH - _M, y + h), radius=14, fill=pal["soft"])
        else:
            draw.rounded_rectangle((_M, y, WIDTH - _M, y + h), radius=14, outline=pal["soft"], width=3)
        _check(draw, _M + 36, y + 20 + 18, 22, pal["accent"])
        ty = _text_lines(draw, text_x, y + 20, label, label_f, _INK, 38)
        _text_lines(draw, text_x, ty + 2, detail, detail_f, _MUTED, 34)
        y += h + gap
    return draw


def render_comparison(spec: VisualSpec) -> Canvas:
    """Two headed columns of paired rows (before/after, myth/fact, do/don't)."""
    pal = _palette(spec)
    head_f, cell_f = _font(28, bold=True), _font(26)
    pdraw = _probe()
    col_w, gutter = (WIDTH - 2 * _M - 16) // 2, 16
    lx, rx = _M, _M + col_w + gutter
    rows = []
    for item in spec.items:
        left = _wrap(pdraw, item.label, cell_f, col_w - 32)
        right = _wrap(pdraw, item.detail, cell_f, col_w - 32)
        rows.append((left, right, 36 + 34 * max(len(left), len(right))))
    head_h, gap = 64, 12
    top = 50 + _title_height(spec.title)
    height = top + head_h + gap + sum(r[2] for r in rows) + gap * (len(rows) - 1) + 50
    draw = _canvas(height)
    _title_block(draw, spec.title, 50, pal)
    y = top
    for x, text, color in ((lx, spec.columns[0], pal["alt"]), (rx, spec.columns[1], pal["accent"])):
        draw.rounded_rectangle((x, y, x + col_w, y + head_h), radius=14, fill=color)
        draw.text((x + col_w // 2, y + head_h // 2), text.strip(), font=head_f, fill=_WHITE, anchor="mm")
    y += head_h + gap
    for left, right, h in rows:
        draw.rounded_rectangle((lx, y, lx + col_w, y + h), radius=12, fill=pal["alt_soft"])
        draw.rounded_rectangle((rx, y, rx + col_w, y + h), radius=12, fill=pal["soft"])
        _text_lines(draw, lx + 16, y + 18, left, cell_f, _INK, 34)
        _text_lines(draw, rx + 16, y + 18, right, cell_f, _INK, 34)
        y += h + gap
    return draw


def render_cards(spec: VisualSpec) -> Canvas:
    """Key points as numbered cards: a grid, or a stacked list."""
    pal = _palette(spec)
    label_f, detail_f, num_f = _font(30, bold=True), _font(26), _font(24, bold=True)
    n = len(spec.items)
    # Two columns at most: a third column leaves too little width to read. Three cards stack.
    cols = 1 if spec.layout == "list" or n == 3 else 2
    gap = 24
    card_w = (WIDTH - 2 * _M - gap * (cols - 1)) // cols
    pdraw = _probe()
    text_x_off = 92 if cols == 1 else 20
    text_w = card_w - text_x_off - 20
    cards = []
    for item in spec.items:
        label = _wrap(pdraw, item.label, label_f, text_w)
        detail = _wrap(pdraw, item.detail, detail_f, text_w) if item.detail.strip() else []
        lead = 36 if cols == 1 else 100
        cards.append((label, detail, lead + 38 * len(label) + 34 * len(detail) + 30))
    row_heights = [max(c[2] for c in cards[i:i + cols]) for i in range(0, n, cols)]
    top = 50 + _title_height(spec.title)
    height = top + sum(row_heights) + gap * (len(row_heights) - 1) + 50
    draw = _canvas(height)
    _title_block(draw, spec.title, 50, pal)
    y = top
    for r, row_h in enumerate(row_heights):
        for c, (label, detail, _) in enumerate(cards[r * cols:(r + 1) * cols]):
            x = _M + c * (card_w + gap)
            num = r * cols + c + 1
            draw.rounded_rectangle((x, y, x + card_w, y + row_h), radius=18, fill=pal["soft"])
            if cols == 1:
                draw.rounded_rectangle((x, y, x + 10, y + row_h), radius=5, fill=pal["accent"])
                cx, cy, ty = x + 56, y + 36 + 18, y + 36
            else:
                draw.rounded_rectangle((x, y, x + card_w, y + 10), radius=5, fill=pal["accent"])
                cx, cy, ty = x + 52, y + 56, y + 100
            draw.ellipse((cx - 24, cy - 24, cx + 24, cy + 24), fill=pal["accent"])
            draw.text((cx, cy), str(num), font=num_f, fill=_WHITE, anchor="mm")
            ty = _text_lines(draw, x + text_x_off, ty, label, label_f, _INK, 38)
            _text_lines(draw, x + text_x_off, ty + 2, detail, detail_f, _MUTED, 34)
        y += row_h + gap
    return draw


def render_rating(spec: VisualSpec) -> Canvas:
    """Items scored on a labelled 1-5 scale: the label, then a bar or five dots under it."""
    pal = _palette(spec)
    label_f, val_f, note_f = _font(28, bold=True), _font(28, bold=True), _font(25)
    pdraw = _probe()
    bar_w = WIDTH - 2 * _M - 90
    rows = [(_wrap(pdraw, i.label, label_f, WIDTH - 2 * _M), float(i.value or 0)) for i in spec.items]
    note = spec.scale_label.strip() or "Score from 1 (low) to 5 (high)"
    notes = _wrap(pdraw, f"{note}. Editorial rating, not measured data.", note_f, WIDTH - 2 * _M)
    height = 50 + _title_height(spec.title) + sum(36 * len(lines) + 68 for lines, _ in rows) + 32 * len(notes) + 40
    draw = _canvas(height)
    y = _title_block(draw, spec.title, 50, pal)
    for lines, value in rows:
        y = _text_lines(draw, _M, y, lines, label_f, _INK, 36) + 4
        if spec.layout == "dots":
            for d in range(5):
                x = _M + d * 60
                draw.ellipse((x, y, x + 36, y + 36), fill=pal["accent"] if d + 1 <= round(value) else _TRACK)
        else:
            draw.rounded_rectangle((_M, y + 2, _M + bar_w, y + 34), radius=12, fill=_TRACK)
            draw.rounded_rectangle((_M, y + 2, _M + max(24, int(bar_w * value / 5)), y + 34), radius=12, fill=pal["accent"])
        draw.text((WIDTH - _M, y + 18), f"{value:g}/5", font=val_f, fill=_INK, anchor="rm")
        y += 64
    _text_lines(draw, _M, y + 8, notes, note_f, _MUTED, 32)
    return draw


def _fmt(value: float) -> str:
    """1234567 -> '1,234,567'; 12.50 -> '12.5'."""
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _with_unit(value: float, unit: str) -> str:
    unit = unit.strip()
    if not unit:
        return _fmt(value)
    if unit in _CURRENCY:
        return f"{unit}{_fmt(value)}" if len(unit) == 1 else f"{unit} {_fmt(value)}"
    return f"{_fmt(value)}{unit}" if unit == "%" else f"{_fmt(value)} {unit}"


def _mix(a, b, t: float):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def _series_colors(pal: dict, n: int) -> list:
    """n clearly different colours from the theme: accent, alt, then darker/lighter shades of each."""
    # Light tints before dark shades: a dark theme colour (slate) mixed with ink would look the same.
    base = [pal["accent"], pal["alt"], _mix(pal["accent"], _WHITE, 0.55), _mix(pal["alt"], _WHITE, 0.5),
            _mix(pal["alt"], _INK, 0.45), _mix(pal["accent"], _WHITE, 0.8)]
    return base[:n]


def _source_line(draw, spec: VisualSpec, y: int) -> int:
    if spec.source.strip():
        f = _font(22)
        for line in _wrap(draw, f"Source: {spec.source.strip()}", f, WIDTH - 2 * _M)[:2]:
            draw.text((_M, y), line, font=f, fill=_MUTED)
            y += 30
    return y


def _source_height(spec: VisualSpec) -> int:
    if not spec.source.strip():
        return 0
    return 30 * len(_wrap(_probe(), f"Source: {spec.source.strip()}", _font(22), WIDTH - 2 * _M)[:2]) + 10


def render_bar(spec: VisualSpec) -> Canvas:
    """Amounts compared as horizontal bars: the label, then the bar with its value and unit."""
    pal = _palette(spec)
    label_f, val_f = _font(26, bold=True), _font(28, bold=True)
    pdraw = _probe()
    rows = [(_wrap(pdraw, i.label, label_f, WIDTH - 2 * _M), float(i.value or 0)) for i in spec.items]
    value_w = max(pdraw.textlength(_with_unit(v, spec.unit), font=val_f) for _, v in rows) + 16
    bar_w = max(200, WIDTH - 2 * _M - int(value_w))
    height = 50 + _title_height(spec.title) + sum(34 * len(lines) + 66 for lines, _ in rows) + 20 + _source_height(spec) + 30
    draw = _canvas(height)
    y = _title_block(draw, spec.title, 50, pal)
    peak = max(v for _, v in rows) or 1
    for lines, value in rows:
        y = _text_lines(draw, _M, y, lines, label_f, _INK, 34) + 4
        draw.rounded_rectangle((_M, y, _M + bar_w, y + 38), radius=10, fill=_TRACK)
        draw.rounded_rectangle((_M, y, _M + max(20, int(bar_w * value / peak)), y + 38), radius=10, fill=pal["accent"])
        draw.text((WIDTH - _M, y + 19), _with_unit(value, spec.unit), font=val_f, fill=_INK, anchor="rm")
        y += 62
    _source_line(draw, spec, y + 10)
    return draw


def render_donut(spec: VisualSpec) -> Canvas:
    """Shares of a whole: a donut with the largest share in the middle, and a legend with percentages."""
    pal = _palette(spec)
    colors = _series_colors(pal, len(spec.items))
    values = [float(i.value or 0) for i in spec.items]
    total = sum(values) or 1
    leg_f, pct_f, big_f, small_f = _font(26, bold=True), _font(26), _font(44, bold=True), _font(20)
    pdraw = _probe()
    size, cx0 = 230, _M
    leg_x = cx0 + size + 34
    leg_w = WIDTH - leg_x - _M
    legend = []
    for item, value in zip(spec.items, values):
        lines = _wrap(pdraw, item.label, leg_f, leg_w - 44)
        legend.append((lines, value, 34 * len(lines) + 34 + 22))
    top = 50 + _title_height(spec.title)
    body = max(size, sum(h for *_, h in legend))
    height = top + body + 30 + _source_height(spec) + 30
    draw = _canvas(height)
    _title_block(draw, spec.title, 50, pal)
    dy = top + (body - size) // 2
    box = (cx0, dy, cx0 + size, dy + size)
    start = -90.0
    for value, color in zip(values, colors):
        sweep = 360.0 * value / total
        draw.pieslice(box, start, start + sweep, fill=color, outline=_WHITE, width=4)
        start += sweep
    hole = size * 0.31   # inner radius: a ring about a fifth of the chart wide
    c = (cx0 + size / 2, dy + size / 2)
    draw.ellipse((c[0] - hole, c[1] - hole, c[0] + hole, c[1] + hole), fill=_WHITE)
    lead = max(range(len(values)), key=values.__getitem__)
    draw.text((c[0], c[1] - 14), f"{round(100 * values[lead] / total)}%", font=big_f, fill=_INK, anchor="mm")
    draw.text((c[0], c[1] + 26), _cut(spec.items[lead].label, 10), font=small_f, fill=_MUTED, anchor="mm")
    y = top + (body - sum(h for *_, h in legend)) // 2
    for (lines, value, h), color in zip(legend, colors):
        draw.rounded_rectangle((leg_x, y + 4, leg_x + 28, y + 32), radius=6, fill=color)
        ty = _text_lines(draw, leg_x + 44, y, lines, leg_f, _INK, 34)
        pct = f"{round(100 * value / total)}%"
        shown = pct if spec.unit.strip() == "%" else f"{pct}  ({_with_unit(value, spec.unit)})"
        draw.text((leg_x + 44, ty), shown, font=pct_f, fill=_MUTED)
        y += h
    _source_line(draw, spec, top + body + 24)
    return draw


def render_stats(spec: VisualSpec) -> Canvas:
    """2-4 key figures shown big, each with a line on what it means."""
    pal = _palette(spec)
    n = len(spec.items)
    cols = 1 if n == 3 else 2      # three side by side would be too narrow on a phone
    gap = 24
    card_w = (WIDTH - 2 * _M - gap * (cols - 1)) // cols
    pdraw = _probe()
    big = 54 if cols <= 2 else 44
    while big > 30 and any(pdraw.textlength(i.label, font=_font(big, bold=True)) > card_w - 48 for i in spec.items):
        big -= 4
    big_f, detail_f = _font(big, bold=True), _font(25)
    cards = []
    for item in spec.items:
        figure = _wrap(pdraw, item.label, big_f, card_w - 48)
        detail = _wrap(pdraw, item.detail, detail_f, card_w - 48) if item.detail.strip() else []
        cards.append((figure, detail, 40 + int(big * 1.2) * len(figure) + 12 + 33 * len(detail) + 36))
    row_heights = [max(c[2] for c in cards[i:i + cols]) for i in range(0, n, cols)]
    top = 50 + _title_height(spec.title)
    height = top + sum(row_heights) + gap * (len(row_heights) - 1) + 30 + _source_height(spec) + 30
    draw = _canvas(height)
    _title_block(draw, spec.title, 50, pal)
    y = top
    for r, row_h in enumerate(row_heights):
        for c, (figure, detail, _) in enumerate(cards[r * cols:(r + 1) * cols]):
            x = _M + c * (card_w + gap)
            draw.rounded_rectangle((x, y, x + card_w, y + row_h), radius=18, fill=pal["soft"])
            draw.rounded_rectangle((x, y, x + 10, y + row_h), radius=5, fill=pal["accent"])
            ty = _text_lines(draw, x + 30, y + 36, figure, big_f, pal["accent"], int(big * 1.2))
            _text_lines(draw, x + 30, ty + 12, detail, detail_f, _INK, 33)
        y += row_h + gap
    _source_line(draw, spec, y - gap + 24)
    return draw


_RENDERERS = {
    "flow": render_flow, "timeline": render_timeline, "checklist": render_checklist,
    "comparison": render_comparison, "cards": render_cards, "rating": render_rating,
    "bar": render_bar, "donut": render_donut, "stats": render_stats,
}


def draw(spec: VisualSpec) -> Canvas:
    return _RENDERERS[spec.kind](spec)


def render(spec: VisualSpec) -> tuple[bytes, str, int, int]:
    """(webp bytes, mime, width, height): twice the design size (svg_graphics.SCALE)."""
    canvas = draw(spec)
    return canvas.webp(), "image/webp", canvas.width * SCALE, canvas.height * SCALE


def render_svg(spec: VisualSpec) -> tuple[bytes, str, int, int]:
    """The same drawing as an SVG file with a title and description for screen readers."""
    canvas = draw(spec)
    return canvas.svg(spec.title, spec.alt_text).encode(), "image/svg+xml", canvas.width, canvas.height


def alt_text(spec: VisualSpec) -> str:
    """The alt text; a chart's also states its main takeaway, when the writer left the figure out."""
    alt = spec.alt_text.strip()
    if spec.kind not in ("bar", "donut") or not spec.items:
        return alt
    top = max(spec.items, key=lambda i: float(i.value or 0))
    value = float(top.value or 0)
    if spec.kind == "donut":
        shown = f"{round(100 * value / (sum(float(i.value or 0) for i in spec.items) or 1))}%"
    else:
        shown = _with_unit(value, spec.unit)
    if value in _numbers(alt) or shown in alt:
        return alt
    takeaway = f"{'Largest share' if spec.kind == 'donut' else 'Highest'}: {top.label.strip()}, {shown}."
    lead = _cut(alt.rstrip(". "), max(20, ALT_MAX - len(takeaway) - 2))
    return f"{lead}. {takeaway}"[:ALT_MAX + 60]


def styled(spec: VisualSpec, design: dict | None) -> VisualSpec:
    """The spec with the article's colour theme and the layout for its kind."""
    design = design or {}
    layout = {
        "flow": design.get("flow_layout", ""),
        "rating": design.get("rating_layout", ""),
        "cards": design.get("card_layout", ""),
    }.get(spec.kind, "")
    return spec.model_copy(update={"theme": design.get("theme", ""), "layout": layout})


def file_slug(spec: VisualSpec, focus_keyword: str) -> str:
    """Keyword-first, hyphenated name: '<focus keyword> <descriptive words>'."""
    from seo import make_slug

    words = spec.filename.strip() or f"{focus_keyword} {spec.title}"
    if focus_keyword and not make_slug(words).startswith(make_slug(focus_keyword, max_words=3)):
        words = f"{focus_keyword} {words}"
    return make_slug(f"{words} {SUFFIX[spec.kind]}", max_chars=60, max_words=7)
