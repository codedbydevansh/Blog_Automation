import hashlib
import logging
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import unescape
from urllib.parse import urlsplit

import nh3
import requests

from reliability import env_flag

logger = logging.getLogger("wp-publisher")

# Model output is untrusted (it is steered by sheet cells). WordPress only
# applies its own kses filter to users without unfiltered_html, so sanitise
# here as well: keep the structural tags the generator is asked to produce
# and drop everything else (scripts, iframes, styles, on* attributes, ...).
_ALLOWED_TAGS = {
    "h2", "h3", "p", "ul", "ol", "li", "strong", "em", "a", "code",
    # Visuals: data tables and <figure> graphics (src/visuals.py).
    "table", "caption", "thead", "tbody", "tr", "th", "td", "figure", "figcaption", "img",
}
_ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height", "loading", "class"},
    "th": {"scope"},
}
_ALLOWED_URL_SCHEMES = {"http", "https"}


def _href_filter(tag: str, attr: str, value: str, link_site: str = "") -> "str | None":
    # Keep only links whose host Python and browsers agree on, so the
    # approval card's domain list covers every link that gets published.
    # Browsers read "/\evil.com" and "https:/\evil.com" as evil.com, but
    # urlsplit finds no host in them.
    if tag == "a" and attr == "href":
        parts = urlsplit(value)
        if parts.scheme not in _ALLOWED_URL_SCHEMES or not parts.hostname or "\\" in value or value != value.strip():
            return None
    if tag == "img" and attr == "src":
        # Only images from this site's own Media Library (the graphics the
        # pipeline uploaded); never hotlinked or tracking images. "This site" is
        # the client's site while sending to it (TK-1527).
        # Also our own public blog-images bucket: graphics of a blog without a WordPress draft are
        # kept there (TK-1572), and the draft step moves them to the site's Media Library.
        parts = urlsplit(value)
        active = _site.get()
        own = active.host if active is not None else _site_host()
        host = (parts.hostname or "").lower().removeprefix("www.")
        stored = _stored_image_prefix()
        if "\\" in value or ".." in value or parts.scheme != "https":
            return None
        # link_site: the site the article is for (the client's site while mirroring it to the
        # library), whose Media Library holds the graphics of a review draft made there (TK-1527).
        mine = {h for h in (own, link_site.lower().removeprefix("www.")) if h}
        if host not in mine and not (stored and value.startswith(stored)):
            return None
    if tag == "img" and attr in ("width", "height") and not value.isdigit():
        return None
    if tag == "img" and attr == "class" and not re.fullmatch(r"wp-image-[0-9]{1,10}", value):
        return None                     # only WordPress's own media id class
    return value


_HREF_RE = re.compile(r'<a\b[^>]*\bhref="([^"]*)"', re.IGNORECASE)
_A_OPEN_RE = re.compile(r'<a\b([^>]*)\bhref="([^"]*)"([^>]*)>', re.IGNORECASE)


def _site_host() -> str:
    import seo

    return seo.site_host()


def _stored_image_prefix() -> str:
    """Public address prefix of our blog-images bucket in Supabase Storage ('' when not configured)."""
    base = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    if not base.startswith("https://"):
        return ""
    return f"{base}/storage/v1/object/public/blog-images/"


def sanitize_post_html(html: str, site_host: "str | None" = None) -> str:
    """Allow-listed HTML. Links to other sites get rel="noopener noreferrer nofollow";
    links to the post's own site (internal links) stay followed, so they pass
    authority between the site's pages as the SEO standard intends."""
    clean = nh3.clean(
        html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes=_ALLOWED_URL_SCHEMES,
        attribute_filter=lambda tag, attr, value: _href_filter(tag, attr, value, site_host or ""),
        link_rel=None,
    ).strip()
    own = (site_host if site_host is not None else _site_host()).lower().removeprefix("www.")

    def add_rel(m: re.Match) -> str:
        host = (urlsplit(unescape(m.group(2))).hostname or "").lower().removeprefix("www.")
        rel = "" if own and host == own else ' rel="noopener noreferrer nofollow"'
        return f'<a{m.group(1)}href="{m.group(2)}"{m.group(3)}{rel}>'

    return _A_OPEN_RE.sub(add_rel, clean)


def external_link_domains(html: str) -> list[str]:
    """Distinct link hosts in the sanitised article, for the approver to review."""
    hosts: list[str] = []
    for href in _HREF_RE.findall(sanitize_post_html(html)):
        host = urlsplit(unescape(href)).hostname or ""
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def sanitize_post_title(title: str) -> str:
    # Titles are plain text: strip every tag.
    return nh3.clean(title, tags=set()).strip()


# ---------------------------------------------------------------------------
# Which WordPress site (TK-1527)
#
# By default every call goes to the publishing site in .env (WP_SITE_URL: the test
# site). Inside `with using_site(site):` they go to a client's own WordPress site with
# the login the team saved in the admin panel. A client's URL is typed in by people, so
# those requests go through safe_http: only public addresses, checked at connect time.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class WPSite:
    site_url: str
    username: str
    app_password: str = field(repr=False)   # never in a repr, log line or error message
    client_id: str = ""

    @property
    def host(self) -> str:
        return (urlsplit(self.site_url).hostname or "").lower().removeprefix("www.")


_site: ContextVar[WPSite | None] = ContextVar("wp_site", default=None)


@contextmanager
def using_site(site: WPSite):
    token = _site.set(site)
    try:
        yield site
    finally:
        _site.reset(token)


def active_site() -> WPSite | None:
    return _site.get()


def _http():
    """The HTTP client for the current site: `requests` for the .env site, safe_http for a client's."""
    if _site.get() is None:
        return requests
    import safe_http

    return safe_http


