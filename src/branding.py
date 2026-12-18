"""The site logo, stamped as a small watermark in a corner of every featured image.

The client registry (admin panel) comes first: a client's uploaded logo or logo
URL is used for its articles (the runner passes it with for_site(..., logo=...)).
Then these settings (.env):
  LOGO_WATERMARK   true | false (default true). Off: images are left unbranded.
  LOGO_PATH        a PNG/JPEG/WebP logo file. Blank: the logo is found automatically,
                   downloaded once a day and cached in logs/brand/, from
                   1. The brand's own website: LOGO_SITE_URL, else the site the
                      article was planned from (a row of the Sites tab, set per
                      article by the runner with for_site()), else RESEARCH_SITE_URL.
                      Its site icon comes first (the square mark browsers show in
                      the tab: WordPress Site Icon, web app manifest icons,
                      apple-touch-icon, <link rel="icon">), the largest version
                      the site offers. Only a site without one falls back to its
                      wordmark logo: the schema.org "logo", else the header <img>
                      marked as the logo.
                   2. WordPress (WP_SITE_URL): the site logo set under
                      Appearance > Customize > Site Identity, else its site icon.
  LOGO_POSITION    bottom-right (default), bottom-left, top-right or top-left.
  LOGO_WIDTH_PCT   logo width as a percentage of the image width (default 12).
  LOGO_SAFE_AREA   false (default): the logo sits in the image's own corner. true: in the
                   corner of the area every theme crop keeps (safe_box), for themes that
                   crop featured images (the headline always stays in that area).
On a blog's page in the admin panel the team can move the logo to another corner, make it
small, medium or large, or hide it (blog_actions.make_preview draws it again).

A transparent PNG works best. The logo sits on a soft rounded plate that
contrasts with the logo itself, so it stays legible on any background. The
image prompt asks the model to keep that corner free of important detail, so
the logo never covers the subject.

No logo is never fatal: the image is published without one and a warning is
logged, because a missing logo should not hold back an article.
"""

from __future__ import annotations

import io
import json
import logging
import contextvars
import hashlib
from collections.abc import Callable
import os
import time
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

from reliability import env_flag

logger = logging.getLogger("branding")

POSITIONS = ("bottom-right", "bottom-left", "top-right", "top-left")
_MAX_LOGO_BYTES = 5 * 1024 * 1024
_MAX_LOGO_PIXELS = 16_000_000
_CACHE_TTL_S = 24 * 3600   # a logo changed in WordPress is picked up within a day
_LOOKUP_VERSION = 2        # 2: the site icon comes before the wordmark logo
_RASTER = {"image/png", "image/jpeg", "image/webp", "image/gif"}

_memo: dict[str, object] = {}
# The website of the article being made (its row's research site), set by the runner.
_current_site: contextvars.ContextVar[str] = contextvars.ContextVar("brand_site", default="")
# The client's own logo from the registry: (stable cache key, loader returning the bytes).
_current_logo: contextvars.ContextVar[tuple[str, Callable[[], bytes]] | None] = contextvars.ContextVar(
    "brand_logo", default=None)


@contextmanager
def for_site(url: str, logo: tuple[str, Callable[[], bytes]] | None = None):
    """Use `url`'s logo for the featured images made inside this block ('' = the default lookup).

    logo: the client's logo from the registry, as (cache key, loader). It wins over every
    other source; if it cannot be loaded, the usual lookup runs instead.
    """
    token = _current_site.set((url or "").strip())
    logo_token = _current_logo.set(logo)
    try:
        yield
    finally:
        _current_logo.reset(logo_token)
        _current_site.reset(token)


def download_logo_url(url: str) -> bytes:
    """A logo URL typed into the admin panel: https only, public hosts only (SSRF-checked), 5 MB cap."""
    return _download_public(url)


def watermark_enabled() -> bool:
    return env_flag("LOGO_WATERMARK", True)


