"""What the stored Search Console numbers say about a site, and how that ranks topics and pages.

  low_hanging      a page at position 8-20 for a query with real impressions
  low_ctr          a page clicked far less than this site's own average at that position
  decay            a page that lost impressions or clicks against the 28 days before
  shared_query     two or more of our pages splitting the impressions of one query

Totals are added up first: CTR is clicks / impressions of the totals, and position is weighted by
impressions. Thresholds are in config/seo.json. A missing query is unknown, never zero demand, so
nothing here lowers a topic for having no data.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta

import search_console
import seo_config
import seo_store

logger = logging.getLogger("search-signals")


@dataclass(frozen=True)
class Totals:
    clicks: float
    impressions: float
    position: float

    @property
    def ctr(self) -> float:
        return self.clicks / self.impressions if self.impressions else 0.0

    def as_dict(self) -> dict:
        return {"clicks": round(self.clicks), "impressions": round(self.impressions), "ctr": round(self.ctr, 4),
                "position": round(self.position, 1)}


@dataclass(frozen=True)
class Signal:
    kind: str
    page: str
    query: str
    score: float           # 0-100, higher first
    reason: str
    pages: tuple[str, ...] = ()


_SUMS = "SUM(clicks) c, SUM(impressions) i, SUM(position * impressions) / NULLIF(SUM(impressions), 0) p"


def _totals(row) -> Totals:
    return Totals(row["c"] or 0.0, row["i"] or 0.0, row["p"] or 0.0)


def _latest(prop: str) -> date | None:
    with seo_store.db() as con:
        row = con.execute("SELECT MAX(date) d FROM gsc_days WHERE property=?", (prop,)).fetchone()
    return date.fromisoformat(row["d"]) if row and row["d"] else None


def _complete(prop: str, start: date, end: date) -> bool:
    with seo_store.db() as con:
        n = con.execute("SELECT COUNT(*) FROM gsc_days WHERE property=? AND date BETWEEN ? AND ?",
                        (prop, start.isoformat(), end.isoformat())).fetchone()[0]
    return n == (end - start).days + 1


def page_totals(prop: str, start: date, end: date) -> dict[str, Totals]:
    with seo_store.db() as con:
        rows = con.execute(f"SELECT page, {_SUMS} FROM gsc_page_daily WHERE property=? AND date BETWEEN ? AND ? "
                           "GROUP BY page", (prop, start.isoformat(), end.isoformat())).fetchall()
    return {r["page"]: _totals(r) for r in rows}


def query_totals(prop: str, start: date, end: date) -> dict[tuple[str, str], Totals]:
    with seo_store.db() as con:
        rows = con.execute(f"SELECT page, query, {_SUMS} FROM gsc_query_daily WHERE property=? AND date BETWEEN ? AND ? "
                           "GROUP BY page, query", (prop, start.isoformat(), end.isoformat())).fetchall()
    return {(r["page"], r["query"]): _totals(r) for r in rows}


def _volume(impressions: float) -> float:
    """0-60 for the size of the demand; 10,000 impressions a window is the top."""
    return min(60.0, 15.0 * math.log10(max(1.0, impressions)))


def _window(prop: str) -> tuple[date, date] | None:
    end = _latest(prop)
    if end is None:
        return None
    return end - timedelta(days=int(seo_config.section("search_signals")["window_days"]) - 1), end


def low_hanging(queries: dict[tuple[str, str], Totals], cfg: dict) -> list[Signal]:
    lo, hi = cfg["low_hanging_min_position"], cfg["low_hanging_max_position"]
    return [Signal("low_hanging", page, q, round(_volume(t.impressions) + 40 * (hi - t.position) / max(1, hi - lo), 1),
                   f"position {t.position:.1f} for '{q}' with {t.impressions:.0f} impressions in {cfg['window_days']} days")
            for (page, q), t in queries.items()
            if lo <= t.position <= hi and t.impressions >= cfg["low_hanging_min_impressions"]]


def low_ctr(pages: dict[str, Totals], cfg: dict) -> list[Signal]:
    """Compared with this site's own pages at the same (rounded) position, the page itself left out."""
    def bucket(t: Totals) -> int:
        return round(t.position) if t.position < 10.5 else 11

    out = []
    for page, t in pages.items():
        if t.impressions < cfg["low_ctr_min_impressions"] or bucket(t) > 10:
            continue
        peers = [o for p, o in pages.items() if p != page and bucket(o) == bucket(t)]
        shown = sum(o.impressions for o in peers)
        if len(peers) < cfg["low_ctr_min_pages"] or not shown:
            continue                    # too few pages at this position to know what is normal here
        normal = sum(o.clicks for o in peers) / shown
        if normal and t.ctr < cfg["low_ctr_ratio"] * normal:
            missed = (normal - t.ctr) * t.impressions
            out.append(Signal("low_ctr", page, "", round(min(100.0, _volume(t.impressions) + 40 * (1 - t.ctr / normal)), 1),
                              f"clicked {t.ctr:.1%} of the time at position {t.position:.1f}; this site's other pages there get "
                              f"{normal:.1%} (about {missed:.0f} clicks missed)"))
    return out