def _get_required_env(name: str) -> str:
    value = os.environ.get(name, "").strip().strip('"').strip("'")
    if not value:
        raise WordPressError(f"Missing required environment variable: {name}", retryable=False, kind="config")
    return value


def _wp_auth_and_url() -> tuple[str, tuple[str, str], dict[str, str]]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "ContentAgent/1.0",
    }
    site = _site.get()
    if site is not None:
        url = site.site_url.strip().rstrip("/")
        if not url.lower().startswith("https://"):
            raise WordPressError(
                f"The WordPress site URL of {site.client_id or 'this client'} must use https:// "
                "(refusing to send credentials over plain HTTP)", retryable=False, kind="config")
        return url, (site.username, site.app_password.replace(" ", "")), headers
    site_url = _get_required_env("WP_SITE_URL").rstrip("/")
    if "://" not in site_url:
        site_url = f"https://{site_url}"
    if not site_url.lower().startswith("https://"):
        # The Application Password is sent via HTTP Basic auth on every
        # request; refuse anything that would send it in cleartext.
        raise WordPressError(
            "WP_SITE_URL must use https:// (refusing to send credentials over plain HTTP)",
            retryable=False,
            kind="config",
        )

    username = _get_required_env("WP_USERNAME")
    app_password = _get_required_env("WP_APP_PASSWORD").replace(" ", "")
    return site_url, (username, app_password), headers


