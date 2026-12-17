"""The featured image edited on the blog's page: replace, remove, logo on/off, corner and size,
headline on/off. Drawn again from a clean copy, never generated again (no AI cost)."""
from __future__ import annotations

import dataclasses
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import reliability_harness as h  # noqa: E402

import blog_actions  # noqa: E402
import blog_library  # noqa: E402
import branding  # noqa: E402
import client_registry  # noqa: E402
import image_generator as ig  # noqa: E402
import runner  # noqa: E402
import wp_publisher as wp  # noqa: E402

STORE = "https://abc.supabase.co/storage/v1/object/public/blog-images/"
BLOG = {"blog_id": "CL-0001-tp_0123456789", "client_id": "CL-0001", "status": "in_review", "title": "GST guide",
        "request_id": "req_abc123def456", "content_html": "<p>x</p>", "featured_image_url": STORE + "req_abc123def456/f.webp",
        "image_base_url": ""}
SETTINGS = {"logo": True, "position": "top-left", "size": "medium", "headline": False}


def _png(w=800, h=450, colour=(128, 128, 128)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, format="PNG")
    return buf.getvalue()


def _logo():
    return Image.new("RGBA", (200, 60), (220, 20, 20, 255))


class Reg:
    def __init__(self, blog=None, files=None):
        self.blog = dict(BLOG, **(blog or {}))
        self.files = dict(files or {})
        self.uploaded: dict[str, tuple[bytes, str]] = {}
        self.finished: list[tuple] = []
        self.queue: list[dict] = []

    def get_blog(self, blog_id, select="*"):
        return dict(self.blog)

    def get_client(self, client_id):
        return SimpleNamespace(client_id=client_id, website_url="https://client.example")

    def blog_image_path(self, url):
        return url[len(STORE):] if (url or "").startswith(STORE) else ""

    def download_blog_image(self, path):
        return self.files[path]

    def upload_blog_image(self, path, data, mime):
        self.uploaded[path] = (data, mime)
        return STORE + path

    def release_blog_actions(self, worker):
        return 0

    def has_queued_blog_action(self):
        return bool(self.queue)

    def claim_blog_action(self, worker=""):
        return self.queue.pop(0) if self.queue else None

    def finish_blog_action(self, action_id, status, message, *, result_url="", site_host="", result=None):
        self.finished.append((action_id, status, message, result_url, result))


def _action(settings=None, upload=""):
    return {"id": 7, "kind": "image_preview", "blog_id": BLOG["blog_id"],
            "payload": {"settings": dict(settings or SETTINGS), "upload": upload}}


def _image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img.convert("RGB")


