import hashlib
import logging
import os
import re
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
    "img": {"src", "alt", "width", "height", "loading"},
    "th": {"scope"},
}
_ALLOWED_URL_SCHEMES = {"http", "https"}


def _href_filter(tag: str, attr: str, value: str) -> "str | None":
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
        # pipeline uploaded); never hotlinked or tracking images.
        parts = urlsplit(value)
        own = _site_host()
        host = (parts.hostname or "").lower().removeprefix("www.")
        if parts.scheme != "https" or not own or host != own or "\\" in value:
            return None
    if tag == "img" and attr in ("width", "height") and not value.isdigit():
        return None
    return value


_HREF_RE = re.compile(r'<a\b[^>]*\bhref="([^"]*)"', re.IGNORECASE)
_A_OPEN_RE = re.compile(r'<a\b([^>]*)\bhref="([^"]*)"([^>]*)>', re.IGNORECASE)


def _site_host() -> str:
    import seo

    return seo.site_host()


def sanitize_post_html(html: str, site_host: "str | None" = None) -> str:
    """Allow-listed HTML. Links to other sites get rel="noopener noreferrer nofollow";
    links to the post's own site (internal links) stay followed, so they pass
    authority between the site's pages as the SEO standard intends."""
    clean = nh3.clean(
        html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes=_ALLOWED_URL_SCHEMES,
        attribute_filter=_href_filter,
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


def _get_required_env(name: str) -> str:
    value = os.environ.get(name, "").strip().strip('"').strip("'")
    if not value:
        raise WordPressError(f"Missing required environment variable: {name}", retryable=False, kind="config")
    return value


def _wp_auth_and_url() -> tuple[str, tuple[str, str], dict[str, str]]:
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
    headers = {
        "Accept": "application/json",
        "User-Agent": "ContentAgent/1.0",
    }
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
        resp = requests.get(f"{site_url}/wp-json/wp/v2/users/me", auth=auth, headers=headers, timeout=30)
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


def find_post_by_request_id(request_id: str) -> dict | None:
    """The draft this agent created earlier for this request, if any.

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
        "status": "draft",
        "author": own_id,
        "context": "edit",
        "per_page": 10,
        "_fields": "id,status,link,content,author,featured_media",
    }
    try:
        resp = requests.get(endpoint, auth=auth, headers=headers, params=params, timeout=30)
    except requests.RequestException as exc:
        raise WordPressError(f"WordPress lookup for {request_id} failed: {exc}") from exc
    if resp.status_code == 400:
        # Some security plugins refuse search queries. The local checkpoint
        # still prevents duplicates; only lost-response recovery is lost.
        logger.warning("WordPress refused the duplicate-draft lookup (HTTP 400); relying on local checkpoints")
        return None
    if resp.status_code != 200:
        raise WordPressError(
            f"WordPress lookup HTTP {resp.status_code} for {request_id}: {resp.text[:200]}", resp.status_code
        )
    try:
        posts = resp.json()
    except ValueError as exc:
        raise WordPressError(f"WordPress lookup returned invalid JSON: {resp.text[:200]}", resp.status_code) from exc
    marker = request_marker(request_id)
    for post in posts if isinstance(posts, list) else []:
        content = post.get("content") or {}
        raw = content.get("raw", "") if isinstance(content, dict) else str(content)
        # Re-check server-side filters: a plugin could ignore author/status params.
        if post.get("author") != own_id or post.get("status") != "draft":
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
            resp = requests.get(endpoint, auth=auth, headers=headers, params=params, timeout=20)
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
            resp = requests.get(endpoint, auth=auth, headers=headers, params=params, timeout=45)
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
        resp = requests.get(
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


def update_post_content(post_id: int, content: str) -> None:
    """Replace a published post's content (WordPress keeps the previous version as a revision)."""
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"
    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(endpoint, auth=auth, headers=headers, json={"content": content}, timeout=45)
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
_MEDIA_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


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
    try:
        resp = requests.get(f"{site_url}/wp-json/wp/v2/media", auth=auth, headers=headers, params=params, timeout=30)
    except requests.RequestException as exc:
        raise WordPressError(f"WordPress media lookup for {request_id} failed: {exc}") from exc
    if resp.status_code == 400:
        logger.warning("WordPress refused the media lookup (HTTP 400); relying on local checkpoints")
        return None
    if resp.status_code != 200:
        raise WordPressError(f"WordPress media lookup HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
    try:
        items = resp.json()
    except ValueError as exc:
        raise WordPressError(f"WordPress media lookup returned invalid JSON: {resp.text[:200]}", resp.status_code) from exc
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
            resp = requests.post(endpoint, auth=auth, headers=headers, json=payload, timeout=45)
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

        filename = f"{make_slug(slug, 50, 6) or 'featured'}-{digest}.{_MEDIA_EXT[mime]}"
    endpoint = f"{site_url}/wp-json/wp/v2/media"
    upload_headers = {
        **headers,
        "Content-Type": mime,
        "Content-Disposition": f'attachment; filename="{filename}"',
    }
    attempts = _attempts()
    resp: requests.Response | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(endpoint, auth=auth, headers=upload_headers, data=data, timeout=120)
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
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"
    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(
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
) -> dict:
    """Create the post as a draft, at most once per request_id.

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
    clean_title = sanitize_post_title(title)
    clean_html = sanitize_post_html(html_content)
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
            resp = requests.post(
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
    preview_url = data.get("link") or f"{site_url}/?p={post_id}&preview=true"
    return {
        "post_id": post_id,
        "preview_url": preview_url,
        "status": created_status,
        "featured_media": int(data.get("featured_media") or 0),
        "reused": False,
    }


def _set_wordpress_post_status(post_id: int, status: str) -> str:
    # Setting a status is idempotent, so transient failures are retried.
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"

    attempts = _attempts()
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(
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


def revert_wordpress_post_to_draft(post_id: int) -> None:
    _set_wordpress_post_status(post_id, "draft")