class WordPressError(RuntimeError):
    """A WordPress REST failure that knows whether retrying can help."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retryable: bool | None = None,
        kind: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        if retryable is None:
            retryable = status_code is None or status_code in (408, 425, 429) or status_code >= 500
        self.retryable = retryable
        self.kind = kind or (
            "auth" if status_code in (401, 403)
            else "timeout" if status_code is None and "timed out" in message.lower()
            else "network" if status_code is None
            else "wordpress_http"
        )


def _attempts() -> int:
    raw = os.environ.get("WP_RETRY_ATTEMPTS", "").strip()
    return max(1, min(int(raw), 8)) if raw.isdigit() else 3


def _backoff(attempt: int) -> None:
    from reliability import _sleep, backoff_delay

    _sleep(backoff_delay(attempt, 2.0, 20.0))


# The request ID is stored in the post as an HTML comment (invisible to
# readers, kept by WordPress) so a retry can find a draft whose create call
# succeeded on the server even though the response never arrived.
def request_marker(request_id: str) -> str:
    return f"<!-- content-agent:request={request_id} -->"


_REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9]{6,40}$")


_own_user_id: dict[str, int] = {}


def current_user_id() -> int:
    """WordPress user ID of the account the agent authenticates as (cached per site/user)."""
    site_url, auth, headers = _wp_auth_and_url()
    key = f"{site_url}|{auth[0]}"
    if key in _own_user_id:
        return _own_user_id[key]
    try:
        resp = _http().get(f"{site_url}/wp-json/wp/v2/users/me", auth=auth, headers=headers, timeout=30)
    except requests.RequestException as exc:
        raise WordPressError(f"WordPress users/me request failed: {exc}") from exc
    if resp.status_code != 200:
        raise WordPressError(f"WordPress users/me HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
    try:
        user_id = int(resp.json()["id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise WordPressError(f"WordPress users/me returned no user id: {resp.text[:200]}", resp.status_code) from exc
    _own_user_id[key] = user_id
    return user_id


_LOOKUP_PAGES = 5      # own items read without a search: 500, newest first


def _own_items(endpoint: str, params: dict[str, str | int], auth: tuple[str, str], headers: dict[str, str],
               what: str) -> list:
    """The agent's own posts or images matching `params`. Some security plugins refuse the search word
    (HTTP 400): then its newest own items are listed without it, and the caller looks for its marker.
    When that fails too, this raises: "could not look" must never be read as "there is none", or a
    retry would make a second article."""
    def get(query: dict[str, str | int]):
        try:
            return _http().get(endpoint, auth=auth, headers=headers, params=query, timeout=30)
        except requests.RequestException as exc:
            raise WordPressError(f"WordPress {what} failed: {exc}") from exc

    def rows(resp) -> list:
        if resp.status_code != 200:
            raise WordPressError(f"WordPress {what} HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
        try:
            data = resp.json()
        except ValueError as exc:
            raise WordPressError(f"WordPress {what} returned invalid JSON: {resp.text[:200]}", resp.status_code) from exc
        return data if isinstance(data, list) else []

    resp = get(params)
    if resp.status_code != 400:
        return rows(resp)
    logger.warning("WordPress refused the search in the %s (HTTP 400); listing the agent's own items instead", what)
    plain = {**{k: v for k, v in params.items() if k != "search"}, "per_page": 100, "orderby": "date", "order": "desc"}
    out: list = []
    for page in range(1, _LOOKUP_PAGES + 1):
        resp = get({**plain, "page": page})
        if resp.status_code == 400 and page > 1:
            break                          # past the last page
        found = rows(resp)
        out += found
        if len(found) < 100:
            break
    return out


def find_post_by_request_id(request_id: str, statuses: tuple[str, ...] = ("draft",)) -> dict | None:
    """The draft this agent created earlier for this request, if any.

    statuses: the post statuses to look in (a client's site: any status the agent's own
    post may have reached, so a re-send updates it instead of making a second one).

    Only drafts authored by the agent's own WordPress user are trusted: request
    IDs are visible in the sheet, so another author could otherwise plant a
    post carrying the marker and have it sent for approval as if the agent
    wrote it.
    """
    if not _REQUEST_ID_RE.match(request_id or ""):
        raise ValueError(f"Invalid request id {request_id!r}")
    site_url, auth, headers = _wp_auth_and_url()
    own_id = current_user_id()
    endpoint = f"{site_url}/wp-json/wp/v2/posts"
    params: dict[str, str | int] = {
        "search": request_id,
        "status": ",".join(statuses),
        "author": own_id,
        "context": "edit",
        "per_page": 10,
        "_fields": "id,status,link,content,author,featured_media",
    }
    posts = _own_items(endpoint, params, auth, headers, f"lookup for {request_id}")
    marker = request_marker(request_id)
    for post in posts if isinstance(posts, list) else []:
        content = post.get("content") or {}
        raw = content.get("raw", "") if isinstance(content, dict) else str(content)
        # Re-check server-side filters: a plugin could ignore author/status params.
        if post.get("author") != own_id or post.get("status") not in statuses:
            continue
        if marker in raw:
            post_id = int(post["id"])
            return {
                "post_id": post_id,
                "preview_url": post.get("link") or f"{site_url}/?p={post_id}&preview=true",
                "status": post.get("status", "draft"),
                "featured_media": int(post.get("featured_media") or 0),
                "reused": True,
            }
    return None


# ---------------------------------------------------------------------------
# Internal-link candidates
# ---------------------------------------------------------------------------
def related_posts(query: str, limit: int = 8, focus: str = "") -> list[dict]:
    """Published posts on the site that are genuinely related to the query, for internal links.

    Looks at the site's search results and its 50 most recent posts, and keeps
    only posts whose title shares 2+ meaningful words with the query, or a word
    of the focus keyword, most related first. One incidental shared word ("india")
    is not enough. An unrelated post is never offered: a link to it reads as
    spam and hurts the article. Returns [{"title", "url"}]; never raises.
    """
    from seo import topic_terms

    try:
        site_url, auth, headers = _wp_auth_and_url()
    except WordPressError:
        return []
    wanted = topic_terms(query)
    if not wanted:
        return []
    endpoint = f"{site_url}/wp-json/wp/v2/posts"
    pool: dict[str, str] = {}
    for extra, per_page in (({"search": query}, 20), ({"orderby": "date", "order": "desc"}, 50)):
        params: dict[str, str | int] = {"status": "publish", "per_page": per_page, "_fields": "title,link", **extra}
        try:
            resp = _http().get(endpoint, auth=auth, headers=headers, params=params, timeout=20)
            items = resp.json() if resp.status_code == 200 else []
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not load published posts for internal links: %s", exc)
            continue
        for item in items if isinstance(items, list) else []:
            url = str(item.get("link") or "").strip()
            title = item.get("title") or {}
            title = sanitize_post_title(unescape(title.get("rendered", "") if isinstance(title, dict) else str(title)))
            if url.startswith("https://") and title:
                pool.setdefault(url, title)
    focus_terms = topic_terms(focus)
    scored = []
    for url, title in pool.items():
        shared = wanted & topic_terms(title)
        if len(shared) >= 2 or shared & focus_terms:
            scored.append((len(shared), title, url))
    scored.sort(key=lambda s: -s[0])
    return [{"title": t, "url": u} for _, t, u in scored[:limit]]


# ---------------------------------------------------------------------------
# Published posts the agent may edit (automatic interlinking, src/interlinker.py)
# ---------------------------------------------------------------------------
def _post_record(item: dict) -> dict | None:
    """{"id", "url", "title", "content", "author", "status", "modified"} from a REST item (context=edit), or None."""
    try:
        post_id = int(item["id"])
    except (KeyError, TypeError, ValueError):
        return None
    url = str(item.get("link") or "").strip()
    title = item.get("title") or {}
    title = title.get("raw") or title.get("rendered", "") if isinstance(title, dict) else str(title)
    content = item.get("content") or {}
    raw = content.get("raw", "") if isinstance(content, dict) else str(content)
    if not url.startswith("https://") or not raw:
        return None
    return {
        "id": post_id,
        "url": url,
        "title": sanitize_post_title(unescape(title or "")),
        "content": raw,
        "author": item.get("author"),
        "status": item.get("status", ""),
        "modified": str(item.get("modified_gmt") or ""),
    }


def own_published_posts(limit: int = 300) -> list[dict]:
    """Published posts written by the agent's own WordPress user, newest first, with raw content.

    Only these are ever edited by the interlinker: an Author can edit its own
    posts, and posts written by people are left alone. Raises WordPressError
    on auth/network failure.
    """
    site_url, auth, headers = _wp_auth_and_url()
    own_id = current_user_id()
    endpoint = f"{site_url}/wp-json/wp/v2/posts"
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        params: dict[str, str | int] = {
            "status": "publish", "author": own_id, "context": "edit", "per_page": 100, "page": page,
            "orderby": "date", "order": "desc", "_fields": "id,link,title,content,author,status,modified_gmt",
        }
        try:
            resp = _http().get(endpoint, auth=auth, headers=headers, params=params, timeout=45)
        except requests.RequestException as exc:
            raise WordPressError(f"WordPress published-post listing failed: {exc}") from exc
        if resp.status_code == 400 and page > 1:
            break  # past the last page
        if resp.status_code != 200:
            raise WordPressError(f"WordPress published-post listing HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
        try:
            items = resp.json()
        except ValueError as exc:
            raise WordPressError(f"WordPress published-post listing returned invalid JSON: {resp.text[:200]}") from exc
        if not isinstance(items, list) or not items:
            break
        for item in items:
            rec = _post_record(item)
            # Re-check server-side filters: a plugin could ignore author/status params.
            if rec and rec["author"] == own_id and rec["status"] == "publish":
                out.append(rec)
        if len(items) < 100:
            break
        page += 1
    return out[:limit]


def get_own_post(post_id: int) -> dict | None:
    """One of the agent's own published posts with raw content, fetched fresh; None if not editable."""
    site_url, auth, headers = _wp_auth_and_url()
    own_id = current_user_id()
    try:
        resp = _http().get(
            f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}", auth=auth, headers=headers,
            params={"context": "edit", "_fields": "id,link,title,content,author,status,modified_gmt"}, timeout=30,
        )
    except requests.RequestException as exc:
        raise WordPressError(f"WordPress fetch of post {post_id} failed: {exc}") from exc
    if resp.status_code in (401, 403, 404):
        return None
    if resp.status_code != 200:
        raise WordPressError(f"WordPress fetch of post {post_id} HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
    try:
        rec = _post_record(resp.json())
    except ValueError:
        return None
    if not rec or rec["author"] != own_id or rec["status"] != "publish":
        return None
    return rec


class NotOwnPostError(WordPressError):
    """The agent was about to change a post its own WordPress user did not write."""

    def __init__(self, message: str):
        super().__init__(message, retryable=False, kind="not_own_post")


def require_own_post(post_id: int) -> dict:
    """Called before every change to an existing post: its state, read fresh, when the agent's own
    WordPress user is its author. Anything else is refused, whatever the login is allowed to do
    (an administrator login can edit everyone's posts). A post whose author a person changed
    counts as theirs."""
    state = post_state(post_id)
    if state is None:
        raise WordPressError(f"WordPress post {post_id} no longer exists", 404)
    own_id = current_user_id()
    if state["author"] != own_id:
        raise NotOwnPostError(
            f"Refused to change WordPress post {post_id}: its author is user {state['author']}, not the agent's "
            f"own user {own_id}. Only posts written by the agent are ever edited.")
    return state


def update_post_content(post_id: int, content: str) -> None:
    """Replace a published post's content (WordPress keeps the previous version as a revision)."""
    require_own_post(post_id)
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"
    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(endpoint, auth=auth, headers=headers, json={"content": content}, timeout=45)
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress content update failed for post {post_id}: {exc}")
        else:
            if resp.status_code in (200, 201):
                return
            error = WordPressError(
                f"WordPress content update HTTP {resp.status_code} for post {post_id}: {resp.text[:250]}",
                resp.status_code,
            )
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)


