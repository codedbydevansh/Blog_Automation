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
    """(cache key, loader) for the client's logo, or None (the usual lookup of its website).

    The logo set in the admin panel wins; else the one client research found once (its
    site profile's logo_url), so the website is not read again for every article."""
    if client is None:
        return None
    if client.logo_path and registry is not None:
        return client.logo_key, lambda: registry.download_logo(client.logo_path)
    if client.logo_url:
        return client.logo_key, lambda: branding.download_logo_url(client.logo_url)
    researched = _researched_logo_url(registry, client)
    if researched:
        return (f"{client.client_id}:researched:{researched}",
                lambda: _big_enough(branding.download_logo_url(researched), client.client_id))
    return None


# Research already chose the largest icon the website serves, so a small one is still the best
# there is: reading the site again finds nothing bigger (TK-1585). Below MIN_ICON_PX (a 16 px
# favicon) it is not used and the website lookup runs, which may find a wordmark instead.
SHARP_LOGO_PX = 128   # smaller marks are enlarged on a featured image and look soft


def _big_enough(data: bytes, client_id: str = "") -> bytes:
    w, h = branding._image_size(data)
    if min(w, h) < branding.MIN_ICON_PX:
        raise ValueError(f"the researched logo is only {w}x{h} pixels")
    if min(w, h) < SHARP_LOGO_PX:
        logger.warning(
            "%s's logo is only %dx%d px, the largest its website serves; it looks soft on featured images. "
            "Upload a logo of at least %d px on the client's page in the admin panel",
            client_id or "The client", w, h, SHARP_LOGO_PX,
        )
    return data


def _researched_logo_url(registry: Any, client) -> str:
    if registry is None:
        return ""
    try:
        url = str((registry.get_site_profile(client.client_id) or {}).get("logo_url") or "").strip()
    except Exception as exc:  # noqa: BLE001 - best effort: the website lookup still runs
        logger.warning("Researched logo of %s not read (%s); its website is looked up instead",
                       client.client_id, str(exc)[:160])
        return ""
    return url if url.startswith("https://") else ""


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
    scenes: list[str] = []
    if registry is not None:
        try:
            scenes = registry.recent_image_scenes(client.client_id)
        except Exception as exc:  # noqa: BLE001 - best effort: the new idea is just not checked against them
            logger.warning("Recent image scenes of %s not read (%s)", client.client_id, str(exc)[:200])
    look = image_style.choose_look(chosen, history)
    logger.info("Featured image look for %s: %s (%s, headline %s on %s; %d of the last %d fresh)",
                client.client_id, look.mode, look.art or "brand style", look.layout, look.tone,
                sum(1 for h in history[-(image_style.FRESH_WINDOW - 1):] if h.mode == "fresh"),
                len(history[-(image_style.FRESH_WINDOW - 1):]))
    return replace(chosen, look=look, recent_scenes=tuple(scenes))


def logo_and_style(registry: Any, client) -> tuple[Any, image_style.ClientStyle | None]:
    """(the client's logo as an RGBA image or None, its image style). The logo is the
    client's own from the registry, else the one found on its website."""
    with branding.for_site(getattr(client, "website_url", "") or "", logo=client_logo(registry, client)):
        logo = branding.load_logo()   # None when LOGO_WATERMARK is off or no logo is found
    return logo, client_image_style(registry, client)
