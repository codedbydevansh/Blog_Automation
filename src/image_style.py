"""Each client's featured image style, learned once from the images already on its blog.

Client research (client_research.py) finds the featured images of the client's recent
posts, sends a few of them to a vision model, and saves a written description of their
shared look in site_profiles.image_style:

  style          one paragraph: colours, lighting, materials, recurring objects or people,
                 photo or illustration, composition. Never one article's topic.
  mode           photo | illustration | mixed
  text_on_image  true when most of the client's images carry a headline
  layout         where the headline and the subject sit, when they do
  colors         the brand colours of those images (hex, e.g. navy and gold)
  font           serif | sans: the kind of type their headlines use
  samples        the image URLs that were looked at (shown in the admin panel)
  found_on       where they were found (the WordPress REST API or a blog page)

Only that description is saved and used. The client's own images are never sent to the
image model and never reused, so every new featured image is generated fresh: unique,
but in the same style as the rest of the client's blog.

When a featured image is made, the runner sets the client's style with for_client():
the style typed on the client's page in the admin panel wins over the researched one,
and "Text on images" (Auto / On / Off) decides whether the blog title is put on the
image as a headline (Auto: whatever the client's own images do).

The headline is never drawn by the image model (it misspells words and ignores margins).
The model draws a text-free picture with a calm left side, and draw_headline() then sets
the exact title there in the client's brand colours, inside the area every theme crop
keeps (branding.safe_box), before the logo is stamped.

Settings (.env):
  IMAGE_STYLE_RESEARCH  true | false (default true): learn each client's image style
  IMAGE_STYLE_MODEL     OpenRouter vision model (default google/gemini-3.5-flash-lite)
"""

from __future__ import annotations

import base64
import contextvars
import io
import json
import logging
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests

from reliability import env_flag

logger = logging.getLogger("image_style")

DEFAULT_MODEL = "google/gemini-3.5-flash-lite"
# Saved image styles older than this are researched again (3: brand colours and font, read by a
# stronger vision model; 2.5-flash-lite gave generic named colours and the wrong type).
STYLE_VERSION = 3
MAX_SAMPLES = 5             # images sent to the vision model
MAX_CANDIDATES = 12         # image URLs tried before giving up
STYLE_MAX = 700             # characters saved for the style paragraph
LAYOUT_MAX = 200
HEADLINE_MAX = 90
MODES = ("photo", "illustration", "mixed")
FONTS = ("serif", "sans")
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
TEXT_CHOICES = ("auto", "on", "off")
# Blog listing pages tried when the site has no WordPress REST API.
BLOG_PATHS = ("/blog/", "/blogs/", "/news/", "/insights/", "/articles/", "/resources/")
# Images that are never a post's featured image.
_NOT_FEATURED = re.compile(
    r"logo|icon|favicon|avatar|gravatar|emoji|whatsapp|sprite|placeholder|spinner|loader|badge|flag|"
    r"facebook|insta|linkedin|twitter|youtube|pinterest|payment|qr[-_]?code", re.IGNORECASE)