# ---------------------------------------------------------------------------
# Featured image (Media Library)
# ---------------------------------------------------------------------------
_MEDIA_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/svg+xml": "svg"}


def image_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _media_stem(request_id: str, digest: str, slug: str = "") -> str:
    from seo import media_stem

    return media_stem(slug or "featured", request_id, digest)


def _legacy_media_stem(request_id: str, digest: str) -> str:
    # Name used before SEO file names; still matched so in-flight retries find old uploads.
    return f"featured-{request_id}-{digest}"


def _media_marker(request_id: str, digest: str) -> str:
    return f"{request_marker(request_id)}<!-- content-agent:image={digest} -->"


def media_filename(request_id: str, mime: str, digest: str, slug: str = "") -> str:
    # Keywords first, hyphen-separated (search engines read hyphens, not
    # underscores, as word breaks). The request-id hex and digest suffix
    # become the attachment's initial title, which find_media_by_request_id
    # searches for; the digest ties the upload to these exact bytes.
    return f"{_media_stem(request_id, digest, slug)}.{_MEDIA_EXT[mime]}"


def find_media_by_request_id(request_id: str, digest: str) -> dict | None:
    """This exact image, if this agent already uploaded it for this request."""
    if not _REQUEST_ID_RE.match(request_id or ""):
        raise ValueError(f"Invalid request id {request_id!r}")
    site_url, auth, headers = _wp_auth_and_url()
    own_id = current_user_id()
    params: dict[str, str | int] = {
        # The hex part matches both the new keyword file names and old "featured-req_..." ones.
        "search": request_id.removeprefix("req_"),
        "author": own_id,
        "media_type": "image",
        "context": "edit",
        "per_page": 10,
        "_fields": "id,author,source_url,title,description",
    }
    items = _own_items(f"{site_url}/wp-json/wp/v2/media", params, auth, headers, f"media lookup for {request_id}")
    marker = _media_marker(request_id, digest)
    for item in items if isinstance(items, list) else []:
        if item.get("author") != own_id:
            continue  # uploaded by someone else: never trusted
        title = item.get("title") or {}
        desc = item.get("description") or {}
        title_raw = title.get("raw", "") if isinstance(title, dict) else str(title)
        desc_raw = desc.get("raw", "") if isinstance(desc, dict) else str(desc)
        # WordPress may turn the file name's hyphens into spaces in the title.
        title_key = "-".join(title_raw.strip().replace("-", " ").split()).lower()
        suffix = f"{request_id.removeprefix('req_')}-{digest}".lower()
        if (
            marker in desc_raw
            or title_key.endswith(suffix)
            or title_raw.strip() == _legacy_media_stem(request_id, digest)
        ):
            return {"media_id": int(item["id"]), "source_url": item.get("source_url", ""), "reused": True}
    return None


def _update_media_details(
    media_id: int, alt_text: str, title: str, request_id: str | None, digest: str, caption: str = ""
) -> None:
    site_url, auth, headers = _wp_auth_and_url()
    payload: dict[str, str] = {"alt_text": sanitize_post_title(alt_text), "title": sanitize_post_title(title)}
    if caption:
        payload["caption"] = sanitize_post_title(caption)
    if request_id:
        payload["description"] = _media_marker(request_id, digest)
    endpoint = f"{site_url}/wp-json/wp/v2/media/{int(media_id)}"
    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(endpoint, auth=auth, headers=headers, json=payload, timeout=45)
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress media update failed for {media_id}: {exc}")
        else:
            if resp.status_code in (200, 201):
                return
            error = WordPressError(
                f"WordPress media update HTTP {resp.status_code} for {media_id}: {resp.text[:250]}", resp.status_code
            )
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)


