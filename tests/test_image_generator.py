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
    assert img.mime in ("image/jpeg", "image/png") and img.data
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


def test_resized_to_web_jpeg():
    pil = pytest.importorskip("PIL.Image")
    import io

    buf = io.BytesIO()
    pil.new("RGBA", (3000, 1500), (10, 120, 200, 255)).save(buf, format="PNG")
    out, mime = ig.optimise_for_web(buf.getvalue(), "image/png")
    assert mime == "image/jpeg" and out.startswith(b"\xff\xd8\xff")
    with pil.open(io.BytesIO(out)) as im:
        assert im.size == (1600, 800)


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
