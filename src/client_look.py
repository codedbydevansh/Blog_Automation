"""A client's logo and image style, as its featured images use them.

Used when a blog's image is made (runner.py) and when it is drawn again on the blog's page in
the admin panel (blog_actions.make_preview), so both look the same.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import branding
import image_style
from image_generator import featured_image_enabled

logger = logging.getLogger("client-look")


def client_logo(registry: Any, client) -> tuple[str, Any] | None:
    """(cache key, loader) for the client's logo from the registry, or None (the usual lookup)."""
    if client is None or not client.has_logo:
        return None
    if client.logo_path and registry is not None:
        return client.logo_key, lambda: registry.download_logo(client.logo_path)
    if client.logo_url:
        return client.logo_key, lambda: branding.download_logo_url(client.logo_url)
    return None


def client_image_style(registry: Any, client) -> image_style.ClientStyle | None:
    """The look of the client's featured images: its admin panel setting, else the style
    research learned from its blog. None (the default style, no text) without a client."""
    if client is None or not featured_image_enabled():
        return None
    found: dict = {}
    if registry is not None:
        try:
            found = (registry.get_site_profile(client.client_id) or {}).get("image_style") or {}
        except Exception as exc:  # noqa: BLE001 - best effort: never holds back the article
            logger.warning("Image style of %s not read (%s); its panel setting or the default is used",
                           client.client_id, str(exc)[:200])
    chosen = image_style.resolve(client.image_style, client.image_text, found)
    if chosen.source or chosen.text_on_image:
        logger.info("Featured image for %s: %s style, %s", client.client_id, chosen.source or "default",
                    "title drawn on the image" if chosen.text_on_image else "no text")
    return chosen


def image_style_for_new_image(registry: Any, client) -> image_style.ClientStyle | None:
    """client_image_style() with this image's look chosen: the brand look most of the time, a fresh
    one for FRESH_PER_WINDOW of every FRESH_WINDOW images (image_style.choose_look)."""
    chosen = client_image_style(registry, client)
    if chosen is None:
        return None
    history: list[image_style.Look] = []
    if registry is not None:
        try:
            for settings in registry.recent_image_settings(client.client_id):
                # An image saved before looks existed was drawn in the original (brand) look.
                history.append(image_style.Look.from_dict(settings.get("look")) or image_style.Look())
        except Exception as exc:  # noqa: BLE001 - best effort: the brand look is used
            logger.warning("Recent image looks of %s not read (%s); using the brand look",
                           client.client_id, str(exc)[:200])
            return chosen
    look = image_style.choose_look(chosen, history)
    logger.info("Featured image look for %s: %s (%s, headline %s on %s; %d of the last %d fresh)",
                client.client_id, look.mode, look.art or "brand style", look.layout, look.tone,
                sum(1 for h in history[-(image_style.FRESH_WINDOW - 1):] if h.mode == "fresh"),
                len(history[-(image_style.FRESH_WINDOW - 1):]))
    return replace(chosen, look=look)


def logo_and_style(registry: Any, client) -> tuple[Any, image_style.ClientStyle | None]:
    """(the client's logo as an RGBA image or None, its image style). The logo is the
    client's own from the registry, else the one found on its website."""
    with branding.for_site(getattr(client, "website_url", "") or "", logo=client_logo(registry, client)):
        logo = branding.load_logo()   # None when LOGO_WATERMARK is off or no logo is found
    return logo, client_image_style(registry, client)
