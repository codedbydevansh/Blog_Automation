import os
import re
from html import unescape
from urllib.parse import urlsplit

import nh3
import requests

# Model output is untrusted (it is steered by sheet cells). WordPress only
# applies its own kses filter to users without unfiltered_html, so sanitise
# here as well: keep the structural tags the generator is asked to produce
# and drop everything else (scripts, iframes, styles, on* attributes, ...).
_ALLOWED_TAGS = {"h2", "h3", "p", "ul", "ol", "li", "strong", "em", "a"}
_ALLOWED_ATTRIBUTES = {"a": {"href", "title"}}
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
    return value


def sanitize_post_html(html: str) -> str:
    return nh3.clean(
        html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes=_ALLOWED_URL_SCHEMES,
        attribute_filter=_href_filter,
        link_rel="noopener noreferrer nofollow",
    ).strip()


_HREF_RE = re.compile(r'<a\b[^>]*\bhref="([^"]*)"', re.IGNORECASE)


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
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _wp_auth_and_url() -> tuple[str, tuple[str, str], dict[str, str]]:
    site_url = _get_required_env("WP_SITE_URL").rstrip("/")
    if "://" not in site_url:
        site_url = f"https://{site_url}"
    if not site_url.lower().startswith("https://"):
        # The Application Password is sent via HTTP Basic auth on every
        # request; refuse anything that would send it in cleartext.
        raise RuntimeError("WP_SITE_URL must use https:// (refusing to send credentials over plain HTTP)")

    username = _get_required_env("WP_USERNAME")
    app_password = _get_required_env("WP_APP_PASSWORD").replace(" ", "")
    headers = {
        "Accept": "application/json",
        "User-Agent": "ContentAgent/1.0",
    }
    return site_url, (username, app_password), headers


def create_wordpress_draft(title: str, html_content: str) -> dict:
    # Always a draft: the Discord approval flow is the only path to publishing.
    site_url, auth, headers = _wp_auth_and_url()
    clean_title = sanitize_post_title(title)
    clean_html = sanitize_post_html(html_content)
    if not clean_title or not clean_html:
        raise RuntimeError("Post title or content is empty after HTML sanitisation; refusing to create draft.")

    endpoint = f"{site_url}/wp-json/wp/v2/posts"
    payload = {
        "title": clean_title,
        "content": clean_html,
        "status": "draft",
    }

    try:
        resp = requests.post(
            endpoint,
            auth=auth,
            headers=headers,
            json=payload,
            timeout=45,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"WordPress request failed for {endpoint}: {exc}") from exc

    if resp.status_code not in (200, 201):
        allow_hdr = resp.headers.get("Allow", "")
        raise RuntimeError(
            f"WordPress HTTP {resp.status_code} "
            f"(endpoint={endpoint}, final_url={resp.url}, allow={allow_hdr}): {resp.text[:250]}"
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(
            f"WordPress returned HTTP {resp.status_code} with invalid JSON "
            f"(endpoint={endpoint}, final_url={resp.url}): {resp.text[:250]}"
        ) from exc

    post_id = int(data["id"])
    created_status = data.get("status", "draft")
    if created_status != "draft":
        raise RuntimeError(
            f"WordPress created post {post_id} with status {created_status!r} instead of 'draft'; "
            "refusing to continue. Check the site for plugins that change post status on create."
        )
    preview_url = data.get("link") or f"{site_url}/?p={post_id}&preview=true"
    return {
        "post_id": post_id,
        "preview_url": preview_url,
        "status": created_status,
    }


def _set_wordpress_post_status(post_id: int, status: str) -> str:
    site_url, auth, headers = _wp_auth_and_url()
    endpoint = f"{site_url}/wp-json/wp/v2/posts/{int(post_id)}"

    try:
        resp = requests.post(
            endpoint,
            auth=auth,
            headers=headers,
            json={"status": status},
            timeout=45,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"WordPress set status={status} failed for post {post_id}: {exc}") from exc

    if resp.status_code not in (200, 201):
        raise RuntimeError(
            f"WordPress set status={status} HTTP {resp.status_code} for post {post_id}: {resp.text[:250]}"
        )

    data = resp.json()
    return data.get("link") or f"{site_url}/?p={post_id}"


def publish_wordpress_post_by_id(post_id: int) -> str:
    return _set_wordpress_post_status(post_id, "publish")


def revert_wordpress_post_to_draft(post_id: int) -> None:
    _set_wordpress_post_status(post_id, "draft")

