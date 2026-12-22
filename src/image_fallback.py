"""A post never lacks a featured image: Seedream, then an optional second model, then a drawn one.

  1. IMAGE_MODEL (image_generator.py), tried again with backoff on timeouts, 429 and 5xx
  2. image_fallback.second_model in config/seo.json (or IMAGE_FALLBACK_MODEL), '' = none
  3. a branded picture drawn by our own code: brand colours, headline and logo. No network needed.

Every picture must open and be a wide image of a usable size before it is accepted. The approval card
says which source was used and why.
"""

from __future__ import annotations

import io
import logging
import os
from typing import Any

import branding
import image_generator as ig
import image_style
import seo_config
from reliability import one_line, redact, retry_call

logger = logging.getLogger("image-fallback")

SIZE = (2048, 1152)
MIN_WIDTH, MIN_HEIGHT = 1000, 500
TEMPLATE = "branded template (drawn by code)"


def check_size(data: bytes) -> None:
    """The picture opens completely and has the asked shape. Raises a retryable ImageGenerationError."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            w, h = img.size
    except Exception as exc:
        raise ig.ImageGenerationError(f"the generated image does not open: {type(exc).__name__}") from exc
    if w < MIN_WIDTH or h < MIN_HEIGHT:
        raise ig.ImageGenerationError(f"the generated image is too small ({w}x{h})")
    asked = os.environ.get("IMAGE_ASPECT_RATIO", "16:9").strip()
    try:
        a, b = (float(v) for v in asked.split(":"))
        ratio = a / b
    except (ValueError, ZeroDivisionError):
        return
    if abs(w / h - ratio) > 0.12 * ratio:
        raise ig.ImageGenerationError(f"the generated image is {w}x{h}, not {asked}")


def template(title: str) -> ig.GeneratedImage:
    """The picture drawn by code. Works without any network."""
    from PIL import Image, ImageDraw

    client = image_style.current()
    panel, _, accent = image_style.headline_palette(client.colors)
    w, h = SIZE
    far = tuple(min(255, round(v * 0.55 + a * 0.45)) for v, a in zip(panel, accent, strict=True))
    ramp = Image.linear_gradient("L").rotate(90).resize((w, h))
    img = Image.composite(Image.new("RGB", (w, h), far), Image.new("RGB", (w, h), panel), ramp)
    shapes = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(shapes)
    for cx, cy, r, alpha in ((0.92, 0.30, 0.36, 50), (0.80, 0.86, 0.26, 40), (0.68, 0.38, 0.12, 60)):
        box = (cx * w - r * h, cy * h - r * h, cx * w + r * h, cy * h + r * h)
        draw.ellipse(box, fill=(*accent, alpha), outline=(*accent, 130), width=4)
    base = Image.alpha_composite(img.convert("RGBA"), shapes).convert("RGB")
    look = image_style.Look()
    style = image_style.ClientStyle(colors=client.colors, font=client.font, text_on_image=True, look=look)
    headline = image_style.headline_for(ig._plain(title)) or "Blog"
    try:
        logo = branding.load_logo()
    except Exception as exc:  # noqa: BLE001 - the picture is still good without it
        logger.warning("No logo on the drawn image: %s", redact(one_line(exc, 200)))
        logo = None
    corner = ig.logo_corner(look)
    fmt = ig._output_format()
    data = ig._encode_within_budget(ig._compose(base, logo, headline, style, corner), fmt)
    clean, clean_mime = ig._encode_base(base)
    return ig.GeneratedImage(
        data=data, mime=ig._FORMAT_MIME[fmt], alt_text=f"Title card reading: {headline}"[:125], prompt="", model=TEMPLATE,
        base_data=clean, base_mime=clean_mime, art_directed=True,      # its own alt text, not the planned scene's
        settings={"logo": logo is not None, "position": corner, "size": "medium", "headline": True, "look": look.as_dict()})


def generate(title: str, summary: str = "", *, scene: str = "", keyword: str = "") -> ig.GeneratedImage:
    """The featured image from the first source that works. note says what failed before it."""
    cfg = seo_config.section("image_fallback")
    if not seo_config.enabled("image_fallback"):
        return ig.generate_featured_image(title, summary, scene=scene, keyword=keyword)
    second = os.environ.get("IMAGE_FALLBACK_MODEL", "").strip() or str(cfg["second_model"]).strip()
    failed: list[str] = []

    def one(model: str) -> Any:
        made = ig.generate_featured_image(title, summary, scene=scene, keyword=keyword, model=model)
        check_size(made.data)
        return made

    for model in dict.fromkeys(m for m in (ig.image_model(), second) if m):
        try:
            made = retry_call(lambda m=model: one(m), attempts=max(1, int(cfg["attempts"])), base_delay=5.0,
                              label=f"featured image from {model}")
        except Exception as exc:  # noqa: BLE001 - the next source takes over
            failed.append(f"{model}: {redact(one_line(exc, 160))}")
            logger.warning("Featured image: %s", failed[-1])
            continue
        made.note = "; ".join(failed)
        return made
    made = template(title)
    made.note = "; ".join(failed)
    return made