_TYPE_REFUSED_RE = re.compile(
    r"file type|not allowed to upload|rest_upload_sideload_error|rest_upload_invalid_type|unsupported media", re.IGNORECASE
)


def _file_type_refused(resp: requests.Response) -> bool:
    """True when WordPress refused the upload because of its file type."""
    return resp.status_code in (400, 403, 415, 500) and bool(_TYPE_REFUSED_RE.search(resp.text or ""))


def svg_is_safe() -> bool:
    """Whether the current site already cleans SVG uploads: the Safe SVG plugin is active. Our login
    must be allowed to list plugins; when it is not, the answer is no."""
    site_url, auth, headers = _wp_auth_and_url()
    try:
        resp = _http().get(f"{site_url}/wp-json/wp/v2/plugins", auth=auth, headers=headers, timeout=20)
        plugins = resp.json() if resp.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return False
    return any(isinstance(p, dict) and str(p.get("plugin", "")).startswith("safe-svg/") and p.get("status") in ("active", "network-active")
               for p in plugins if isinstance(plugins, list))


def upload_featured_image(
    data: bytes,
    mime: str,
    alt_text: str,
    title: str,
    request_id: str | None = None,
    slug: str = "",
    caption: str = "",
) -> dict:
    """Upload the image to the Media Library with its alt text, at most once per request_id.

    slug: the post's keyword slug, used to start the file name.
    Returns {"media_id", "source_url", "reused"}.
    """
    if mime not in _MEDIA_EXT:
        raise WordPressError(f"Unsupported featured image type {mime!r}", retryable=False, kind="content")
    site_url, auth, headers = _wp_auth_and_url()
    digest = image_digest(data)
    if request_id:
        existing = find_media_by_request_id(request_id, digest)
        if existing:
            _update_media_details(existing["media_id"], alt_text, title, request_id, digest, caption)
            return existing

    if request_id:
        filename = media_filename(request_id, mime, digest, slug)
    else:
        from seo import make_slug

        filename = f"{make_slug(slug, 50, 6) or 'featured'}.{_MEDIA_EXT[mime]}"
    endpoint = f"{site_url}/wp-json/wp/v2/media"
    # The request marker travels with the upload itself (WordPress reads query parameters
    # on a raw-body upload), so a retry finds an upload whose response was lost while the
    # file name stays clean keywords (WordPress adds -1, -2 to a repeated name).
    upload_params = {"description": _media_marker(request_id, digest)} if request_id else None
    upload_headers = {
        **headers,
        "Content-Type": mime,
        "Content-Disposition": f'attachment; filename="{filename}"',
    }
    attempts = _attempts()
    resp: requests.Response | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(endpoint, auth=auth, headers=upload_headers, data=data, params=upload_params,
                                timeout=120)
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress media upload failed: {exc}")
        else:
            if resp.status_code in (200, 201):
                break
            if mime == "image/webp" and _file_type_refused(resp):
                # Some hosts (older WordPress, security plugins, missing server WebP
                # support) refuse WebP uploads. A JPEG copy is the next best thing.
                from image_generator import to_jpeg

                logger.warning("WordPress refused the WebP upload (HTTP %s); uploading a JPEG copy", resp.status_code)
                return upload_featured_image(to_jpeg(data), "image/jpeg", alt_text, title, request_id, slug, caption)
            error = WordPressError(f"WordPress media upload HTTP {resp.status_code}: {resp.text[:250]}", resp.status_code)
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)
        if request_id:
            existing = find_media_by_request_id(request_id, digest)
            if existing:
                _update_media_details(existing["media_id"], alt_text, title, request_id, digest, caption)
                return existing
    if resp is None:  # unreachable: every attempt breaks with a response, returns or raises
        raise WordPressError("WordPress media upload produced no response")
    try:
        media = resp.json()
        media_id = int(media["id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise WordPressError(f"WordPress media upload returned no id: {resp.text[:250]}", resp.status_code) from exc
    _update_media_details(media_id, alt_text, title, request_id, digest, caption)
    return {"media_id": media_id, "source_url": media.get("source_url", ""), "reused": False}


def set_post_featured_media(post_id: int, media_id: int) -> None:
    """Attach an uploaded image as the post's featured image (idempotent)."""
    require_own_post(post_id)
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"
    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(
                endpoint, auth=auth, headers=headers, json={"featured_media": int(media_id)}, timeout=45
            )
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress set featured image failed for post {post_id}: {exc}")
        else:
            if resp.status_code in (200, 201):
                return
            error = WordPressError(
                f"WordPress set featured image HTTP {resp.status_code} for post {post_id}: {resp.text[:250]}",
                resp.status_code,
            )
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)


def create_wordpress_draft(
    title: str,
    html_content: str,
    request_id: str | None = None,
    featured_media: int | None = None,
    slug: str = "",
    excerpt: str = "",
    table_style: str = "",
    seo_title: str = "",
    focus_keyword: str = "",
) -> dict:
    """Create the post as a draft, at most once per request_id.

    seo_title / focus_keyword (with excerpt as the description) go to Rank Math: set_seo_meta().

    slug sets the post URL (SEO standard: short, lowercase, hyphenated);
    excerpt carries the meta description, which themes and SEO plugins
    (Yoast, Rank Math) fall back to when no custom description is set.

    With a request_id the call is idempotent: an existing post carrying the
    request's marker is returned instead of creating another. Network errors,
    timeouts, 429 and 5xx are retried; after an ambiguous failure (the post
    may exist) the marker is looked up again before the next attempt.
    """
    # Always a draft: the Discord approval flow is the only path to publishing.
    site_url, auth, headers = _wp_auth_and_url()
    site = _site.get()
    clean_title = sanitize_post_title(title)
    # Links to the site the draft is on stay followed (a client's own site, or the test site).
    clean_html = sanitize_post_html(html_content, site_host=site.host if site is not None else None)
    if not clean_title or not clean_html:
        raise WordPressError(
            "Post title or content is empty after HTML sanitisation; refusing to create draft.",
            retryable=False,
            kind="content",
        )
    if env_flag("WP_BLOCK_MARKUP", True):
        from wp_blocks import to_blocks

        clean_html = to_blocks(clean_html, table_style)
    if request_id:
        existing = find_post_by_request_id(request_id)
        if existing:
            set_seo_meta(int(existing["post_id"]), seo_title, excerpt, focus_keyword)
            return existing
        clean_html = f"{clean_html}\n{request_marker(request_id)}"

    endpoint = f"{site_url}/wp-json/wp/v2/posts"
    payload: dict[str, str | int] = {
        "title": clean_title,
        "content": clean_html,
        "status": "draft",
    }
    if featured_media:
        payload["featured_media"] = int(featured_media)
    if slug:
        from seo import make_slug

        clean_slug = make_slug(slug)
        if clean_slug:
            payload["slug"] = clean_slug
    if excerpt:
        payload["excerpt"] = sanitize_post_title(excerpt)

    attempts = _attempts()
    resp: requests.Response | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(
                endpoint,
                auth=auth,
                headers=headers,
                json=payload,
                timeout=45,
            )
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress request failed for {endpoint}: {exc}")
        else:
            if resp.status_code in (200, 201):
                break
            allow_hdr = resp.headers.get("Allow", "")
            error = WordPressError(
                f"WordPress HTTP {resp.status_code} "
                f"(endpoint={endpoint}, final_url={resp.url}, allow={allow_hdr}): {resp.text[:250]}",
                resp.status_code,
            )
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)
        if request_id:
            existing = find_post_by_request_id(request_id)
            if existing:
                return existing

    if resp is None:  # unreachable: every attempt breaks with a response, returns or raises
        raise WordPressError(f"WordPress request to {endpoint} produced no response")
    try:
        data = resp.json()
    except ValueError as exc:
        raise WordPressError(
            f"WordPress returned HTTP {resp.status_code} with invalid JSON "
            f"(endpoint={endpoint}, final_url={resp.url}): {resp.text[:250]}",
            resp.status_code,
        ) from exc

    post_id = int(data["id"])
    created_status = data.get("status", "draft")
    if created_status != "draft":
        raise WordPressError(
            f"WordPress created post {post_id} with status {created_status!r} instead of 'draft'; "
            "refusing to continue. Check the site for plugins that change post status on create.",
            retryable=False,
            kind="wordpress_state",
        )
    set_seo_meta(post_id, seo_title, excerpt, focus_keyword)
    preview_url = data.get("link") or f"{site_url}/?p={post_id}&preview=true"
    return {
        "post_id": post_id,
        "preview_url": preview_url,
        "status": created_status,
        "featured_media": int(data.get("featured_media") or 0),
        "reused": False,
    }


