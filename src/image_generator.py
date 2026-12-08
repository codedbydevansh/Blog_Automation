"""Featured image for each blog post, generated through OpenRouter.

Settings (.env):
  FEATURED_IMAGE_ENABLED   true | false (default true). When true every draft
                           gets a generated featured image, and a request whose
                           image cannot be generated is retried, not drafted
                           without one.
  IMAGE_MODEL              OpenRouter image model
                           (default bytedance-seed/seedream-5-0-flash)
  IMAGE_ASPECT_RATIO       default 16:9 (a wide blog header)
  IMAGE_STYLE              optional style sentence appended to the prompt
  IMAGE_MAX_WIDTH          resize to at most this many pixels wide (default 1600)
  OPENROUTER_API_KEY       shared with the text models

The image costs money on OpenRouter; its tokens and cost are added to the
same USAGE counters as the text calls, so the approval card and execution log
show the real total.
"""

from __future__ import annotations

import base64
import io
import ipaddress
import logging
import os
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

import safe_http
from llm_client import OPENROUTER_URL, _headers, record_usage
from reliability import env_flag

logger = logging.getLogger("image-generator")

DEFAULT_IMAGE_MODEL = "bytedance-seed/seedream-5-0-flash"
_MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
# Decoding is refused above this many pixels (a 4K image is ~8.3M): a tiny
# compressed file can otherwise expand to gigabytes in memory.
_MAX_PIXELS = 40_000_000

DEFAULT_STYLE = (
    "Modern editorial illustration, clean composition, soft natural lighting, "
    "professional colour palette, high detail."
)


class ImageGenerationError(RuntimeError):
    """An image failure that knows whether retrying can help (read by classify_error)."""

    def __init__(self, message: str, retryable: bool = True, kind: str = "image_generation"):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind


