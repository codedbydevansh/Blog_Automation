"""Automated revision workflow: evaluate -> revise -> re-evaluate, with a hard limit.

The loop is bounded by QualitySettings.max_revisions, which load_settings()
clamps to MAX_REVISIONS_HARD_CAP, so no configuration can start an endless AI
loop. Each revision rewrites only the part that failed (blog, social, or
both) using the evaluator's issues as instructions. The best-scoring version
is kept: a revision that makes things worse is discarded, and ends the loop,
since another try from the same version rarely does better. Content that still
fails is returned with status NEEDS_REVIEW so it is flagged, never silently
treated as complete; it still goes to a human, who makes the final call.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from collections.abc import Callable

from pydantic import ValidationError

import humanizer
import seo_autofix
import style

from content_evaluator import (
    MAX_REVISIONS_HARD_CAP,
    AttemptSummary,
    ContentRequest,
    QualityReport,
    QualitySettings,
    _split_keywords,
    evaluate_content,
    load_settings,
)
from content_generator import (
    SOCIAL_FIELDS,
    SOCIAL_SYSTEM_PROMPT,
    NO_EM_DASH_RULE,
    BlogDraft,
    ContentPackage,
    SocialPosts,
    _ask_ollama,
    ask_social_fields,
    blog_seo_rules,
    clean_lsi,
    count_words,
    finalize_links,
    image_and_keyword_fields,
    post_slug,
    settle_visuals,
    visual_rules,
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
        f"- Length: {style.length_rule()}; clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>, <a href>, <table>, "
        "<code>), no <h1> or ```.\n"
        "- Keep the blog structure below: short direct intro, Key takeaways list, answer-first sections with lists, "
        "and a closing next-steps section.\n"
        "- Do NOT invent statistics, studies or quotes. Remove or soften any claim you cannot attribute.\n"
        "- Replace generic filler with specific examples and concrete steps.\n"
        "- Keep the existing working links, tables and [[visual:id]] placeholders unless a problem names them; "
        "return the graphic specs in visuals.\n"
        f"- {NO_EM_DASH_RULE}\n"
        f"{style.voice_rules()}\n"
        f"{style.structure_rules()}\n"
        # Keep the focus keyword chosen for the first draft so revisions do not drift to another one.
        f"{blog_seo_rules(request.keywords or pkg.focus_keyword, request.topic, request.internal_link_dicts(), pkg.plan.get('long_tail_keyword', ''))}\n"
        f"{visual_rules()}\n"
        "Return the complete revised article as JSON with blog_title, seo_title, meta_description, "
        "blog_html, lsi_keywords, focus_keyword, image_alt, image_caption and visuals."
    )
    user = (
        f"Topic: {request.topic}\nAudience: {request.audience}\nTone: {request.tone}\n"
        f"Keywords: {request.keywords or pkg.focus_keyword or request.topic}\n\n"
        + (f"{style.experience_block(request.experience)}\nKeep every use of this material.\n\n"
           if request.experience.strip() else "")
        + f"QUALITY REVIEW PROBLEMS TO FIX (blog score {report.blog.score}/100, needs {report.threshold}+):\n"
        f"{_feedback_block(feedback)}\n\n"
        f"CURRENT TITLE: {pkg.blog_title}\n\nCURRENT ARTICLE HTML:\n{pkg.blog_html}\n\n"
        f"CURRENT GRAPHIC SPECS (visuals): {json.dumps(pkg.visuals, ensure_ascii=False)}"
    )
    raw = _ask_ollama(
        model=cfg["model"],
        system=system,
        user=user,
        schema=BlogDraft.model_json_schema(),
        opts={
            "num_ctx": max(cfg["num_ctx"], 8192),
            "num_predict": max(cfg["blog_predict"], 8192),
            "temperature": max(cfg["blog_temperature"] - 0.1, 0.2),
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
    # A revision that dropped the specs but kept the placeholders reuses the previous graphics.
    html, visual_specs = settle_visuals(
        finalize_links(blog.blog_html, request.internal_link_dicts()), blog.visuals or pkg.visuals
    )
    return pkg.model_copy(
        update={
            "blog_title": blog.blog_title,
            "seo_title": seo_title,
            "meta_description": meta,
            "blog_html": html,
            "visuals": visual_specs,
            "slug": post_slug(blog.blog_title),
            "lsi_keywords": clean_lsi(blog.lsi_keywords) or pkg.lsi_keywords,
            **{
                k: v or getattr(pkg, k)
                for k, v in image_and_keyword_fields(
                    blog, request.keywords or pkg.focus_keyword, request.topic
                ).items()
            },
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
    fields = ask_social_fields(
        model=cfg["model"],
        system=SOCIAL_SYSTEM_PROMPT,
        user=user,
        opts={"num_ctx": cfg["num_ctx"], "num_predict": cfg["social_predict"], "temperature": cfg["temperature"]},
    )
    if not fields:
        raise RuntimeError("Social revision returned no usable posts")
    missing = [f for f in SOCIAL_FIELDS if f not in fields]
    if missing:
        # Keep the previous version of any post the revision left out.
        logger.warning("Social revision missing %s; keeping previous text", ", ".join(missing))
        fields.update({f: getattr(pkg, f) for f in missing})
    social = SocialPosts(**fields)
    return pkg.model_copy(
        update={
            "linkedin_post": social.linkedin_post,
            "x_post": trim_x_post(social.x_post),
            "instagram_caption": social.instagram_caption,
            # Still flagged if a kept post was template text.
            "social_is_fallback": pkg.social_is_fallback and bool(missing),
        }
    )


def _is_better(a: QualityReport, b: QualityReport) -> bool:
    # Meeting more SEO-standard rules beats a slightly higher score.
    return (a.passed, -len(a.seo_failures()), a.overall_score) > (b.passed, -len(b.seo_failures()), b.overall_score)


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


def _autofixed(pkg: ContentPackage, request: ContentRequest, attempt: int, humanize: bool = True) -> ContentPackage:
    """Humanize machine-cadence sentences (when the blog text is new), then SEO placement fixes. Never raises."""
    if humanize:
        try:
            pkg, rewritten = humanizer.humanize(pkg, _split_keywords(request, pkg)[0])
            logger.info("Humanizer (attempt %d): %d sentence(s) rewritten", attempt, len(rewritten))
            for change in rewritten:
                logger.debug("Humanizer: %s", change)
        except Exception as exc:  # noqa: BLE001 - a failed rewrite must not sink the gate
            logger.warning("Humanizer skipped on attempt %d: %s", attempt, exc)
    try:
        fixed, changes = seo_autofix.autofix(pkg, request)
    except Exception as exc:  # noqa: BLE001 - a failed fix must not sink the gate
        logger.warning("SEO autofix skipped on attempt %d: %s", attempt, exc)
        return pkg
    for change in changes:
        logger.info("SEO autofix (attempt %d): %s", attempt, change)
    return fixed


def _log_reasons(report: QualityReport) -> None:
    """Why an attempt did not pass: a good overall score can still fail on one weak criterion or an SEO rule."""
    for reason in report.failure_reasons:
        logger.info("  needs review: %s", reason)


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

    pkg = _autofixed(pkg, request, 0)
    report = evaluate(pkg, request, settings)
    history = [_summary(0, [], report)]
    best_pkg, best_report, best_attempt = pkg, report, 0
    logger.info("Quality attempt 0: %s", report.summary_line())
    _log_reasons(report)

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

        # A social-only revision leaves the already-humanized blog as it was: don't rewrite it again.
        candidate = _autofixed(candidate, request, revisions, humanize="blog" in targets)
        new_report = evaluate(candidate, request, settings)
        note = ""
        if _is_better(new_report, best_report):
            best_pkg, best_report, best_attempt = candidate, new_report, revisions
        else:
            note = "scored lower; discarded"
        history.append(_summary(revisions, targets, new_report, note))
        logger.info("Quality attempt %d (%s): %s %s", revisions, "+".join(targets), new_report.summary_line(), note)
        _log_reasons(new_report)
        if note:
            # Each revision starts from the same best version with the same feedback, so one that
            # made no progress rarely leads to a pass on the next try: stop instead of spending
            # minutes on another rewrite, humanize and judge round.
            logger.info("Revision %d did not improve on attempt %d; stopping revisions.", revisions, best_attempt)
            break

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
