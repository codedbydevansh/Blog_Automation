import base64
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import image_concept  # noqa: E402
import image_generator as ig  # noqa: E402
import image_style  # noqa: E402

BAKSHI = ("Professional editorial photography and clean graphic design overlay, featuring a corporate navy blue "
          "and warm gold color palette. The lighting is bright and evenly diffused, creating a trustworthy mood. "
          "Scenes include office interiors, legal symbols like gavels and scales of justice, and professional "
          "consultations. Composition utilizes a split layout with dark panels on the left for text.")

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63e0aa38010001da014b10fbf1000000000049454e44ae426082"
)


class _Resp:
    def __init__(self, data, status=200):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


def _reply(obj) -> _Resp:
    return _Resp({"model": "google/gemini-3.5-flash-lite", "usage": {"prompt_tokens": 300, "completion_tokens": 120},
                  "choices": [{"message": {"content": json.dumps(obj)}}]})


IDEA = {"idea": "A tenant handed back keys and a full deposit",
        "scene": "A young couple on the doorstep of a Faridabad flat, the landlord handing back a thick envelope "
                 "of their deposit while the wife holds the house keys, evening light on the stairwell, navy and "
                 "warm gold tones, shot from the side with the open door framing them.",
        "alt": "Landlord returning a security deposit to a young couple at their Faridabad flat door"}


def test_vibe_only_drops_recurring_props_but_keeps_the_look():
    vibe = image_concept.vibe_only(BAKSHI)
    assert "gavel" not in vibe and "scales" not in vibe
    assert "navy blue" in vibe and "diffused" in vibe


def test_direct_sends_recent_scenes_and_returns_the_new_idea(monkeypatch):
    monkeypatch.setenv("IMAGE_ART_DIRECTION", "true")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    sent = {}

    def post(url, headers=None, json=None, timeout=None):  # noqa: A002
        sent.update(json)
        return _reply(IDEA)

    c = image_concept.direct("Tenant Rights in Faridabad", keyword="tenant rights", recent=["Papers on a desk"],
                             vibe="navy and gold", rng=random.Random(1), post=post)
    brief = sent["messages"][1]["content"]
    assert "Papers on a desk" in brief and "Suggested camera view" in brief and "Tenant Rights" in brief
    assert c is not None and c.scene.startswith("A young couple") and c.alt.startswith("Landlord")
    assert len(c.alt) <= 125


def test_direct_gives_none_when_it_fails_or_is_off(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("IMAGE_ART_DIRECTION", "true")
    assert image_concept.direct("T", post=lambda *a, **k: _Resp({"error": "x"}, 500)) is None
    assert image_concept.direct("T", post=lambda *a, **k: _reply({"scene": "too short"})) is None
    monkeypatch.setenv("IMAGE_ART_DIRECTION", "false")
    assert image_concept.direct("T", post=lambda *a, **k: _reply(IDEA)) is None


def test_shots_vary():
    rng = random.Random(7)
    picks = {rng.choice(image_concept.SHOTS) for _ in range(30)}
    assert len(picks) >= 5


def test_brand_prompt_keeps_look_without_props():
    style = image_style.ClientStyle(style=BAKSHI, text_on_image=True, source="research")
    with image_style.for_client(style):
        prompt = ig.build_prompt("Tenant Rights", scene="A couple at a flat door")
    assert "gavel" not in prompt and "navy blue" in prompt and "A couple at a flat door" in prompt


def test_generated_image_uses_the_art_directed_scene_and_alt(monkeypatch):
    monkeypatch.setenv("IMAGE_ART_DIRECTION", "true")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("LOGO_WATERMARK", "false")
    calls = []
    image_body = {"model": "bytedance-seed/seedream-5-0-flash", "usage": {"cost": 0.02},
                  "choices": [{"message": {"images": [{"image_url": {
                      "url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}]}}]}

    def post(url, headers=None, json=None, timeout=None):  # noqa: A002
        calls.append(json)
        return _reply(IDEA) if len(calls) == 1 else _Resp(image_body)

    monkeypatch.setattr(ig.requests, "post", post)
    style = image_style.ClientStyle(style=BAKSHI, recent_scenes=("Papers on a desk",))
    with image_style.for_client(style):
        img = ig.generate_featured_image("Tenant Rights in Faridabad", scene="Keys and papers on a table")
    assert len(calls) == 2
    assert "Papers on a desk" in calls[0]["messages"][1]["content"]
    assert "young couple on the doorstep" in calls[1]["messages"][0]["content"]
    assert img.art_directed and img.alt_text == IDEA["alt"]


SYNAPSE = ("Bright mixed media blog graphic featuring a clean, modern desk setup with a laptop displaying a software "
           "dashboard. The composition places large dark sans-serif headlines with yellow marker highlights on the "
           "left third.")


def test_marker_highlight_style_reads_as_the_highlight_look():
    look = image_style.brand_look(image_style.ClientStyle(style=SYNAPSE))
    assert look.tone == "highlight"
    assert image_style.brand_look(image_style.ClientStyle(style=BAKSHI)).tone == "dark"


def test_storytelling_is_kept_and_sent_to_the_art_director(monkeypatch):
    monkeypatch.setenv("IMAGE_ART_DIRECTION", "true")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    style = image_style.resolve("", "auto", {"style": SYNAPSE, "storytelling": "Software shown as a dashboard in its setting."})
    assert style.storytelling == "Software shown as a dashboard in its setting."
    sent = {}

    def post(url, headers=None, json=None, timeout=None):  # noqa: A002
        sent.update(json)
        return _reply(IDEA)

    image_concept.direct("OTT Platform Development", story=style.storytelling, post=post)
    assert "storytelling recipe" in sent["messages"][1]["content"]