@dataclass
class GeneratedImage:
    data: bytes
    mime: str          # image/jpeg | image/png | image/webp
    alt_text: str
    prompt: str
    model: str
    cost_usd: float = 0.0

    @property
    def extension(self) -> str:
        return {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[self.mime]


def featured_image_enabled() -> bool:
    return env_flag("FEATURED_IMAGE_ENABLED", True)


def image_model() -> str:
    return os.environ.get("IMAGE_MODEL", "").strip() or DEFAULT_IMAGE_MODEL


_TAG_RE = re.compile(r"<[^>]*>")


def _plain(text: str) -> str:
    return " ".join(_TAG_RE.sub(" ", text or "").split())


def alt_text_for(title: str) -> str:
    """Alt text built from the blog title: plain text, at most 125 characters."""
    title = _plain(title)
    if len(title) > 110:
        title = title[:109].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return f"Illustration for {title}" if title else "Blog featured image"


def build_prompt(title: str, summary: str = "") -> str:
    title = _plain(title)[:200]
    summary = _plain(summary)[:300]
    style = os.environ.get("IMAGE_STYLE", "").strip() or DEFAULT_STYLE
    parts = [
        f'A featured header image for a blog article titled "{title}".',
    ]
    if summary:
        parts.append(f"The article is about: {summary}")
    parts.append(
        "Show the idea visually with a clear central subject. "
        "Do not include any text, letters, words, numbers, captions, logos or watermarks."
    )
    parts.append(style)
    return " ".join(parts)


def _sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _require_public_host(host: str, port: int) -> None:
    """Refuse to download from this machine or a private network (SSRF guard)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ImageGenerationError(f"Image host {host!r} could not be resolved: {exc}") from exc
    for info in infos:
        addr = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if not safe_http.is_public_ip(addr):
            raise ImageGenerationError(
                f"Image URL points to a non-public address ({addr}); refusing to download it",
                retryable=False,
            )


def _decode_image_url(url: str) -> bytes:
    """Bytes of a data: URL or an https URL returned by the model."""
    if url.startswith("data:"):
        header, _, payload = url.partition(",")
        if ";base64" not in header:
            raise ImageGenerationError("Image data URL is not base64-encoded", retryable=True)
        if len(payload) > _MAX_DOWNLOAD_BYTES * 4 // 3 + 4:
            raise ImageGenerationError("Generated image is larger than 25 MB", retryable=False)
        try:
            return base64.b64decode(payload, validate=False)
        except ValueError as exc:
            raise ImageGenerationError(f"Image data URL could not be decoded: {exc}") from exc
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ImageGenerationError("Image model returned an unsupported image URL", retryable=True)
    _require_public_host(parts.hostname, parts.port or 443)
    try:
        # No redirects: a redirect could lead to an address the check above refused.
        # safe_http repeats the check when the socket opens and connects to the
        # checked address, so DNS rebinding between check and connect is refused.
        resp = safe_http.get(url, timeout=60, stream=True, allow_redirects=False)
        resp.raise_for_status()
        buf = io.BytesIO()
        for chunk in resp.iter_content(64 * 1024):
            buf.write(chunk)
            if buf.tell() > _MAX_DOWNLOAD_BYTES:
                raise ImageGenerationError("Generated image is larger than 25 MB", retryable=False)
        return buf.getvalue()
    except safe_http.UnsafeAddressError as exc:
        raise ImageGenerationError(
            f"Image URL points to a non-public address ({exc}); refusing to download it", retryable=False,
        ) from exc
    except requests.RequestException as exc:
        raise ImageGenerationError(f"Downloading the generated image failed: {exc}") from exc


def optimise_for_web(data: bytes, mime: str) -> tuple[bytes, str]:
    """Resize to IMAGE_MAX_WIDTH and re-encode as JPEG. Without Pillow the original is kept."""
    try:
        from PIL import Image
    except ImportError:
        logger.warning("Pillow is not installed; uploading the image without resizing")
        return data, mime
    raw = os.environ.get("IMAGE_MAX_WIDTH", "").strip()
    max_width = max(320, min(int(raw), 4096)) if raw.isdigit() else 1600
    try:
        with Image.open(io.BytesIO(data)) as src:
            # open() only reads the header, so the size is known before decoding.
            if src.width * src.height > _MAX_PIXELS:
                raise ImageGenerationError(
                    f"Generated image is {src.width}x{src.height} pixels; refusing to decode it",
                    retryable=False,
                )
            src.load()
            img: Image.Image = src
            if img.width > max_width:
                img = img.resize(
                    (max_width, round(img.height * max_width / img.width)), Image.Resampling.LANCZOS
                )
            if img.mode != "RGB":
                img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=85, optimize=True, progressive=True)
    except ImageGenerationError:
        raise
    except Exception as exc:  # noqa: BLE001 - a corrupt image is a bad generation
        raise ImageGenerationError(f"Generated image could not be read: {exc}") from exc
    return out.getvalue(), "image/jpeg"


def generate_featured_image(title: str, summary: str = "", *, timeout: float = 180) -> GeneratedImage:
    """Generate one featured image for the post. Raises ImageGenerationError."""
    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise ImageGenerationError(
            "Featured images need OPENROUTER_API_KEY (or set FEATURED_IMAGE_ENABLED=false)",
            retryable=False, kind="config",
        )
    model = image_model()
    prompt = build_prompt(title, summary)
    body: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "modalities": ["image"],
        "usage": {"include": True},
    }
    aspect = os.environ.get("IMAGE_ASPECT_RATIO", "16:9").strip()
    if aspect:
        body["image_config"] = {"aspect_ratio": aspect}

    try:
        resp = requests.post(OPENROUTER_URL, headers=_headers(), json=body, timeout=timeout)
    except requests.Timeout as exc:
        raise ImageGenerationError(f"Image generation timed out: {exc}", kind="timeout") from exc
    except requests.RequestException as exc:
        raise ImageGenerationError(f"Image generation request failed: {exc}", kind="network") from exc

    if resp.status_code in (401, 403):
        raise ImageGenerationError(f"OpenRouter HTTP {resp.status_code}: {resp.text[:200]}", retryable=False, kind="auth")
    if resp.status_code == 402:
        raise ImageGenerationError(f"OpenRouter HTTP 402: {resp.text[:200]}", retryable=False, kind="billing")
    if resp.status_code in (400, 404):
        # Unknown model, unsupported option, or a refused prompt: the same
        # request will be refused again.
        raise ImageGenerationError(
            f"Image model {model} refused the request (HTTP {resp.status_code}): {resp.text[:300]}",
            retryable=False, kind="config" if resp.status_code == 404 else "image_generation",
        )
    if resp.status_code != 200:
        raise ImageGenerationError(
            f"Image generation HTTP {resp.status_code}: {resp.text[:200]}",
            kind="rate_limit" if resp.status_code == 429 else "server",
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise ImageGenerationError(f"Image generation returned invalid JSON: {resp.text[:200]}") from exc
    if "error" in data:
        raise ImageGenerationError(f"Image generation error: {str(data['error'])[:300]}")

    usage = data.get("usage") or {}
    cost = float(usage.get("cost") or 0.0)
    served_model = str(data.get("model") or model)
    record_usage(
        "openrouter", served_model,
        int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), cost,
    )

    message = ((data.get("choices") or [{}])[0].get("message") or {})
    images = message.get("images") or []
    url = ""
    for item in images:
        url = ((item or {}).get("image_url") or {}).get("url", "")
        if url:
            break
    if not url:
        raise ImageGenerationError(f"Image model {served_model} returned no image")

    raw = _decode_image_url(url)
    mime = _sniff_mime(raw)
    if mime is None:
        raise ImageGenerationError("Image model returned data that is not a PNG, JPEG or WebP image")
    out, mime = optimise_for_web(raw, mime)
    logger.info("Featured image generated by %s (%d KB, $%.4f)", served_model, len(out) // 1024, cost)
    return GeneratedImage(
        data=out, mime=mime, alt_text=alt_text_for(title), prompt=prompt, model=served_model, cost_usd=cost,
    )