_SIZE_SUFFIX = re.compile(r"-\d{2,5}x\d{2,5}(?=\.[a-z]{3,4}$)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# The style used for the featured image being made (set per article by the runner)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ClientStyle:
    style: str = ""          # '' = IMAGE_STYLE / the default photo style
    text_on_image: bool = False
    layout: str = ""
    source: str = ""         # "panel", "research" or "" (the default)
    colors: tuple[str, ...] = ()   # brand colours (#rrggbb) for the headline panel
    font: str = "sans"


_current: contextvars.ContextVar[ClientStyle] = contextvars.ContextVar("client_image_style", default=ClientStyle())


@contextmanager
def for_client(style: ClientStyle | None):
    token = _current.set(style or ClientStyle())
    try:
        yield
    finally:
        _current.reset(token)


def current() -> ClientStyle:
    return _current.get()


def _clean(text: object, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(",;:-")


def resolve(panel_style: str, panel_text: str, found: dict | None) -> ClientStyle:
    """The style for a client's images: the admin panel's setting, else what research found."""
    found = found if isinstance(found, dict) else {}
    researched = _clean(found.get("style"), STYLE_MAX)
    style = _clean(panel_style, STYLE_MAX)
    choice = (panel_text or "auto").strip().lower()
    text = (choice == "on") or (choice not in ("on", "off") and bool(found.get("text_on_image")))
    font = str(found.get("font") or "").strip().lower()
    return ClientStyle(
        style=style or researched,
        text_on_image=text,
        layout=_clean(found.get("layout"), LAYOUT_MAX),
        source="panel" if style else ("research" if researched else ""),
        colors=clean_colors(found.get("colors")),
        font=font if font in FONTS else "sans",
    )


def clean_colors(value: object) -> tuple[str, ...]:
    """Up to 4 distinct #rrggbb colours from what the model or the database gave."""
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        m = _HEX.match(str(item or "").strip())
        if m and f"#{m.group(1).lower()}" not in out:
            out.append(f"#{m.group(1).lower()}")
    return tuple(out[:4])


def headline_for(title: str) -> str:
    """The blog title as an on-image headline: short enough to stay large and legible."""
    title = " ".join(re.sub(r"<[^>]*>", " ", title or "").split())
    if len(title) <= HEADLINE_MAX:
        return title
    for sep in (":", " - ", " – ", " — ", "|", "?"):
        head = title.split(sep, 1)[0].strip()
        if 12 <= len(head) <= HEADLINE_MAX:
            return head + ("?" if sep == "?" else "")
    return title[:HEADLINE_MAX].rsplit(" ", 1)[0].rstrip(",;:-")


# ---------------------------------------------------------------------------
# Research: find the client's featured images and describe their look
# ---------------------------------------------------------------------------
def research_enabled() -> bool:
    return env_flag("IMAGE_STYLE_RESEARCH", True)


def vision_model() -> str:
    return os.environ.get("IMAGE_STYLE_MODEL", "").strip() or DEFAULT_MODEL


class _ImgParser(HTMLParser):
    """<img> sources (src, data-src, the widest srcset entry) and og:image."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta" and a.get("property", "").lower() == "og:image" and a.get("content"):
            self.urls.append(a["content"])
        if tag != "img":
            return
        srcset = a.get("data-srcset") or a.get("srcset") or ""
        if srcset:
            best = max((p.strip().split(" ") for p in srcset.split(",") if p.strip()),
                       key=lambda p: int(p[1][:-1]) if len(p) > 1 and p[1][:-1].isdigit() else 0, default=None)
            if best:
                self.urls.append(best[0])
        for key in ("data-src", "data-lazy-src", "src"):
            if a.get(key) and not a[key].startswith("data:"):
                self.urls.append(a[key])
                break


def featured_candidates(html: str, page_url: str) -> list[str]:
    """Likely featured images on a blog page, in page order, without icons, logos or repeats."""
    parser = _ImgParser()
    try:
        parser.feed(html or "")
    except Exception:  # noqa: BLE001 - a broken page just gives fewer candidates
        pass
    out: list[str] = []
    seen: set[str] = set()
    for raw in parser.urls:
        url = urljoin(page_url, raw.strip())
        parts = urlsplit(url)
        path = parts.path.lower()
        if parts.scheme != "https" or not path.endswith((".jpg", ".jpeg", ".png", ".webp")):
            continue
        if _NOT_FEATURED.search(path) or "flaticon" in (parts.hostname or ""):
            continue
        key = _SIZE_SUFFIX.sub("", path)
        if key in seen:
            continue
        seen.add(key)
        out.append(url)
    return out


def _wp_featured(base: str, fetch) -> list[str]:
    """Featured images of the newest posts from the WordPress REST API ([] when there is none)."""
    page = fetch(f"{base}/wp-json/wp/v2/posts?per_page=8&_embed=wp:featuredmedia")
    if page is None or page.status >= 400 or "json" not in (page.content_type or ""):
        return []
    try:
        posts = json.loads(page.text)
    except ValueError:
        return []
    urls: list[str] = []
    for post in posts if isinstance(posts, list) else []:
        media = ((post or {}).get("_embedded") or {}).get("wp:featuredmedia") or []
        info = media[0] if media and isinstance(media[0], dict) else {}
        sizes = ((info.get("media_details") or {}).get("sizes") or {})
        url = next((str((sizes.get(s) or {}).get("source_url") or "") for s in ("large", "medium_large", "full")
                    if (sizes.get(s) or {}).get("source_url")), "") or str(info.get("source_url") or "")
        if url.startswith("https://"):
            urls.append(url)
    return urls


def find_blog_images(website_url: str, fetch=None) -> tuple[list[str], str]:
    """(candidate featured image URLs, where they were found). Raises nothing for a site with none."""
    from site_crawler import http_fetch

    fetch = fetch or http_fetch
    base = website_url.rstrip("/")
    try:
        urls = _wp_featured(base, fetch)
    except Exception as exc:  # noqa: BLE001 - fall back to the blog pages
        logger.info("WordPress posts of %s not readable: %s", base, str(exc)[:200])
        urls = []
    if len(urls) >= 2:
        return urls[:MAX_CANDIDATES], "WordPress posts"
    for path in BLOG_PATHS:
        try:
            page = fetch(base + path)
        except Exception as exc:  # noqa: BLE001 - try the next path
            logger.info("Blog page %s%s not readable: %s", base, path, str(exc)[:200])
            continue
        if page is None or page.status >= 400 or "html" not in (page.content_type or "html"):
            continue
        found = featured_candidates(page.text, page.url)
        if len(found) >= 2:
            return found[:MAX_CANDIDATES], page.url
    return urls, "WordPress posts" if urls else ""


def _sample(data: bytes) -> str | None:
    """A data: URL of the image at most 768 px wide, or None when it is no featured image
    (too small, or an odd shape such as an icon or a tall graphic)."""
    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:  # noqa: BLE001 - not an image
        return None
    w, h = img.size
    if w < 400 or h < 200 or not 1.0 <= w / h <= 2.6:
        return None
    img = img.convert("RGB")
    img.thumbnail((768, 768))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


SYSTEM = (
    "You are an art director. You are shown featured images from one company's blog. Describe the "
    "visual style they share, so a designer can create NEW images for future articles that clearly "
    "belong to the same blog. Describe the common look only: colour palette (plain colour names), "
    "lighting and mood, photo or illustration or 3D render, recurring kinds of objects, settings or "
    "people (generic, e.g. 'an Indian lawyer in a dark suit'), materials and textures, composition and "
    "framing. Never describe one article's topic, never copy any text you see, and never include brand "
    "names, people's names, phone numbers or web addresses. Leave text, headlines and typography out of "
    "the style paragraph: report them only in text_on_image, layout and font. Answer with JSON only."
)
SCHEMA_HINT = (
    '{"style": "one paragraph, 50-100 words, written as an instruction for an image model, e.g. '
    "'Premium editorial photo, deep navy and gold palette, ...'\", "
    '"mode": "photo | illustration | mixed", '
    '"text_on_image": true if most images carry a large headline or title, else false, '
    '"layout": "where the headline and the main subject sit, e.g. \'headline on a dark panel on the left '
    "third, subject on the right'; empty when there is no headline\", "
    '"colors": ["2 to 4 brand colours as #rrggbb hex, the darkest background colour first, then the accent '
    'colour used for highlights (e.g. gold), not skin or wood tones"], '
    '"font": "serif or sans: the type the headlines use (sans when there are none)"}'
)


def describe(samples: list[str], *, timeout: float = 90) -> dict:
    """The vision model's description of the samples' shared style. Raises on failure."""
    from llm_client import OPENROUTER_URL, _headers, record_usage

    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise RuntimeError("image style research needs OPENROUTER_API_KEY")
    model = vision_model()
    content: list[dict] = [{"type": "text", "text": f"Return JSON shaped like this: {SCHEMA_HINT}"}]
    content += [{"type": "image_url", "image_url": {"url": url}} for url in samples]
    resp = requests.post(OPENROUTER_URL, headers=_headers(), timeout=timeout, json={
        "model": model, "temperature": 0.2, "max_tokens": 1200, "usage": {"include": True},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}]})
    if resp.status_code != 200:
        raise RuntimeError(f"vision model {model} HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    usage = data.get("usage") or {}
    record_usage("openrouter", str(data.get("model") or model), int(usage.get("prompt_tokens") or 0),
                 int(usage.get("completion_tokens") or 0), float(usage.get("cost") or 0.0))
    raw = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    start, end = raw.find("{"), raw.rfind("}")
    try:
        found = json.loads(raw[start:end + 1]) if 0 <= start < end else {}
    except ValueError:
        found = {}
    style = _clean(found.get("style") if isinstance(found, dict) else "", STYLE_MAX)
    if len(style) < 30:
        raise RuntimeError(f"vision model {model} gave no usable style description")
    mode = str(found.get("mode") or "").strip().lower()
    text = found.get("text_on_image")
    font = str(found.get("font") or "").strip().lower()
    return {
        "style": style,
        "mode": mode if mode in MODES else "mixed",
        "text_on_image": text is True or str(text).strip().lower() == "true",
        "layout": _clean(found.get("layout"), LAYOUT_MAX),
        "colors": list(clean_colors(found.get("colors"))),
        "font": font if font in FONTS else "sans",
        "model": str(data.get("model") or model)[:100],
    }


def research(website_url: str, *, fetch=None, download=None, ask=None) -> dict:
    """The client's image style ({} when its site shows no featured images). Raises on a
    failure worth retrying (the vision model could not be reached)."""
    import branding

    candidates, found_on = find_blog_images(website_url, fetch)
    download = download or branding._download_public
    samples: list[str] = []
    used: list[str] = []
    for url in candidates:
        if len(samples) >= MAX_SAMPLES:
            break
        try:
            sample = _sample(download(url))
        except (requests.RequestException, ValueError) as exc:
            logger.info("Blog image %s skipped: %s", url[:120], exc)
            continue
        if sample:
            samples.append(sample)
            used.append(url)
    if len(samples) < 2:
        logger.info("Image style of %s: fewer than 2 featured images found; the default style is used", website_url)
        return {}
    result = (ask or describe)(samples)
    return {**result, "samples": used, "found_on": found_on[:300], "version": STYLE_VERSION}


# ---------------------------------------------------------------------------
# The headline, drawn by us in the client's brand colours
# ---------------------------------------------------------------------------
_DEFAULT_PANEL = (15, 23, 42)       # deep slate, when research found no colours
_FONT_FILES = {
    "serif": ("georgiab.ttf", "DejaVuSerif-Bold.ttf", "timesbd.ttf"),
    "sans": ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"),
}


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _lum(c: tuple[int, int, int]) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _saturation(c: tuple[int, int, int]) -> float:
    hi, lo = max(c), min(c)
    return 0.0 if hi == 0 else (hi - lo) / hi


def headline_palette(colors: tuple[str, ...]) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    """(panel, text, accent) from the brand colours. The panel is the darkest colour, made
    dark enough for white type; the accent is the most vivid colour that stands out on it."""
    rgb = [_rgb(c) for c in colors]
    panel = min(rgb, key=_lum) if rgb else _DEFAULT_PANEL
    if _lum(panel) > 70:                       # a light brand colour: darken it for contrast
        k = 70 / max(_lum(panel), 1)
        panel = tuple(round(v * k) for v in panel)
    others = [c for c in rgb if c != panel and _lum(c) - _lum(panel) > 60]
    accent = max(others, key=lambda c: (_saturation(c), _lum(c))) if others else (255, 255, 255)
    return panel, (255, 255, 255), accent


def _font(kind: str, size: int):
    from PIL import ImageFont

    for name in _FONT_FILES.get(kind, _FONT_FILES["sans"]) + _FONT_FILES["sans"]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _wrap(draw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    line = ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return lines + ([line] if line else [])


def split_headline(headline: str) -> tuple[str, str]:
    """(lead, rest): the part before a colon is set large in the accent colour, the rest
    below it in white; a headline without a colon is all lead."""
    lead, sep, rest = headline.partition(":")
    if sep and lead.strip() and rest.strip():
        return lead.strip(), rest.strip()
    return headline.strip(), ""


def draw_headline(img, headline: str, style: ClientStyle):
    """img with the headline on a brand-colour panel down its left side. Returns an RGB image.

    Every line stays inside branding.safe_box(), so the theme's 3:2 crop and social cards
    never cut a word. The panel fades out towards the subject on the right."""
    from PIL import Image, ImageDraw

    import branding

    headline = " ".join((headline or "").split())
    if not headline:
        return img
    base = img.convert("RGBA")
    w, h = base.size
    s_left, s_top, s_right, s_bottom = branding.safe_box(w, h)
    safe_w, safe_h = s_right - s_left, s_bottom - s_top
    panel, ink, accent = headline_palette(style.colors)

    # The panel: solid behind the text, fading out across the middle of the picture.
    solid, fade = s_left + round(safe_w * 0.47), s_left + round(safe_w * 0.85)
    ramp = Image.new("L", (w, 1))
    # smoothstep, so the panel melts into the picture instead of ending in a visible edge
    def alpha(x: int) -> int:
        t = min(1.0, max(0.0, (x - solid) / max(fade - solid, 1)))
        return round(232 * (1 - t * t * (3 - 2 * t)))
    ramp.putdata([alpha(x) for x in range(w)])
    shade = Image.new("RGBA", (w, h), panel + (0,))
    shade.putalpha(ramp.resize((w, h)))
    base = Image.alpha_composite(base, shade)

    lead, rest = split_headline(headline)
    pad = round(safe_w * 0.06)
    x0, max_w = s_left + pad, round(safe_w * 0.50) - pad
    draw = ImageDraw.Draw(base)
    size = round(h * 0.085)
    while True:
        f_lead, f_rest = _font(style.font, size), _font(style.font, round(size * 0.72))
        lead_lines = _wrap(draw, lead, f_lead, max_w)
        rest_lines = _wrap(draw, rest, f_rest, max_w) if rest else []
        step_lead, step_rest = round(size * 1.18), round(size * 0.72 * 1.25)
        gap = round(size * 0.45) if rest_lines else 0
        rule = round(size * 0.55)
        block = rule + len(lead_lines) * step_lead + gap + len(rest_lines) * step_rest
        fits = all(draw.textlength(l, font=f_lead) <= max_w for l in lead_lines) and \
            all(draw.textlength(l, font=f_rest) <= max_w for l in rest_lines)
        if (fits and block <= safe_h * 0.78 and len(lead_lines) + len(rest_lines) <= 6) or size <= round(h * 0.034):
            break
        size = round(size * 0.93)

    y = s_top + (safe_h - block) // 2
    bar_h = max(4, round(size * 0.09))
    draw.rectangle((x0, y, x0 + round(size * 1.6), y + bar_h), fill=accent + (255,))
    y += rule
    shadow = (0, 0, 0, 110)
    off = max(1, round(size * 0.03))
    for line in lead_lines:
        draw.text((x0 + off, y + off), line, font=f_lead, fill=shadow)
        draw.text((x0, y), line, font=f_lead, fill=(accent if rest_lines else ink) + (255,))
        y += step_lead
    y += gap
    for line in rest_lines:
        draw.text((x0 + off, y + off), line, font=f_rest, fill=shadow)
        draw.text((x0, y), line, font=f_rest, fill=ink + (255,))
        y += step_rest
    return base.convert("RGB")
