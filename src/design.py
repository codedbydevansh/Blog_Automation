"""Per-article design: so consecutive posts never look the same.

Each article gets a colour theme, graphic layouts, a table style and a
suggested table format. The choice avoids what the last few articles used
(remembered in a small JSON history file), and the outline stage is told
which graphic kinds were used recently so it picks different ones when the
content allows.
"""

from __future__ import annotations

import json
import logging
import os
import random
from pathlib import Path

logger = logging.getLogger("design")

# Colour themes for rendered graphics. accent = main colour, soft = tinted fill,
# alt = second colour for the other side of a comparison.
THEMES: dict[str, dict[str, tuple[int, int, int]]] = {
    "ocean":   {"accent": (37, 99, 235),  "soft": (219, 234, 254), "alt": (234, 88, 12),  "alt_soft": (255, 237, 213)},
    "forest":  {"accent": (5, 150, 105),  "soft": (209, 250, 229), "alt": (190, 18, 60),  "alt_soft": (255, 228, 230)},
    "violet":  {"accent": (124, 58, 237), "soft": (237, 233, 254), "alt": (217, 119, 6),  "alt_soft": (254, 243, 199)},
    "sunset":  {"accent": (234, 88, 12),  "soft": (255, 237, 213), "alt": (37, 99, 235),  "alt_soft": (219, 234, 254)},
    "teal":    {"accent": (13, 148, 136), "soft": (204, 251, 241), "alt": (219, 39, 119), "alt_soft": (252, 231, 243)},
    "berry":   {"accent": (190, 24, 93),  "soft": (252, 231, 243), "alt": (13, 148, 136), "alt_soft": (204, 251, 241)},
    "slate":   {"accent": (51, 65, 85),   "soft": (226, 232, 240), "alt": (202, 138, 4),  "alt_soft": (254, 249, 195)},
    "indigo":  {"accent": (67, 56, 202),  "soft": (224, 231, 255), "alt": (22, 163, 74),  "alt_soft": (220, 252, 231)},
}

FLOW_LAYOUTS = ("vertical", "horizontal")
RATING_LAYOUTS = ("bars", "dots")
CARD_LAYOUTS = ("grid", "list")
TABLE_STYLES = ("regular", "stripes")

GRAPHIC_KINDS = ("flow", "rating", "checklist", "timeline", "comparison", "cards", "bar", "donut", "stats")

# Table formats the writer can use; one is suggested per article, rotating.
TABLE_FORMATS = (
    "comparison table: options side by side across 3-5 criteria",
    "checklist table: item, why it matters, and a ✓ / ✗ or Yes / No column",
    "quick-reference table: term or tool, what it does, when to use it",
    "action plan table: step, time needed, expected result",
    "pros and cons table: option, pros, cons, best for",
    "do and don't table: situation, do this, avoid this",
    "before and after table: area, before, after",
)

HISTORY_KEEP = 12


def history_path() -> Path:
    raw = os.environ.get("DESIGN_HISTORY_PATH", "").strip()
    return Path(raw) if raw else Path(__file__).resolve().parent.parent / "logs" / "design_history.json"


def load_history(path: Path | None = None) -> list[dict]:
    path = path or history_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [d for d in data if isinstance(d, dict)][-HISTORY_KEEP:]
    except (OSError, ValueError):
        return []


def record(design: dict, graphic_kinds: list[str], path: Path | None = None) -> None:
    """Remember what this article used. Never raises: variety is nice-to-have."""
    path = path or history_path()
    entry = {**design, "graphic_kinds": list(graphic_kinds)}
    try:
        history = load_history(path) + [entry]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(history[-HISTORY_KEEP:], indent=1), encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not save design history: %s", exc)


def _least_recent(options, used: list[str], rng: random.Random) -> str:
    """An option not used recently; among equals, a random one."""
    def last_seen(opt: str) -> int:
        return max((i for i, u in enumerate(used) if u == opt), default=-1)

    oldest = min(last_seen(o) for o in options)
    return rng.choice([o for o in options if last_seen(o) == oldest])


def pick_design(history: list[dict] | None = None, seed: str | None = None) -> dict:
    history = load_history() if history is None else history
    rng = random.Random(seed)
    axes = {"theme": tuple(THEMES), "flow_layout": FLOW_LAYOUTS, "rating_layout": RATING_LAYOUTS,
            "card_layout": CARD_LAYOUTS, "table_style": TABLE_STYLES, "table_format": TABLE_FORMATS}
    return {k: _least_recent(opts, [h.get(k, "") for h in history], rng) for k, opts in axes.items()}


def recent_graphic_kinds(history: list[dict], last: int = 3) -> list[str]:
    kinds: list[str] = []
    for h in history[-last:]:
        kinds += [k for k in h.get("graphic_kinds", []) if k not in kinds]
    return kinds


def variety_block(design: dict, history: list[dict]) -> str:
    """Prompt lines telling the planner/writer what to vary this time."""
    import visuals

    skipped = sorted(visuals.skipped_kinds())
    recent = [k for k in recent_graphic_kinds(history) if k not in skipped]
    fresh = [k for k in GRAPHIC_KINDS if k not in recent and k not in skipped]
    lines = ["VARIETY (readers see many of our posts; this one must not look like the last ones):"]
    if skipped:
        lines.append(f"- NEVER use these graphic kinds, the client does not want them: {', '.join(skipped)}. "
                     "Use a table or another graphic kind instead.")
    if recent:
        lines.append(f"- Graphic kinds used in recent posts: {', '.join(recent)}. Prefer different kinds this time"
                     + (f" ({', '.join(fresh)})" if fresh else "") + ", as long as they fit the content.")
    lines.append(f"- If a table fits, use this format: {design['table_format']}.")
    return "\n".join(lines)


def theme(name: str) -> dict[str, tuple[int, int, int]]:
    return THEMES.get(name) or THEMES["ocean"]
