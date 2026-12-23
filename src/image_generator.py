"""Featured image for each blog post, generated through OpenRouter.

Settings (.env):
  FEATURED_IMAGE_ENABLED   true | false (default true). When true every draft
                           gets a generated featured image, and a request whose
                           image cannot be generated is retried, not drafted
                           without one.
  IMAGE_MODEL              OpenRouter image model
                           (default bytedance-seed/seedream-5-0-flash)
  IMAGE_ASPECT_RATIO       default 16:9 (a wide blog header)
  IMAGE_STYLE              optional style sentence appended to the prompt. A registry
                           client's own style (image_style.py: typed in the admin panel,
                           else learned from its blog's images) wins over it
  IMAGE_MAX_WIDTH          resize to at most this many pixels wide (default and
                           ceiling 2048: 2K, 2048x1152 at 16:9; no side is ever
                           over 2048), then sharpen lightly
  LOGO_*                   site logo watermark: see branding.py
  IMAGE_FORMAT             webp (default) or jpeg. WordPress sites that refuse
                           WebP uploads get a JPEG copy automatically.
  IMAGE_MAX_KB             file size budget (default 200). Quality steps down
                           until the image fits; it is never cropped or shrunk.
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
import time
import os
import re
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import requests

import branding
import llm_spend
import image_concept
import image_style
import safe_http
from llm_client import OPENROUTER_URL, _headers, record_usage
from reliability import env_flag

logger = logging.getLogger("image-generator")

DEFAULT_IMAGE_MODEL = "bytedance-seed/seedream-5-0-flash"
_MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
# Decoding is refused above this many pixels (a 4K image is ~8.3M): a tiny
# compressed file can otherwise expand to gigabytes in memory.
_MAX_PIXELS = 40_000_000
# 2K: the largest featured image published. Bigger files only slow the page down;
# no theme shows a header wider than this.
MAX_SIDE = 2048

# Photographic by default: an editorial photo reads as more believable than stock
# illustration. IMAGE_STYLE replaces this sentence (e.g. a brand illustration style).
DEFAULT_STYLE = (
    "Style: professional editorial photograph, full-frame camera with a 35mm lens, soft natural window "
    "light, true-to-life colours and skin texture, gentle depth of field, high detail, magazine quality."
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
    # The picture before its headline and logo, kept so the admin panel can change them
    # without a new generation (b"" = none), and how it was drawn.
    base_data: bytes = b""
    base_mime: str = ""
    settings: dict = field(default_factory=dict)
    # True when the scene came from art direction (image_concept): alt_text then describes
    # that scene, not the article's image_alt, and is the alt text to use.
    art_directed: bool = False
    note: str = ""      # why an earlier image source was not used (image_fallback.py)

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


def alt_text_for(title: str, scene: str = "") -> str:
    """Alt text, plain and at most 125 characters.

    scene: what the image was asked to show (the article's image_alt). It is the
    best alt text, because the picture was drawn from it. Without one, the title
    is the fallback.
    """
    scene = _plain(scene)
    if scene:
        return scene if len(scene) <= 125 else scene[:124].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    title = _plain(title)
    if len(title) > 110:
        title = title[:109].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return f"Illustration for {title}" if title else "Blog featured image"


# Chat models that can also draw (Gemini image, GPT-5 image) answer with text and an image;
# image-only models (Seedream, FLUX, gpt-image, ...) take "image" alone.
_TEXT_AND_IMAGE_PREFIXES = ("google/gemini", "openai/gpt-5")


def output_modalities(model: str) -> list[str]:
    return ["image", "text"] if model.lower().startswith(_TEXT_AND_IMAGE_PREFIXES) else ["image"]


def logo_corner(look: image_style.Look, headline: bool = True) -> str:
    """The logo's corner (LOGO_POSITION), moved off the headline: a headline on the right sends a
    right-hand logo to the left, and a bottom band keeps the logo on its right end."""
    corner = branding.position()
    if not headline:
        return corner
    vertical, side = corner.split("-")
    if look.layout == "right" and side == "right":
        return f"{vertical}-left"
    if look.layout == "left" and side == "left":
        return f"{vertical}-right"
    if look.layout == "bottom" and corner == "bottom-left":
        return "bottom-right"
    return corner


def style_sentence(client: image_style.ClientStyle) -> str:
    """The look of this image: a fresh art direction, the client's own vibe, or the default."""
    look = client.look
    if look.mode == "fresh" and look.art in image_style.FRESH_ART:
        # A fresh look (image_style.choose_look): a different art direction from the client's usual one.
        style = image_style.FRESH_ART[look.art] + " A new, original image."
        if client.colors:
            style += f" Use {', '.join(client.colors[:3])} as accent colours so it still fits the brand."
        return style
    vibe = image_concept.vibe_only(client.style)
    if vibe:
        # The look of the client's own blog images (colours, light, mood, finish); never its usual
        # props, or every image shows the same gavel and scales.
        return (f"Look and feel, matching the rest of this blog: {vibe} Take only the colours, light, mood "
                "and finish from this; the subject and objects are only those of the scene above. "
                "Create a new, original image; do not copy any existing picture.")
    return os.environ.get("IMAGE_STYLE", "").strip() or DEFAULT_STYLE


def composition_sentence(client: image_style.ClientStyle) -> str:
    """Where the subject goes and which areas stay calm for the headline and the logo."""
    look = client.look
    headline = client.text_on_image
    if headline:
        tones = "the darker tones of the scene" if look.tone == "dark" else "bright, light, airy tones"
        if look.layout == "bottom":
            where, subject = "bottom 40% of the frame", "in the upper part of the frame, centred"
        elif look.layout == "right":
            where, subject = "right 45% of the frame", "in the left half of the frame"
        else:
            where, subject = "left 45% of the frame", "in the right half of the frame"
        composition = (
            f"Composition: wide 16:9 banner. Put the one clear focal subject {subject}. "
            f"Keep the {where} calm and simple: softly blurred background in {tones}, "
            "with no people, hands, faces or important objects there, because a headline is placed over it later."
        )
    else:
        composition = (
            "Composition: one clear focal subject, uncluttered background, wide 16:9 framing, the subject "
            "kept in the centre of the frame (the edges may be cropped)."
        )
    if branding.watermark_enabled():
        corner = logo_corner(look, bool(headline)).replace("-", " ")
        composition += (
            f" Keep the {corner} corner calm, plain background with no faces, hands or important objects, "
            "because a small logo is placed there."
        )
    return composition


def build_prompt(title: str, summary: str = "", scene: str = "", keyword: str = "") -> str:
    """scene: the exact scene to draw, which is also the image's alt text, so the two match.
    keyword: the article's focus keyword. The picture must show its meaning through what it
    shows, so a reader who sees only the image can tell what the article is about.

    The client's style (image_style.for_client, set by the runner) decides the look. The
    model never draws text: for a client with text on images it leaves the left side calm,
    and generate_featured_image sets the title there itself (image_style.draw_headline).
    """
    client = image_style.current()
    title = _plain(title)[:200]
    summary = _plain(summary)[:300]
    scene = _plain(scene)[:700]
    keyword = _plain(keyword)[:80]
    style = style_sentence(client)
    parts = [
        f'A featured header image for a blog article titled "{title}".',
    ]
    if keyword:
        parts.append(
            f'The topic is "{keyword}". Someone who sees only this picture, without reading the article, '
            "must understand that topic at a glance: show the specific product, task, problem or outcome it "
            "names through objects, actions and setting, not a generic office or stock scene."
        )
    if summary:
        parts.append(f"The article's main point: {summary}")
    if scene:
        parts.append(f"Depict exactly this scene: {scene}")
    parts.append(composition_sentence(client))
    parts.append(
        "Quality: sharp focus on the subject, natural proportions, realistic hands with five fingers, natural "
        "faces and eyes, clean edges, no distortion, no motion blur."
    )
    parts.append(
        "Strictly no text: no letters, words, numbers, captions, signs or labels, and no logos or "
        "watermarks. Screens and dashboards may show the topic through charts, graphs, icons, cards, map "
        "pins and progress bars, but with no readable words or numbers; papers and signs stay blank or out "
        "of focus."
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


# Quality steps tried in order until the file fits IMAGE_MAX_KB.
_QUALITY_STEPS = {"WEBP": (82, 76, 70, 64, 58, 52), "JPEG": (85, 80, 74, 68, 62, 56)}
_FORMAT_MIME = {"WEBP": "image/webp", "JPEG": "image/jpeg"}


def _output_format() -> str:
    raw = os.environ.get("IMAGE_FORMAT", "").strip().lower()
    return "JPEG" if raw in {"jpeg", "jpg"} else "WEBP"


def _max_bytes() -> int:
    raw = os.environ.get("IMAGE_MAX_KB", "").strip()
    return (max(30, min(int(raw), 5000)) if raw.isdigit() else 200) * 1024


def _encode(img, fmt: str, quality: int) -> bytes:
    out = io.BytesIO()
    if fmt == "WEBP":
        img.save(out, format="WEBP", quality=quality, method=6)
    else:
        img.save(out, format="JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def _encode_within_budget(img, fmt: str) -> bytes:
    """The highest quality step that fits the size budget; the lowest step if none does."""
    budget = _max_bytes()
    out = b""
    for quality in _QUALITY_STEPS[fmt]:
        out = _encode(img, fmt, quality)
        if len(out) <= budget:
            return out
    logger.warning(
        "Featured image is %d KB at the lowest quality step; over the %d KB budget", len(out) // 1024, budget // 1024
    )
    return out


def to_jpeg(data: bytes) -> bytes:
    """A JPEG copy within the size budget, for sites that refuse WebP uploads."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as src:
        if src.width * src.height > _MAX_PIXELS:
            raise ImageGenerationError(f"Image is {src.width}x{src.height} pixels; refusing to decode it", retryable=False)
        img = src.convert("RGB")
    return _encode_within_budget(img, "JPEG")


def _web_image(data: bytes):
    """The picture as an RGB PIL image resized for the web: within IMAGE_MAX_WIDTH and MAX_SIDE,
    lightly sharpened after a downscale. Raises ImageGenerationError for an unreadable image."""
    from PIL import Image, ImageFilter

    raw = os.environ.get("IMAGE_MAX_WIDTH", "").strip()
    max_width = max(320, min(int(raw), MAX_SIDE)) if raw.isdigit() else MAX_SIDE
    try:
        with Image.open(io.BytesIO(data)) as src:
            # open() only reads the header, so the size is known before decoding.
            if src.width * src.height > _MAX_PIXELS:
                raise ImageGenerationError(
                    f"Image is {src.width}x{src.height} pixels; refusing to decode it", retryable=False,
                )
            src.load()
            logger.info("Image is %dx%d", src.width, src.height)
            img = src.convert("RGB") if src.mode != "RGB" else src.copy()
    except ImageGenerationError:
        raise
    except Exception as exc:  # noqa: BLE001 - a corrupt image is a bad generation
        raise ImageGenerationError(f"Image could not be read: {exc}") from exc
    # Within max_width, and no side over MAX_SIDE (a tall or square image too).
    scale = min(max_width / img.width, MAX_SIDE / img.height)
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.LANCZOS)
        # Downscaling softens fine detail; a light unsharp mask restores crisp edges
        # without halos (threshold 3 leaves smooth skin and sky alone).
        img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=3))
    return img


def _compose(img, logo=None, headline: str = "", style: image_style.ClientStyle | None = None,
             where: str | None = None, size: str = "medium"):
    """img with the headline set and the logo stamped (either may be left out)."""
    if headline:
        img = image_style.draw_headline(img, headline, style or image_style.ClientStyle())
    if logo is not None:
        img = branding.apply_watermark(img, logo, where, size=size)
    return img


# The clean copy (no headline, no logo) is the source of later edits, so it is kept at a high
# quality, not squeezed into IMAGE_MAX_KB: each edit encodes it once more.
_BASE_QUALITY = 90


def _encode_base(img) -> tuple[bytes, str]:
    return _encode(img, "WEBP", _BASE_QUALITY), "image/webp"


def optimise_for_web(data: bytes, mime: str, logo=None, headline: str = "",
                     style: image_style.ClientStyle | None = None) -> tuple[bytes, str]:
    """Resize to IMAGE_MAX_WIDTH, sharpen, set the headline, stamp the logo, and re-encode as
    WebP (or IMAGE_FORMAT=jpeg) within IMAGE_MAX_KB.

    logo: an RGBA PIL image (branding.load_logo()), or None for no watermark.
    headline: the blog title to set on the image in the client's brand colours ('' = none).
    Without Pillow the original is kept.
    """
    out = optimise_with_base(data, mime, logo, headline, style)
    return out[0], out[1]


def optimise_with_base(data: bytes, mime: str, logo=None, headline: str = "",
                       style: image_style.ClientStyle | None = None,
                       where: str | None = None) -> tuple[bytes, str, bytes, str]:
    """optimise_for_web(), and the clean copy before the headline and logo: (image, mime, clean, clean mime).

    The clean copy lets the admin panel move or remove the logo later without a new
    generation. Without Pillow: the original, and no clean copy (b"").
    """
    try:
        import PIL  # noqa: F401
    except ImportError:
        logger.warning("Pillow is not installed; uploading the image without resizing")
        return data, mime, b"", ""
    fmt = _output_format()
    img = _web_image(data)
    try:
        base, base_mime = _encode_base(img)
        out = _encode_within_budget(_compose(img, logo, headline, style, where), fmt)
    except ImageGenerationError:
        raise
    except Exception as exc:  # noqa: BLE001 - a corrupt image is a bad generation
        raise ImageGenerationError(f"Generated image could not be read: {exc}") from exc
    return out, _FORMAT_MIME[fmt], base, base_mime


def clean_copy(data: bytes) -> tuple[bytes, str]:
    """An uploaded replacement, resized for the web, as a clean copy (no headline, no logo)."""
    return _encode_base(_web_image(data))


def render_featured(base: bytes, logo=None, headline: str = "", style: image_style.ClientStyle | None = None,
                    *, where: str | None = None, size: str = "medium") -> tuple[bytes, str]:
    """The featured image drawn again from its clean copy, with the logo at `where` in `size`
    and the headline (no AI call). Encoded as optimise_for_web() does."""
    fmt = _output_format()
    img = _compose(_web_image(base), logo, headline, style, where, size)
    return _encode_within_budget(img, fmt), _FORMAT_MIME[fmt]


def generate_featured_image(
    title: str, summary: str = "", *, scene: str = "", keyword: str = "", timeout: float = 90, model: str = ""
) -> GeneratedImage:
    """Generate one featured image for the post. Raises ImageGenerationError.

    scene: the scene to draw (the article's image_alt). The image is drawn from it and it
    becomes the alt text, so the two describe the same picture. summary is used without one.
    keyword: the focus keyword. The picture is drawn to show its meaning; the keyword
    itself is never drawn by the model. A client with text on images gets its title set on
    the image by image_style.draw_headline, spelled exactly, in its brand colours.
    timeout: a healthy generation takes 15-60s; one that has not answered in 90s has hung,
    and the caller's retry is quicker than waiting longer.
    """
    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise ImageGenerationError(
            "Featured images need OPENROUTER_API_KEY (or set FEATURED_IMAGE_ENABLED=false)",
            retryable=False, kind="config",
        )
    model = model or image_model()
    client = image_style.current()
    # A new idea for this image (image_concept.py), unlike the client's recent ones; the
    # article's own scene when art direction is off or fails.
    concept = image_concept.direct(
        _plain(title), keyword=keyword, summary=summary, scene=scene, medium=style_sentence(client),
        vibe=image_concept.vibe_only(client.style), composition=composition_sentence(client),
        recent=list(client.recent_scenes), story=client.storytelling,
    )
    prompt = build_prompt(title, summary, concept.scene if concept else scene, keyword)
    alt_text = concept.alt if concept else alt_text_for(title, scene)
    body: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "modalities": output_modalities(model),
        "usage": {"include": True},
    }
    aspect = os.environ.get("IMAGE_ASPECT_RATIO", "16:9").strip()
    if aspect:
        body["image_config"] = {"aspect_ratio": aspect}

    llm_spend.check()
    sent = time.monotonic()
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
        int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), cost, kind="image",
        schema="FeaturedImage", seconds=time.monotonic() - sent,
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
    headline = image_style.headline_for(title) if client.text_on_image else ""
    logo = branding.load_logo()
    corner = logo_corner(client.look, bool(headline))
    out, mime, base, base_mime = optimise_with_base(raw, mime, logo, headline, client, where=corner)
    # look: saved with the image, so an edit in the admin panel draws the headline the same way.
    settings = {"logo": logo is not None, "position": corner, "size": "medium",
                "headline": bool(headline), "look": client.look.as_dict()}
    look = client.look
    # Tokens shown so the run's COMPLETED total adds up against the per-call lines (audit row 96).
    logger.info("Featured image generated by %s (%d KB, %d tokens, $%.4f), %s look: %s%s", served_model,
                len(out) // 1024,
                int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0), cost, look.mode, f"{look.art} art, " if look.art else "", f"headline {look.layout} on {look.tone}"
                if headline else "no headline")
    return GeneratedImage(
        data=out, mime=mime, alt_text=alt_text, prompt=prompt, model=served_model, cost_usd=cost,
        base_data=base, base_mime=base_mime, settings=settings, art_directed=concept is not None,
    )
