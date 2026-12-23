"""The client registry (Supabase): which websites we write for, and how.

The admin panel (admin_panel/) is where the team adds, edits, pauses and
reactivates clients. The pipeline only reads them, plus a few writes of its own:
the last planning result on the client, and one `blogs` record per planned article.

Settings (.env):
  SUPABASE_URL               https://<project>.supabase.co
  SUPABASE_SERVICE_ROLE_KEY  the service-role (or sb_secret_...) key. Server side only:
                             it bypasses Row Level Security, so it never goes in the panel.
                             SUPABASE_SECRET_KEY is read as another name for it.

Both set = the registry is the list of sites to research (the Sites tab and
RESEARCH_SITE_URL are no longer read). Neither set = the pipeline works as before.

IDs
  client_id  CL-0001 ... assigned by the database, never changed or reused.
  blog_id    <client_id>-<plan_id>, e.g. CL-0001-tp_3f9a1c2b7d. The plan ID is random and the
             client ID is unique, so two clients can never resolve to the same blog record.
             A row typed into the sheet (no plan) whose Website is a client's site gets
             <client_id>-<request_id>, e.g. CL-0001-req_8Kd2mQ4xYz (TK-1524).
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import requests

logger = logging.getLogger("client-registry")

CLIENT_ID_RE = re.compile(r"^CL-\d{4,}$")
PLAN_ID_RE = re.compile(r"^tp_[0-9a-f]{10}$")
REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9]{6,40}$")
LOGO_BUCKET = "client-logos"
# Images of blogs written without a WordPress draft: public, uploaded by the pipeline only.
BLOG_IMAGE_BUCKET = "blog-images"
_BLOG_IMAGE_PATH_RE = re.compile(r"^req_[A-Za-z0-9]{6,40}/[a-z0-9][a-z0-9._-]{0,150}\.(?:png|jpe?g|webp)$")
# A replacement the team uploaded on the blog's page (storage policy in 20270102000000_featured_image_edits).
_UPLOAD_PATH_RE = re.compile(r"^uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(?:png|jpg|webp)$")
_MAX_BLOG_IMAGE_BYTES = 10 * 1024 * 1024
_LOGO_PATH_RE = re.compile(r"^CL-\d+/[A-Za-z0-9._-]+$")
_MAX_LOGO_BYTES = 5 * 1024 * 1024
PLATFORMS = ("wordpress", "webflow", "shopify", "custom", "other")


class RegistryError(RuntimeError):
    """The registry could not be read or written (network, credentials, bad reply)."""


class BlogStatusError(RegistryError):
    """The database refused a status change: not an allowed transition, or a field it needs
    is missing (TK-1525). Not retried: the same call would be refused again."""


class BlogNotFound(RegistryError):
    """No blogs record has this blog ID."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip().strip('"').strip("'")


def _settings() -> tuple[str, str]:
    url = _env("SUPABASE_URL").rstrip("/")
    key = _env("SUPABASE_SERVICE_ROLE_KEY") or _env("SUPABASE_SECRET_KEY")
    return url, key


def configured() -> bool:
    """True when SUPABASE_URL and the service key are both set."""
    url, key = _settings()
    return bool(url and key)


def blog_id_for(client_id: str, plan_id: str) -> str:
    """The stable blog ID: client ID + plan ID (or request ID for a typed-in row).

    Without a client (no registry) it is the plan ID."""
    return f"{client_id}-{plan_id}" if client_id else plan_id


# Library fields (TK-1524) the pipeline may set on a blog: name -> max length (text) or type.
# Never "status": a blog's status changes only through move_blog_status (TK-1525).
_BLOG_TEXT = {"title": 300, "focus_keyword": 200, "request_id": 40, "published_url": 1000,
              "slug": 200, "seo_title": 300, "meta_description": 500, "content_html": 1_000_000,
              "featured_image_url": 2000, "featured_image_alt": 500, "draft_url": 1000, "generated_at": 40}
LIBRARY_COLUMNS = ("blog_id,client_id,plan_id,request_id,title,status,slug,seo_title,meta_description,"
                   "focus_keyword,secondary_keywords,content_html,word_count,featured_image_url,internal_links,"
                   "wp_post_id,draft_url,published_url,generated_at,created_at,updated_at,revision,"
                   "status_changed_at,status_changed_by,scheduled_for,published_at,review_flag,last_error,"
                   "backlink_suggestions")


def _host(url: str) -> str:
    host = (urlsplit(url if "://" in url else f"https://{url}").hostname or "").lower()
    return host.removeprefix("www.")


def _text(row: dict, key: str, limit: int = 2000) -> str:
    v = row.get(key)
    return v.strip()[:limit] if isinstance(v, str) else ""


def _strings(row: dict, key: str, limit: int) -> tuple[str, ...]:
    v = row.get(key)
    if not isinstance(v, list):
        return ()
    return tuple(s.strip()[:200] for s in v if isinstance(s, str) and s.strip())[:limit]


def _opt_int(row: dict, key: str) -> int | None:
    v = row.get(key)
    return v if isinstance(v, int) and not isinstance(v, bool) else None


# In-article graphic kinds (visuals.py, design.GRAPHIC_KINDS), for clients.hidden_graphics.
GRAPHIC_KINDS = ("flow", "rating", "checklist", "timeline", "comparison", "cards", "bar", "donut", "stats")


@dataclass(frozen=True)
class Client:
    client_id: str
    name: str
    website_url: str
    platform: str = "wordpress"
    niche: str = ""
    target_audience: str = ""
    tone_of_voice: str = ""
    keywords: tuple[str, ...] = ()
    content_pillars: tuple[str, ...] = ()
    logo_url: str = ""
    logo_path: str = ""
    status: str = "active"
    min_queue: int | None = None
    max_per_day: int | None = None
    # Featured images (image_style.py): a style typed in the admin panel ('' = researched),
    # and whether the blog title is drawn on the image: auto (as the client's blog does), on, off.
    image_style: str = ""
    image_text: str = "auto"
    # Article layout (admin panel): the "In this article" contents box, and graphic kinds
    # never used for this client (visuals.py kinds).
    show_toc: bool = True
    hidden_graphics: tuple[str, ...] = ()
    # Approval cards and failure alerts about this client in Discord (admin panel switch).
    discord_notifications: bool = False   # off unless switched on in the admin panel
    # When a content profile setting (niche, tone, audience, pillars, keywords, website) last
    # changed in the admin panel: research runs again with the changes (client_research).
    profile_changed_at: str = ""
    extra: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def active(self) -> bool:
        return self.status == "active"

    @property
    def host(self) -> str:
        return _host(self.website_url)

    @property
    def has_logo(self) -> bool:
        return bool(self.logo_path or self.logo_url)

    @property
    def logo_key(self) -> str:
        """Stable cache key for this client's logo (changes when the logo changes)."""
        return f"{self.client_id}:{self.logo_path or self.logo_url}"

    @classmethod
    def from_row(cls, row: dict) -> Client:
        client_id = _text(row, "client_id", 20)
        if not CLIENT_ID_RE.match(client_id):
            raise RegistryError(f"registry returned a client without a valid client_id: {client_id!r}")
        platform = _text(row, "platform", 20).lower()
        status = _text(row, "status", 20).lower()
        logo_path = _text(row, "logo_path", 300)
        logo_url = _text(row, "logo_url", 1000)
        image_text = _text(row, "image_text", 10).lower()
        return cls(
            client_id=client_id,
            name=_text(row, "name", 200),
            website_url=_text(row, "website_url", 500),
            platform=platform if platform in PLATFORMS else "other",
            niche=_text(row, "niche", 200),
            target_audience=_text(row, "target_audience", 1000),
            tone_of_voice=_text(row, "tone_of_voice", 300),
            keywords=_strings(row, "keywords", 50),
            content_pillars=_strings(row, "content_pillars", 12),
            logo_url=logo_url if logo_url.startswith("https://") else "",
            logo_path=logo_path if _LOGO_PATH_RE.match(logo_path) else "",
            # Anything but an explicit "active" is treated as paused: never generate by mistake.
            status="active" if status == "active" else "paused",
            min_queue=_opt_int(row, "min_queue"),
            max_per_day=_opt_int(row, "max_per_day"),
            image_style=_text(row, "image_style", 700),
            image_text=image_text if image_text in ("on", "off") else "auto",
            show_toc=row.get("show_toc") is not False,
            hidden_graphics=tuple(k for k in _strings(row, "hidden_graphics", 9) if k in GRAPHIC_KINDS),
            discord_notifications=row.get("discord_notifications") is True,
            profile_changed_at=_text(row, "profile_changed_at", 40),
        )