def _set_wordpress_post_status(post_id: int, status: str) -> str:
    require_own_post(post_id)
    # Setting a status is idempotent, so transient failures are retried.
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"

    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(
                endpoint,
                auth=auth,
                headers=headers,
                json={"status": status},
                timeout=45,
            )
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress set status={status} failed for post {post_id}: {exc}")
        else:
            if resp.status_code in (200, 201):
                data = resp.json()
                return data.get("link") or f"{site_url}/?p={post_id}"
            error = WordPressError(
                f"WordPress set status={status} HTTP {resp.status_code} for post {post_id}: {resp.text[:250]}",
                resp.status_code,
            )
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)
    raise AssertionError("unreachable")  # pragma: no cover


def publish_wordpress_post_by_id(post_id: int) -> str:
    return _set_wordpress_post_status(post_id, "publish")



# ---------------------------------------------------------------------------
# A client's own WordPress site (TK-1527): drafts and scheduled posts, never published
# ---------------------------------------------------------------------------
SEND_STATUSES = ("draft", "future")
_ANY_OWN_STATUS = ("draft", "pending", "future", "private", "publish")
# A scheduled post must still be in the future when WordPress receives it: WordPress
# publishes a "future" post whose date has passed straight away.
MIN_SCHEDULE_LEAD = timedelta(minutes=5)