def position() -> str:
    raw = os.environ.get("LOGO_POSITION", "").strip().lower()
    return raw if raw in POSITIONS else "bottom-right"


def _width_fraction() -> float:
    raw = os.environ.get("LOGO_WIDTH_PCT", "").strip()
    try:
        pct = float(raw) if raw else 12.0
    except ValueError:
        pct = 12.0
    return max(5.0, min(pct, 30.0)) / 100


def _cache_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "logs" / "brand"


# ---------------------------------------------------------------------------
# Finding the logo
# ---------------------------------------------------------------------------
def _site_base() -> str:
    import seo

    base = seo.site_url().rstrip("/")
    if base and "://" not in base:
        base = f"https://{base}"
    return base


def _download(url: str, site_host: str) -> bytes:
    """Logo bytes from the WordPress site itself (same host, https only)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if parts.scheme != "https" or host != site_host:
        raise ValueError(f"logo URL {url!r} is not on the WordPress site")
    import safe_http

    # Same SSRF guard as _download_public: the URL comes from the site's REST
    # response, so the address is checked at connect time unless private hosts
    # are allowed for local testing.
    getter = requests.get if env_flag("PLANNER_ALLOW_PRIVATE_HOSTS", False) else safe_http.get
    try:
        resp = getter(url, timeout=30, stream=True, allow_redirects=False)
    except safe_http.UnsafeAddressError as exc:
        raise ValueError(str(exc)) from exc
    resp.raise_for_status()
    buf = io.BytesIO()
    for chunk in resp.iter_content(64 * 1024):
        buf.write(chunk)
        if buf.tell() > _MAX_LOGO_BYTES:
            raise ValueError("logo file is larger than 5 MB")
    return buf.getvalue()


def fetch_wordpress_logo() -> tuple[bytes, str] | None:
    """(bytes, source url) of the site logo, else the site icon; None when the site has neither.

    Both are public: the REST index lists their media ids and the media endpoint their files.
    """
    base = _site_base()
    if not base:
        return None
    site_host = (urlsplit(base).hostname or "").lower().removeprefix("www.")
    index = requests.get(f"{base}/wp-json/", params={"_fields": "site_logo,site_icon"}, timeout=30)
    index.raise_for_status()
    ids = index.json() or {}
    for key in ("site_logo", "site_icon"):
        media_id = int(ids.get(key) or 0)
        if not media_id:
            continue
        media = requests.get(
            f"{base}/wp-json/wp/v2/media/{media_id}", params={"_fields": "source_url,mime_type"}, timeout=30
        )
        media.raise_for_status()
        info = media.json() or {}
        if info.get("mime_type") not in _RASTER:
            logger.warning(
                "WordPress %s is %s, which can't be drawn onto images; upload a PNG logo or set LOGO_PATH",
                key, info.get("mime_type"),
            )
            continue
        url = str(info.get("source_url") or "")
        return _download(url, site_host), url
    return None


def brand_site_url() -> str:
    """The brand's own website: LOGO_SITE_URL, else the current article's site (for_site),
    else RESEARCH_SITE_URL (the older single-site setting)."""
    values = [os.environ.get("LOGO_SITE_URL", ""), _current_site.get()]
    values += [os.environ.get(n, "") for n in ("RESEARCH_SITE_URL", "TOPIC_PLANNER_SITE_URL")]
    for raw in values:
        value = raw.strip().strip('"').strip("'")
        if value:
            return value if "://" in value else f"https://{value}"
    return ""


def _declared_size(sizes: str) -> int:
    """The largest side in a sizes attribute ("32x32 192x192" -> 192; "any" or none -> 0)."""
    best = 0
    for part in (sizes or "").lower().split():
        w, _, h = part.partition("x")
        if w.isdigit() and h.isdigit():
            best = max(best, min(int(w), int(h)))
    return best


class _LogoParser(HTMLParser):
    """Site icons (with their declared size) and wordmark logo candidates in a page."""

    def __init__(self, site_name: str) -> None:
        super().__init__(convert_charrefs=True)
        self.site_name = site_name.lower()
        self.schema: list[str] = []
        self.imgs: list[str] = []
        self.icons: list[tuple[str, int]] = []   # (href, declared size)
        self.manifest = ""
        self._ld = False
        self._ld_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        rel = a.get("rel", "").lower().split()
        if tag == "script" and "ld+json" in a.get("type", "").lower():
            self._ld, self._ld_text = True, []
        elif tag == "link" and a.get("href") and "manifest" in rel:
            self.manifest = self.manifest or a["href"]
        elif tag == "link" and a.get("href") and "mask-icon" not in rel and any("icon" in r for r in rel):
            # apple-touch-icon is 180 px when it does not say
            size = _declared_size(a.get("sizes", "")) or (180 if any(r.startswith("apple-touch-icon") for r in rel) else 0)
            self.icons.append((a["href"], size))
        elif tag == "meta" and a.get("name", "").lower() == "msapplication-tileimage" and a.get("content"):
            self.icons.append((a["content"], 144))
        elif tag == "img":
            src = a.get("src") or (a.get("srcset") or "").split(" ")[0]
            hint = " ".join((src, a.get("class", ""), a.get("id", ""), a.get("alt", ""))).lower()
            alt = a.get("alt", "").lower().strip()
            if src and ("logo" in hint or (alt and self.site_name and alt.startswith(self.site_name))):
                self.imgs.append(src)

    def handle_data(self, data):
        if self._ld:
            self._ld_text.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._ld:
            self._ld = False
            self.schema.extend(_schema_logos("".join(self._ld_text)))

    def candidates(self) -> list[str]:
        """Wordmark logos, best first (used only when the site has no icon)."""
        return self.schema + self.imgs


def _schema_logos(raw: str) -> list[str]:
    """Every "logo" URL in a JSON-LD block (string, ImageObject url, or list of them)."""
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "logo":
                    if isinstance(value, str):
                        found.append(value)
                    elif isinstance(value, dict) and isinstance(value.get("url"), str):
                        found.append(value["url"])
                    elif isinstance(value, list):
                        found.extend(v if isinstance(v, str) else v.get("url", "") for v in value if isinstance(v, (str, dict)))
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return [u for u in found if u]


def _unwrap_image_proxy(url: str) -> str:
    """Next.js and similar optimisers wrap the real file: /_next/image?url=%2Fassets%2Flogo.png&w=..."""
    parts = urlsplit(url)
    if parts.path.endswith("/_next/image"):
        inner = parse_qs(parts.query).get("url", [""])[0]
        if inner:
            return urljoin(url, inner)
    return url


def _download_public(url: str) -> bytes:
    """A logo image from any public https host (SSRF-checked, no redirects, size-capped)."""
    from site_crawler import CrawlError, _check_public_host

    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"logo URL {url!r} is not https")
    try:
        _check_public_host(parts.hostname)
    except CrawlError as exc:
        raise ValueError(str(exc)) from exc
    import safe_http

    # The site's own crawler setting decides whether private hosts are allowed;
    # otherwise the address is re-checked at connect time (no DNS-rebinding window).
    getter = requests.get if env_flag("PLANNER_ALLOW_PRIVATE_HOSTS", False) else safe_http.get
    try:
        resp = getter(url, timeout=30, stream=True, allow_redirects=False,
                      headers={"User-Agent": "Mozilla/5.0 (compatible; BlogAutomation logo fetch)"})
    except safe_http.UnsafeAddressError as exc:
        raise ValueError(str(exc)) from exc
    resp.raise_for_status()
    buf = io.BytesIO()
    for chunk in resp.iter_content(64 * 1024):
        buf.write(chunk)
        if buf.tell() > _MAX_LOGO_BYTES:
            raise ValueError("logo file is larger than 5 MB")
    return buf.getvalue()


def _is_raster(data: bytes) -> bool:
    return data.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


# The smallest site icon worth using; smaller ones (16 px favicons) fall back to the wordmark.
MIN_ICON_PX = 32
_MAX_ICON_TRIES = 6


def _image_size(data: bytes) -> tuple[int, int]:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        return img.size


def _icon_candidates(page_url: str, parser: _LogoParser, fetch) -> list[tuple[str, int]]:
    """(url, declared size) of the site's icons, largest first: the WordPress Site Icon
    (its original upload, often 512 px), the web app manifest's icons, then the page's
    <link rel="icon"> / apple-touch-icon / tile image."""
    found: list[tuple[str, int]] = []
    parts = urlsplit(page_url)
    base = f"{parts.scheme}://{parts.netloc}"
    try:
        idx = fetch(f"{base}/wp-json/?_fields=site_icon_url")
        if idx is not None and idx.status < 400 and "json" in (idx.content_type or ""):
            url = str((json.loads(idx.text) or {}).get("site_icon_url") or "")
            if url:
                found.append((url, 512))
    except (ValueError, AttributeError):
        pass
    if parser.manifest:
        try:
            man = fetch(urljoin(page_url, parser.manifest))
            if man is not None and man.status < 400:
                for icon in (json.loads(man.text) or {}).get("icons") or []:
                    if isinstance(icon, dict) and icon.get("src"):
                        found.append((urljoin(man.url, str(icon["src"])), _declared_size(str(icon.get("sizes") or ""))))
        except (ValueError, AttributeError):
            pass
    found += [(urljoin(page_url, href.strip()), size) for href, size in parser.icons]
    return sorted(found, key=lambda c: -c[1])


def _best_icon(page_url: str, parser: _LogoParser, fetch) -> tuple[bytes, str] | None:
    """The largest raster site icon actually served (declared sizes are often wrong)."""
    best: tuple[int, bytes, str] | None = None
    seen: set[str] = set()
    for url, _ in _icon_candidates(page_url, parser, fetch):
        url = _unwrap_image_proxy(url)
        path = urlsplit(url).path.lower()
        if url in seen or path.endswith((".svg", ".ico")) or len(seen) >= _MAX_ICON_TRIES:
            continue
        seen.add(url)
        try:
            data = _download_public(url)
            if not _is_raster(data):
                continue
            w, h = _image_size(data)
        except Exception as exc:  # noqa: BLE001 - try the next icon
            logger.info("Site icon %s skipped: %s", url[:120], exc)
            continue
        side = min(w, h)
        if side >= MIN_ICON_PX and 0.8 <= w / h <= 1.25 and (best is None or side > best[0]):
            best = (side, data, url)
    return (best[1], best[2]) if best else None


def fetch_website_logo(site: str, fetch=None) -> tuple[bytes, str] | None:
    """(bytes, url) of the website's mark, or None: its site icon (largest version), else
    the wordmark logo it declares. SVG and ICO files are skipped."""
    from site_crawler import CrawlError, http_fetch

    fetch = fetch or http_fetch
    try:
        page = fetch(site)
    except CrawlError as exc:
        raise ValueError(str(exc)) from exc
    if page is None or page.status >= 400:
        raise ValueError(f"{site} could not be loaded")
    host = (urlsplit(page.url).hostname or "").removeprefix("www.")
    parser = _LogoParser(host.split(".")[0])
    parser.feed(page.text)
    icon = _best_icon(page.url, parser, fetch)
    if icon:
        return icon
    seen: set[str] = set()
    for raw in parser.candidates():
        url = _unwrap_image_proxy(urljoin(page.url, raw.strip()))
        if url in seen or urlsplit(url).path.lower().endswith(".svg"):
            continue
        seen.add(url)
        try:
            data = _download_public(url)
        except (requests.RequestException, ValueError) as exc:
            logger.info("Logo candidate %s skipped: %s", url[:120], exc)
            continue
        if _is_raster(data):
            return data, url
    return None


def _find_logo() -> tuple[bytes, str] | None:
    """The brand website's logo, else the WordPress logo. Raises nothing."""
    site = brand_site_url()
    if site:
        try:
            found = fetch_website_logo(site)
            if found:
                return found
            logger.warning("No raster logo found on %s; trying the WordPress site logo", site)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not read the logo from %s (%s); trying the WordPress site logo", site, exc)
    try:
        return fetch_wordpress_logo()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Could not fetch the site logo from WordPress: %s", exc)
        return None


