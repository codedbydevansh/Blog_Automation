"""Settings of the SEO features: config/seo.json, with each on/off switch overridable in .env.

A missing key uses the default below, and so does a value of the wrong type (logged), so a typo
in the file can never switch a check off without a trace.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from reliability import env_flag

logger = logging.getLogger("seo-config")

_ROOT = Path(__file__).resolve().parents[1]

DEFAULTS: dict[str, dict[str, Any]] = {
    "content_index": {"enabled": True, "max_age_hours": 6, "max_posts": 2000, "read_focus_keywords": True},
    "embeddings": {"provider": "openrouter", "model": "openai/text-embedding-3-small", "batch_size": 64,
                   "timeout_seconds": 30},
    "cannibalization": {"enabled": True, "keyword_overlap_review": 0.6, "similarity_review": 0.75,
                        "similarity_block": 0.86, "calibrated_for": "openrouter:openai/text-embedding-3-small",
                        "ranking_min_impressions": 20, "max_conflicts_shown": 5},
    "search_console": {"enabled": False, "properties": {}, "backfill_days": 60, "final_after_days": 3,
                       "refetch_days": 5, "row_limit": 25000, "timeout_seconds": 60},
    "search_signals": {"window_days": 28, "low_hanging_min_position": 8, "low_hanging_max_position": 20,
                       "low_hanging_min_impressions": 50, "low_ctr_min_impressions": 200, "low_ctr_ratio": 0.5,
                       "low_ctr_min_pages": 3, "decay_min_impressions": 200, "decay_drop": 0.3,
                       "shared_query_min_impressions": 50, "shared_query_min_share": 0.2, "max_in_prompt": 12},
    "rewrites": {"enabled": False, "min_age_days": 28, "cooldown_days": 60, "max_per_run": 1,
                 "queries_per_page": 8, "measure_after_days": 28},
    # The featured image when Seedream fails: a second OpenRouter image model ('' = none), then a drawn one.
    "image_fallback": {"enabled": True, "attempts": 3, "second_model": ""},
    # In-article graphics are WebP. upload_svg sends SVG instead, only to a site running the Safe SVG plugin.
    "graphics": {"upload_svg": False},
    # Human-written posts that should link to a new post. 0.50 was "clearly related" in the calibration data.
    "link_suggestions": {"enabled": True, "max_suggestions": 3, "min_similarity": 0.50, "max_posts_read": 10},
    "structured_data": {"enabled": True, "max_tries": 12},
}


def config_path() -> Path:
    raw = os.environ.get("SEO_CONFIG_PATH", "").strip()
    return Path(raw) if raw else _ROOT / "config" / "seo.json"


def _same_type(value: Any, default: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, type(default))


def section(name: str) -> dict[str, Any]:
    """One section's settings: defaults, then the file, then SEO_<SECTION>_ENABLED."""
    out = dict(DEFAULTS[name])
    path = config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8")).get(name) or {}
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError, AttributeError) as exc:
        logger.error("%s cannot be read (%s); using the built-in SEO settings", path, exc)
        raw = {}
    for key, default in DEFAULTS[name].items():
        if key not in raw:
            continue
        if _same_type(raw[key], default):
            out[key] = raw[key]
        else:
            logger.error("config/seo.json: %s.%s has the wrong type; using %r", name, key, default)
    if "enabled" in out:
        out["enabled"] = env_flag(f"SEO_{name.upper()}_ENABLED", out["enabled"])
    return out


def enabled(name: str) -> bool:
    return bool(section(name).get("enabled"))
