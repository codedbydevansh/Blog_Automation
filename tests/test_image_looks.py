"""Featured image looks: the client's brand look read from its learned style, a fresh look for
2 of every 5 images, saved with the image so panel edits draw it the same way."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import client_registry  # noqa: E402
import image_generator as ig  # noqa: E402
import image_style as s  # noqa: E402

BAKSHI = {"style": "Professional editorial photography and clean graphic design overlay, featuring a corporate navy "
                   "blue and warm gold color palette. Composition utilizes a split layout with dark solid or gradient "
                   "panels on the left for text and photography or graphic elements on the right.",
          "layout": "large headline and sub-elements on a dark navy panel on the left third, photographic subject "
                    "on the right two-thirds",
          "colors": ["#0b1d3a", "#d4af37", "#ffffff"], "text_on_image": True, "font": "serif"}
LETMECHECK = {"style": "Minimalist corporate tech illustration style featuring a clean off-white background with "
                       "subtle faded code watermark, paired with bold black sans-serif typography on the left third. "
                       "A tight color palette of deep black, soft cream, and fiery orange gradients.",
              "layout": "headline, category tag, and descriptive text left-aligned on the left third",
              "colors": ["#111111", "#f9f4f0", "#f36c21"], "text_on_image": True}
SYNAPSE = {"style": "Bright, clean photography mixed with crisp graphic overlays and floating UI cards against a light "
                    "neutral background. The composition places a bold headline on the left side with a highlighted "
                    "background text banner.",
           "layout": "Headline with highlighted text block on the left half, subject on the right half",
           "colors": ["#111827", "#facc15", "#22c55e"], "text_on_image": True}


@pytest.mark.parametrize("found, tone", [(BAKSHI, "dark"), (LETMECHECK, "light"), (SYNAPSE, "highlight"), ({}, "dark")])
def test_brand_look_follows_the_learned_style(found, tone):
    look = s.resolve("", "auto", found).look
    assert look == s.Look("brand", "left", tone, "")


def test_two_of_every_five_images_are_fresh_never_two_in_a_row():
    style = s.resolve("", "auto", BAKSHI)
    history: list[s.Look] = []
    for _ in range(30):
        history.append(s.choose_look(style, history))
    modes = [h.mode for h in history]
    assert modes.count("fresh") == 12                       # 40% fresh, 60% brand
    assert all(not (a == b == "fresh") for a, b in zip(modes, modes[1:], strict=False))
    for i in range(len(modes) - 4):                           # every 5 in a row: 1 or 2 fresh
        assert 1 <= modes[i:i + 5].count("fresh") <= 2
    fresh = [h for h in history if h.mode == "fresh"]
    arts = [h.art for h in fresh]
    assert len(set(arts[:len(s.FRESH_ART)])) == min(len(arts), len(s.FRESH_ART))   # no art repeats until all used
    assert all((h.layout, h.tone) != ("left", "dark") for h in fresh)              # never the brand's own look
    assert all(h == s.Look("brand", "left", "dark", "") for h in history if h.mode == "brand")


def test_first_image_follows_the_brand():
    assert s.choose_look(s.resolve("", "auto", SYNAPSE), []).mode == "brand"


def test_old_images_without_a_look_count_as_brand():
    style = s.resolve("", "auto", BAKSHI)
    assert s.choose_look(style, [s.Look()] * 6).mode == "fresh"


def test_look_round_trip_and_validation():
    look = s.Look("fresh", "bottom", "light", "paper-cut")
    assert s.Look.from_dict(look.as_dict()) == look
    assert s.Look.from_dict({"mode": "fresh", "layout": "middle", "tone": "dark", "art": ""}) is None
    assert s.Look.from_dict({"mode": "brand", "layout": "left", "tone": "dark", "art": "<script>"}) is None
    assert s.Look.from_dict(None) is None


def test_light_palette_keeps_vivid_colours_off_the_panel():
    panel, ink, accent = s.light_palette(("#111827", "#facc15", "#22c55e"))
    assert panel == (247, 245, 240) and ink == (17, 24, 39) and accent == (250, 204, 21)
    panel, ink, accent = s.light_palette(("#111111", "#f9f4f0", "#f36c21"))
    assert panel == (249, 244, 240) and accent == (243, 108, 33)


@pytest.mark.parametrize("layout", s.LAYOUTS)
@pytest.mark.parametrize("tone", s.TONES)
def test_every_layout_and_tone_draws(layout, tone):
    from PIL import Image

    img = Image.new("RGB", (1600, 900), (120, 130, 140))
    style = s.ClientStyle(text_on_image=True, colors=("#0b1d3a", "#d4af37"), look=s.Look("brand", layout, tone))
    out = s.draw_headline(img, "Cheque Bounce Case Defence: 2026 Guide for Faridabad Accused", style)
    assert out.size == img.size and out.tobytes() != img.tobytes()


def test_fresh_prompt_uses_the_art_direction_and_the_headline_side(monkeypatch):
    monkeypatch.setenv("LOGO_POSITION", "bottom-right")
    look = s.Look("fresh", "right", "light", "blueprint")
    with s.for_client(s.ClientStyle(style="navy and gold photos", text_on_image=True, colors=("#0b1d3a",), look=look)):
        prompt = ig.build_prompt("Bail in Faridabad", keyword="bail application")
    assert s.FRESH_ART["blueprint"] in prompt and "navy and gold photos" not in prompt
    assert "Keep the right 45% of the frame calm" in prompt and "bright, light, airy tones" in prompt
    assert "bottom left corner" in prompt                        # the logo moved off the headline


def test_brand_prompt_keeps_the_client_style(monkeypatch):
    with s.for_client(s.resolve("", "auto", LETMECHECK)):
        prompt = ig.build_prompt("API key leaks", keyword="api key leak")
    assert "off-white background" in prompt and "Keep the left 45% of the frame calm" in prompt
    assert "bright, light, airy tones" in prompt


@pytest.mark.parametrize("layout, position, corner", [
    ("right", "bottom-right", "bottom-left"), ("right", "top-left", "top-left"),
    ("left", "bottom-left", "bottom-right"), ("left", "bottom-right", "bottom-right"),
    ("bottom", "bottom-left", "bottom-right"), ("bottom", "top-left", "top-left"),
])
def test_logo_moves_off_the_headline(monkeypatch, layout, position, corner):
    monkeypatch.setenv("LOGO_POSITION", position)
    assert ig.logo_corner(s.Look("brand", layout, "dark")) == corner
    assert ig.logo_corner(s.Look("brand", layout, "dark"), headline=False) == position


def test_blog_row_saves_the_clean_copy_and_settings_with_the_look():
    look = {"mode": "fresh", "layout": "bottom", "tone": "light", "art": "paper-cut"}
    row = client_registry._blog_row({
        "client_id": "CL-0001", "request_id": "req_0123456789ab",
        "image_base_url": "https://x.supabase.co/storage/v1/object/public/blog-images/req/clean.webp",
        "image_settings": {"logo": True, "position": "bottom-right", "size": "medium", "headline": True,
                           "look": look, "extra": "dropped"}})
    assert row["image_base_url"].endswith("clean.webp")
    assert row["image_settings"] == {"logo": True, "position": "bottom-right", "size": "medium",
                                     "headline": True, "look": look}


def test_blog_row_drops_bad_image_fields():
    row = client_registry._blog_row({
        "client_id": "CL-0001", "request_id": "req_0123456789ab", "image_base_url": "javascript:alert(1)",
        "image_settings": {"logo": "yes", "position": "middle"}})
    assert row["image_base_url"] == "" and row["image_settings"] == {}


# ---------------------------------------------------------------------------
# The researched logo (audit row 96: the website was read again for every article)
# ---------------------------------------------------------------------------
def _png(w, h):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (10, 20, 30, 255)).save(buf, "PNG")
    return buf.getvalue()


class _ProfileRegistry:
    def __init__(self, logo_url):
        self.logo_url = logo_url

    def get_site_profile(self, client_id):
        return {"logo_url": self.logo_url}


def test_the_researched_logo_is_used_before_the_website(monkeypatch):
    import branding
    import client_look
    from client_registry import Client

    client = Client(client_id="CL-0015", name="Synapse", website_url="https://synapsetechsolution.com")
    url = "https://synapsetechsolution.com/wp-content/uploads/favicon-300.png"
    got = client_look.client_logo(_ProfileRegistry(url), client)
    assert got is not None and got[0] == f"CL-0015:researched:{url}"
    monkeypatch.setattr(branding, "download_logo_url", lambda u: _png(300, 300))
    assert len(got[1]()) > 0
    monkeypatch.setattr(branding, "download_logo_url", lambda u: _png(16, 16))
    with pytest.raises(ValueError, match="16x16"):
        got[1]()                                   # a 16 px favicon: the usual website lookup runs instead
    assert client_look.client_logo(_ProfileRegistry(""), client) is None
    assert client_look.client_logo(_ProfileRegistry("http://x.example/l.png"), client) is None


def test_the_researched_logo_is_used_without_fetching_the_site(monkeypatch, tmp_path, caplog):
    # TK-1585: the featured-image step fetched the client's homepage again to find its logo.
    import logging

    import branding
    import client_look
    from client_registry import Client

    monkeypatch.setattr(branding, "_cache_dir", lambda: tmp_path)
    monkeypatch.delenv("LOGO_PATH", raising=False)
    monkeypatch.setenv("LOGO_WATERMARK", "true")
    branding.clear_cache()
    url = "https://synapsetechsolution.com/wp-content/uploads/favicon-300.png"
    monkeypatch.setattr(branding, "download_logo_url", lambda u: _png(300, 300))
    monkeypatch.setattr(branding, "fetch_website_logo", lambda *a, **k: pytest.fail("the site must not be fetched"))
    monkeypatch.setattr(branding, "_cached_wordpress_logo", lambda: pytest.fail("the site must not be fetched"))
    client = Client(client_id="CL-0015", name="Synapse", website_url="https://synapsetechsolution.com")
    with caplog.at_level(logging.INFO), branding.for_site(client.website_url,
                                                          logo=client_look.client_logo(_ProfileRegistry(url), client)):
        assert branding.load_logo() is not None
    assert f"CL-0015's researched logo {url}" in caplog.text
    branding.clear_cache()


def test_a_favicon_only_client_keeps_its_researched_icon_and_is_told_to_upload_a_larger_one(monkeypatch, caplog):
    # TK-1585: a client whose site serves only a 32 px favicon. Research already picked the largest icon,
    # so the site is not read again; the log says the logo will look soft and how to fix it.
    import logging

    import branding
    import client_look
    from client_registry import Client

    client = Client(client_id="CL-0001", name="Bakshi", website_url="https://bakshiandassociates.com")
    url = "https://bakshiandassociates.com/wp-content/uploads/favicon-32x32-1.png"
    monkeypatch.setattr(branding, "download_logo_url", lambda u: _png(32, 32))
    with caplog.at_level(logging.WARNING):
        assert len(client_look.client_logo(_ProfileRegistry(url), client)[1]()) > 0
    assert "CL-0001's logo is only 32x32 px" in caplog.text and "Upload a logo of at least 128 px" in caplog.text