def _cached_wordpress_logo() -> bytes | None:
    """The automatically found logo, cached for a day per source (brand site or WordPress)."""
    cache = _cache_dir()
    source = brand_site_url() or "wordpress"
    # One cached logo per source, so articles for different sites never swap logos.
    tag = "" if source == "wordpress" else "-" + hashlib.sha1(source.encode()).hexdigest()[:10]
    file, meta = cache / f"site-logo{tag}.img", cache / f"site-logo{tag}.json"
    try:
        info = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        # Cached before site icons came first (no "lookup" mark): looked up again.
        cached_source = info.get("site") if info.get("lookup") == _LOOKUP_VERSION else None
    except ValueError:
        cached_source = None
    fresh = file.exists() and time.time() - file.stat().st_mtime < _CACHE_TTL_S
    if fresh and cached_source == source:
        return file.read_bytes()
    found = _find_logo()
    if found is None:
        if file.exists() and cached_source == source:
            return file.read_bytes()  # a stale logo beats none
        logger.warning(
            "No logo found (set LOGO_PATH or LOGO_SITE_URL, or research a site that declares one, "
            "or a site logo in WordPress); featured images are published without a logo"
        )
        return None
    data, url = found
    cache.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    meta.write_text(json.dumps({"site": source, "source_url": url, "fetched_at": int(time.time()),
                                "lookup": _LOOKUP_VERSION}), encoding="utf-8")
    logger.info("Logo for featured images: %s", url)
    return data


