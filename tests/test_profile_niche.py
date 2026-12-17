import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import topic_planner as tp  # noqa: E402

PROFILE = {"site_name": "Synapse", "business_purpose": "Builds websites, mobile apps and AI products for businesses.",
           "offerings": ["Web development", "Mobile apps", "AI engineering"], "target_audience": "Founders and CTOs",
           "brand_tone": "plain, pragmatic"}


def _snap():
    return tp.SiteSnapshot(url="https://example.com", host="example.com", site_name="Synapse", pages=[], posts=[])


def test_niche_is_asked_for_as_required():
    seen = {}

    def ask(system, user, schema, opts):
        seen["schema"] = schema
        return json.dumps({**PROFILE, "niche": "Digital product agency"})

    p = tp.build_profile(_snap(), ask)
    assert "niche" in seen["schema"]["required"] and p.niche == "Digital product agency"


def test_missing_niche_is_named_by_a_follow_up_call():
    calls = []

    def ask(system, user, schema, opts):
        calls.append(system)
        return json.dumps(PROFILE) if len(calls) == 1 else json.dumps({"niche": "Digital product engineering agency"})

    p = tp.build_profile(_snap(), ask)
    assert len(calls) == 2 and calls[1] == tp.NICHE_SYSTEM
    assert p.niche == "Digital product engineering agency"


def test_missing_niche_falls_back_to_the_offerings():
    calls = []

    def ask(system, user, schema, opts):
        calls.append(system)
        if len(calls) == 1:
            return json.dumps(PROFILE)
        raise RuntimeError("model down")

    p = tp.build_profile(_snap(), ask)
    assert p.niche == "Web development, Mobile apps, AI engineering"
