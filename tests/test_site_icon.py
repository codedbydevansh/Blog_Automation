"""The website's mark for featured images: its site icon first, the wordmark logo only without one."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import branding  # noqa: E402
from site_crawler import Response  # noqa: E402

SITE = "https://law.example"
PAGE = """<html><head>
<link rel="icon" href="/wp-content/uploads/favicon-32x32.png" sizes="32x32" />
<link rel="icon" href="/wp-content/uploads/favicon-192.png" sizes="192x192" />
<link rel="apple-touch-icon" href="/apple.png" />
<link rel="mask-icon" href="/safari.svg" />
<link rel="manifest" href="/site.webmanifest" />
<meta name="msapplication-TileImage" content="/tile.png" />
<script type="application/ld+json">{"logo": {"url": "https://law.example/wordmark.png"}}</script>
</head><body><img class="site-logo" src="/header-logo.png"></body></html>"""


def png(w: int, h: int, opaque: bool = True) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (20, 20, 20, 255 if opaque else 0)).save(buf, "PNG")
    return buf.getvalue()


def fetcher(pages: dict):
    def fetch(url):
        if url in pages:
            body, ctype = pages[url]
            return Response(url, 200, ctype, body)
        return Response(url, 404, "text/html", "")
    return fetch


def test_parser_reads_icons_with_sizes_and_keeps_wordmarks_apart():
    p = branding._LogoParser("law")
    p.feed(PAGE)
    assert p.icons == [("/wp-content/uploads/favicon-32x32.png", 32), ("/wp-content/uploads/favicon-192.png", 192),
                       ("/apple.png", 180), ("/tile.png", 144)]          # mask-icon (SVG) left out
    assert p.manifest == "/site.webmanifest"
    assert p.candidates() == ["https://law.example/wordmark.png", "/header-logo.png"]


def test_the_largest_icon_actually_served_wins_over_the_wordmark(monkeypatch):
    files = {f"{SITE}/wp-content/uploads/favicon-32x32.png": png(32, 32),
             f"{SITE}/wp-content/uploads/favicon-192.png": png(64, 64),   # declared 192, really 64
             f"{SITE}/apple.png": png(180, 180), f"{SITE}/tile.png": png(144, 144),
             f"{SITE}/icon-512.png": png(512, 512), f"{SITE}/wordmark.png": png(400, 60)}
    monkeypatch.setattr(branding, "_download_public", lambda url: files[url])
    manifest = json.dumps({"icons": [{"src": "/icon-512.png", "sizes": "512x512"}]})
    fetch = fetcher({SITE: (PAGE, "text/html"), f"{SITE}/site.webmanifest": (manifest, "application/manifest+json")})
    data, url = branding.fetch_website_logo(SITE, fetch)
    assert url == f"{SITE}/icon-512.png" and branding._image_size(data) == (512, 512)


def test_wordpress_site_icon_original_is_used(monkeypatch):
    files = {f"{SITE}/uploads/cropped-icon.png": png(512, 512)}
    monkeypatch.setattr(branding, "_download_public", lambda url: files.get(url) or png(32, 32))
    fetch = fetcher({SITE: ("<html><head></head></html>", "text/html"),
                     f"{SITE}/wp-json/?_fields=site_icon_url": (json.dumps({"site_icon_url": f"{SITE}/uploads/cropped-icon.png"}),
                                                                "application/json")})
    assert branding.fetch_website_logo(SITE, fetch)[1] == f"{SITE}/uploads/cropped-icon.png"


def test_a_site_with_only_a_tiny_favicon_falls_back_to_its_wordmark(monkeypatch):
    page = '<link rel="icon" href="/fav16.png" sizes="16x16"><img class="logo" src="/logo.png">'
    files = {f"{SITE}/fav16.png": png(16, 16), f"{SITE}/logo.png": png(300, 80)}
    monkeypatch.setattr(branding, "_download_public", lambda url: files[url])
    assert branding.fetch_website_logo(SITE, fetcher({SITE: (page, "text/html")}))[1] == f"{SITE}/logo.png"


def test_wide_images_marked_as_icons_are_not_taken_as_the_icon(monkeypatch):
    page = '<link rel="icon" href="/banner.png" sizes="192x192"><img class="logo" src="/logo.png">'
    files = {f"{SITE}/banner.png": png(600, 200), f"{SITE}/logo.png": png(300, 80)}
    monkeypatch.setattr(branding, "_download_public", lambda url: files[url])
    assert branding.fetch_website_logo(SITE, fetcher({SITE: (page, "text/html")}))[1] == f"{SITE}/logo.png"


def test_an_icon_on_its_own_tile_gets_no_plate():
    from PIL import Image

    base = Image.new("RGB", (2048, 1152), (250, 250, 250))
    icon = Image.new("RGBA", (32, 32), (17, 17, 17, 255))
    out = branding.apply_watermark(base, icon)
    left, top, right, bottom = branding.logo_box(2048, 1152)
    # the icon itself is stamped (dark) and no light plate surrounds it
    assert out.getpixel((right - 60, bottom - 60))[0] < 60
    xs = [x for x in range(left, right) if out.getpixel((x, bottom - 60))[0] < 60]
    assert xs and out.getpixel((min(xs) - 6, bottom - 60)) == (250, 250, 250)


def test_a_transparent_wordmark_still_gets_its_plate():
    from PIL import Image

    logo = Image.new("RGBA", (300, 60), (0, 0, 0, 0))
    for x in range(20, 280):
        for y in range(20, 40):
            logo.putpixel((x, y), (10, 10, 10, 255))
    assert not branding._has_own_background(logo)
    assert branding._has_own_background(Image.new("RGBA", (32, 32), (17, 17, 17, 255)))


def test_a_logo_cached_before_icons_came_first_is_looked_up_again(monkeypatch, tmp_path):
    monkeypatch.setattr(branding, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(branding, "brand_site_url", lambda: SITE)
    tag = "-" + __import__("hashlib").sha1(SITE.encode()).hexdigest()[:10]
    (tmp_path / f"site-logo{tag}.img").write_bytes(b"old wordmark")
    (tmp_path / f"site-logo{tag}.json").write_text(json.dumps({"site": SITE}), encoding="utf-8")
    monkeypatch.setattr(branding, "_find_logo", lambda: (b"new icon", f"{SITE}/icon.png"))
    assert branding._cached_wordpress_logo() == b"new icon"
    assert branding._cached_wordpress_logo() == b"new icon"            # now cached with the new lookup mark
    assert json.loads((tmp_path / f"site-logo{tag}.json").read_text())["lookup"] == branding._LOOKUP_VERSION


def test_the_logo_sits_in_the_images_own_corner(monkeypatch):
    # 2026-12-18: the team wants the client's mark right in the bottom-right corner, not 320 px in
    # (the 4:3 safe area), where it landed on the picture's own icons.
    from PIL import Image

    monkeypatch.delenv("LOGO_SAFE_AREA", raising=False)
    base = Image.new("RGB", (2560, 1440), (250, 250, 250))
    icon = Image.new("RGBA", (64, 64), (17, 17, 17, 255))
    out = branding.apply_watermark(base, icon, where="bottom-right")
    dark = [x for x in range(2560) if out.getpixel((x, 1440 - 100))[0] < 60]
    assert dark and 2560 - max(dark) < 80                  # within the normal margin of the right edge
    monkeypatch.setenv("LOGO_SAFE_AREA", "true")             # a theme that crops: back inside the safe area
    out = branding.apply_watermark(base, icon, where="bottom-right")
    dark = [x for x in range(2560) if out.getpixel((x, 1440 - 140))[0] < 60]
    left, top, right, bottom = branding.safe_box(2560, 1440)
    assert dark and max(dark) < right