def _cached_client_logo(key: str, loader: Callable[[], bytes]) -> bytes | None:
    """The registry logo, cached for a day per client and logo (a changed logo has a new key)."""
    cache = _cache_dir()
    file = cache / f"client-logo-{hashlib.sha1(key.encode()).hexdigest()[:12]}.img"
    if file.exists() and time.time() - file.stat().st_mtime < _CACHE_TTL_S:
        return file.read_bytes()
    try:
        data = loader()
        if len(data) > _MAX_LOGO_BYTES or not _is_raster(data):
            raise ValueError("not a PNG, JPEG, WebP or GIF image under 5 MB")
    except Exception as exc:  # noqa: BLE001 - fall back to the usual lookup
        if file.exists():
            return file.read_bytes()   # a stale logo beats none
        logger.warning("The client's saved logo could not be used (%s); looking it up instead", str(exc)[:200])
        return None
    cache.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    client_id, _, rest = key.partition(":")
    if rest.startswith("researched:"):
        # The logo client research found once: no request to the client's site (TK-1585).
        logger.info("Logo for featured images: %s's researched logo %s (cached, the site is not fetched again)",
                    client_id, rest.split(":", 1)[1])
    else:
        logger.info("Logo for featured images: the client's logo from the registry (%s)", client_id)
    return data