def _gmt(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def post_state(post_id: int) -> dict | None:
    """{"id", "status", "date_gmt", "link", "author", "modified_gmt"} of a post in any status,
    trash included; None when it is gone (404 / 410). Raises WordPressError otherwise."""
    site_url, auth, headers = _wp_auth_and_url()
    try:
        resp = _http().get(
            f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}", auth=auth, headers=headers,
            params={"context": "edit", "_fields": "id,status,date_gmt,link,author,modified_gmt"}, timeout=30,
        )
    except requests.RequestException as exc:
        raise WordPressError(f"WordPress fetch of post {post_id} failed: {exc}") from exc
    if resp.status_code in (404, 410):
        return None
    if resp.status_code != 200:
        raise WordPressError(f"WordPress fetch of post {post_id} HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
    try:
        data = resp.json()
    except ValueError as exc:
        raise WordPressError(f"WordPress fetch of post {post_id} returned invalid JSON: {resp.text[:200]}") from exc
    if not isinstance(data, dict) or "status" not in data:
        raise WordPressError(f"WordPress fetch of post {post_id} returned no status: {resp.text[:200]}")
    return {
        "id": int(data.get("id") or post_id),
        "status": str(data.get("status") or ""),
        "date_gmt": str(data.get("date_gmt") or ""),
        "link": str(data.get("link") or ""),
        "author": data.get("author"),
        "modified_gmt": str(data.get("modified_gmt") or ""),
    }


def _save(endpoint: str, payload: dict, what: str, *, retry_lookup=None) -> dict:
    """POST payload with retries (network errors, timeouts, 429, 5xx). retry_lookup: called
    before each retry of a create; a post it returns means the create did go through."""
    _, auth, headers = _wp_auth_and_url()
    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = _http().post(endpoint, auth=auth, headers=headers, json=payload, timeout=45)
        except requests.RequestException as exc:
            error = WordPressError(f"WordPress {what} failed: {exc}")
        else:
            if resp.status_code in (200, 201):
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise WordPressError(f"WordPress {what} returned invalid JSON: {resp.text[:250]}", resp.status_code) from exc
                if isinstance(data, dict) and data.get("id"):
                    return data
                raise WordPressError(f"WordPress {what} returned no post: {resp.text[:250]}", resp.status_code)
            error = WordPressError(f"WordPress {what} HTTP {resp.status_code}: {resp.text[:250]}", resp.status_code)
        if not error.retryable or attempt >= attempts:
            raise error
        _backoff(attempt)
        if retry_lookup is not None:
            found = retry_lookup()
            if found:
                return found
    raise AssertionError("unreachable")  # pragma: no cover


def set_seo_meta(post_id: int, seo_title: str = "", description: str = "", focus_keyword: str = "") -> bool:
    """Write the post's SEO title, meta description and focus keyword into Rank Math.

    Without this Rank Math shows its default "post title - site name" title (often far
    over 60 characters) and a description it builds from the excerpt. Uses Rank Math's
    own REST route (/rankmath/v1/updateMeta, the one its editor sidebar uses). A site
    without Rank Math, or a login it refuses, is logged and skipped: the draft is still
    good, and the excerpt carries the description for other SEO plugins.
    """
    def plain(text: str) -> str:
        # Plain text, not HTML: Rank Math escapes on output, so "&" must not arrive as "&amp;".
        return " ".join(unescape(re.sub(r"<[^>]*>", " ", text or "")).split())[:300]

    meta: dict[str, str] = {}
    if plain(seo_title):
        meta["rank_math_title"] = plain(seo_title)
    if plain(description):
        meta["rank_math_description"] = plain(description)
    if plain(focus_keyword):
        meta["rank_math_focus_keyword"] = plain(focus_keyword).lower()
    if not meta:
        return False
    try:
        require_own_post(post_id)
    except WordPressError as exc:
        logger.error("Rank Math SEO fields not set on post %s: %s", post_id, exc)
        return False
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/rankmath/v1/updateMeta"
    payload = {"objectID": int(post_id), "objectType": "post", "meta": meta}
    try:
        resp = _http().post(endpoint, auth=auth, headers=headers, json=payload, timeout=30)
    except Exception as exc:  # noqa: BLE001 - SEO fields never fail a draft that was saved
        logger.warning("Rank Math SEO fields not set on post %s: %s", post_id, type(exc).__name__)
        return False
    if resp.status_code == 404:
        logger.info("No Rank Math on %s: SEO title not set on post %s (excerpt carries the description)",
                    _site_host(), post_id)
        return False
    if resp.status_code not in (200, 201):
        logger.warning("Rank Math refused the SEO fields of post %s (HTTP %s): %s",
                       post_id, resp.status_code, " ".join(resp.text[:200].split()))
        return False
    return True


def send_post(
    title: str,
    html_content: str,
    *,
    request_id: str,
    status: str = "draft",
    publish_at: datetime | None = None,
    post_id: int | None = None,
    featured_media: int | None = None,
    slug: str = "",
    excerpt: str = "",
    table_style: str = "",
    categories: list[int] | None = None,
    seo_title: str = "",
    focus_keyword: str = "",
) -> dict:
    """Create or update the agent's post on the active site as a draft or a scheduled post.

    categories: category IDs of the site (wp_categories.for_blog); None or [] leaves them as
    they are (a new post gets the site's default category).

    Never published: status is "draft", or "future" with publish_at (at least
    MIN_SCHEDULE_LEAD ahead). post_id: the post sent before, updated in place. Without it
    the post carrying this request's marker is looked up first, in any status, and
    updated; only when there is none is a new post created (no duplicates on re-send).
    Returns {"post_id", "status", "date_gmt", "link", "created"}.
    """
    if status not in SEND_STATUSES:
        raise WordPressError(f"Refusing to send a post with status {status!r}", retryable=False, kind="content")
    if status == "future" and (publish_at is None or publish_at - datetime.now(UTC) < MIN_SCHEDULE_LEAD):
        raise WordPressError("A scheduled post needs a publish time at least 5 minutes ahead",
                             retryable=False, kind="content")
    site_url, _, _ = _wp_auth_and_url()
    site = _site.get()
    host = site.host if site is not None else _site_host()
    clean_title = sanitize_post_title(title)
    clean_html = sanitize_post_html(html_content, site_host=host)
    if not clean_title or not clean_html:
        raise WordPressError("Post title or content is empty after HTML sanitisation; refusing to send it.",
                             retryable=False, kind="content")
    if env_flag("WP_BLOCK_MARKUP", True):
        from wp_blocks import to_blocks

        clean_html = to_blocks(clean_html, table_style)
    clean_html = f"{clean_html}\n{request_marker(request_id)}"
    payload: dict[str, str | int] = {"title": clean_title, "content": clean_html, "status": status}
    if status == "future" and publish_at is not None:
        payload["date_gmt"] = _gmt(publish_at)
    if featured_media:
        payload["featured_media"] = int(featured_media)
    if slug:
        from seo import make_slug

        clean_slug = make_slug(slug)
        if clean_slug:
            payload["slug"] = clean_slug
    if excerpt:
        payload["excerpt"] = sanitize_post_title(excerpt)
    if categories:
        payload["categories"] = [int(c) for c in categories][:10]

    created = False
    if not post_id:
        existing = find_post_by_request_id(request_id, _ANY_OWN_STATUS)
        post_id = int(existing["post_id"]) if existing else None
    if post_id:
        if require_own_post(post_id)["status"] == "publish":
            # Saving it as a draft or scheduled post would take a live page offline.
            raise WordPressError(f"Post {post_id} is already published: change it in WordPress. Nothing was sent.",
                                 retryable=False, kind="wordpress_state")
        data = _save(f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}", payload, f"update of post {post_id}")
    else:
        def lookup() -> dict | None:
            found = find_post_by_request_id(request_id, _ANY_OWN_STATUS)
            return {"id": found["post_id"], "status": found["status"], "link": found["preview_url"]} if found else None

        data = _save(f"{site_url}/wp-json/wp/v2/posts", payload, "post create", retry_lookup=lookup)
        created = True
    saved_id = int(data["id"])
    saved_status = str(data.get("status") or "")
    if saved_status != status:
        # e.g. a plugin that publishes on save, or a schedule in the past: say so, loudly.
        raise WordPressError(
            f"WordPress saved post {saved_id} as {saved_status!r} instead of {status!r}; check the site "
            "for plugins that change a post's status on save.", retryable=False, kind="wordpress_state")
    set_seo_meta(saved_id, seo_title, excerpt, focus_keyword)
    return {
        "post_id": saved_id,
        "status": saved_status,
        "date_gmt": str(data.get("date_gmt") or ""),
        "link": str(data.get("link") or f"{site_url}/?p={saved_id}"),
        "created": created,
    }


def schedule_post(post_id: int, status: str, publish_at: datetime | None = None) -> dict:
    """Move one of the agent's posts between draft and scheduled (never to published)."""
    if status not in SEND_STATUSES:
        raise WordPressError(f"Refusing to set status {status!r}", retryable=False, kind="content")
    payload: dict[str, str] = {"status": status}
    if status == "future":
        if publish_at is None or publish_at - datetime.now(UTC) < MIN_SCHEDULE_LEAD:
            raise WordPressError("A scheduled post needs a publish time at least 5 minutes ahead",
                                 retryable=False, kind="content")
        payload["date_gmt"] = _gmt(publish_at)
    if require_own_post(post_id)["status"] == "publish":
        # It went live meanwhile: this change would take the page offline.
        raise WordPressError(f"Post {post_id} is already published: change it in WordPress. Nothing was changed.",
                             retryable=False, kind="wordpress_state")
    site_url, _, _ = _wp_auth_and_url()
    data = _save(f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}", payload, f"schedule change of post {post_id}")
    if str(data.get("status") or "") != status:
        raise WordPressError(f"WordPress set post {post_id} to {data.get('status')!r} instead of {status!r}",
                             retryable=False, kind="wordpress_state")
    return {"post_id": int(data["id"]), "status": status, "date_gmt": str(data.get("date_gmt") or ""),
            "link": str(data.get("link") or "")}


# What the agent needs on a client's site: write posts, schedule them, upload images.
REQUIRED_CAPABILITIES = {
    "edit_posts": "write posts",
    "publish_posts": "schedule posts",
    "upload_files": "upload images",
}


def check_login() -> tuple[bool, str]:
    """Connection test for the active site: can this login reach the REST API and do what
    the agent needs? (ok, message for the team). Never includes the password."""
    try:
        site_url, auth, headers = _wp_auth_and_url()
    except WordPressError as exc:
        return False, str(exc)
    endpoint = f"{site_url}/wp-json/wp/v2/users/me"
    try:
        resp = _http().get(endpoint, auth=auth, headers=headers, params={"context": "edit"},
                           timeout=20, allow_redirects=False)
    except requests.RequestException as exc:
        return False, f"Could not reach {site_url}: {type(exc).__name__}"
    except ValueError as exc:   # safe_http: a private address
        return False, f"Refused: {exc}"
    if resp.status_code in (301, 302, 303, 307, 308):
        where = resp.headers.get("Location", "")
        return False, f"{site_url} redirects to {where[:120] or 'another address'}: save the final https:// address instead"
    if resp.status_code == 401:
        return False, "WordPress refused the user name or application password (401)"
    if resp.status_code == 403:
        return False, "WordPress refused access (403): a security plugin may block the REST API or application passwords"
    if resp.status_code == 404:
        return False, f"No WordPress REST API at {site_url}/wp-json (404): check the site URL"
    if resp.status_code != 200:
        return False, f"WordPress answered HTTP {resp.status_code}"
    try:
        me = resp.json()
    except ValueError:
        return False, "The site answered, but not with WordPress REST API data"
    caps = me.get("capabilities") if isinstance(me, dict) else None
    if not isinstance(caps, dict):
        return False, "WordPress did not return the user's permissions (is this a WordPress site?)"
    missing = [what for cap, what in REQUIRED_CAPABILITIES.items() if not caps.get(cap)]
    name = str(me.get("username") or me.get("slug") or me.get("name") or "?")[:80]
    roles = ", ".join(str(r) for r in (me.get("roles") or []))[:80] or "no role"
    if missing:
        return False, f"Connected as {name} ({roles}), but this user cannot {', '.join(missing)}: use an Author or Editor account"
    # The agent only writes its own posts: a leaked administrator password would hand over the whole site.
    admin = (". This is an administrator account, which can do far more than needed: an Author account is safer"
             if caps.get("manage_options") else "")
    return True, f"Connected as {name} ({roles}): can write, schedule and upload images{admin}"

