"""Each client's featured image style, learned from its blog (image_style)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import image_generator as ig  # noqa: E402
import image_style  # noqa: E402
from client_registry import Client  # noqa: E402
from site_crawler import Response  # noqa: E402

STYLE = "Editorial photo, deep navy and gold palette, warm wood desk, gavel and leather law books, soft moody light."


def _png(w: int, h: int) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (20, 30, 60)).save(buf, "PNG")
    return buf.getvalue()


# -- the style used for an article -------------------------------------------------
def test_panel_style_wins_over_research():
    found = {"style": STYLE, "text_on_image": True, "layout": "headline left, subject right"}
    chosen = image_style.resolve("Flat vector illustration, teal palette", "auto", found)
    assert chosen.style.startswith("Flat vector") and chosen.source == "panel" and chosen.text_on_image
    chosen = image_style.resolve("", "auto", found)
    assert chosen.style == STYLE and chosen.source == "research" and chosen.layout.startswith("headline left")


def test_text_setting_overrides_what_research_found():
    found = {"style": STYLE, "text_on_image": True}
    assert not image_style.resolve("", "off", found).text_on_image
    assert image_style.resolve("", "on", {}).text_on_image
    assert not image_style.resolve("", "auto", {}).text_on_image   # nothing learned: no text
    assert image_style.resolve("", "", {}).source == ""


def test_client_reads_its_image_settings():
    c = Client.from_row({"client_id": "CL-0009", "name": "Law", "website_url": "https://law.example",
                         "image_style": "  Flat illustration  ", "image_text": "ON"})
    assert c.image_style == "Flat illustration" and c.image_text == "on"
    assert Client.from_row({"client_id": "CL-0009", "name": "Law", "website_url": "https://law.example",
                            "image_text": "sometimes"}).image_text == "auto"


def test_long_titles_become_short_headlines():
    assert image_style.headline_for("MACT Lawyer in Faridabad") == "MACT Lawyer in Faridabad"
    long = "Anticipatory Bail Lawyer in Faridabad: How to Protect Yourself and Your Family Before an Arrest in 2027"
    assert image_style.headline_for(long) == "Anticipatory Bail Lawyer in Faridabad"
    assert len(image_style.headline_for("word " * 40)) <= image_style.HEADLINE_MAX


# -- the image prompt ------------------------------------------------------------------
def test_default_prompt_has_no_text_and_the_default_style():
    prompt = ig.build_prompt("Divorce by mutual consent", keyword="mutual consent divorce")
    assert "Strictly no text" in prompt and "editorial photograph" in prompt and "headline" not in prompt


def test_client_style_without_text():
    with image_style.for_client(image_style.ClientStyle(style=STYLE, source="research")):
        prompt = ig.build_prompt("Divorce by mutual consent", keyword="mutual consent divorce")
    assert STYLE in prompt and "matching the rest of this blog" in prompt and "do not copy" in prompt
    assert "Strictly no text" in prompt and "headline" not in prompt
    assert "editorial photograph, full-frame" not in prompt          # the default style is replaced


def test_the_model_never_draws_the_headline():
    chosen = image_style.ClientStyle(style=STYLE, text_on_image=True, colors=("#0b1d3a", "#d4af37"), font="serif")
    with image_style.for_client(chosen):
        prompt = ig.build_prompt("Anticipatory Bail Lawyer in Faridabad: How to Protect Yourself",
                                 keyword="anticipatory bail lawyer")
    assert "Strictly no text" in prompt and "Anticipatory Bail Lawyer in Faridabad:" not in prompt.split("titled", 1)[1][60:]
    assert "left 45% of the frame calm" in prompt and "right half" in prompt


def test_palette_uses_the_dark_brand_colour_and_the_vivid_accent():
    panel, ink, accent = image_style.headline_palette(("#ffffff", "#0b1d3a", "#d4af37"))
    assert panel == (11, 29, 58) and ink == (255, 255, 255) and accent == (212, 175, 55)
    panel, _, accent = image_style.headline_palette(("#88aaff",))      # one light colour: a dark panel of it, itself the accent
    assert image_style._lum(panel) <= 71 and accent == (136, 170, 255)
    assert image_style.headline_palette(())[0] == image_style._DEFAULT_PANEL


def test_colours_are_cleaned():
    assert image_style.clean_colors(["#0B1D3A", "d4af37", "navy", "#0b1d3a", 7, "#fff"]) == ("#0b1d3a", "#d4af37")
    assert image_style.clean_colors("not a list") == ()


def test_headline_splits_at_the_colon():
    assert image_style.split_headline("Cheque Bounce Lawyer: Section 138 Explained") == ("Cheque Bounce Lawyer", "Section 138 Explained")
    assert image_style.split_headline("MACT Lawyer in Faridabad") == ("MACT Lawyer in Faridabad", "")


def test_headline_is_drawn_inside_the_crop_safe_area():
    from PIL import Image

    import branding

    img = Image.new("RGB", (2048, 1152), (240, 240, 240))
    style = image_style.ClientStyle(text_on_image=True, colors=("#0b1d3a", "#d4af37"), font="serif")
    out = image_style.draw_headline(img, "Cyber Crime Complaint 2026: Faridabad Victim Guide", style)
    left, top, right, bottom = branding.safe_box(2048, 1152)
    gold = [(x, y) for x in range(0, 2048, 4) for y in range(0, 1152, 4)
            if (lambda p: abs(p[0] - 212) < 30 and abs(p[1] - 175) < 30 and p[2] < 110)(out.getpixel((x, y)))]
    assert gold, "the accent colour is used"
    assert all(left <= x <= right and top <= y <= bottom for x, y in gold)     # never where a crop cuts
    assert max(x for x, _ in gold) < 2048 // 2                                  # on the left, away from the subject
    assert out.getpixel((20, 600))[2] < 120 and out.getpixel((2000, 600)) == (240, 240, 240)  # panel left, photo right


def test_optimise_sets_the_headline_before_the_logo(monkeypatch):
    from PIL import Image

    calls = []
    monkeypatch.setattr(image_style, "draw_headline", lambda img, text, style: calls.append(("headline", text)) or img)
    monkeypatch.setattr(ig.branding, "apply_watermark", lambda img, logo, *_a, **_k: calls.append(("logo",)) or img)
    buf = io.BytesIO()
    Image.new("RGB", (1600, 900), (90, 90, 90)).save(buf, "PNG")
    ig.optimise_for_web(buf.getvalue(), "image/png", object(), "Exact Title", image_style.ClientStyle())
    assert calls == [("headline", "Exact Title"), ("logo",)]
    calls.clear()
    ig.optimise_for_web(buf.getvalue(), "image/png", None)
    assert calls == []


# -- finding the client's blog images ------------------------------------------------
BLOG_HTML = """
<html><head><meta property="og:image" content="https://law.example/wp-content/uploads/hero.jpg"></head><body>
<img src="https://law.example/wp-content/themes/x/assets/images/facebook.svg">
<img data-src="https://law.example/wp-content/uploads/2026/08/logo.webp">
<img src="data:image/gif;base64,R0lGOD" data-src="https://law.example/wp-content/uploads/2026/12/bail-1024x576.png">
<img src="https://law.example/wp-content/uploads/2026/12/bail-300x169.png">
<img srcset="https://law.example/wp-content/uploads/divorce-300x200.jpg 300w, https://law.example/wp-content/uploads/divorce-1024x683.jpg 1024w">
<img src="https://cdn-icons-png.flaticon.com/512/1828/1828778.png">
<img src="/wp-content/uploads/2026/09/whatsapp-75.webp">
</body></html>
"""


def test_blog_page_images_skip_icons_logos_and_repeats():
    urls = image_style.featured_candidates(BLOG_HTML, "https://law.example/blogs/")
    assert urls == ["https://law.example/wp-content/uploads/hero.jpg",
                    "https://law.example/wp-content/uploads/2026/12/bail-1024x576.png",
                    "https://law.example/wp-content/uploads/divorce-1024x683.jpg"]


def test_wordpress_featured_images_come_first():
    posts = [{"_embedded": {"wp:featuredmedia": [{"source_url": f"https://law.example/full{i}.png",
                                                    "media_details": {"sizes": {"large": {"source_url": f"https://law.example/large{i}.png"}}}}]}}
             for i in range(3)] + [{"_embedded": {}}]

    def fetch(url):
        assert url.startswith("https://law.example/wp-json/wp/v2/posts")
        return Response(url, 200, "application/json; charset=UTF-8", json.dumps(posts))

    urls, where = image_style.find_blog_images("https://law.example", fetch)
    assert urls == [f"https://law.example/large{i}.png" for i in range(3)] and where == "WordPress posts"


def test_blog_pages_are_used_without_wordpress():
    def fetch(url):
        if "wp-json" in url:
            return Response(url, 404, "text/html", "")
        if url.endswith("/blogs/"):
            return Response(url, 200, "text/html", BLOG_HTML)
        return Response(url, 404, "text/html", "")

    urls, where = image_style.find_blog_images("https://law.example", fetch)
    assert len(urls) == 3 and where == "https://law.example/blogs/"


def test_research_sends_only_featured_sized_images_and_keeps_their_urls():
    sizes = {"a": (1024, 576), "b": (64, 64), "c": (1024, 683), "d": (400, 1200)}
    candidates = [f"https://law.example/{k}.png" for k in sizes]
    got = {}

    def ask(samples):
        got["n"] = len(samples)
        assert all(s.startswith("data:image/jpeg;base64,") for s in samples)
        return {"style": STYLE, "mode": "photo", "text_on_image": True, "layout": "", "model": "m"}

    import image_style as mod
    orig = mod.find_blog_images
    mod.find_blog_images = lambda url, fetch=None: (candidates, "WordPress posts")
    try:
        out = image_style.research("https://law.example", ask=ask,
                                   download=lambda u: _png(*sizes[u.rsplit("/", 1)[1][0]]))
    finally:
        mod.find_blog_images = orig
    assert got["n"] == 2 and out["samples"] == [candidates[0], candidates[2]] and out["style"] == STYLE
    assert out["version"] == image_style.STYLE_VERSION


def test_research_with_too_few_images_finds_nothing(monkeypatch):
    monkeypatch.setattr(image_style, "find_blog_images", lambda url, fetch=None: (["https://law.example/a.png"], "x"))
    called = []
    out = image_style.research("https://law.example", ask=lambda s: called.append(1), download=lambda u: _png(1024, 576))
    assert out == {} and called == []


def test_vision_reply_is_cleaned(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    reply = {"model": "google/gemini-2.5-flash-lite", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001},
             "choices": [{"message": {"content": "```json\n" + json.dumps(
                 {"style": STYLE + " " + "x " * 600, "mode": "Painting", "text_on_image": "true", "layout": "left",
                  "colors": ["#0B1D3A", "gold", "#d4af37"], "font": "Serif"}) + "\n```"}}]}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return reply

    sent = {}
    monkeypatch.setattr(image_style.requests, "post", lambda url, **kw: sent.update(kw) or R())
    out = image_style.describe(["data:image/jpeg;base64,AAAA", "data:image/jpeg;base64,BBBB"])
    assert len(out["style"]) <= image_style.STYLE_MAX and out["mode"] == "mixed" and out["text_on_image"] is True
    assert out["colors"] == ["#0b1d3a", "#d4af37"] and out["font"] == "serif"
    content = sent["json"]["messages"][1]["content"]
    assert [c["type"] for c in content] == ["text", "image_url", "image_url"]
    assert sent["json"]["model"] == image_style.DEFAULT_MODEL


def test_vision_failure_raises(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

    class R:
        status_code = 503
        text = "down"

    monkeypatch.setattr(image_style.requests, "post", lambda url, **kw: R())
    with pytest.raises(RuntimeError, match="HTTP 503"):
        image_style.describe(["data:image/jpeg;base64,AAAA"])