def load_logo():
    """The logo as an RGBA PIL image, or None (watermark off, no logo, unreadable file).

    Looked up once per process (per client, when the registry gives one).
    """
    if not watermark_enabled():
        return None
    path = os.environ.get("LOGO_PATH", "").strip().strip('"')
    client_logo = _current_logo.get()
    if client_logo is not None:
        key = f"client:{client_logo[0]}"
    else:
        key = f"path:{path}" if path else f"site:{brand_site_url() or 'wordpress'}"
    if key in _memo:
        return _memo[key]
    logo = None
    try:
        from PIL import Image

        data = _cached_client_logo(*client_logo) if client_logo is not None else None
        if data:
            pass
        elif path:
            data = Path(path).read_bytes()
        else:
            data = _cached_wordpress_logo()
        if data:
            with Image.open(io.BytesIO(data)) as src:
                if src.width * src.height > _MAX_LOGO_PIXELS:
                    raise ValueError(f"logo is {src.width}x{src.height} pixels; use a smaller file")
                logo = _trim(_clear_white_background(src.convert("RGBA")))
    except ImportError:
        logger.warning("Pillow is not installed; featured images are published without a logo")
    except Exception as exc:  # noqa: BLE001 - a bad logo file must never stop an article
        logger.warning("Logo %s could not be read (%s); featured images are published without a logo", path or "from WordPress", exc)
        logo = None
    _memo[key] = logo
    return logo


