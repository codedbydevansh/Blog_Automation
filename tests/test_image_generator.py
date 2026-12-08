import base64
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import image_generator as ig  # noqa: E402
from llm_client import reset_usage, usage_snapshot  # noqa: E402
from reliability import classify_error  # noqa: E402

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63e0aa38010001da014b10fbf1000000000049454e44ae426082"
)


class _Resp:
    def __init__(self, status_code, data=None, text=""):
        self.status_code = status_code
        self._data = data
        self.text = text or str(data)

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


@pytest.fixture
def openrouter(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.delenv("IMAGE_MODEL", raising=False)
    sent: dict = {}

    def install(response):
        def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
            sent.update(url=url, body=json)
            if isinstance(response, BaseException):
                raise response
            return response

        monkeypatch.setattr(ig.requests, "post", fake_post)
        return sent

    reset_usage()
    return install


def _ok_body(url: str) -> dict:
    return {
        "model": "bytedance-seed/seedream-5-0-flash",
        "choices": [{"message": {"role": "assistant", "content": "", "images": [
            {"type": "image_url", "image_url": {"url": url}},
        ]}}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 4096, "cost": 0.0177},
    }


def test_generates_image_from_data_url(openrouter):
    sent = openrouter(_Resp(200, _ok_body("data:image/png;base64," + base64.b64encode(PNG).decode())))
    img = ig.generate_featured_image("How small teams ship <b>reliable</b> automations", "A practical guide.")
    body = sent["body"]
    assert body["model"] == "bytedance-seed/seedream-5-0-flash"
    assert body["modalities"] == ["image"]
    assert body["image_config"] == {"aspect_ratio": "16:9"}
    assert "How small teams ship reliable automations" in body["messages"][0]["content"]
    assert "no text" in body["messages"][0]["content"].lower() or "not include any text" in body["messages"][0]["content"]
    assert img.mime in ("image/webp", "image/png") and img.data
    assert img.alt_text == "Illustration for How small teams ship reliable automations"
    assert img.cost_usd == pytest.approx(0.0177)
    usage = usage_snapshot()
    assert usage["cost_usd"] == pytest.approx(0.0177) and usage["models"] == ["openrouter:bytedance-seed/seedream-5-0-flash"]


def test_model_is_configurable(openrouter, monkeypatch):
    monkeypatch.setenv("IMAGE_MODEL", "bytedance-seed/seedream-5-0-pro")
    sent = openrouter(_Resp(200, _ok_body("data:image/png;base64," + base64.b64encode(PNG).decode())))
    ig.generate_featured_image("Title")
    assert sent["body"]["model"] == "bytedance-seed/seedream-5-0-pro"


def test_no_image_in_response_is_retryable(openrouter):
    body = _ok_body("")
    body["choices"][0]["message"]["images"] = []
    openrouter(_Resp(200, body))
    with pytest.raises(ig.ImageGenerationError) as exc:
        ig.generate_featured_image("Title")
    assert classify_error(exc.value).retryable


def test_non_image_bytes_rejected(openrouter):
    openrouter(_Resp(200, _ok_body("data:image/png;base64," + base64.b64encode(b"<html>nope</html>").decode())))
    with pytest.raises(ig.ImageGenerationError, match="not a PNG"):
        ig.generate_featured_image("Title")


@pytest.mark.parametrize(
    "status,kind,retryable",
    [(401, "auth", False), (402, "billing", False), (400, "image_generation", False),
     (404, "config", False), (429, "rate_limit", True), (503, "server", True)],
)
def test_http_errors_classified(openrouter, status, kind, retryable):
    openrouter(_Resp(status, {"error": {"message": "x"}}))
    with pytest.raises(ig.ImageGenerationError) as exc:
        ig.generate_featured_image("Title")
    info = classify_error(exc.value)
    assert (info.kind, info.retryable) == (kind, retryable)


def test_timeout_is_retryable(openrouter):
    openrouter(requests.Timeout("read timed out"))
    with pytest.raises(ig.ImageGenerationError) as exc:
        ig.generate_featured_image("Title")
    assert classify_error(exc.value).retryable and classify_error(exc.value).kind == "timeout"


def test_missing_key_is_config_error(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ig.ImageGenerationError) as exc:
        ig.generate_featured_image("Title")
    assert classify_error(exc.value).kind == "config" and not classify_error(exc.value).retryable


def test_plain_http_image_url_refused(openrouter):
    openrouter(_Resp(200, _ok_body("http://insecure.example/img.png")))
    with pytest.raises(ig.ImageGenerationError, match="unsupported image URL"):
        ig.generate_featured_image("Title")


def test_alt_text_is_short_and_plain():
    alt = ig.alt_text_for("<script>x</script>" + "word " * 60)
    assert "<" not in alt and len(alt) <= 125 and alt.endswith("…")
    assert ig.alt_text_for("") == "Blog featured image"


def test_resized_to_web_webp():
    pil = pytest.importorskip("PIL.Image")
    import io

    buf = io.BytesIO()
    pil.new("RGBA", (3000, 1500), (10, 120, 200, 255)).save(buf, format="PNG")
    out, mime = ig.optimise_for_web(buf.getvalue(), "image/png")
    assert mime == "image/webp" and out[:4] == b"RIFF" and out[8:12] == b"WEBP"
    with pil.open(io.BytesIO(out)) as im:
        assert im.size == (2048, 1024)  # 2K ceiling


@pytest.mark.parametrize(("size", "env", "expected"), [
    ((2560, 1440), None, (2048, 1152)),     # Seedream's 16:9 output -> 2K
    ((1600, 900), None, (1600, 900)),       # smaller images are never upscaled
    ((2560, 1440), "4096", (2048, 1152)),   # the setting cannot go past 2K
    ((2560, 1440), "1280", (1280, 720)),    # but it can go lower
    ((2048, 3000), None, (1398, 2048)),     # a tall image: no side over 2048
])
def test_images_are_capped_at_2k(monkeypatch, size, env, expected):
    pil = pytest.importorskip("PIL.Image")
    import io

    if env:
        monkeypatch.setenv("IMAGE_MAX_WIDTH", env)
    buf = io.BytesIO()
    pil.new("RGB", size, (10, 120, 200)).save(buf, format="PNG")
    out, _ = ig.optimise_for_web(buf.getvalue(), "image/png")
    with pil.open(io.BytesIO(out)) as im:
        assert im.size == expected


def test_jpeg_format_still_available(monkeypatch):
    pil = pytest.importorskip("PIL.Image")
    import io

    monkeypatch.setenv("IMAGE_FORMAT", "jpeg")
    buf = io.BytesIO()
    pil.new("RGB", (800, 450), (10, 120, 200)).save(buf, format="PNG")
    out, mime = ig.optimise_for_web(buf.getvalue(), "image/png")
    assert mime == "image/jpeg" and out.startswith(b"\xff\xd8\xff")


def _noise_png(width: int, height: int) -> bytes:
    """A photo-like image that does not compress well, to exercise the size budget."""
    import io
    import os as _os

    pil = pytest.importorskip("PIL.Image")
    img = pil.frombytes("RGB", (width, height), _os.urandom(width * height * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_quality_steps_down_to_fit_size_budget(monkeypatch):
    data = _noise_png(1600, 900)
    monkeypatch.setenv("IMAGE_MAX_KB", "5000")
    roomy, _ = ig.optimise_for_web(data, "image/png")
    monkeypatch.setenv("IMAGE_MAX_KB", str(len(roomy) // 1024 - 60))
    tight, mime = ig.optimise_for_web(data, "image/png")
    assert mime == "image/webp"
    assert len(tight) < len(roomy)


def test_over_budget_image_is_kept_not_failed(monkeypatch):
    monkeypatch.setenv("IMAGE_MAX_KB", "30")
    out, mime = ig.optimise_for_web(_noise_png(1200, 675), "image/png")
    assert mime == "image/webp" and len(out) > 30 * 1024  # lowest quality step, with a warning


def test_to_jpeg_converts_webp():
    out, _ = ig.optimise_for_web(_noise_png(400, 225), "image/png")
    jpg = ig.to_jpeg(out)
    assert jpg.startswith(b"\xff\xd8\xff")


def test_scene_drives_prompt_and_alt_text(openrouter):
    sent = openrouter(_Resp(200, _ok_body("data:image/png;base64," + base64.b64encode(PNG).decode())))
    scene = "A developer comparing two pull requests side by side on a wide monitor"
    img = ig.generate_featured_image("Review AI code", "A practical guide.", scene=scene)
    prompt = sent["body"]["messages"][0]["content"]
    assert f"Depict exactly this scene: {scene}" in prompt
    assert "The article is about" not in prompt
    assert img.alt_text == scene


def test_modalities_follow_the_model():
    assert ig.output_modalities("bytedance-seed/seedream-5-0-flash") == ["image"]
    assert ig.output_modalities("openai/gpt-image-2") == ["image"]
    assert ig.output_modalities("google/gemini-3.1-flash-image") == ["image", "text"]
    assert ig.output_modalities("openai/gpt-5.4-image-2") == ["image", "text"]


def test_scene_alt_text_is_capped():
    alt = ig.alt_text_for("Title", "word " * 60)
    assert len(alt) <= 125 and alt.endswith("…")


def test_approval_embed_shows_featured_image():
    from discord_approval_bot import build_approval_embed

    emb = build_approval_embed(
        approval_id="apr_x", blog_title="T", source_url="", preview_url="https://blog.example.com/?p=1",
        seo_title="S", meta_description="M", ai_cost="$0.01 + $0.0177 image",
        featured_image={"alt_text": "Illustration for T", "media_id": 55,
                        "media_url": "https://blog.example.com/wp-content/uploads/featured-req_x.jpg"},
        image_attachment_name="featured-apr_x.jpg",
    )
    assert emb.image.url == "attachment://featured-apr_x.jpg"
    field = next(f for f in emb.fields if "Featured Image" in f.name)
    assert "Illustration for T" in field.value and "55" in field.value


@pytest.mark.parametrize("url", [
    "https://127.0.0.1/x.png", "https://10.0.0.5/x.png", "https://169.254.169.254/latest/meta-data",
    "https://[::1]/x.png", "https://localhost/x.png",
])
def test_image_download_refuses_private_addresses(openrouter, monkeypatch, url):
    def no_download(*a, **k):
        raise AssertionError("must not download from a private address")

    monkeypatch.setattr(ig.requests, "get", no_download)
    openrouter(_Resp(200, _ok_body(url)))
    with pytest.raises(ig.ImageGenerationError, match="non-public address"):
        ig.generate_featured_image("Title")


def test_decompression_bomb_refused(monkeypatch):
    pil = pytest.importorskip("PIL.Image")
    import io

    buf = io.BytesIO()
    pil.new("L", (100, 100)).save(buf, format="PNG")
    monkeypatch.setattr(ig, "_MAX_PIXELS", 5_000)
    with pytest.raises(ig.ImageGenerationError, match="refusing to decode"):
        ig.optimise_for_web(buf.getvalue(), "image/png")


def test_prompt_shows_the_keyword_meaning_without_writing_it():
    prompt = ig.build_prompt(
        "Replit Security: 6 Checks", "Lock down secrets and sharing before you share a Replit app.",
        scene="A developer hides an API key in the Replit Secrets panel", keyword="replit security",
    )
    assert '"replit security"' in prompt and "without reading the article" in prompt
    assert "main point: Lock down secrets" in prompt and "Depict exactly this scene: A developer" in prompt
    assert "Strictly no text" in prompt
    assert "headline" not in prompt  # nothing invites the model to draw words
