import os
import requests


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


def create_wordpress_draft(title: str, html_content: str, status: str = "draft") -> dict:
    site_url, auth, headers = _wp_auth_and_url()
    clean_status = status.strip().lower()
    if clean_status not in {"draft", "publish", "pending", "private"}:
        clean_status = "draft"

    endpoint = f"{site_url}/wp-json/wp/v2/posts"
    payload = {
        "title": title,
        "content": html_content,
        "status": clean_status,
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
    preview_url = data.get("link") or f"{site_url}/?p={post_id}&preview=true"
    return {
        "post_id": post_id,
        "preview_url": preview_url,
        "status": data.get("status", clean_status),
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


def publish_wordpress_post(title: str, html_content: str, status: str = "draft") -> str:
    created = create_wordpress_draft(title=title, html_content=html_content, status=status)
    return created["preview_url"]