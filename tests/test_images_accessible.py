"""Featured image fallback order, and graphics that are readable, accessible and correctly sized."""

import io
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_visuals import DATA_KINDS, FLOW, NEW_KINDS, RATING

import image_fallback as fb
import image_generator as ig
import image_style
import visuals as vis
import wp_publisher as wp
from wp_blocks import to_blocks

ALL = [FLOW, RATING, *NEW_KINDS, *DATA_KINDS]


def png(w=1600, h=900):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (20, 60, 120)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr("reliability._sleep", lambda s: None)
    monkeypatch.setattr(fb.branding, "load_logo", lambda: Image.new("RGBA", (300, 120), (200, 30, 30, 255)))
    for k in ("IMAGE_MODEL", "IMAGE_FALLBACK_MODEL", "IMAGE_ASPECT_RATIO", "IMAGE_FORMAT"):
        monkeypatch.delenv(k, raising=False)


def models(monkeypatch, answers):
    """answers: model -> bytes or an exception."""
    asked = []

    def fake(title, summary="", *, scene="", keyword="", model="", **kw):
        asked.append(model)
        answer = answers[model]
        if isinstance(answer, Exception):
            raise answer
        return ig.GeneratedImage(data=answer, mime="image/png", alt_text="a", prompt="p", model=model)

    monkeypatch.setattr(ig, "generate_featured_image", fake)
    return asked


SEEDREAM = ig.DEFAULT_IMAGE_MODEL


def test_seedream_is_used_when_it_works(monkeypatch):
    asked = models(monkeypatch, {SEEDREAM: png()})
    made = fb.generate("Title")
    assert made.model == SEEDREAM and made.note == "" and asked == [SEEDREAM]


def test_a_seedream_timeout_is_retried_then_the_second_model_is_used(monkeypatch):
    monkeypatch.setenv("IMAGE_FALLBACK_MODEL", "other/model")
    asked = models(monkeypatch, {SEEDREAM: ig.ImageGenerationError("timed out", kind="timeout"), "other/model": png()})
    made = fb.generate("Title")
    assert asked == [SEEDREAM] * 3 + ["other/model"] and made.model == "other/model" and "timed out" in made.note


def test_a_refused_request_is_not_repeated(monkeypatch):
    asked = models(monkeypatch, {SEEDREAM: ig.ImageGenerationError("HTTP 402", retryable=False)})
    assert fb.generate("Title").model == fb.TEMPLATE and asked == [SEEDREAM]


def test_with_no_network_at_all_the_post_still_gets_a_branded_picture(monkeypatch):
    def offline(*a, **kw):
        raise requests.ConnectionError("no network")

    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.setattr(ig.requests, "post", offline)
    monkeypatch.setattr(ig.image_concept, "direct", lambda *a, **kw: None)
    monkeypatch.setattr(fb.branding, "load_logo", offline)
    style = image_style.ClientStyle(colors=("#0a2540", "#f5a623"))
    with image_style.for_client(style):
        made = fb.generate("How to Apply for Bail in India: A Step by Step Guide")
    with Image.open(io.BytesIO(made.data)) as img:
        assert img.size == fb.SIZE
    assert made.model == fb.TEMPLATE and made.alt_text.startswith("Title card reading: How to Apply for Bail") and made.base_data


@pytest.mark.parametrize("data", [b"not an image", png()[:200], png(400, 225), png(1200, 1200)])
def test_a_broken_small_or_wrongly_shaped_picture_is_refused(data):
    with pytest.raises(ig.ImageGenerationError):
        fb.check_size(data)


def test_switched_off_means_the_old_behaviour(monkeypatch):
    monkeypatch.setenv("SEO_IMAGE_FALLBACK_ENABLED", "false")
    models(monkeypatch, {"": ig.ImageGenerationError("down")})
    with pytest.raises(ig.ImageGenerationError):
        fb.generate("Title")


def test_the_approval_card_names_the_source():
    import inspect

    import discord_approval_bot as bot

    given = {"approval_id": "a", "wp_post_id": 1, "blog_title": "T", "source_url": "", "preview_url": "", "seo_title": "T",
             "meta_description": "D", "ai_cost": "", "featured_image": {"alt_text": "x", "model": fb.TEMPLATE, "note": "Seedream: timed out"}}
    names = inspect.signature(bot.build_approval_embed).parameters
    embed = bot.build_approval_embed(**{k: v for k, v in given.items() if k in names})
    field = next(f.value for f in embed.fields if "Featured Image" in f.name)
    assert "branded template" in field and "timed out" in field