def _red(img, box) -> int:
    """How many reddish pixels are in box (the logo is red on a grey picture)."""
    crop = img.crop(box)
    return sum(1 for r, g, b in crop.getdata() if r > 150 and g < 90 and b < 90)


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def test_the_logo_goes_in_the_chosen_corner():
    base = _png()
    w, hgt = 800, 450
    left = _image(ig.render_featured(base, _logo(), where="top-left")[0])
    right = _image(ig.render_featured(base, _logo(), where="bottom-right")[0])
    tl, br = (0, 0, w // 2, hgt // 2), (w // 2, hgt // 2, w, hgt)
    assert _red(left, tl) > 500 and _red(left, br) == 0
    assert _red(right, br) > 500 and _red(right, tl) == 0


def test_the_logo_size_changes_how_much_it_covers():
    base = _png()
    sizes = {s: _red(_image(ig.render_featured(base, _logo(), where="top-left", size=s)[0]), (0, 0, 800, 450))
             for s in ("small", "medium", "large")}
    assert sizes["small"] < sizes["medium"] < sizes["large"]


def test_no_logo_leaves_the_picture_clean():
    out = _image(ig.render_featured(_png(), None)[0])
    assert _red(out, (0, 0, 800, 450)) == 0


def test_a_new_image_keeps_a_clean_copy_without_logo_or_headline():
    out, mime, base, base_mime = ig.optimise_with_base(_png(), "image/png", _logo())
    assert base_mime == "image/webp" and mime in ("image/webp", "image/jpeg")
    assert _red(_image(out), (0, 0, 800, 450)) > 500, "the image itself has the logo"
    assert _red(_image(base), (0, 0, 800, 450)) == 0, "the clean copy does not"


# ---------------------------------------------------------------------------
# The preview request
# ---------------------------------------------------------------------------
def test_a_replacement_becomes_the_clean_copy_and_gets_the_logo():
    up = "uploads/0b6f3c1e-4a8d-4c2b-9e7f-1a2b3c4d5e6f.png"
    reg = Reg(files={up: _png(1600, 900)})
    out = blog_actions.make_preview(reg, _action(upload=up), look=(_logo(), None))
    assert out.ok and "Use this image" in out.message
    [clean] = [p for p in reg.uploaded if "/upload-" in p]
    [made] = [p for p in reg.uploaded if "/featured-" in p]
    assert clean.startswith("req_abc123def456/") and made.startswith("req_abc123def456/")
    assert out.url == STORE + made and out.result["base_url"] == STORE + clean
    # The look the image was made with is kept (a blog from before looks: the original one).
    assert out.result["settings"] == {**SETTINGS, "look": {"mode": "brand", "layout": "left", "tone": "dark", "art": ""}}
    assert _red(_image(reg.uploaded[clean][0]), (0, 0, 1600, 900)) == 0
    assert _red(_image(reg.uploaded[made][0]), (0, 0, 800, 450)) > 500, "logo top-left"


def test_with_a_clean_copy_the_logo_moves_without_an_upload():
    reg = Reg({"image_base_url": STORE + "req_abc123def456/base.webp"},
              files={"req_abc123def456/base.webp": _png()})
    out = blog_actions.make_preview(reg, _action({**SETTINGS, "logo": False}), look=(_logo(), None))
    assert out.ok and out.result["base_url"] == STORE + "req_abc123def456/base.webp"
    [made] = list(reg.uploaded)
    assert _red(_image(reg.uploaded[made][0]), (0, 0, 800, 450)) == 0, "logo removed"


def test_an_image_made_before_editing_needs_a_replacement():
    out = blog_actions.make_preview(Reg(), _action(), look=(_logo(), None))
    assert not out.ok and "Upload a replacement" in out.message


def test_a_logo_that_cannot_be_found_is_said():
    reg = Reg({"image_base_url": STORE + "req_abc123def456/base.webp"}, files={"req_abc123def456/base.webp": _png()})
    out = blog_actions.make_preview(reg, _action(), look=(None, None))
    assert out.ok and "none was added" in out.message and out.result["settings"]["logo"] is False


def test_the_headline_is_the_current_title(monkeypatch):
    drawn = []
    monkeypatch.setattr(ig.image_style, "draw_headline", lambda img, text, style: drawn.append(text) or img)
    reg = Reg({"image_base_url": STORE + "req_abc123def456/base.webp", "title": "Edited title"},
              files={"req_abc123def456/base.webp": _png()})
    assert blog_actions.make_preview(reg, _action({**SETTINGS, "headline": True}), look=(None, None)).ok
    assert drawn and "Edited title" in drawn[0]


@pytest.mark.parametrize("bad", [{**SETTINGS, "position": "middle"}, {**SETTINGS, "size": "huge"},
                                 {**SETTINGS, "logo": "yes"}, {}])
def test_settings_that_are_not_valid_are_refused(bad):
    action = _action()
    action["payload"]["settings"] = bad
    out = blog_actions.make_preview(Reg(), action, look=(None, None))
    assert not out.ok and "not valid" in out.message


def test_an_upload_that_is_not_an_image_fails_cleanly():
    up = "uploads/0b6f3c1e-4a8d-4c2b-9e7f-1a2b3c4d5e6f.png"
    out = blog_actions.make_preview(Reg(files={up: b"not an image"}), _action(upload=up), look=(None, None))
    assert not out.ok and "could not be read" in out.message


def test_the_watch_saves_the_preview_result(monkeypatch):
    reg = Reg({"image_base_url": STORE + "req_abc123def456/base.webp"}, files={"req_abc123def456/base.webp": _png()})
    reg.queue = [_action()]
    monkeypatch.setattr("client_look.logo_and_style", lambda r, c: (_logo(), None))
    watch = blog_actions.BlogActionWatch(registry_factory=lambda: reg, worker="vps-1")
    assert watch.poll() == 1
    [(aid, status, _msg, url, result)] = reg.finished
    assert aid == 7 and status == "done" and url.startswith(STORE) and result["settings"]["position"] == "top-left"


# ---------------------------------------------------------------------------
# Storage paths
# ---------------------------------------------------------------------------
def test_only_our_own_bucket_addresses_are_read(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://abc.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    reg = client_registry.ClientRegistry()
    assert reg.blog_image_path(STORE + "req_abc123def456/base-1.webp") == "req_abc123def456/base-1.webp"
    assert reg.blog_image_path(STORE + "uploads/0b6f3c1e-4a8d-4c2b-9e7f-1a2b3c4d5e6f.jpg").startswith("uploads/")
    for url in ("https://evil.example/storage/v1/object/public/blog-images/req_abc123def456/a.webp",
                STORE + "../client-logos/CL-0001/logo.png", STORE + "req_abc123def456/a.svg", ""):
        assert reg.blog_image_path(url) == ""
    with pytest.raises(client_registry.RegistryError):
        reg.download_blog_image("CL-0001/logo.png")


# ---------------------------------------------------------------------------
# The pipeline and re-runs
# ---------------------------------------------------------------------------
def test_a_new_blog_stores_its_clean_copy(tmp_path):
    env = h.Env(tmp_path, [h.make_row()])
    stored: list[str] = []

    def store(path, data, mime):
        stored.append(path)
        return f"https://store.example/blog-images/{path}"

    base = env.services

    def generate(title, summary="", *, scene="", keyword=""):
        return ig.GeneratedImage(data=h.FakeImageGen.PNG, mime="image/png", alt_text="alt", prompt="p", model="m",
                                 base_data=b"RIFF....WEBP", base_mime="image/webp", settings=dict(SETTINGS))

    env.services = lambda: dataclasses.replace(base(), auto_draft=lambda: False, store_image=store, generate_image=generate)
    [r] = env.run()
    assert r.status == "COMPLETED"
    assert any("-clean-" in p and p.endswith(".webp") for p in stored), stored
    state = env.store.load(r.request_id)
    assert state["image"]["base_url"].startswith("https://store.example/") and state["image"]["settings"] == SETTINGS
    assert state["image"]["generated_at"]


def test_the_library_record_carries_the_clean_copy():
    state = {"request_id": "req_abc123def456", "media": {"source_url": "https://s.example/f.webp"},
             "image": {"alt_text": "a", "base_url": "https://s.example/base.webp", "settings": SETTINGS},
             "content": {"package": {"blog_title": "T", "blog_html": "<p>x</p>"}}}
    rec = blog_library.blog_record(state, client_id="CL-0001", plan_id="", request_id="req_abc123def456",
                                   status="draft")
    assert rec["image_base_url"] == "https://s.example/base.webp" and rec["image_settings"] == SETTINGS
    del state["image"]["base_url"]
    rec = blog_library.blog_record(state, client_id="CL-0001", plan_id="", request_id="req_abc123def456",
                                   status="draft")
    assert "image_base_url" not in rec, "an image without a clean copy leaves the column alone"


def test_a_rerun_keeps_the_image_changed_in_the_panel():
    class R:
        def __init__(self, when):
            self.when = when

        def get_blog(self, blog_id, select="*"):
            return {"edited_at": None, "image_edited_at": self.when}

    def record():
        return {"content_html": "<p>x</p>", "featured_image_url": "https://run/f.webp", "featured_image_alt": "a",
                "image_base_url": "https://run/b.webp", "image_settings": {}}

    state = {"image": {"generated_at": "2026-12-16T10:00:00+00:00"}}
    blog = record()
    runner._keep_panel_edits(R("2026-12-16T11:00:00+00:00"), "B", blog, state)
    assert "featured_image_url" not in blog and "image_base_url" not in blog and "featured_image_alt" not in blog
    blog = record()
    runner._keep_panel_edits(R("2026-12-16T09:00:00+00:00"), "B", blog, state)
    assert blog["featured_image_url"] == "https://run/f.webp", "a newer image replaces the edit"


# ---------------------------------------------------------------------------
# Removed image and the WordPress draft
# ---------------------------------------------------------------------------
def test_a_removed_image_is_taken_off_the_draft_too(monkeypatch):
    import client_wordpress

    cleared = []
    import contextlib

    monkeypatch.setattr(client_wordpress, "draft_site",
                        lambda reg, client: SimpleNamespace(host="client.example", site_url="https://client.example"))
    monkeypatch.setattr(wp, "using_site", lambda s: contextlib.nullcontext())
    monkeypatch.setattr(wp, "find_post_by_request_id",
                        lambda rid, statuses=("draft",): {"post_id": 301, "status": "draft", "featured_media": 88})
    monkeypatch.setattr(client_wordpress, "prepare", lambda blog, host, fetch=None: (blog["content_html"], None))
    monkeypatch.setattr(wp, "send_post", lambda title, html, **kw: {"post_id": 301, "link": "https://client.example/?p=301"})
    monkeypatch.setattr(wp, "set_post_featured_media", lambda pid, mid: cleared.append((pid, mid)))
    monkeypatch.setattr(blog_actions, "_record_in_sheets", lambda *a: None)

    class R(Reg):
        def get_client(self, client_id):
            return SimpleNamespace(client_id=client_id, platform="wordpress", show_toc=True)

        def wordpress_login(self, client_id):
            return None

        def wordpress_deliveries(self, states, blog_id=""):
            return []

        def update_blog(self, blog_id, fields):
            pass

    assert blog_actions.send_draft(R({"featured_image_url": ""}), BLOG["blog_id"]).ok
    assert cleared == [(301, 0)]
    cleared.clear()
    assert blog_actions.send_draft(R(), BLOG["blog_id"]).ok
    assert cleared == [], "an image that is still there is left alone"


def test_logo_sizes_are_known_to_branding():
    assert set(branding.SIZES) == {"small", "medium", "large"}


def test_an_edit_keeps_the_look_the_image_was_made_with():
    import image_style

    look = {"mode": "fresh", "layout": "right", "tone": "light", "art": "blueprint"}
    reg = Reg({"image_base_url": STORE + "req_abc123def456/clean.webp", "image_settings": {**SETTINGS, "look": look}},
              files={"req_abc123def456/clean.webp": _png(1600, 900)})
    drawn = []
    real = image_style.draw_headline
    image_style.draw_headline = lambda img, headline, style: drawn.append(style.look) or real(img, headline, style)
    try:
        action = _action()
        action["payload"]["settings"] = {**SETTINGS, "headline": True}
        out = blog_actions.make_preview(reg, action, look=(_logo(), image_style.ClientStyle(text_on_image=True)))
    finally:
        image_style.draw_headline = real
    assert out.ok, out.message
    assert drawn == [image_style.Look(**look)] and out.result["settings"]["look"] == look
