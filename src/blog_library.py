"""The blog library (TK-1524): every generated blog in one place, ready to copy into a CMS.

Supabase `blogs` is the single source of truth. After a request runs, the pipeline
writes the blog there by blog ID (a retry updates the same record). The
"Blog_Library" tab of the Google Sheet is a one-way mirror of it:

  * one row per generated blog, matched by Blog ID (column A), never by row number;
  * rows are rewritten from Supabase whenever the blog changes (sheet_dirty), so a
    re-run or retry updates its row instead of adding one;
  * the team finds and copies blogs there, but edits are made in the admin panel:
    a sheet edit is overwritten by the next sync. The tab is protected with a
    warning to say so;
  * a filter on every column, plus one saved filter view per client
    ("Client: <name>") in Data > Filter views.

Which blogs: articles of a registry client. A planned topic's blog ID is
client ID + plan ID; a row typed into Sheet1 whose Website is a client's site gets
client ID + request ID. Rows for a site that is not a client are left out, and the
row's Error / Note cell says so.

Settings (.env), all optional:
  BLOG_LIBRARY_ENABLED       on/off (default on when the client registry is configured)
  BLOG_LIBRARY_TAB           tab name (default Blog_Library)
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from html import unescape
from typing import Any
from urllib.parse import urlsplit

from reliability import env_flag

logger = logging.getLogger("blog-library")

# Sheets refuses a cell over 50,000 characters.
CELL_LIMIT = 49_000

LIBRARY_COLUMNS: list[tuple[str, str]] = [
    ("blog_id", "Blog ID"),                         # A  the key every sync matches on
    ("client_id", "Client ID"),                     # B
    ("client", "Client"),                           # C
    ("status", "Status"),                           # D
    ("title", "Blog Title"),                        # E
    ("slug", "Slug"),                               # F
    ("seo_title", "Meta Title"),                    # G
    ("meta_description", "Meta Description"),       # H
    ("focus_keyword", "Focus Keyword"),             # I
    ("secondary_keywords", "Secondary Keywords"),   # J
    ("word_count", "Word Count"),                   # K
    ("featured_image_url", "Featured Image"),       # L
    ("internal_links", "Internal Links"),           # M
    ("draft_url", "WordPress Draft"),               # N
    ("created_at", "Created (UTC)"),                # O
    ("updated_at", "Last Updated (UTC)"),           # P
    ("content_html", "Content (HTML)"),             # Q  last: the widest cell
]
HEADERS = [label for _, label in LIBRARY_COLUMNS]
CONTENT_COL = len(LIBRARY_COLUMNS) - 1
_LAST_COL = chr(ord("A") + len(LIBRARY_COLUMNS) - 1)
_FILTER_VIEW_PREFIX = "Client: "
_HREF_RE = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)


def enabled() -> bool:
    import client_registry

    return env_flag("BLOG_LIBRARY_ENABLED", True) and client_registry.configured()


def tab_name() -> str:
    return os.environ.get("BLOG_LIBRARY_TAB", "").strip() or "Blog_Library"


# ---------------------------------------------------------------------------
# Request state -> blogs record
# ---------------------------------------------------------------------------
def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def internal_links(html: str, hosts: set[str]) -> list[dict]:
    """Links in the article to the given sites (the client's and the publishing site), in order."""
    own = {h.lower().removeprefix("www.") for h in hosts if h}
    out: list[dict] = []
    seen: set[str] = set()
    for href, inner in _HREF_RE.findall(html or ""):
        url = unescape(href).strip()
        if _host(url) not in own or url in seen:
            continue
        seen.add(url)
        out.append({"text": " ".join(unescape(re.sub(r"<[^>]+>", " ", inner)).split())[:300], "url": url})
    return out


def secondary_keywords(focus: str, typed: list[str], lsi: list[str]) -> list[str]:
    """The request's other keywords, then the related (LSI) keywords; no repeats, never the focus."""
    out: list[str] = []
    seen = {focus.strip().lower()}
    for k in [*typed, *lsi]:
        k = " ".join(str(k).split())
        if k and k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out[:30]


def blog_record(state: dict | None, *, client_id: str, plan_id: str, request_id: str, status: str,
                publish_host: str = "", client_host: str = "") -> dict:
    """The `blogs` fields for one request: always status and request ID, plus the library
    fields once content exists. Built from the request's saved state (RequestStore)."""
    rec: dict[str, Any] = {"client_id": client_id, "request_id": request_id, "status": status}
    if plan_id:
        rec["plan_id"] = plan_id
    state = state or {}
    content = state.get("content") or {}
    pkg = content.get("package") if isinstance(content, dict) else None
    if not isinstance(pkg, dict) or not pkg.get("blog_html"):
        return rec

    from content_generator import count_words
    from wp_publisher import sanitize_post_html
    import visuals as vis

    raw = state.get("article_html") or vis.strip_placeholders(pkg["blog_html"])
    html = sanitize_post_html(raw, site_host=publish_host)
    report = content.get("report")
    stats = report.get("stats") if isinstance(report, dict) else None
    words = stats.get("word_count") if isinstance(stats, dict) else None
    inputs = state.get("inputs") or {}
    focus = str(pkg.get("focus_keyword") or "")
    media = state.get("media") or {}
    wp = state.get("wp") or {}
    rec.update({
        "title": pkg.get("blog_title") or "",
        "slug": pkg.get("slug") or "",
        "seo_title": pkg.get("seo_title") or "",
        "meta_description": pkg.get("meta_description") or "",
        "focus_keyword": focus,
        "secondary_keywords": secondary_keywords(focus, list(inputs.get("keywords") or []), list(pkg.get("lsi_keywords") or [])),
        "content_html": html,
        "word_count": int(words) if isinstance(words, int) else count_words(html),
        "featured_image_url": str(media.get("source_url") or ""),
        "internal_links": internal_links(html, {publish_host, client_host}),
        "draft_url": str(wp.get("preview_url") or ""),
    })
    if content.get("generated_at"):
        rec["generated_at"] = str(content["generated_at"])
    if isinstance(wp.get("post_id"), int):
        rec["wp_post_id"] = wp["post_id"]
    return rec


# ---------------------------------------------------------------------------
# blogs record -> sheet row
# ---------------------------------------------------------------------------
def content_cell(html: str, blog_id: str) -> str:
    """The whole HTML when it fits in a cell; otherwise a note and as much as fits."""
    if len(html) <= CELL_LIMIT:
        return html
    note = (f"<!-- TOO LONG FOR ONE CELL ({len(html):,} characters): this is the start only. "
            f"Copy the full HTML from Supabase, table blogs, content_html of {blog_id}. -->\n")
    cut = html[: CELL_LIMIT - len(note)]
    cut = cut[: cut.rfind(">") + 1] or cut
    return note + cut


def _date(value: Any) -> str:
    text = str(value or "")
    return text[:19].replace("T", " ") if text else ""


def sheet_row(blog: dict) -> list[str]:
    links = blog.get("internal_links") or []
    values = {
        "blog_id": blog.get("blog_id") or "",
        "client_id": blog.get("client_id") or "",
        "client": blog.get("client_name") or "",
        "status": blog.get("status") or "",
        "title": blog.get("title") or "",
        "slug": blog.get("slug") or "",
        "seo_title": blog.get("seo_title") or "",
        "meta_description": blog.get("meta_description") or "",
        "focus_keyword": blog.get("focus_keyword") or "",
        "secondary_keywords": ", ".join(blog.get("secondary_keywords") or []),
        "word_count": "" if blog.get("word_count") is None else str(blog["word_count"]),
        "featured_image_url": blog.get("featured_image_url") or "",
        "internal_links": "\n".join(str(link.get("url") or "") for link in links if isinstance(link, dict)),
        "draft_url": blog.get("draft_url") or "",
        "created_at": _date(blog.get("generated_at") or blog.get("created_at")),
        "updated_at": _date(blog.get("updated_at")),
        "content_html": content_cell(str(blog.get("content_html") or ""), str(blog.get("blog_id") or "")),
    }
    return [str(values[key])[:CELL_LIMIT] for key, _ in LIBRARY_COLUMNS]


# ---------------------------------------------------------------------------
# The mirror
# ---------------------------------------------------------------------------
@dataclass
class SyncResult:
    updated: int = 0
    added: int = 0
    behind: list[str] = field(default_factory=list)   # changed again while syncing: next sync

    def __str__(self) -> str:
        return f"{self.added} added, {self.updated} updated" + (f", {len(self.behind)} left for the next sync" if self.behind else "")


class LibrarySheet:
    """The Blog_Library tab: created with headers, filter, protection and widths on first use."""

    def __init__(self, worksheet=None, spreadsheet=None):
        self._ws = worksheet
        self._spreadsheet = spreadsheet

    def worksheet(self):
        if self._ws is None:
            from gspread.exceptions import WorksheetNotFound
            from sheets_client import _get_client_and_spreadsheet, _retry_sheets

            _, sp = _get_client_and_spreadsheet()
            self._spreadsheet = sp
            try:
                self._ws = _retry_sheets(lambda: sp.worksheet(tab_name()), what="open blog library tab")
            except WorksheetNotFound:
                self._ws = self._create()
        return self._ws

    def _create(self):
        from gspread.utils import ValueInputOption
        from sheets_client import _retry_sheets

        sp = self._spreadsheet
        if sp is None:
            raise RuntimeError("LibrarySheet needs a spreadsheet to create its tab")
        ws = _retry_sheets(lambda: sp.add_worksheet(title=tab_name(), rows=200, cols=len(HEADERS)), what="add blog library tab")
        _retry_sheets(lambda: ws.update(range_name="A1", values=[HEADERS], value_input_option=ValueInputOption.raw))
        sid = ws.id
        width = [(0, 150), (1, 80), (2, 160), (3, 130), (4, 280), (5, 200), (6, 260), (7, 320), (8, 160), (9, 220),
                 (10, 80), (11, 220), (12, 260), (13, 220), (14, 140), (15, 140), (16, 420)]
        requests: list[dict] = [
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                       "fields": "gridProperties.frozenRowCount"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                            "fields": "userEnteredFormat.textFormat.bold"}},
            # Clip (not wrap) so a whole article doesn't make its row a screen tall.
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "CLIP", "verticalAlignment": "TOP"}},
                            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}},
            {"setBasicFilter": {"filter": {"range": {"sheetId": sid, "startRowIndex": 0,
                                                     "startColumnIndex": 0, "endColumnIndex": len(HEADERS)}}}},
            # Edits belong in the admin panel: warn anyone who types here.
            {"addProtectedRange": {"protectedRange": {
                "range": {"sheetId": sid}, "warningOnly": True,
                "description": "Mirror of the blog library in Supabase: edit blogs in the admin panel. "
                               "Changes made here are overwritten by the next sync."}}},
        ] + [
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                                           "properties": {"pixelSize": px}, "fields": "pixelSize"}}
            for i, px in width
        ]
        try:
            _retry_sheets(lambda: sp.batch_update({"requests": requests}), what="format blog library tab")
        except Exception as exc:  # noqa: BLE001
            # A batch update is atomic: a retry after a lost reply finds it already applied.
            if "already has sheet protection" not in str(exc):
                raise
        logger.info("Created the %s tab", tab_name())
        return ws

    def _extend_filters(self, ws) -> None:
        """Stretch the filter and the client views over the whole tab after it grew
        (Sheets fixes their range to the rows the tab had when they were made)."""
        from sheets_client import _retry_sheets

        sp = self._spreadsheet or ws.spreadsheet
        full = {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": ws.row_count,
                "startColumnIndex": 0, "endColumnIndex": len(HEADERS)}
        meta = _retry_sheets(lambda: sp.fetch_sheet_metadata({"fields": "sheets(properties(sheetId),filterViews(filterViewId))"}),
                             what="read filter views")
        views = [v["filterViewId"] for sh in meta.get("sheets", []) if sh.get("properties", {}).get("sheetId") == ws.id
                 for v in sh.get("filterViews", [])]
        requests: list[dict] = [{"setBasicFilter": {"filter": {"range": full}}}] + [
            {"updateFilterView": {"filter": {"filterViewId": vid, "range": full}, "fields": "range"}} for vid in views
        ]
        _retry_sheets(lambda: sp.batch_update({"requests": requests}), what="extend blog library filters")

    def blog_rows(self) -> tuple[dict[str, int], int]:
        """({blog_id: sheet row}, last used row) from column A (one small read)."""
        from sheets_client import _retry_sheets

        ws = self.worksheet()
        ids = _retry_sheets(lambda: ws.col_values(1), what="read blog library IDs")
        where: dict[str, int] = {}
        for i, v in enumerate(ids, start=1):
            if i > 1 and str(v).strip():
                where.setdefault(str(v).strip(), i)
        return where, len(ids)

    def write(self, rows: list[list[str]]) -> tuple[int, int]:
        """Update the rows whose Blog ID is already there, append the rest. (updated, added)."""
        from gspread.utils import ValueInputOption
        from sheets_client import _retry_sheets

        ws = self.worksheet()
        where, last = self.blog_rows()
        if last == 0:   # a tab made by hand, still empty: give it the headers first
            _retry_sheets(lambda: ws.update(range_name="A1", values=[HEADERS], value_input_option=ValueInputOption.raw),
                          what="write blog library headers")
            last = 1
        updates, new = [], []
        for row in rows:
            at = where.get(row[0])
            if at:
                updates.append({"range": f"A{at}:{_LAST_COL}{at}", "values": [row]})
            else:
                new.append(row)
        if updates:
            # RAW: a title starting with = or + is stored as text, never run as a formula.
            _retry_sheets(lambda: ws.batch_update([dict(u) for u in updates], value_input_option=ValueInputOption.raw),
                          what="update blog library rows")
        if new:
            first = last + 1   # below every used row, even one whose Blog ID cell was cleared
            needed = first + len(new) - 1
            if ws.row_count < needed:
                _retry_sheets(lambda: ws.add_rows(needed - ws.row_count + 500), what="grow blog library tab")
                try:
                    self._extend_filters(ws)
                except Exception as exc:  # noqa: BLE001 - the rows matter more than the filter
                    logger.warning("Could not stretch the %s filters over the new rows: %s", tab_name(), exc)
            _retry_sheets(lambda: ws.update(range_name=f"A{first}:{_LAST_COL}{needed}", values=new,
                                            value_input_option=ValueInputOption.raw), what="append blog library rows")
        return len(updates), len(new)

    def ensure_client_views(self, clients: dict[str, str]) -> int:
        """A saved filter view per client ({client_id: name}); only missing ones are added. Returns how many."""
        from sheets_client import _retry_sheets

        ws = self.worksheet()
        sp = self._spreadsheet or ws.spreadsheet
        meta = _retry_sheets(lambda: sp.fetch_sheet_metadata({"fields": "sheets(properties(sheetId),filterViews(title))"}),
                             what="read filter views")
        have: set[str] = set()
        for sheet in meta.get("sheets", []):
            if sheet.get("properties", {}).get("sheetId") == ws.id:
                have = {v.get("title", "") for v in sheet.get("filterViews", [])}
        requests = []
        for cid, name in sorted(clients.items()):
            title = f"{_FILTER_VIEW_PREFIX}{name or cid}"[:100]
            if title in have:
                continue
            requests.append({"addFilterView": {"filter": {
                "title": title,
                "range": {"sheetId": ws.id, "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": len(HEADERS)},
                "filterSpecs": [{"columnIndex": 1, "filterCriteria": {
                    "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": cid}]}}}],
            }}})
        if requests:
            _retry_sheets(lambda: sp.batch_update({"requests": requests}), what="add client filter views")
        return len(requests)


def sync(registry, sheet: LibrarySheet | None = None, *, full: bool = False, limit: int = 200) -> SyncResult:
    """Mirror changed blogs (all of them with full=True) from Supabase into the Blog_Library tab.

    Sheet first, then each blog is marked as mirrored at the revision that was written,
    so a blog changed meanwhile stays due and a failed sheet write loses nothing.
    """
    blogs = registry.library_blogs(only_dirty=not full, limit=limit)
    result = SyncResult()
    if not blogs:
        return result
    sheet = sheet or LibrarySheet()
    result.updated, result.added = sheet.write([sheet_row(b) for b in blogs])
    for b in blogs:
        if not registry.mark_blog_mirrored(str(b["blog_id"]), int(b.get("revision") or 0)):
            result.behind.append(str(b["blog_id"]))
    try:
        sheet.ensure_client_views({str(b["client_id"]): str(b.get("client_name") or "") for b in blogs})
    except Exception as exc:  # noqa: BLE001 - the views are a convenience; the rows are what matter
        logger.warning("Could not add client filter views to %s: %s", tab_name(), exc)
    return result