def decay(now: dict[str, Totals], before: dict[str, Totals], cfg: dict) -> list[Signal]:
    out = []
    for page, old in before.items():
        if old.impressions < cfg["decay_min_impressions"]:
            continue
        new = now.get(page, Totals(0, 0, 0))
        drop = 1 - new.impressions / old.impressions
        lost_clicks = 1 - new.clicks / old.clicks if old.clicks >= 10 else 0.0
        worst = max(drop, lost_clicks)
        if worst >= cfg["decay_drop"]:
            what = "impressions" if drop >= lost_clicks else "clicks"
            a, b = (old.impressions, new.impressions) if what == "impressions" else (old.clicks, new.clicks)
            out.append(Signal("decay", page, "", round(min(100.0, _volume(old.impressions) + 40 * worst), 1),
                              f"{what} fell {worst:.0%} against the {cfg['window_days']} days before ({a:.0f} to {b:.0f})"))
    return out


def shared_queries(queries: dict[tuple[str, str], Totals], cfg: dict) -> list[Signal]:
    by_query: dict[str, list[tuple[str, Totals]]] = {}
    for (page, q), t in queries.items():
        by_query.setdefault(q, []).append((page, t))
    out = []
    for q, rows in by_query.items():
        total = sum(t.impressions for _, t in rows)
        if total < cfg["shared_query_min_impressions"]:
            continue
        sharing = sorted(((p, t) for p, t in rows if t.impressions >= cfg["shared_query_min_share"] * total),
                         key=lambda x: -x[1].impressions)
        if len(sharing) >= 2:
            pages = tuple(p for p, _ in sharing)
            out.append(Signal("shared_query", pages[0], q, round(min(100.0, _volume(total) + 20), 1),
                              f"{len(pages)} pages share '{q}': " + ", ".join(
                                  f"{p} ({t.impressions / total:.0%})" for p, t in sharing[:4]), pages))
    return out


def signals(host: str) -> list[Signal]:
    """Every signal of a site, strongest first. [] when Search Console is off or not synced yet."""
    if not seo_config.enabled("search_console"):
        return []
    prop = search_console.property_for(host)
    span = _window(prop) if prop else None
    if span is None:
        return []
    cfg = seo_config.section("search_signals")
    start, end = span
    queries, pages = query_totals(prop, start, end), page_totals(prop, start, end)
    out = low_hanging(queries, cfg) + low_ctr(pages, cfg) + shared_queries(queries, cfg)
    length = timedelta(days=int(cfg["window_days"]))
    if _complete(prop, start - length, end):         # a day not synced yet would look like a loss
        out += decay(pages, page_totals(prop, start - length, start - timedelta(days=1)), cfg)
    return sorted(out, key=lambda s: -s.score)


def pages_for_query(host: str, keyword: str) -> dict[str, int]:
    """page -> impressions for this keyword (same words, any order) in the current window."""
    from topic_planner import terms

    if not seo_config.enabled("search_console"):
        return {}
    prop = search_console.property_for(host)
    span = _window(prop) if prop else None
    wanted = terms(keyword)
    out: dict[str, int] = {}
    if span is None or not wanted:
        return out
    for (page, q), t in query_totals(prop, *span).items():
        if terms(q) == wanted:
            out[page] = out.get(page, 0) + round(t.impressions)
    return out


def page_metrics(host: str, url: str, start: date, end: date) -> dict:
    """A page's totals over a period, {} when any of its days is not synced."""
    prop = search_console.property_for(host)
    if not prop or not _complete(prop, start, end):
        return {}
    from cannibalization import _url_key

    rows = [t for p, t in page_totals(prop, start, end).items() if _url_key(p) == _url_key(url)]
    shown = sum(t.impressions for t in rows)
    total = Totals(sum(t.clicks for t in rows), shown, sum(t.position * t.impressions for t in rows) / shown if shown else 0.0)
    return {"from": start.isoformat(), "to": end.isoformat(), **total.as_dict()}


def topic_priority(found: list[Signal], focus_keyword: str, secondary: list[str]) -> tuple[int, str]:
    """(0-100, reason) for a new topic. A query a page already ranks 8-20 for, or that pages share, is
    better served by improving those pages, so it lowers the topic; related demand raises it."""
    from topic_planner import _jaccard, terms

    focus, words = terms(focus_keyword), terms(" ".join([focus_keyword, *secondary]))
    score, reasons = 50.0, []
    for s in found:
        theirs = terms(s.query)
        if not theirs:
            continue
        if _jaccard(focus, theirs) >= 0.75:
            score -= 30
            reasons.append(f"the site already has a page for this ({s.reason})")
        elif len(theirs & words) >= 2 and s.kind == "low_hanging":
            score += 10 + s.score / 10
            reasons.append(f"supports a page close to page one ({s.reason})")
        if len(reasons) >= 3:
            break
    return round(max(0.0, min(100.0, score))), "; ".join(reasons) or "no Search Console signal for this topic"


def planning_lines(found: list[Signal]) -> list[str]:
    """What the idea prompt is told, strongest first."""
    limit = int(seo_config.section("search_signals")["max_in_prompt"])
    say = {"low_hanging": "Close to page one, a supporting article would help",
           "shared_query": "Several pages compete for it, do not plan another", "decay": "Losing traffic, will be updated",
           "low_ctr": "Shown but rarely clicked, will be updated"}
    return [f"[{round(s.score)}/100] {say[s.kind]}: {s.reason} ({s.page})" for s in found[:limit]]