class ClientRegistry:
    """Supabase REST (PostgREST + Storage) with the service key. One instance per run is plenty."""

    def __init__(self, url: str | None = None, key: str | None = None, *,
                 session: requests.Session | None = None, timeout: float = 20.0, attempts: int = 3):
        env_url, env_key = _settings()
        self.url = (url if url is not None else env_url).rstrip("/")
        self._key = key if key is not None else env_key
        if not self.url or not self._key:
            raise RegistryError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must both be set to use the client registry")
        parts = urlsplit(self.url)
        local = parts.hostname in {"localhost", "127.0.0.1"}
        if parts.scheme != "https" and not local:
            raise RegistryError("SUPABASE_URL must be an https:// URL")
        self._session = session or requests.Session()
        self._timeout = timeout
        self._attempts = max(1, attempts)
        self._clients: list[Client] | None = None

    # -- HTTP -------------------------------------------------------------------
    def _headers(self, extra: dict | None = None) -> dict:
        h = {"apikey": self._key, "Accept": "application/json"}
        # Legacy service_role keys are JWTs and go in Authorization too; new sb_secret_ keys must not.
        if self._key.startswith("eyJ"):
            h["Authorization"] = f"Bearer {self._key}"
        h.update(extra or {})
        return h

    def _request(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
                 headers: dict | None = None, stream: bool = False, allow: tuple[int, ...] = ()) -> requests.Response:
        """allow: error statuses handed back to the caller instead of raised (e.g. 404, 409)."""
        url = f"{self.url}{path}"
        last: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                resp = self._session.request(method, url, params=params, json=json, headers=self._headers(headers),
                                             timeout=self._timeout, stream=stream, allow_redirects=False)
            except requests.RequestException as exc:
                last = exc
            else:
                if resp.status_code < 400 or resp.status_code in allow:
                    return resp
                detail = _error_detail(resp)
                if resp.status_code in (401, 403):
                    raise RegistryError(f"Supabase refused the service key ({resp.status_code}): check "
                                        f"SUPABASE_SERVICE_ROLE_KEY. {detail}")
                if resp.status_code < 500 and resp.status_code != 429:
                    raise RegistryError(f"Supabase {method} {path} failed ({resp.status_code}): {detail}")
                last = RegistryError(f"Supabase {method} {path} failed ({resp.status_code}): {detail}")
            if attempt < self._attempts:
                time.sleep(0.8 * 2 ** (attempt - 1))
        raise RegistryError(f"client registry unreachable: {type(last).__name__}: {str(last)[:200]}")

    # -- clients ----------------------------------------------------------------
    def list_clients(self, refresh: bool = False) -> list[Client]:
        """Every client, active and paused (cached for the life of this object)."""
        if self._clients is None or refresh:
            resp = self._request("GET", "/rest/v1/clients", params={"select": "*", "order": "client_id.asc"})
            try:
                rows = resp.json()
            except ValueError as exc:
                raise RegistryError("Supabase returned something that is not JSON for /clients") from exc
            if not isinstance(rows, list):
                raise RegistryError("Supabase returned an unexpected reply for /clients")
            clients = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                try:
                    clients.append(Client.from_row(row))
                except RegistryError as exc:
                    logger.warning("Skipping a client record: %s", exc)
            self._clients = clients
        return list(self._clients)

    def active_clients(self) -> list[Client]:
        return [c for c in self.list_clients() if c.active]

    # Run-on-save (runner.NewClientWatch). created_at is set by the database and cannot be changed,
    # so "created after the newest one seen" means "added since", whatever this computer's clock says.
    def _created_rows(self, params: dict) -> list[dict]:
        rows = self._request("GET", "/rest/v1/clients", params={"select": "client_id,created_at", **params}).json()
        if not isinstance(rows, list):
            raise RegistryError("Supabase returned an unexpected reply for /clients")
        return [r for r in rows if isinstance(r, dict) and r.get("client_id") and r.get("created_at")]

    def newest_client_created_at(self) -> str:
        """When the newest client (active or paused) was added; '' when there are none."""
        rows = self._created_rows({"order": "created_at.desc", "limit": "1"})
        return str(rows[0]["created_at"]) if rows else ""

    def active_clients_created_after(self, since: str, limit: int = 20) -> list[dict]:
        """Active clients added after `since` (a created_at from the database), oldest first."""
        return self._created_rows({"status": "eq.active", "created_at": f"gt.{since}",
                                   "order": "created_at.asc", "limit": str(limit)})

    # Content profile edits (runner.ProfileWatch): profile_changed_at is set only by the database,
    # when one of the profile settings changes, so a later stamp always means a newer edit.
    def _profile_rows(self, params: dict) -> list[dict]:
        rows = self._request("GET", "/rest/v1/clients", params={
            "select": "client_id,profile_changed_at", "profile_changed_at": "not.is.null", **params}).json()
        if not isinstance(rows, list):
            raise RegistryError("Supabase returned an unexpected reply for /clients")
        return [r for r in rows if isinstance(r, dict) and r.get("client_id") and r.get("profile_changed_at")]

    def newest_profile_change(self) -> str:
        """When any client's content profile settings last changed; '' when never."""
        rows = self._profile_rows({"order": "profile_changed_at.desc", "limit": "1"})
        return str(rows[0]["profile_changed_at"]) if rows else ""

    def profiles_changed_after(self, since: str, limit: int = 20) -> list[dict]:
        """Active clients whose profile settings changed after `since`, oldest change first."""
        return self._profile_rows({"status": "eq.active", "profile_changed_at": f"gt.{since}",
                                   "order": "profile_changed_at.asc", "limit": str(limit)})

    def get_client(self, client_id: str) -> Client | None:
        return next((c for c in self.list_clients() if c.client_id == client_id), None)

    def find_by_host(self, url_or_host: str) -> Client | None:
        host = _host(url_or_host)
        return next((c for c in self.list_clients() if host and c.host == host), None)

    def create_client(self, name: str, website_url: str, *, status: str = "active", notes: str = "",
                      platform: str = "other", min_queue: int | None = None, max_per_day: int | None = None) -> Client:
        """Add a client (used by --import-sites; people use the panel)."""
        body: dict[str, Any] = {"name": name[:200], "website_url": website_url, "status": status,
                                "platform": platform if platform in PLATFORMS else "other", "notes": notes[:5000]}
        if min_queue is not None:
            body["min_queue"] = min_queue
        if max_per_day is not None:
            body["max_per_day"] = max_per_day
        resp = self._request("POST", "/rest/v1/clients", json=body, headers={"Prefer": "return=representation"})
        rows = resp.json()
        self._clients = None
        return Client.from_row(rows[0] if isinstance(rows, list) else rows)

    def record_planning(self, client_id: str, result: str) -> None:
        """last_planned_at / last_result on the client (shown in the panel)."""
        _check_client_id(client_id)
        from datetime import datetime

        self._request("PATCH", "/rest/v1/clients", params={"client_id": f"eq.{client_id}"},
                      json={"last_planned_at": datetime.now(UTC).isoformat(), "last_result": result[:500]},
                      headers={"Prefer": "return=minimal"})

    # -- blogs ------------------------------------------------------------------
    def upsert_blogs(self, records: Iterable[dict]) -> int:
        """Insert or update blog records by blog_id. Only the fields given are written.

        Each needs client_id and either plan_id (planned article) or request_id alone
        (a typed-in row: blog_id is client_id + request_id). Library fields (TK-1524):
        slug, seo_title, meta_description, secondary_keywords, content_html, word_count,
        featured_image_url, internal_links, wp_post_id, draft_url, generated_at.
        """
        groups: dict[tuple[str, ...], list[dict]] = {}
        for r in records:
            row = _blog_row(r)
            groups.setdefault(tuple(sorted(row)), []).append(row)
        # PostgREST wants the same keys in every object of one request (a missing key would
        # be written as its default, wiping a field this record does not mean to touch).
        for rows in groups.values():
            self._request("POST", "/rest/v1/blogs", params={"on_conflict": "blog_id"}, json=rows,
                          headers={"Prefer": "resolution=merge-duplicates,return=minimal"})
        return sum(len(rows) for rows in groups.values())

    def library_blogs(self, *, limit: int = 200) -> list[dict]:
        """Every blog record with the client's name, oldest first. Planned blogs with no
        content yet are included, so every blog's status shows (TK-1525)."""
        params = {"select": f"{LIBRARY_COLUMNS},clients(name)",
                  "order": "created_at.asc", "limit": str(max(1, min(1000, limit)))}
        rows = _json_list(self._request("GET", "/rest/v1/blogs", params=params), "/blogs")
        out = []
        for r in rows:
            if isinstance(r, dict):
                client = r.pop("clients", None)
                r["client_name"] = str((client or {}).get("name") or "") if isinstance(client, dict) else ""
                out.append(r)
        return out

    def move_blog_status(self, blog_id: str, status: str, *, by: str = "pipeline", note: str = "",
                         live_url: str | None = None, scheduled_for: str | None = None,
                         flag: str | None = None, error: str | None = None,
                         version: int | None = None, reason: str | None = None) -> dict:
        """Move a blog to `status` through the allowed transitions (TK-1525); returns
        {"blog_id", "from", "to", "steps"}. Same status: only the given fields change.

        An approval (in_review -> approved or published) needs `version`, the text_version that was
        read, a named person in `by` ("discord:<user>") and, for an article that failed its checks or was
        never fact-checked, a `reason`. The database refuses it otherwise.

        Raises BlogStatusError when the move is not allowed (e.g. published -> generating,
        rejected -> published) and BlogNotFound when there is no such blog.
        """
        body: dict[str, Any] = {"p_blog_id": str(blog_id), "p_status": status, "p_by": str(by)[:200],
                                "p_note": str(note or "")[:1000]}
        if live_url is not None:
            body["p_live_url"] = str(live_url)[:1000]
        if scheduled_for is not None:
            body["p_scheduled_for"] = scheduled_for
        if flag is not None:
            body["p_flag"] = flag
        if error is not None:
            body["p_error"] = str(error)[:2000]
        if version is not None:
            body["p_version"] = int(version)
        if reason is not None:
            body["p_reason"] = str(reason)[:500]
        resp = self._request("POST", "/rest/v1/rpc/move_blog_status", json=body, allow=(400, 404))
        if resp.status_code >= 400:
            detail = _error_detail(resp)
            code = ""
            try:
                data = resp.json()
                code = str(data.get("code") or "") if isinstance(data, dict) else ""
            except ValueError:
                pass
            if code == "P0002" or "not found" in detail:
                raise BlogNotFound(f"blog {blog_id} not found")
            if code == "23514":
                raise BlogStatusError(detail)
            raise RegistryError(f"Supabase move_blog_status failed ({resp.status_code}): {detail}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise RegistryError("Supabase returned something that is not JSON for move_blog_status") from exc
        return data if isinstance(data, dict) else {}

    def blog_by_request(self, request_id: str) -> dict | None:
        """{blog_id, status, ...} of the blog made by this request, or None."""
        if not REQUEST_ID_RE.match(request_id or ""):
            return None
        resp = self._request("GET", "/rest/v1/blogs", params={
            "select": "blog_id,client_id,status,published_url,review_flag", "request_id": f"eq.{request_id}", "limit": "1"})
        rows = [r for r in _json_list(resp, "/blogs") if isinstance(r, dict)]
        return rows[0] if rows else None

    def approval_state(self, request_id: str) -> dict | None:
        """What an approval of this request's blog must know: its status, text_version, when its text or
        image last changed, and whether approving it needs a written reason. None: not in the library."""
        if not REQUEST_ID_RE.match(request_id or ""):
            return None
        resp = self._request("GET", "/rest/v1/blogs", params={
            "select": "blog_id,status,text_version,generated_at,edited_at,image_edited_at,approval_needs_reason",
            "request_id": f"eq.{request_id}", "limit": "1"})
        rows = [r for r in _json_list(resp, "/blogs") if isinstance(r, dict)]
        return rows[0] if rows else None

    def recent_image_settings(self, client_id: str, limit: int = 10) -> list[dict]:
        """image_settings of the client's latest blogs that have a featured image, oldest first
        (image_style.choose_look balances brand and fresh looks over them)."""
        _check_client_id(client_id)
        resp = self._request("GET", "/rest/v1/blogs", params={
            "select": "image_settings", "client_id": f"eq.{client_id}", "featured_image_url": "neq.",
            "order": "created_at.desc", "limit": str(max(1, min(int(limit), 50)))})
        rows = [r for r in _json_list(resp, "/blogs") if isinstance(r, dict)]
        return [r.get("image_settings") if isinstance(r.get("image_settings"), dict) else {} for r in reversed(rows)]

    def recent_image_scenes(self, client_id: str, limit: int = 12) -> list[str]:
        """Alt texts of the client's latest featured images, oldest first. Each describes what its
        picture shows, so a new image can be drawn unlike them (image_concept.direct)."""
        _check_client_id(client_id)
        resp = self._request("GET", "/rest/v1/blogs", params={
            "select": "featured_image_alt", "client_id": f"eq.{client_id}", "featured_image_url": "neq.",
            "featured_image_alt": "neq.", "order": "created_at.desc", "limit": str(max(1, min(int(limit), 50)))})
        rows = [r for r in _json_list(resp, "/blogs") if isinstance(r, dict)]
        alts = [str(r.get("featured_image_alt") or "").strip() for r in reversed(rows)]
        # "Illustration for <title>" says nothing about the picture.
        return [a for a in alts if a and not a.startswith("Illustration for ")]

    # -- WordPress publishing (TK-1527) ------------------------------------------------
    def get_blog(self, blog_id: str, select: str = "*") -> dict | None:
        resp = self._request("GET", "/rest/v1/blogs", params={"select": select, "blog_id": f"eq.{blog_id}", "limit": "1"})
        rows = [r for r in _json_list(resp, "/blogs") if isinstance(r, dict)]
        return rows[0] if rows else None

    def wordpress_login(self, client_id: str) -> dict | None:
        """{client_id, site_url, username, app_password} of the client's WordPress login, or
        None. The password comes from Supabase Vault; keep it out of logs and messages."""
        _check_client_id(client_id)
        resp = self._request("POST", "/rest/v1/rpc/client_wordpress_login", json={"p_client_id": client_id})
        rows = [r for r in _json_list(resp, "client_wordpress_login") if isinstance(r, dict)]
        return rows[0] if rows and rows[0].get("app_password") else None

    def wordpress_login_status(self, client_id: str) -> dict | None:
        """The login without its password (site_url, username, set_at, test result), or None."""
        _check_client_id(client_id)
        resp = self._request("GET", "/rest/v1/client_wordpress", params={
            "select": "client_id,site_url,username,set_at,tested_at,test_ok,test_message", "client_id": f"eq.{client_id}"})
        rows = [r for r in _json_list(resp, "/client_wordpress") if isinstance(r, dict)]
        return rows[0] if rows else None

    def record_wordpress_test(self, client_id: str, ok: bool, message: str) -> None:
        _check_client_id(client_id)
        self._request("POST", "/rest/v1/rpc/record_client_wordpress_test",
                      json={"p_client_id": client_id, "p_ok": bool(ok), "p_message": str(message)[:500]})

    def wordpress_deliveries(self, states: tuple[str, ...], blog_id: str = "") -> list[dict]:
        params = {"select": "*", "state": f"in.({','.join(states)})", "order": "queued_at.asc", "limit": "200"}
        if blog_id:
            params["blog_id"] = f"eq.{blog_id}"
        resp = self._request("GET", "/rest/v1/wordpress_deliveries", params=params)
        return [r for r in _json_list(resp, "/wordpress_deliveries") if isinstance(r, dict)]

    def claim_wordpress_delivery(self, blog_id: str) -> dict | None:
        """Take a pending or failed delivery for sending (state -> 'sending'), atomically:
        the row, or None when another sender has it or it is not waiting (#32)."""
        resp = self._request("POST", "/rest/v1/rpc/claim_wordpress_delivery", json={"p_blog_id": str(blog_id)})
        rows = [r for r in _json_list(resp, "claim_wordpress_delivery") if isinstance(r, dict)]
        return rows[0] if rows else None

    def update_wordpress_delivery(self, blog_id: str, fields: dict) -> None:
        body = {**fields, "updated_at": _utc_iso(datetime.now(UTC))}
        if "last_error" in body:
            body["last_error"] = str(body["last_error"] or "")[:1000]
        self._request("PATCH", "/rest/v1/wordpress_deliveries", params={"blog_id": f"eq.{blog_id}"}, json=body,
                      headers={"Prefer": "return=minimal"})

    # -- "Generate blog" in the admin panel (runner.GenerateWatch) ----------------------
    def has_queued_generate_request(self) -> bool:
        """Is any click of "Generate blog" waiting? (A cheap read, every few seconds.)"""
        resp = self._request("GET", "/rest/v1/generate_requests",
                             params={"select": "id", "status": "eq.queued", "limit": "1"})
        return bool([r for r in _json_list(resp, "/generate_requests") if isinstance(r, dict)])

    def claim_generate_request(self, worker: str = "") -> dict | None:
        """Take the oldest queued request (queued -> planning), atomically, recording which
        pipeline took it; None when none waits."""
        resp = self._request("POST", "/rest/v1/rpc/claim_generate_request", json={"p_worker": str(worker)[:200]})
        rows = [r for r in _json_list(resp, "claim_generate_request") if isinstance(r, dict)]
        return rows[0] if rows else None

    def release_generate_requests(self, worker: str) -> int:
        """Close as failed whatever this pipeline had taken and left open (it was stopped or
        restarted). Call only while holding the run lock. Returns how many were closed."""
        resp = self._request("POST", "/rest/v1/rpc/release_generate_requests", json={"p_worker": str(worker)[:200]})
        try:
            return int(resp.json() or 0)
        except (ValueError, TypeError):
            return 0

    def update_generate_request(self, request_id: int, fields: dict) -> None:
        body = {**fields, "updated_at": _utc_iso(datetime.now(UTC))}
        for key, cap in (("message", 500), ("title", 300), ("blog_id", 100)):
            if key in body:
                body[key] = str(body[key] or "")[:cap]
        self._request("PATCH", "/rest/v1/generate_requests", params={"id": f"eq.{int(request_id)}"}, json=body,
                      headers={"Prefer": "return=minimal"})

    # -- overview and alerts (TK-1529, see alerts.py) ----------------------------------
    def client_overview(self, period: str = "week", *, grace_hours: int = 6, queue_days: int = 7) -> list[dict] | None:
        """One row per client from client_overview(): counts, on track / behind, queue.
        None when the function does not exist yet (the TK-1529 migration is not applied)."""
        if period not in ("week", "month"):
            raise RegistryError(f"not an overview period: {period!r}")
        resp = self._request("POST", "/rest/v1/rpc/client_overview", allow=(404,), json={
            "p_period": period, "p_grace_hours": int(grace_hours), "p_queue_days": int(queue_days)})
        if resp.status_code == 404:
            return None
        return [r for r in _json_list(resp, "client_overview") if isinstance(r, dict)]

    def alert_blogs(self, statuses: tuple[str, ...] = (), blog_ids: Iterable[str] = ()) -> list[dict]:
        """Blogs in these statuses, or with these IDs: what an alert says about them (no content)."""
        params = {"select": "blog_id,client_id,title,status,status_changed_at,last_error,request_id",
                  "order": "status_changed_at.asc", "limit": "500"}
        ids = sorted({str(b) for b in blog_ids if b})
        if ids:
            if any(not re.fullmatch(r"CL-[0-9]{4,}-[A-Za-z0-9_]{6,60}", b) for b in ids):
                raise RegistryError("not a blog id in the alert lookup")
            params["blog_id"] = f"in.({','.join(ids)})"
        elif statuses:
            params["status"] = f"in.({','.join(statuses)})"
        else:
            return []
        return [r for r in _json_list(self._request("GET", "/rest/v1/blogs", params=params), "/blogs") if isinstance(r, dict)]

    def missed_slots(self, since: datetime) -> list[dict]:
        resp = self._request("GET", "/rest/v1/schedule_slots", params={
            "select": "slot_id,client_id,slot_at,planned_at,note", "status": "eq.missed",
            "planned_at": f"gte.{_utc_iso(since)}", "order": "planned_at.asc", "limit": "500"})
        return [r for r in _json_list(resp, "/schedule_slots") if isinstance(r, dict)]

    def open_notifications(self) -> list[dict] | None:
        """Notifications whose issue is still open. None when the table does not exist yet."""
        resp = self._request("GET", "/rest/v1/notifications", allow=(404,), params={
            "select": "id,client_id,blog_id,kind,dedupe_key,message,last_seen_at,sent_at,times_sent,read_at",
            "resolved_at": "is.null", "order": "id.asc", "limit": "1000"})
        if resp.status_code == 404:
            return None
        return [r for r in _json_list(resp, "/notifications") if isinstance(r, dict)]

    def add_notification(self, row: dict) -> dict | None:
        """Open a notification; None when one for the same issue is already open (another run)."""
        resp = self._request("POST", "/rest/v1/notifications", json=row, allow=(409,),
                             headers={"Prefer": "return=representation"})
        if resp.status_code == 409:
            return None
        rows = [r for r in _json_list(resp, "/notifications") if isinstance(r, dict)]
        return rows[0] if rows else None

    def update_notification(self, notification_id: int, fields: dict) -> None:
        self._request("PATCH", "/rest/v1/notifications", params={"id": f"eq.{int(notification_id)}"},
                      json=fields, headers={"Prefer": "return=minimal"})

    # -- publishing schedules (TK-1523, see scheduler.py) ------------------------------
    def list_schedules(self) -> list[dict] | None:
        """Every client's schedule row, or None when the table does not exist yet (not migrated)."""
        resp = self._request("GET", "/rest/v1/client_schedules", params={"select": "*"}, allow=(404,))
        if resp.status_code == 404:
            return None
        rows = _json_list(resp, "/client_schedules")
        return [r for r in rows if isinstance(r, dict) and CLIENT_ID_RE.match(str(r.get("client_id") or ""))]

    # "Schedule blogs" in the admin panel (runner.ScheduleWatch). effective_from is set by the
    # database only when a schedule's rules change (never by the pipeline's own writes), so
    # "after the newest one seen" means "saved in the panel since", whatever this clock says.
    def _schedule_changes(self, params: dict) -> list[dict]:
        resp = self._request("GET", "/rest/v1/client_schedules",
                             params={"select": "client_id,effective_from", **params}, allow=(404,))
        if resp.status_code == 404:
            return []
        rows = _json_list(resp, "/client_schedules")
        return [r for r in rows if isinstance(r, dict) and CLIENT_ID_RE.match(str(r.get("client_id") or ""))
                and r.get("effective_from")]

    def newest_schedule_change(self) -> str:
        """When any schedule's rules last changed; '' when there are no schedules."""
        rows = self._schedule_changes({"order": "effective_from.desc", "limit": "1"})
        return str(rows[0]["effective_from"]) if rows else ""

    def schedules_turned_on_after(self, since: str, limit: int = 20) -> list[dict]:
        """Switched-on schedules whose rules changed after `since` (an effective_from), oldest first."""
        return self._schedule_changes({"enabled": "eq.true", "effective_from": f"gt.{since}",
                                       "order": "effective_from.asc", "limit": str(limit)})

    def due_planned_slots(self, since: datetime, until: datetime, limit: int = 20) -> list[dict]:
        """Planned slots whose time (planned_at: a moved slot's new time) is in [since, until]:
        due now and not yet started (runner.SlotWatch)."""
        resp = self._request("GET", "/rest/v1/schedule_slots", allow=(404,), params={
            "select": "slot_id,client_id,planned_at", "status": "eq.planned",
            "and": f"(planned_at.gte.{_utc_iso(since)},planned_at.lte.{_utc_iso(until)})",
            "order": "planned_at.asc", "limit": str(limit)})
        if resp.status_code == 404:
            return []
        return [r for r in _json_list(resp, "/schedule_slots")
                if isinstance(r, dict) and r.get("slot_id") is not None and CLIENT_ID_RE.match(str(r.get("client_id") or ""))]

    def list_slots(self, client_ids: Iterable[str], since: datetime) -> list[dict]:
        """Slots of these clients made by the rules, or planned (a moved slot keeps its rule time), since `since`."""
        ids = sorted(set(client_ids))
        for cid in ids:
            _check_client_id(cid)
        if not ids:
            return []
        at = _utc_iso(since)
        resp = self._request("GET", "/rest/v1/schedule_slots", params={
            "select": "slot_id,client_id,slot_at,planned_at,status,plan_id,pinned", "client_id": f"in.({','.join(ids)})",
            "or": f"(slot_at.gte.{at},planned_at.gte.{at})", "order": "planned_at.asc"})
        return [r for r in _json_list(resp, "/schedule_slots") if isinstance(r, dict)]

    def record_slot(self, client_id: str, slot_at: str, status: str, *, note: str = "", worker: str = "") -> dict | None:
        """Write a slot the rules made: planned (in the content calendar), missed or skipped.

        Returns the new row, or None when the slot already exists (another run wrote it).
        """
        _check_client_id(client_id)
        if status not in ("planned", "missed", "skipped"):
            raise RegistryError(f"not a slot status for record_slot: {status!r}")
        resp = self._request("POST", "/rest/v1/schedule_slots", params={"on_conflict": "client_id,slot_at"},
                             json={"client_id": client_id, "slot_at": slot_at, "planned_at": slot_at, "status": status,
                                   "note": note[:500], "claimed_by": worker[:80]},
                             headers={"Prefer": "resolution=ignore-duplicates,return=representation"})
        rows = [r for r in _json_list(resp, "/schedule_slots") if isinstance(r, dict)]
        return rows[0] if rows else None

    def _patch_planned_slot(self, slot_id: int, conditions: dict, body: dict) -> bool:
        """Change a slot that is still planned (and matches `conditions`). False = it was not."""
        params = {"slot_id": f"eq.{int(slot_id)}", "status": "eq.planned", **conditions}
        resp = self._request("PATCH", "/rest/v1/schedule_slots", params=params, json=body,
                             headers={"Prefer": "return=representation"}, allow=(409,))
        if resp.status_code == 409:   # the topic already fills another slot (unique plan_id)
            return False
        return bool(_json_list(resp, "/schedule_slots"))

    def set_slot_plan(self, slot_id: int, plan_id: str | None, *, current: str | None = None) -> bool:
        """Give a planned slot a topic (plan_id), or take a stale one away (None).

        current: the topic the slot must still have (None = it must have none), so a change
        the team made a moment ago in the panel is never overwritten.
        """
        if plan_id is not None and not PLAN_ID_RE.match(plan_id):
            raise RegistryError(f"not a plan id: {plan_id!r}")
        if current is not None and not PLAN_ID_RE.match(current):
            raise RegistryError(f"not a plan id: {current!r}")
        cond = {"plan_id": f"eq.{current}" if current else "is.null"}
        return self._patch_planned_slot(slot_id, cond, {"plan_id": plan_id, "blog_id": ""})

    def claim_planned_slot(self, slot_id: int, plan_id: str, *, blog_id: str = "", worker: str = "") -> bool:
        """Start a due planned slot with its topic. Only one run can: False = another run did, or the
        team changed its topic since this run read the calendar."""
        if not PLAN_ID_RE.match(plan_id or ""):
            raise RegistryError(f"not a plan id: {plan_id!r}")
        return self._patch_planned_slot(slot_id, {"plan_id": f"eq.{plan_id}"},
                                        {"status": "claimed", "blog_id": blog_id[:80], "claimed_by": worker[:80]})

    def miss_slot(self, slot_id: int, note: str = "") -> bool:
        """A planned slot that was not filled in time: missed, and its topic is free for another slot."""
        return self._patch_planned_slot(slot_id, {}, {"status": "missed", "plan_id": None, "note": note[:500]})

    def finish_slot(self, client_id: str, plan_id: str, status: str, *, request_id: str = "", blog_id: str = "") -> None:
        """The claimed slot of this topic is filled or failed."""
        _check_client_id(client_id)
        if not PLAN_ID_RE.match(plan_id or ""):
            raise RegistryError(f"not a plan id: {plan_id!r}")
        if status not in ("filled", "failed"):
            raise RegistryError(f"not a final slot status: {status!r}")
        body = {"status": status, "updated_at": _utc_iso(datetime.now(UTC))}
        if request_id:
            body["request_id"] = request_id[:40]
        if blog_id:
            body["blog_id"] = blog_id[:80]
        self._request("PATCH", "/rest/v1/schedule_slots",
                      params={"client_id": f"eq.{client_id}", "plan_id": f"eq.{plan_id}", "status": "eq.claimed"},
                      json=body, headers={"Prefer": "return=minimal"})

    def update_schedule_state(self, client_id: str, *, next_slot_at: str | None, last_checked_at: str) -> None:
        _check_client_id(client_id)
        self._request("PATCH", "/rest/v1/client_schedules", params={"client_id": f"eq.{client_id}"},
                      json={"next_slot_at": next_slot_at, "last_checked_at": last_checked_at},
                      headers={"Prefer": "return=minimal"})

    # -- topic planner state (TK-1531, see topic_planner.SupabaseTopicStore) ----------
    def _planner_request(self, method: str, table: str, *, allow: tuple[int, ...] = (), **kwargs) -> requests.Response:
        resp = self._request(method, f"/rest/v1/{table}", allow=(404, *allow), **kwargs)
        if resp.status_code == 404:
            raise RegistryError(f"the {table} table is missing in Supabase: apply the migration "
                                "admin_panel/supabase/migrations/20261213000000_topic_planner_state.sql")
        return resp

    def get_site_profile(self, client_id: str) -> dict | None:
        _check_client_id(client_id)
        resp = self._planner_request("GET", "site_profiles", params={"select": "*", "client_id": f"eq.{client_id}"})
        rows = [r for r in _json_list(resp, "/site_profiles") if isinstance(r, dict)]
        return rows[0] if rows else None

    def save_site_profile(self, client_id: str, fields: dict) -> None:
        """Upsert some of: profile, profile_version, profile_updated_at, crawl_cache, crawl_saved_at,
        logo_url, logo_checked_at, image_style, image_style_checked_at (client_research)."""
        _check_client_id(client_id)
        allowed = ("profile", "profile_version", "profile_updated_at", "crawl_cache", "crawl_saved_at",
                   "logo_url", "logo_checked_at", "image_style", "image_style_checked_at")
        body = {"client_id": client_id, **{k: v for k, v in fields.items() if k in allowed}}
        self._planner_request("POST", "site_profiles", params={"on_conflict": "client_id"}, json=body,
                              headers={"Prefer": "resolution=merge-duplicates,return=minimal"})

    def list_topic_plans(self, *, client_id: str = "", publish_host: str = "", statuses: Iterable[str] = (),
                         since: datetime | None = None, columns: str = "*") -> list[dict]:
        """Topic rows of one client, or of every client publishing to publish_host (or both: OR)."""
        params: dict[str, str] = {"select": columns, "order": "created_at.asc"}
        if client_id:
            _check_client_id(client_id)
        if publish_host:
            _check_host(publish_host)
        if client_id and publish_host:
            params["or"] = f"(client_id.eq.{client_id},publish_host.eq.{publish_host})"
        elif client_id:
            params["client_id"] = f"eq.{client_id}"
        elif publish_host:
            params["publish_host"] = f"eq.{publish_host}"
        else:
            raise RegistryError("list_topic_plans needs a client_id or a publish_host")
        wanted = [s for s in statuses]
        for s in wanted:
            _check_topic_status(s)
        if wanted:
            params["status"] = f"in.({','.join(wanted)})"
        if since is not None:
            params["created_at"] = f"gte.{_utc_iso(since)}"
        resp = self._planner_request("GET", "topic_plans", params=params)
        return [r for r in _json_list(resp, "/topic_plans") if isinstance(r, dict)]

    # -- internal-link pools (TK-1526, see link_pool.py) --------------------------
    def get_link_pool(self, client_id: str) -> dict | None:
        _check_client_id(client_id)
        resp = self._request("GET", "/rest/v1/client_link_pools", params={"select": "*", "client_id": f"eq.{client_id}"})
        rows = [r for r in _json_list(resp, "/client_link_pools") if isinstance(r, dict)]
        return rows[0] if rows else None

    def save_link_pool(self, row: dict) -> None:
        """Upsert by client_id; only the fields given are written."""
        _check_client_id(str(row.get("client_id") or ""))
        body = {**row, "updated_at": _utc_iso(datetime.now(UTC))}
        self._request("POST", "/rest/v1/client_link_pools", params={"on_conflict": "client_id"}, json=body,
                      headers={"Prefer": "resolution=merge-duplicates,return=minimal"})

    def published_blogs(self, client_id: str) -> list[dict]:
        """The client's blogs marked Published, with their live URL (newest first)."""
        _check_client_id(client_id)
        resp = self._request("GET", "/rest/v1/blogs", params={
            "select": "blog_id,title,focus_keyword,published_url", "client_id": f"eq.{client_id}",
            "status": "eq.published", "order": "published_at.desc.nullslast", "limit": "500"})
        return [r for r in _json_list(resp, "/blogs") if isinstance(r, dict)]

    def blog_statuses(self, client_id: str) -> dict[str, str]:
        """{plan_id: status} of the client's blogs records."""
        _check_client_id(client_id)
        resp = self._request("GET", "/rest/v1/blogs", params={"select": "plan_id,status", "client_id": f"eq.{client_id}"})
        return {str(r.get("plan_id")): str(r.get("status") or "") for r in _json_list(resp, "/blogs") if isinstance(r, dict)}

    def get_topic_plan(self, plan_id: str) -> dict | None:
        if not PLAN_ID_RE.match(plan_id or ""):
            return None
        resp = self._planner_request("GET", "topic_plans", params={"select": "*", "plan_id": f"eq.{plan_id}"})
        rows = [r for r in _json_list(resp, "/topic_plans") if isinstance(r, dict)]
        return rows[0] if rows else None

    def insert_topic_plan(self, row: dict) -> bool:
        """True when this call stored the topic. False when the database refused it as a repeat
        (the same plan_id, title or focus keyword is already live for the client: 23505)."""
        _check_topic_row(row)
        resp = self._planner_request("POST", "topic_plans", json=row, headers={"Prefer": "return=minimal"}, allow=(409,))
        return not _is_repeat(resp, "POST /topic_plans")

    def update_topic_plan(self, plan_id: str, fields: dict, *, only_status: str = "") -> bool:
        """Change one topic. only_status: change it only while it still has that status
        (e.g. take a backlog idea only if no other run took it first). True when a row changed.
        A change that would repeat another live topic of the client is refused (False)."""
        if not PLAN_ID_RE.match(plan_id or ""):
            raise RegistryError(f"not a plan id: {plan_id!r}")
        params = {"plan_id": f"eq.{plan_id}"}
        if only_status:
            _check_topic_status(only_status)
            params["status"] = f"eq.{only_status}"
        body = {k: v for k, v in fields.items() if k in _TOPIC_FIELDS}
        if "status" in body:
            _check_topic_status(str(body["status"]))
        resp = self._planner_request("PATCH", "topic_plans", params=params, json=body,
                                     headers={"Prefer": "return=representation"}, allow=(409,))
        if _is_repeat(resp, "PATCH /topic_plans"):
            return False
        return bool(_json_list(resp, "/topic_plans"))

    def drop_topic_plans(self, plan_ids: Iterable[str], *, only_status: str = "backlog") -> None:
        ids = sorted(set(plan_ids))
        for pid in ids:
            if not PLAN_ID_RE.match(pid):
                raise RegistryError(f"not a plan id: {pid!r}")
        _check_topic_status(only_status)
        if ids:
            self._planner_request("PATCH", "topic_plans",
                                  params={"plan_id": f"in.({','.join(ids)})", "status": f"eq.{only_status}"},
                                  json={"status": "dropped"}, headers={"Prefer": "return=minimal"})

    # -- blog images and the blog page's buttons (manual WordPress drafts) --------------
    def upload_blog_image(self, path: str, data: bytes, mime: str) -> str:
        """Put one of a blog's images in the public blog-images bucket (replacing the file at
        that path). Returns its public address."""
        if not _BLOG_IMAGE_PATH_RE.match(path or ""):
            raise RegistryError(f"not a blog image path: {path!r}")
        if mime not in ("image/png", "image/jpeg", "image/webp"):
            raise RegistryError(f"blog images are PNG, JPEG or WebP, not {mime!r}")
        url = f"{self.url}/storage/v1/object/{BLOG_IMAGE_BUCKET}/{quote(path)}"
        last: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                resp = self._session.post(url, data=data, timeout=max(self._timeout, 60), allow_redirects=False,
                                          headers=self._headers({"Content-Type": mime, "x-upsert": "true",
                                                                 "Cache-Control": "max-age=31536000"}))
            except requests.RequestException as exc:
                last = exc
            else:
                if resp.status_code < 300:
                    return f"{self.url}/storage/v1/object/public/{BLOG_IMAGE_BUCKET}/{quote(path)}"
                last = RegistryError(f"image upload failed ({resp.status_code}): {_error_detail(resp)}")
                if resp.status_code < 500 and resp.status_code != 429:
                    raise last
            if attempt < self._attempts:
                time.sleep(0.8 * 2 ** (attempt - 1))
        raise RegistryError(f"image upload failed: {type(last).__name__}: {str(last)[:200]}")

    def update_blog(self, blog_id: str, fields: dict) -> None:
        """Write a few fields of one blog (not its status: move_blog_status does that)."""
        if "status" in fields:
            raise RegistryError("change a blog's status with move_blog_status")
        self._request("PATCH", "/rest/v1/blogs", params={"blog_id": f"eq.{blog_id}"}, json=dict(fields),
                      headers={"Prefer": "return=minimal"})

    def has_queued_blog_action(self) -> bool:
        """Is a "Send to WordPress as draft" or "Update Google Sheet" click waiting? (cheap read)"""
        resp = self._request("GET", "/rest/v1/blog_actions", params={"select": "id", "status": "eq.queued", "limit": "1"})
        return bool([r for r in _json_list(resp, "/blog_actions") if isinstance(r, dict)])

    def claim_blog_action(self, worker: str = "") -> dict | None:
        """Take the oldest queued click (queued -> working), atomically; None when none waits."""
        resp = self._request("POST", "/rest/v1/rpc/claim_blog_action", json={"p_worker": str(worker)[:200]})
        rows = [r for r in _json_list(resp, "claim_blog_action") if isinstance(r, dict)]
        return rows[0] if rows else None

    def release_blog_actions(self, worker: str) -> int:
        """Close as failed the clicks this pipeline had taken when it was stopped."""
        resp = self._request("POST", "/rest/v1/rpc/release_blog_actions", json={"p_worker": str(worker)[:200]})
        try:
            return int(resp.json() or 0)
        except (ValueError, TypeError):
            return 0

    def finish_blog_action(self, action_id: int, status: str, message: str, *, result_url: str = "",
                           site_host: str = "", result: dict | None = None) -> None:
        if status not in ("done", "failed"):
            raise RegistryError(f"not a finished state: {status!r}")
        now = _utc_iso(datetime.now(UTC))
        body = {"status": status, "message": str(message or "")[:500], "finished_at": now, "updated_at": now,
                "result_url": result_url if re.match(r"^https?://\S+$", result_url or "") else "",
                "site_host": str(site_host or "")[:255]}
        if result:
            body["result"] = result
        self._request("PATCH", "/rest/v1/blog_actions", params={"id": f"eq.{int(action_id)}"}, json=body,
                      headers={"Prefer": "return=minimal"})

    def blog_image_path(self, url: str) -> str:
        """The path in the blog-images bucket of one of its public addresses, else ''."""
        prefix = f"{self.url}/storage/v1/object/public/{BLOG_IMAGE_BUCKET}/"
        if not (url or "").startswith(prefix):
            return ""
        path = unquote(url[len(prefix):])
        return path if _BLOG_IMAGE_PATH_RE.match(path) or _UPLOAD_PATH_RE.match(path) else ""

    def download_blog_image(self, path: str) -> bytes:
        """A file of the blog-images bucket: a clean copy or the team's upload (10 MB cap)."""
        if not (_BLOG_IMAGE_PATH_RE.match(path or "") or _UPLOAD_PATH_RE.match(path or "")):
            raise RegistryError(f"not a blog image path: {path!r}")
        resp = self._request("GET", f"/storage/v1/object/public/{BLOG_IMAGE_BUCKET}/{quote(path)}", stream=True)
        data = bytearray()
        for chunk in resp.iter_content(64 * 1024):
            data.extend(chunk)
            if len(data) > _MAX_BLOG_IMAGE_BYTES:
                raise RegistryError("image file is larger than 10 MB")
        return bytes(data)

    # -- logos ------------------------------------------------------------------
    def download_logo(self, logo_path: str) -> bytes:
        """An uploaded logo from the private client-logos bucket (size-capped)."""
        if not _LOGO_PATH_RE.match(logo_path or ""):
            raise RegistryError(f"not a logo path: {logo_path!r}")
        resp = self._request("GET", f"/storage/v1/object/authenticated/{LOGO_BUCKET}/{quote(logo_path)}", stream=True)
        data = bytearray()
        for chunk in resp.iter_content(64 * 1024):
            data.extend(chunk)
            if len(data) > _MAX_LOGO_BYTES:
                raise RegistryError("logo file is larger than 5 MB")
        return bytes(data)

    # -- SEO audits (TK-1563, seo_audits.SeoAuditWatch) ----------------------------------
    def claim_seo_audit(self, worker: str = "", daily_budget: float | None = None) -> dict | None:
        """Take the oldest queued audit (queued -> running), atomically; None when none waits.
        Also closes stuck runs, audits nobody took in 6 hours and those of paused clients.
        daily_budget: once the audits started today (UTC) cost that much, nothing is taken
        and the queued audits say why (GitHub #40)."""
        body: dict = {"p_worker": str(worker)[:200]}
        if daily_budget:
            body["p_daily_budget"] = round(float(daily_budget), 2)
        resp = self._request("POST", "/rest/v1/rpc/claim_seo_audit", json=body)
        rows = [r for r in _json_list(resp, "claim_seo_audit") if isinstance(r, dict)]
        return rows[0] if rows else None

    def claim_seo_audit_pdf(self, worker: str = "") -> dict | None:
        """Take the oldest PDF report request (queued -> rendering); None when none waits."""
        resp = self._request("POST", "/rest/v1/rpc/claim_seo_audit_pdf", json={"p_worker": str(worker)[:200]})
        rows = [r for r in _json_list(resp, "claim_seo_audit_pdf") if isinstance(r, dict)]
        return rows[0] if rows else None

    def release_seo_audits(self, worker: str) -> int:
        """Close as failed the audits this pipeline had running when it stopped (and put its
        unfinished PDFs back in the queue). Returns how many audits were closed."""
        resp = self._request("POST", "/rest/v1/rpc/release_seo_audits", json={"p_worker": str(worker)[:200]})
        try:
            return int(resp.json() or 0)
        except (ValueError, TypeError):
            return 0

    def update_seo_audit(self, audit_id: int, fields: dict, *, while_running_by: str | None = None) -> bool:
        """Write fields on one audit. while_running_by: only if the audit is still running and
        was claimed by that worker (GitHub #42), so a late result cannot reopen an audit that
        was meanwhile closed as failed or cancelled. Returns whether a row was written."""
        body = {**fields, "updated_at": _utc_iso(datetime.now(UTC))}
        for key, cap in (("message", 500), ("error", 1000), ("raw_output", 200000), ("pdf_error", 500),
                         ("score_label", 100), ("pdf_path", 300)):
            if key in body:
                body[key] = str(body[key] or "")[:cap]
        params = {"audit_id": f"eq.{int(audit_id)}"}
        if while_running_by is None:
            self._request("PATCH", "/rest/v1/seo_audits", params=params, json=body,
                          headers={"Prefer": "return=minimal"})
            return True
        params.update({"status": "eq.running", "worker": f"eq.{str(while_running_by)[:200]}", "select": "audit_id"})
        resp = self._request("PATCH", "/rest/v1/seo_audits", params=params, json=body,
                             headers={"Prefer": "return=representation"})
        return bool(_json_list(resp, "update_seo_audit"))

    def requeue_seo_audit(self, audit_id: int, worker: str) -> bool:
        """Put an audit this worker claimed back in the queue, keeping its place (GitHub #41):
        the SEO worker was still busy with an earlier one. False if it was no longer ours."""
        resp = self._request("POST", "/rest/v1/rpc/requeue_seo_audit",
                             json={"p_audit_id": int(audit_id), "p_worker": str(worker)[:200]})
        try:
            return bool(resp.json())
        except ValueError:
            return False

    def upload_seo_report(self, path: str, data: bytes) -> None:
        """Put a PDF report in the private seo-reports bucket (replacing the file at that path)."""
        if not _SEO_REPORT_PATH_RE.match(path or ""):
            raise RegistryError(f"not an SEO report path: {path!r}")
        if not data.startswith(b"%PDF-"):
            raise RegistryError("an SEO report must be a PDF")
        url = f"{self.url}/storage/v1/object/{SEO_REPORT_BUCKET}/{quote(path)}"
        last: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                resp = self._session.post(url, data=data, timeout=max(self._timeout, 60), allow_redirects=False,
                                          headers=self._headers({"Content-Type": "application/pdf", "x-upsert": "true"}))
            except requests.RequestException as exc:
                last = exc
            else:
                if resp.status_code < 300:
                    return
                last = RegistryError(f"PDF upload failed ({resp.status_code}): {_error_detail(resp)}")
                if resp.status_code < 500 and resp.status_code != 429:
                    raise last
            if attempt < self._attempts:
                time.sleep(0.8 * 2 ** (attempt - 1))
        raise RegistryError(f"PDF upload failed: {type(last).__name__}: {str(last)[:200]}")


SEO_REPORT_BUCKET = "seo-reports"
_SEO_REPORT_PATH_RE = re.compile(r"^CL-\d{4,}/[0-9]+-[0-9]{8}T[0-9]{6}Z\.pdf$")


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json_list(resp: requests.Response, what: str) -> list:
    try:
        data = resp.json()
    except ValueError as exc:
        raise RegistryError(f"Supabase returned something that is not JSON for {what}") from exc
    if not isinstance(data, list):
        raise RegistryError(f"Supabase returned an unexpected reply for {what}")
    return data




def _check_client_id(client_id: str) -> None:
    # Validated before it is put in a query string, so no filter syntax can ride along.
    if not CLIENT_ID_RE.match(client_id or ""):
        raise RegistryError(f"not a client id: {client_id!r}")


TOPIC_STATUSES = ("backlog", "queued", "used", "dropped")
_TOPIC_FIELDS = ("plan_id", "client_id", "title", "focus_keyword", "status", "publish_host", "plan", "blog_id",
                 "sheet_row", "created_at")
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")


def _is_repeat(resp: requests.Response, what: str) -> bool:
    """True for a unique-index refusal (23505). Any other 409 (e.g. an unknown client, 23503) is an error."""
    if resp.status_code != 409:
        return False
    try:
        code = resp.json().get("code")
    except (ValueError, AttributeError):
        code = None
    if code == "23505":
        return True
    raise RegistryError(f"Supabase {what} failed (409): {_error_detail(resp)}")


def _blog_row(r: dict) -> dict:
    """A validated `blogs` row with only the fields the caller set."""
    client_id, plan_id = str(r.get("client_id") or ""), str(r.get("plan_id") or "")
    request_id = str(r.get("request_id") or "")
    _check_client_id(client_id)
    if plan_id:
        if not PLAN_ID_RE.match(plan_id):
            raise RegistryError(f"not a plan id: {plan_id!r}")
        row: dict[str, Any] = {"blog_id": blog_id_for(client_id, plan_id), "client_id": client_id, "plan_id": plan_id}
    elif REQUEST_ID_RE.match(request_id):
        row = {"blog_id": blog_id_for(client_id, request_id), "client_id": client_id}
    else:
        raise RegistryError(f"a blog needs a plan id or a request id (got {plan_id!r}, {request_id!r})")
    for key, limit in _BLOG_TEXT.items():
        if r.get(key) is not None:
            row[key] = str(r[key])[:limit]
    if row.get("featured_image_url") and not re.match(r"^https?://\S+$", row["featured_image_url"]):
        row["featured_image_url"] = ""
    if r.get("secondary_keywords") is not None:
        row["secondary_keywords"] = [str(k)[:200] for k in r["secondary_keywords"] if str(k).strip()][:30]
    if r.get("backlink_suggestions") is not None:
        row["backlink_suggestions"] = [
            {"source_url": str(b.get("source_url") or "")[:1000], "source_title": str(b.get("source_title") or "")[:300],
             "anchors": [str(a)[:120] for a in (b.get("anchors") or [])][:5]}
            for b in r["backlink_suggestions"] if isinstance(b, dict) and b.get("source_url")][:20]
    if r.get("internal_links") is not None:
        row["internal_links"] = [{"text": str(link.get("text") or "")[:300], "url": str(link.get("url") or "")[:1000]}
                                 for link in r["internal_links"] if isinstance(link, dict) and link.get("url")][:50]
    for key in ("word_count", "wp_post_id", "legacy_sheet_row"):
        value = r.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= (1 if key == "wp_post_id" else 0):
            row[key] = value
    # The featured image's clean copy and how it was drawn (TK-1572: edited on the blog's page).
    # Left out of this list until 2026-12-17, so no blog had them and image edits could not work.
    if r.get("image_base_url") is not None:
        url = str(r["image_base_url"])[:2000]
        row["image_base_url"] = url if re.match(r"^https://\S+$", url) else ""
    if isinstance(r.get("image_settings"), dict):
        row["image_settings"] = clean_image_settings(r["image_settings"])
    if isinstance(r.get("fact_check"), dict):
        row["fact_check"] = _fact_check_summary(r["fact_check"])
    return row


FACT_CHECK_MAX_CHARS = 60000   # the column allows 100 kB; JSON text is a little larger than jsonb


def _fact_check_summary(raw: dict) -> dict:
    """blogs.fact_check as the panel reads it (fact_check.FactCheckReport.panel_summary()), kept
    under the column's size limit by dropping flagged claims from the end."""
    data = json.loads(json.dumps(raw, ensure_ascii=False, default=str))
    while len(json.dumps(data, ensure_ascii=False)) > FACT_CHECK_MAX_CHARS and data.get("flagged"):
        data["flagged"] = data["flagged"][: len(data["flagged"]) // 2]
        data["flagged_cut"] = True
    if len(json.dumps(data, ensure_ascii=False)) > FACT_CHECK_MAX_CHARS:
        data["sources"] = []
    return data


_CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")


def clean_image_settings(raw: dict) -> dict:
    """image_settings as public.clean_image_settings() keeps them; {} when they are not valid."""
    import image_style

    logo, headline = raw.get("logo"), raw.get("headline")
    position, size = raw.get("position"), raw.get("size")
    if not isinstance(logo, bool) or not isinstance(headline, bool) or position not in _CORNERS \
            or size not in ("small", "medium", "large"):
        return {}
    out = {"logo": logo, "position": position, "size": size, "headline": headline}
    look = image_style.Look.from_dict(raw.get("look"))
    if look is not None:
        out["look"] = look.as_dict()
    return out


def _check_host(host: str) -> None:
    if not _HOST_RE.match(host or ""):
        raise RegistryError(f"not a host name: {host!r}")


def _check_topic_status(status: str) -> None:
    if status not in TOPIC_STATUSES:
        raise RegistryError(f"not a topic status: {status!r}")


def _check_topic_row(row: dict) -> None:
    _check_client_id(str(row.get("client_id") or ""))
    if not PLAN_ID_RE.match(str(row.get("plan_id") or "")):
        raise RegistryError(f"not a plan id: {row.get('plan_id')!r}")
    _check_topic_status(str(row.get("status") or ""))
    if row.get("publish_host"):
        _check_host(str(row["publish_host"]))
    unknown = set(row) - set(_TOPIC_FIELDS)
    if unknown:
        raise RegistryError(f"unknown topic fields: {sorted(unknown)}")


def _error_detail(resp: requests.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return (resp.text or "")[:200]
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or data.get("msg") or data)[:200]
    return str(data)[:200]
