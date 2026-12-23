"""Art direction: one new visual idea for every featured image.

Without this step every image of a client came out alike: the article writer's scene was
nearly always "papers on a desk", and the client's learned style named its recurring props
(Bakshi: "gavels and scales of justice"), so the image model put them in every picture.

Before each image a text model acts as the art director. It gets the title, the focus
keyword, the article's main point, the writer's scene, this image's medium and the client's
vibe, the client's storytelling recipe (how its own images explain a title, learned by
image_style research), and the scenes of the client's recent images. It picks a format by
what the title is (a comparison, the product in its world, a cost, a process, people and
stakes, an outcome) so every key word of the title is visible, avoids generic stock scenes,
and differs from the recent images. A camera view is suggested at random in code, so two
images of the same topic still differ.

The idea becomes the scene the image model draws and the image's alt text, so the two match.
When the call fails, the writer's scene is used as before: the image is never held back.

Settings (.env):
  IMAGE_ART_DIRECTION   true | false (default true)
  IMAGE_CONCEPT_MODEL   OpenRouter text model (default google/gemini-3.5-flash-lite)
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
from dataclasses import dataclass

import requests

import llm_spend
from reliability import env_flag

logger = logging.getLogger("image-concept")

DEFAULT_MODEL = "google/gemini-3.5-flash-lite"
RECENT_MAX = 12          # recent scenes of the client the new idea must differ from
SCENE_MAX = 700
ALT_MAX = 125

# Drawn in code, so the model cannot settle on its favourite framing. A suggestion only: the
# model keeps it unless it would make the idea harder to read.
SHOTS = (
    "a wide shot that shows the whole setting",
    "a three-quarter view at eye level",
    "a slightly elevated view, looking down at a gentle angle",
    "a close view on the hero with the setting softly behind",
    "a low angle, giving the hero weight",
    "a straight-on, symmetrical front view",
    "a side-on view with clear foreground and background layers",
)

# Ways a picture can carry a title's meaning, chosen by what the title is.
FORMATS = (
    "COMPARISON ('X vs Y', 'best', 'which to choose'): the options as distinct objects or cards side by "
    "side, each instantly recognisable by its shape, colour or use, with the reader's goal in the scene.",
    "PRODUCT IN ITS WORLD (software, apps, platforms, tools, 'development', 'build'): the thing being built "
    "shown working, a clean dashboard or app screen on a laptop or phone (charts, icons, map pins, cards, "
    "no readable words), placed in the real-world setting it serves with its domain objects (an EV "
    "charger, a school campus, a streaming TV wall, a clinic, a warehouse).",
    "COST OR BUDGET ('cost', 'price', 'budget', 'how much'): the thing being paid for, plus clear money "
    "props (a calculator, stacked coins, rupee notes, a rising bar chart).",
    "HOW-TO OR PROCESS ('how to', 'steps', 'guide to set up', 'pipeline'): a clear left-to-right flow of "
    "3-4 stages as icons or objects joined by arrows, ending in the result.",
    "PEOPLE AND STAKES (services for people: legal, health, HR, family, money troubles): a person in a "
    "moment whose face, posture and action tell the story, in a setting that names the situation.",
    "OUTCOME OR METAPHOR (anything else): the result the reader wants, or one simple visual metaphor "
    "built from real objects of the field.",
)

SYSTEM = (
    "You are a world-class art director for a premium blog. For each article you invent ONE featured "
    "header image that makes a reader understand the title at a glance, without reading the article, "
    "and that looks like it belongs on the client's website.\n"
    "Pick the format that fits the title (several can combine, e.g. cost + product in its world):\n"
    + "\n".join(f"- {f}" for f in FORMATS) + "\n"
    "When the client's own images follow a storytelling recipe (given below), use that recipe: it is "
    "how their readers already recognise a topic. Follow the KIND of hero it names, but never its exact "
    "staging: change the device (a big TV wall, a phone in a hand, a tablet on a stand, a wide monitor, "
    "a kiosk, a laptop) and the place every time, and put it in the topic's own world (a living room "
    "with a streaming wall for OTT, a clinic for healthcare, a factory floor for manufacturing, a "
    "startup team room for an MVP), not on an office desk unless the topic is about offices.\n"
    "Rules:\n"
    "- Every key word of the title must be visible in the picture: its subject (EV charging, OTT "
    "streaming, school ERP), its angle (cost, comparison, steps, risks) and its place or reader when it "
    "names one. A viewer should be able to guess the title from the picture.\n"
    "- Never generic: a person typing on a keyboard, a person looking at a tablet or laptop, a "
    "handshake, a lightbulb, puzzle pieces, a rocket, an upward arrow, glowing code, a padlock on a "
    "circuit board, gavels or scales. A laptop or phone may appear only when its screen shows the "
    "topic's own product (a dashboard, an app, a streaming catalogue), never as a lone prop.\n"
    "- Paperwork (papers, folders, pens, envelopes) only as a small background detail.\n"
    "- Clearly different from every recent image listed: a different hero, setting and view.\n"
    "- Set it where the reader lives when the title names a place (India: Indian people, streets, "
    "homes, offices, campuses).\n"
    "- Follow the given medium and vibe (colours, light, mood).\n"
    "- No readable words, numbers or logos anywhere: screens show charts, icons, cards and map pins; "
    "papers and signs are blank or out of focus.\n"
    "- Respect the given composition: where the hero goes and which area stays calm.\n"
    "First write three very different ideas, then keep the one a stranger would understand fastest "
    "from the picture alone and that is least like the recent images.\n"
    'Return only JSON: {"candidates": ["idea 1", "idea 2", "idea 3"], "format": "the format(s) used", '
    '"idea": "the chosen idea in one short line", "scene": "70-120 words: the hero, what it shows or '
    'what is happening, the setting, 2-5 key objects, the camera view, the light and the colours", '
    '"alt": "plain alt text under 125 characters describing what the picture shows"}'
)


@dataclass(frozen=True)
class Concept:
    idea: str
    scene: str     # what the image model draws
    alt: str       # the image's alt text (describes the same picture)
    shot: str
    model: str = ""
    format: str = ""   # which FORMATS the idea uses (logged)


def enabled() -> bool:
    return env_flag("IMAGE_ART_DIRECTION", True) and bool(os.environ.get("OPENROUTER_API_KEY", "").strip())


def concept_model() -> str:
    return os.environ.get("IMAGE_CONCEPT_MODEL", "").strip() or DEFAULT_MODEL


def _clean(text: object, limit: int) -> str:
    text = " ".join(re.sub(r"<[^>]*>", " ", str(text or "")).split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(",;:-")


def _brief(title: str, keyword: str, summary: str, scene: str, medium: str, vibe: str,
           composition: str, recent: list[str], shot: str, story: str = "") -> str:
    lines = [f'Article title: "{title}"']
    if keyword:
        lines.append(f'Focus keyword: "{keyword}"')
    if summary:
        lines.append(f"Main point: {summary}")
    if scene:
        lines.append(f"The writer's first thought for the scene (improve on it or replace it): {scene}")
    lines.append(f"Medium: {medium}")
    if vibe:
        lines.append(f"Client's vibe to match (look only, not its objects): {vibe}")
    if composition:
        lines.append(f"Composition: {composition}")
    if story:
        lines.append(f"Client's storytelling recipe (how its own images explain a title): {story}")
    lines.append(f"Suggested camera view (keep it unless it makes the idea harder to read): {shot}.")
    if recent:
        lines.append("Recent images of this client (do not repeat their subject, setting or view):")
        lines += [f"- {r}" for r in recent]
    return "\n".join(lines)


def direct(title: str, *, keyword: str = "", summary: str = "", scene: str = "", medium: str = "",
           vibe: str = "", composition: str = "", recent: list[str] | tuple[str, ...] = (),
           story: str = "", timeout: float = 45, rng: random.Random | None = None, post=None) -> Concept | None:
    """A new image idea for this article, or None (the caller keeps the writer's scene).

    Never raises: art direction makes images better but must not stop one being made."""
    if not enabled():
        return None
    from llm_client import OPENROUTER_URL, _headers, record_usage

    rng = rng or random.Random()
    shot = rng.choice(SHOTS)
    recent = [r for r in (_clean(x, 200) for x in list(recent)[-RECENT_MAX:]) if r]
    brief = _brief(_clean(title, 200), _clean(keyword, 80), _clean(summary, 300), _clean(scene, 300),
                   medium, _clean(vibe, 500), composition, recent, shot,
                   _clean(story, 500))
    model = concept_model()
    try:
        llm_spend.check()
        resp = (post or requests.post)(OPENROUTER_URL, headers=_headers(), timeout=timeout, json={
            "model": model, "temperature": 0.95, "max_tokens": 1200, "usage": {"include": True},
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": brief}]})
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        usage = data.get("usage") or {}
        served = str(data.get("model") or model)
        record_usage("openrouter", served, int(usage.get("prompt_tokens") or 0),
                     int(usage.get("completion_tokens") or 0), float(usage.get("cost") or 0.0), schema="ImageConcept")
        raw = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        start, end = raw.find("{"), raw.rfind("}")
        found = json.loads(raw[start:end + 1]) if 0 <= start < end else {}
        if not isinstance(found, dict):
            raise ValueError("reply is not a JSON object")
        new_scene = _clean(found.get("scene"), SCENE_MAX)
        if len(new_scene) < 40:
            raise ValueError("reply has no usable scene")
        alt = _clean(found.get("alt"), ALT_MAX) or _clean(new_scene, ALT_MAX)
        concept = Concept(_clean(found.get("idea"), 200), new_scene, alt, shot, served,
                          _clean(found.get("format"), 120))
    except Exception as exc:  # noqa: BLE001 - best effort: the writer's scene is used
        logger.warning("Image art direction by %s failed (%s); drawing the article's own scene", model, str(exc)[:200])
        return None
    logger.info("Image idea (%s; %s): %s", concept.format or "format not named", served, concept.idea or concept.alt)
    return concept


# Sentences of a learned style that name its recurring subjects or props, not its look.
_PROP_SENTENCE = re.compile(
    r"\b(?:scenes?|subjects?|imagery|motifs?|elements?)\s+(?:include|includes|show|shows|feature|features|"
    r"depict|depicts|often|typically|commonly)\b|\b(?:recurring|symbols?\s+(?:like|such as))\b", re.I)


def vibe_only(style: str) -> str:
    """The client's learned style without the sentences that list its recurring scenes and props:
    the new image takes the look (colours, light, mood, finish), never the same objects."""
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(str(style or "").split()))
    return " ".join(s for s in sentences if s and not _PROP_SENTENCE.search(s))