def _clear_white_background(logo):
    """An opaque logo on a white canvas (common for schema.org logos) gets that white made transparent.

    Only when the logo has no transparency at all and its corners are near-white;
    logos that already have an alpha channel in use are left exactly as they are.
    """
    alpha = logo.getchannel("A")
    if alpha.getextrema()[0] < 250:
        return logo
    w, h = logo.size
    corners = [logo.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    if not all(min(c[:3]) >= 240 for c in corners):
        return logo
    from PIL import Image

    rgb = logo.convert("RGB")
    # Lightness distance from white -> alpha: pure white disappears, anti-aliased edges fade.
    light = rgb.convert("L").point(lambda v: 0 if v >= 250 else 255 if v <= 215 else round((250 - v) * 255 / 35))
    sat = Image.eval(Image.merge("RGB", rgb.split()).convert("HSV").getchannel("S"), lambda s: 255 if s > 40 else 0)
    from PIL import ImageChops

    out = logo.copy()
    out.putalpha(ImageChops.lighter(light, sat))  # coloured pixels stay opaque even when light
    return out


def _trim(logo):
    """Crop transparent margins, so the size setting applies to the visible mark."""
    box = logo.getchannel("A").getbbox()
    return logo.crop(box) if box else logo


# ---------------------------------------------------------------------------
# Stamping
# ---------------------------------------------------------------------------
def _has_own_background(logo) -> bool:
    """True for a mark drawn on its own solid tile (most site icons): nearly all of it is opaque."""
    alpha = logo.getchannel("A")
    opaque = sum(alpha.point(lambda v: 1 if v > 200 else 0).getdata())
    return opaque >= 0.8 * logo.width * logo.height


def _luminance(img) -> float:
    """Mean perceived brightness 0-255 of the opaque pixels."""
    from PIL import ImageStat

    rgb = img.convert("RGB")
    mask = img.getchannel("A") if img.mode == "RGBA" else None
    stat = ImageStat.Stat(rgb, mask)
    if not stat.count or not stat.count[0]:
        return 128.0
    r, g, b = stat.mean[:3]
    return 0.299 * r + 0.587 * g + 0.114 * b


_DEFAULT_SAFE_RATIOS = ((4, 3), (2, 1))


def _safe_ratios() -> list[float]:
    """IMAGE_SAFE_RATIOS: the crops themes and social cards apply, e.g. "4:3,2:1"."""
    raw = os.environ.get("IMAGE_SAFE_RATIOS", "").strip()
    pairs: list[tuple[float, float]] = []
    for part in raw.split(","):
        a, sep, b = part.strip().partition(":")
        try:
            if sep and float(a) > 0 and float(b) > 0:
                pairs.append((float(a), float(b)))
        except ValueError:
            continue
    return [a / b for a, b in (pairs or _DEFAULT_SAFE_RATIOS)]


def safe_box(w: int, h: int) -> tuple[int, int, int, int]:
    """The part of a w x h image that stays visible under every centre crop in
    IMAGE_SAFE_RATIOS (left, top, right, bottom).

    Blog themes rarely show a featured image at its own shape: many crop a 16:9
    header to 3:2 or 4:3 (cutting the sides) and social cards crop it to about
    2:1 (cutting top and bottom). Anything stamped outside this box gets cut off.
    """
    left = top = 0
    for ratio in _safe_ratios():
        if w / h > ratio:           # narrower crop: the sides go
            left = max(left, round((w - h * ratio) / 2))
        elif w / h < ratio:         # wider crop: top and bottom go
            top = max(top, round((h - w / ratio) / 2))
    return left, top, w - left, h - top


def logo_box(w: int, h: int) -> tuple[int, int, int, int]:
    """The area whose corner the logo goes in: the whole image, the client's mark right in its
    corner (the team's choice, 2026-12-18); safe_box() with LOGO_SAFE_AREA=true, for a theme
    that crops featured images and would cut a corner logo off."""
    if env_flag("LOGO_SAFE_AREA", False):
        return safe_box(w, h)
    return 0, 0, w, h


# Logo sizes chosen on the blog's page in the admin panel, relative to LOGO_WIDTH_PCT (medium).
SIZES = {"small": 0.65, "medium": 1.0, "large": 1.5}


def apply_watermark(img, logo=None, where: str | None = None, size: str = "medium"):
    """img with the logo in a corner on a contrasting rounded plate. Returns an RGB image.

    The corner is the image's own corner (logo_box(); the safe-area corner with LOGO_SAFE_AREA=true).
    logo: an RGBA image (load_logo() when None); with no logo the image is returned unchanged.
    where: one of POSITIONS (LOGO_POSITION when None). size: small, medium or large.
    """
    factor = SIZES.get(size, 1.0)
    if where not in POSITIONS:
        where = None
    from PIL import Image, ImageDraw

    logo = load_logo() if logo is None else logo
    if logo is None:
        return img
    base = img.convert("RGBA")
    w, h = base.size
    s_left, s_top, s_right, s_bottom = logo_box(w, h)
    target_w = max(round(96 * factor), round(w * min(_width_fraction() * factor, 0.40)))
    scale = target_w / logo.width
    # Wide wordmarks are capped by width, tall marks by height (at most 9% of the image at medium).
    max_h = max(round(48 * factor), round(h * 0.09 * factor))
    if logo.height * scale > max_h:
        scale = max_h / logo.height
    mark = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), Image.Resampling.LANCZOS)
    if scale > 2:
        # A small site icon (e.g. a 32 px favicon) enlarged: restore crisp edges.
        from PIL import ImageFilter

        mark = mark.filter(ImageFilter.UnsharpMask(radius=1.5, percent=90, threshold=2))

    if _has_own_background(logo):
        # An app-icon style mark (letter on its own rounded tile) is legible as it is.
        margin = max(12, round(w * 0.022))
        where = where or position()
        x = s_right - margin - mark.width if where.endswith("right") else s_left + margin
        y = s_bottom - margin - mark.height if where.startswith("bottom") else s_top + margin
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        overlay.alpha_composite(mark, (x, y))
        return Image.alpha_composite(base, overlay).convert("RGB")

    pad = max(8, round(mark.height * 0.28))
    margin = max(12, round(w * 0.022))
    plate_w, plate_h = mark.width + 2 * pad, mark.height + 2 * pad
    where = where or position()
    x = s_right - margin - plate_w if where.endswith("right") else s_left + margin
    y = s_bottom - margin - plate_h if where.startswith("bottom") else s_top + margin

    # Dark logo -> light plate, light logo -> dark plate: legible on any photo.
    dark_logo = _luminance(mark) < 140
    plate_rgba = (255, 255, 255, 214) if dark_logo else (17, 17, 17, 170)
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rounded_rectangle((x, y, x + plate_w, y + plate_h), radius=round(plate_h * 0.22), fill=plate_rgba)
    overlay.alpha_composite(mark, (x + pad, y + pad))
    return Image.alpha_composite(base, overlay).convert("RGB")


def clear_cache() -> None:
    """Forget the logo looked up in this process (tests, or after changing LOGO_PATH)."""
    _memo.clear()
