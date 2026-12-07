"""Automated revision workflow: evaluate -> revise -> re-evaluate, with a hard limit.

The loop is bounded by QualitySettings.max_revisions, which load_settings()
clamps to MAX_REVISIONS_HARD_CAP, so no configuration can start an endless AI
loop. Each revision rewrites only the part that failed (blog, social, or
both) using the evaluator's issues as instructions. The best-scoring version
is kept: a revision that makes things worse is discarded. Content that still
fails is returned with status NEEDS_REVIEW so it is flagged, never silently
treated as complete; it still goes to a human, who makes the final call.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from pydantic import ValidationError

from content_evaluator import (
    MAX_REVISIONS_HARD_CAP,
    AttemptSummary,
    ContentRequest,
    QualityReport,
    QualitySettings,
    evaluate_content,
    load_settings,
)
from content_generator import (
    SOCIAL_SYSTEM_PROMPT,
    NO_EM_DASH_RULE,
    BlogDraft,
    ContentPackage,
    SocialPosts,
    _ask_ollama,
    count_words,
    finalize_seo_fields,
    ollama_settings,
    plain_text,
    trim_x_post,
)

logger = logging.getLogger("content-reviser")

EvaluateFn = Callable[[ContentPackage, ContentRequest, QualitySettings], QualityReport]
ReviseFn = Callable[[ContentPackage, QualityReport, ContentRequest], ContentPackage]


@dataclass
class QualityOutcome:
    package: ContentPackage
    report: QualityReport


def _feedback_block(lines: list[str]) -> str:
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1)) or "1. Improve overall quality."


def revise_blog(pkg: ContentPackage, report: QualityReport, request: ContentRequest) -> ContentPackage:
    cfg = ollama_settings()
    feedback = report.feedback_for("blog")
    system = (
        "You are a senior editor revising a blog article that failed quality review.\n"
        "Fix every listed problem while keeping what already works. Rules:\n"
        "- Stay strictly on the brief's topic, audience and tone.\n"
        "- 800-1,200 words; clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>), no <h1> or ```.\n"
        "- Open with a hook paragraph before the first <h2>; end with a conclusion section that gives a clear takeaway.\n"
        "- Use the primary keyword in the title, the first paragraph and at least one <h2>, without stuffing.\n"
        "- Do NOT invent statistics, studies or quotes. Remove or soften any claim you cannot attribute.\n"
        "- Replace generic filler with specific examples and concrete steps.\n"
        f"- {NO_EM_DASH_RULE}\n"
        "Return the complete revised article as JSON with blog_title, seo_title (<=60 chars), "
        "meta_description (<=155 chars) and blog_html."
    )
    user = (
        f"Topic: {request.topic}\nAudience: {request.audience}\nTone: {request.tone}\n"
        f"Keywords: {request.keywords or request.topic}\n\n"
        f"QUALITY REVIEW PROBLEMS TO FIX (blog score {report.blog.score}/100, needs {report.threshold}+):\n"
        f"{_feedback_block(feedback)}\n\n"
        f"CURRENT TITLE: {pkg.blog_title}\n\nCURRENT ARTICLE HTML:\n{pkg.blog_html}"
    )
    raw = _ask_ollama(
        model=cfg["model"],
        system=system,
        user=user,
        schema=BlogDraft.model_json_schema(),
        opts={
            "num_ctx": max(cfg["num_ctx"], 8192),
            "num_predict": max(cfg["blog_predict"], 8192),
            "temperature": max(cfg["temperature"] - 0.1, 0.2),
        },
    )
    if not raw:
        raise RuntimeError("Blog revision returned empty output")
    try:
        blog = BlogDraft.model_validate_json(raw)
    except ValidationError as exc:
        raise RuntimeError(f"Blog revision returned invalid JSON: {str(exc)[:200]}") from exc
    words = count_words(blog.blog_html)
    if words < cfg["min_words"]:
        raise RuntimeError(f"Blog revision too short ({words} words)")
    seo_title, meta = finalize_seo_fields(blog, request.audience)
    return pkg.model_copy(
        update={
            "blog_title": blog.blog_title,
            "seo_title": seo_title,
            "meta_description": meta,
            "blog_html": blog.blog_html,
        }
    )


def revise_social(pkg: ContentPackage, report: QualityReport, request: ContentRequest) -> ContentPackage:
    cfg = ollama_settings()
    feedback = report.feedback_for("social")
    user = (
        f"Title: {pkg.blog_title}\nAudience: {request.audience}\nTone: {request.tone}\n"
        f"Summary: {plain_text(pkg.blog_html)[:1500]}\n\n"
        f"The previous posts failed quality review. Problems to fix:\n{_feedback_block(feedback)}\n\n"
        f"PREVIOUS LINKEDIN POST:\n{pkg.linkedin_post}\n\nPREVIOUS X POST:\n{pkg.x_post}\n\n"
        f"PREVIOUS INSTAGRAM CAPTION:\n{pkg.instagram_caption}\n\n"
        "Write improved linkedin_post, x_post and instagram_caption that are specific to this article."
    )
    raw = _ask_ollama(
        model=cfg["model"],
        system=SOCIAL_SYSTEM_PROMPT,
        user=user,
        schema=SocialPosts.model_json_schema(),
        opts={"num_ctx": cfg["num_ctx"], "num_predict": cfg["social_predict"], "temperature": cfg["temperature"]},
    )
    if not raw:
        raise RuntimeError("Social revision returned empty output")
    try:
        social = SocialPosts.model_validate_json(raw)
    except ValidationError as exc:
        raise RuntimeError(f"Social revision returned invalid JSON: {str(exc)[:200]}") from exc
    return pkg.model_copy(
        update={
            "linkedin_post": social.linkedin_post,
            "x_post": trim_x_post(social.x_post),
            "instagram_caption": social.instagram_caption,
            "social_is_fallback": False,
        }
    )


def _is_better(a: QualityReport, b: QualityReport) -> bool:
    return (a.passed, a.overall_score) > (b.passed, b.overall_score)


def _summary(attempt: int, revised: list[str], report: QualityReport | None, error: str = "") -> AttemptSummary:
    if report is None:
        return AttemptSummary(attempt=attempt, revised=revised, error=error[:200])
    return AttemptSummary(
        attempt=attempt,
        revised=revised,
        overall_score=report.overall_score,
        blog_score=report.blog.score,
        social_score=report.social.score,
        passed=report.passed,
        error=error[:200],
    )


def run_quality_gate(
    pkg: ContentPackage,
    request: ContentRequest,
    settings: QualitySettings | None = None,
    evaluate: EvaluateFn = evaluate_content,
    blog_reviser: ReviseFn = revise_blog,
    social_reviser: ReviseFn = revise_social,
) -> QualityOutcome:
    """Evaluate a package and run the bounded revision cycle if it fails."""
    settings = settings or load_settings()
    max_revisions = max(0, min(settings.max_revisions, MAX_REVISIONS_HARD_CAP))

    report = evaluate(pkg, request, settings)
    history = [_summary(0, [], report)]
    best_pkg, best_report, best_attempt = pkg, report, 0
    logger.info("Quality attempt 0: %s", report.summary_line())

    revisions = 0
    while not best_report.passed and revisions < max_revisions:
        targets = best_report.revision_targets()
        if not targets:
            logger.info("Quality gate failed for reasons a rewrite cannot fix; skipping revisions.")
            break
        revisions += 1
        candidate = best_pkg
        try:
            if "blog" in targets:
                candidate = blog_reviser(candidate, best_report, request)
            if "social" in targets:
                candidate = social_reviser(candidate, best_report, request)
        except Exception as exc:
            logger.warning("Revision %d (%s) failed: %s", revisions, "+".join(targets), exc)
            history.append(_summary(revisions, targets, None, f"revision failed: {exc}"))
            continue

        new_report = evaluate(candidate, request, settings)
        note = ""
        if _is_better(new_report, best_report):
            best_pkg, best_report, best_attempt = candidate, new_report, revisions
        else:
            note = "scored lower; discarded"
        history.append(_summary(revisions, targets, new_report, note))
        logger.info("Quality attempt %d (%s): %s %s", revisions, "+".join(targets), new_report.summary_line(), note)

    reasons = list(best_report.failure_reasons)
    if not best_report.passed and revisions:
        reasons.append(f"Still failing after {revisions} automatic revision(s); flagged for manual review.")
    final = best_report.model_copy(
        update={
            "revision_count": revisions,
            "selected_attempt": best_attempt,
            "attempts": history,
            "failure_reasons": reasons,
        }
    )
    return QualityOutcome(package=best_pkg, report=final)