# -- in-article graphics -----------------------------------------------------
def long(raw):
    items = [{**i, "detail": (i.get("detail") or "") + " with a longer explanation that needs several lines to fit"} for i in raw["items"]]
    return {**raw, "title": "A rather long heading that has to wrap on the drawing", "items": items}


@pytest.mark.parametrize("raw", ALL + [long(r) for r in ALL if r["kind"] != "stats"], ids=lambda r: r["kind"])
def test_text_is_readable_on_a_360_px_phone_and_stays_inside(raw):
    spec = vis.usable_specs([raw])[0]
    for layout in ("", "horizontal", "dots", "list"):
        c = vis.draw(spec.model_copy(update={"layout": layout}))
        assert min(c.font_sizes()) * 328 / c.width >= 12
        assert all(left >= 0 and right <= c.width for left, right, _ in c.text_boxes())


def test_svg_has_a_name_a_description_and_unique_ids():
    seen = set()
    for raw in ALL:
        spec = vis.usable_specs([{**raw, "alt_text": 'Fees <b> & "more"'}])[0]
        data, mime, _, _ = vis.render_svg(spec)
        root = ET.fromstring(data)
        ns = "{http://www.w3.org/2000/svg}"
        title, desc = root.find(f"{ns}title"), root.find(f"{ns}desc")
        assert mime == "image/svg+xml" and root.get("role") == "img" and desc.text == 'Fees <b> & "more"'
        assert root.get("aria-labelledby") == f"{title.get('id')} {desc.get('id')}"
        assert title.get("id") not in seen and b"<script" not in data
        seen.add(title.get("id"))


def test_webp_is_twice_the_display_size():
    data, _, w, h = vis.render(vis.usable_specs([FLOW])[0])
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (w, h) == (2 * vis.WIDTH, h)


def test_chart_alt_text_states_the_takeaway_once():
    bar, donut = (vis.usable_specs([r])[0] for r in DATA_KINDS[:2])
    assert vis.alt_text(bar) == "Bar chart of court fees. Highest: Appeal, ₹250."
    assert vis.alt_text(donut).endswith("Largest share: Hearings, 50%.")
    assert vis.alt_text(bar.model_copy(update={"alt_text": "Appeals cost most at ₹250"})) == "Appeals cost most at ₹250"
    assert vis.alt_text(vis.usable_specs([FLOW])[0]) == FLOW["alt_text"]


def test_the_saved_block_carries_the_media_id(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", "https://site.example")
    url = "https://site.example/wp-content/uploads/a.webp"
    fig = vis.figure_html(url, "Alt", "Cap", 1360, 900, 42)
    assert 'width="1360" height="900" class="wp-image-42"' in fig
    out = to_blocks(wp.sanitize_post_html(fig))
    assert re.search(r'<!-- wp:image \{"id": ?42,', out) and 'class="wp-image-42"/>' in out
    assert "evil" not in wp.sanitize_post_html(fig.replace("wp-image-42", "wp-image-42 evil"))


@pytest.mark.parametrize("plugins,safe", [([{"plugin": "safe-svg/safe-svg", "status": "active"}], True),
                                          ([{"plugin": "safe-svg/safe-svg", "status": "inactive"}], False), ([], False)])
def test_svg_only_where_the_site_cleans_it(monkeypatch, plugins, safe):
    http = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: plugins))
    monkeypatch.setattr(wp, "_wp_auth_and_url", lambda: ("https://s.example", ("u", "p"), {}))
    monkeypatch.setattr(wp, "_http", lambda: http)
    assert wp.svg_is_safe() is safe


def test_a_refused_svg_becomes_a_webp():
    from pipeline import RequestProcessor

    sent = []

    def upload(data, mime, *a, **kw):
        sent.append(mime)
        if mime == "image/svg+xml":
            raise wp.WordPressError("not allowed", 403, retryable=False)
        return {"media_id": 1, "source_url": "u"}

    spec = vis.usable_specs([FLOW])[0]
    me = SimpleNamespace(cfg=SimpleNamespace(step_attempts=1), s=SimpleNamespace(
        upload_visual=upload, render_visual=lambda s: (b"w", "image/webp", 2, 2), svg_visual=lambda s: (b"s", "image/svg+xml", 1, 1)))
    _, w, _ = RequestProcessor._upload_graphic(me, spec, "req_1", SimpleNamespace(focus_keyword="k"))
    assert sent == ["image/svg+xml", "image/webp"] and w == 2
