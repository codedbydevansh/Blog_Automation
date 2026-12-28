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
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

import claim_cleanup
import fact_check
import grounding
import humanizer
import seo
import seo_autofix
import style
import visuals as vis
from content_evaluator import (
    MAX_REVISIONS_HARD_CAP,
    SOURCE_ACCURACY,
    AttemptSummary,
    ContentRequest,
    QualityReport,
    QualitySettings,
    _section_fails,
    _section_score,
    _split_keywords,
    apply_fact_check,
    evaluate_content,
    flag_prompt_leaks,
    load_settings,
    repeats_existing,
    sensitive_request,
    with_marks_of,
)
from content_generator import (
    NO_EM_DASH_RULE,
    SOCIAL_FIELDS,
    SOCIAL_SYSTEM_PROMPT,
    BlogDraft,
    ContentPackage,
    SocialPosts,
    _ask_ollama,
    _cut,
    ask_social_fields,
    blog_seo_rules,
    clean_lsi,
    count_words,
    cut_meta,
    finalize_links,
    finalize_seo_fields,
    image_and_keyword_fields,
    normalize_model_text,
    ollama_settings,
    plain_text,
    post_slug,
    settle_visuals,
    trim_x_post,
    visual_rules,
)
from reliability import env_flag, one_line

logger = logging.getLogger("content-reviser")

EvaluateFn = Callable[[ContentPackage, ContentRequest, QualitySettings], QualityReport]
ReviseFn = Callable[[ContentPackage, QualityReport, ContentRequest], ContentPackage]


@dataclass
class QualityOutcome:
    package: ContentPackage
    report: QualityReport


def _feedback_block(lines: list[str]) -> str:
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1)) or "1. Improve overall quality."


def _research_part(request: ContentRequest) -> str:
    """The research pack and its source rules: a revision may not add facts the pack does not hold."""
    text = getattr(request, "research_text", "")
    if not text:
        return ""
    return (f"{text}\nA fix that needs a fact or a source uses the research pack; never add "
            "a fact or link that is not in it.\n\n")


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
        "- A number that has no source in the notes or a link in its sentence (statistic, percentage, price, "
        "cost range, time saving) is replaced with words, not kept and not swapped for another number.\n"
        "- Replace generic filler with specific examples and concrete steps.\n"
        "- Keep the existing working links, tables and [[visual:id]] placeholders unless a problem names them; "
        "return the graphic specs in visuals.\n"
        f"- {NO_EM_DASH_RULE}\n"
        f"{style.voice_rules(sensitive_request(request))}\n"
        f"{style.structure_rules()}\n"
        # Keep the focus keyword chosen for the first draft so revisions do not drift to another one.
        f"{blog_seo_rules(request.keywords or pkg.focus_keyword, request.topic, request.internal_link_dicts(), pkg.plan.get('long_tail_keyword', ''), grounded=bool(getattr(request, 'research_text', '')))}\n"
        f"{visual_rules()}\n"
        "Return the complete revised article as JSON with blog_title, seo_title, meta_description, "
        "blog_html, lsi_keywords, focus_keyword, image_alt, image_caption and visuals."
    )
    user = (
        _research_part(request)
        + f"Topic: {request.topic}\nAudience: {request.audience}\nTone: {request.tone}\n"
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
        finalize_links(blog.blog_html, request.internal_link_dicts(), unwrap_invented=False), blog.visuals or pkg.visuals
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


# ---------------------------------------------------------------------------
# Targeted revision: change only the blocks the review points at.
#
# A full rewrite sends the whole article back (8-11k tokens, 18-40 s) and then every paragraph
# is humanized again, so a round that only had to add one source link took ~50 s and often
# brought new problems into text that was fine. When the article itself is good and only
# SEO-standard rules fail (nearly every flagged blog), the model returns just the blocks it
# changes; the rest of the article stays exactly as it was.
# ---------------------------------------------------------------------------

MAX_TARGETED_EDITS = 15
_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?(/?)>")
_VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "source", "wbr"}
_UNSAFE_BLOCK_RE = re.compile(r"<\s*(h1|script|style|iframe|object|embed|form)\b|```", re.IGNORECASE)


class BlockEdit(BaseModel):
    action: Literal["replace", "insert_after", "delete"] = Field(
        ..., description="replace block N, insert a new block after block N, or delete block N")
    block: int = Field(..., description="The block number N from the article (insert_after -1 = at the very start)")
    html: str = Field(default="", description="The new block's complete HTML (empty for delete)")


class ArticleEdits(BaseModel):
    edits: list[BlockEdit] = Field(default_factory=list, description="Only the blocks that change")
    blog_title: str = Field(default="", description="New title, only if a problem is about the title; else empty")
    seo_title: str = Field(default="", description="New SEO title, only if a problem is about it; else empty")
    meta_description: str = Field(default="", description="New meta description, only if a problem is about it; else empty")
    lsi_keywords: list[str] = Field(default_factory=list, description="The full LSI list if it changes; else empty")


def split_blocks(html: str) -> list[str]:
    """The article's top-level blocks (<p>, <h2>, <ul>, <table>...), in order; nested tags stay inside."""
    blocks: list[str] = []
    depth, start, pos = 0, 0, 0
    for m in _TAG_RE.finditer(html):
        closing, tag, self_closing = m.group(1), m.group(2).lower(), m.group(3)
        if depth == 0:
            text = html[pos:m.start()].strip()
            if text:
                blocks.append(text)   # loose text between blocks keeps its place
            if closing:
                pos = m.end()          # a stray closing tag: drop it
                continue
            if tag in _VOID_TAGS or self_closing:
                blocks.append(m.group(0))
                pos = m.end()
                continue
            start, depth = m.start(), 1
            continue
        if tag in _VOID_TAGS or self_closing:
            continue
        depth += -1 if closing else 1
        if depth == 0:
            blocks.append(html[start:m.end()])
            pos = m.end()
    tail = html[start:] if depth else html[pos:]
    if tail.strip():
        blocks.append(tail.strip())
    return blocks


def _style_faults(block_html: str) -> int:
    """Repeated phrases, machine-cadence sentences and stock phrases in one block (the gate's own checks)."""
    texts = humanizer._body_paragraphs(block_html) if block_html else []
    return (sum(len(style.repeated_phrases(t)) for t in texts) + len(style.ai_patterns(texts))
            + sum(len(style.find_stock_phrases(t)) for t in texts))


def apply_block_edits(blocks: list[str], edits: list[BlockEdit]) -> tuple[list[str], int]:
    """Blocks with the edits applied, and how many were applied. Graphic placeholders are never touched,
    an edit that brings in more repeated phrases or AI patterns than the block had is dropped, and so is an
    inserted block that mostly repeats sentences already in the article."""
    replace: dict[int, str] = {}
    delete: set[int] = set()
    after: dict[int, list[str]] = {}
    for edit in edits[:MAX_TARGETED_EDITS]:
        n, new = edit.block, edit.html.strip()
        if edit.action == "insert_after":
            if (-1 <= n < len(blocks) and new and not _UNSAFE_BLOCK_RE.search(new)
                    and not vis.PLACEHOLDER_RE.search(new) and not _style_faults(new)):
                if repeats_existing(plain_text(new), [plain_text(b) for b in blocks]
                                    + [plain_text(b) for v in after.values() for b in v]):
                    # A copy of a paragraph (often with a link added) instead of an edit of it.
                    logger.info("Targeted revision: dropped an inserted block that repeats the article: %s",
                                plain_text(new)[:100])
                    continue
                after.setdefault(n, []).append(new)
            continue
        if not 0 <= n < len(blocks) or vis.PLACEHOLDER_RE.search(blocks[n]):
            continue
        if edit.action == "delete":
            delete.add(n)
        elif (new and not _UNSAFE_BLOCK_RE.search(new) and new != blocks[n]
              and _style_faults(new) <= _style_faults(blocks[n])):
            replace[n] = new
    out = list(after.get(-1, []))
    for i, block in enumerate(blocks):
        if i not in delete:
            out.append(replace.get(i, block))
        out += after.get(i, [])
    return out, len(replace) + len(delete) + sum(len(v) for v in after.values())


def fact_blocks(report: QualityReport, blocks: list[str]) -> set[int] | None:
    """When flagged facts are the only problem: the blocks that hold a flagged claim. None = no limit
    (SEO rules to fix too, nothing flagged, or no claim found in any block)."""
    if report.seo_failures() or not report.fact_problems() or report.fact_check is None:
        return None
    keys = [fact_check.squash(c.claim)[:80] for c in report.fact_check.flagged()]
    found = {i for i, b in enumerate(blocks)
             if any(k and k in fact_check.squash(plain_text(b)) for k in keys)}
    return found or None


def revise_blog_targeted(pkg: ContentPackage, report: QualityReport, request: ContentRequest) -> ContentPackage:
    """Fix the listed problems by changing only the blocks they concern. Raises when nothing usable comes back."""
    cfg = ollama_settings()
    blocks = split_blocks(pkg.blog_html)
    if not blocks:
        raise RuntimeError("Article has no blocks to edit")
    numbered = "\n".join(f"[{i}] {b}" for i, b in enumerate(blocks))
    # Only the unmet rules: the article itself already scores well, and the judge's general
    # suggestions ("add a next-steps section") lead a small fix to restructure what was fine.
    problems = report.fact_problems() + [f"Not met: {f}" for f in report.seo_failures()]
    text = " ".join(humanizer._body_paragraphs(pkg.blog_html)).lower()
    missing_lsi = [k for k in pkg.lsi_keywords if k.lower() not in text]
    if any(f.startswith("LSI variations") for f in report.seo_failures()) and missing_lsi:
        problems.append("LSI phrases not yet in the text word for word: " + "; ".join(missing_lsi))
    system = (
        "You are a senior editor making small, precise fixes to a blog article that failed quality review. "
        "The article is good; only the listed problems need fixing.\n"
        "The article is given as numbered blocks. Return ONLY the blocks you change, as edits:\n"
        "- replace: block N becomes your html (one complete block, e.g. <p>...</p> or <ul>...</ul>).\n"
        "- insert_after: a new block after block N (-1 = before the first block). Only for something the article "
        "does not say yet: never a copy of an existing block, with or without a link.\n"
        "- delete: remove block N.\n"
        "Rules:\n"
        "- Change as little as possible: fix each problem in the block where it occurs. Leave every other block out.\n"
        "- Do not add new sections, headings or a second conclusion or call to action; the structure stays.\n"
        "- Never make a block longer by restating what it already says.\n"
        "- Keep each changed block's existing links, numbers, bold text and meaning unless the problem names them.\n"
        "- Never touch [[visual:...]] placeholder blocks. No <h1>, no ```.\n"
        "- Do NOT invent statistics, studies or quotes.\n"
        "- A number that has no source in the notes or a link in its sentence (statistic, percentage, price, "
        "cost range, time saving) is replaced with words, not kept and not swapped for another number.\n"
        "- A missing trusted source: link a research-pack source that states the fact (its exact URL), on "
        "existing words of the sentence that relies on it, worded after the source's title or issuer. Never link "
        "a page that is not in the research pack or the related posts, even one you are sure exists.\n"
        "- Adding a link: replace the block that already holds the words, with the <a> around them. Never insert "
        "a new block to carry a link.\n"
        "- No first-person advice: rewrite each sentence named as what the law or court says, to \"you\".\n"
        "- No repeated sentences: delete or rewrite each later copy of the sentences named.\n"
        "- Links verified: for each link named, change the href to a research-pack source or related post that "
        "supports the sentence, or remove the <a> and keep its words.\n"
        "- Repeated phrases or AI patterns: rewrite only the sentences named.\n"
        "- LSI variations: work the missing related phrases word-for-word into existing sentences, and return the "
        "full lsi_keywords list.\n"
        f"- {NO_EM_DASH_RULE}\n"
        f"{style.voice_rules(sensitive_request(request))}\n"
        f"{blog_seo_rules(request.keywords or pkg.focus_keyword, request.topic, request.internal_link_dicts(), pkg.plan.get('long_tail_keyword', ''), grounded=bool(getattr(request, 'research_text', '')))}\n"
        "Leave blog_title, seo_title and meta_description empty unless a problem is about them."
    )
    user = (
        _research_part(request)
        + f"Topic: {request.topic}\nAudience: {request.audience}\nTone: {request.tone}\n"
        f"Focus keyword: {pkg.focus_keyword or request.keywords or request.topic}\n"
        f"Current LSI keywords: {', '.join(pkg.lsi_keywords) or 'none'}\n\n"
        f"PROBLEMS TO FIX (facts the sources do not back, and SEO standard rules not met yet):\n"
        f"{_feedback_block(problems)}\n\n"
        f"CURRENT TITLE: {pkg.blog_title}\nCURRENT SEO TITLE: {pkg.seo_title}\n"
        f"CURRENT META DESCRIPTION: {pkg.meta_description}\n\n"
        f"ARTICLE BLOCKS:\n{numbered}"
    )
    raw = _ask_ollama(
        model=cfg["model"],
        system=system,
        user=user,
        schema=ArticleEdits.model_json_schema(),
        opts={
            "num_ctx": max(cfg["num_ctx"], 8192),
            "num_predict": 4096,
            "temperature": max(cfg["blog_temperature"] - 0.1, 0.2),
        },
    )
    if not raw:
        raise RuntimeError("Targeted revision returned empty output")
    try:
        edits = ArticleEdits.model_validate_json(raw)
    except ValidationError as exc:
        raise RuntimeError(f"Targeted revision returned invalid JSON: {str(exc)[:200]}") from exc
    for edit in edits.edits:
        edit.html = normalize_model_text(edit.html)
    allowed = fact_blocks(report, blocks)
    if allowed is not None:
        # Only flagged facts to fix: an edit anywhere else is an unrequested rewrite (the model
        # sometimes echoes the whole article back as "edits"), and could cut the real fix.
        kept = [e for e in edits.edits if e.block in allowed]
        if len(kept) < len(edits.edits):
            logger.info("Targeted revision: %d edit(s) outside the flagged blocks %s dropped",
                        len(edits.edits) - len(kept), sorted(allowed))
        edits.edits = kept
    new_blocks, applied = apply_block_edits(blocks, edits.edits)
    title = " ".join(normalize_model_text(edits.blog_title).split())
    seo_title = " ".join(normalize_model_text(edits.seo_title).split())
    meta = " ".join(normalize_model_text(edits.meta_description).split())
    lsi = clean_lsi(edits.lsi_keywords)
    if not applied and not (title or seo_title or meta or lsi):
        raise RuntimeError("Targeted revision changed nothing")
    html = finalize_links("\n".join(new_blocks), request.internal_link_dicts(), unwrap_invented=False)
    words = count_words(html)
    if words < cfg["min_words"]:
        raise RuntimeError(f"Targeted revision left the article too short ({words} words)")
    html, visual_specs = settle_visuals(html, pkg.visuals)
    logger.info("Targeted revision: %d block(s) changed of %d%s", applied, len(blocks),
                "; title/SEO fields updated" if (title or seo_title or meta) else "")
    update: dict = {"blog_html": html, "visuals": visual_specs}
    if title and title != pkg.blog_title:
        update.update(blog_title=title, slug=post_slug(title))
    if seo_title:
        update["seo_title"] = _cut(seo_title, seo.TITLE_MAX_CHARS)
    if meta:
        update["meta_description"] = cut_meta(meta)
    if lsi:
        update["lsi_keywords"] = lsi
    return pkg.model_copy(update=update)


def targeted_enabled() -> bool:
    """QUALITY_TARGETED_REVISIONS (default on): fix only the flagged blocks when the article itself is good."""
    return env_flag("QUALITY_TARGETED_REVISIONS", True)


def revise_blog_auto(pkg: ContentPackage, report: QualityReport, request: ContentRequest) -> ContentPackage:
    """Targeted edits when only SEO-standard rules fail; a full rewrite when the article itself is weak,
    or when the targeted edit fails."""
    # A flagged fact is a sentence to fix, not a weak article: judge the article without it.
    blog = report.blog
    if any(c.key == SOURCE_ACCURACY.key for c in blog.criteria):
        criteria = [c for c in blog.criteria if c.key != SOURCE_ACCURACY.key]
        blog = blog.model_copy(update={"criteria": criteria, "score": _section_score(criteria)})
    article_ok = not _section_fails(blog, report.threshold, report.criterion_floor)
    if targeted_enabled() and article_ok and (report.seo_failures() or report.fact_problems()):
        try:
            return revise_blog_targeted(pkg, report, request)
        except Exception as exc:  # noqa: BLE001 - the full rewrite is the fallback
            logger.warning("Targeted revision failed (%s); rewriting the whole article instead", one_line(exc))
    return revise_blog(pkg, report, request)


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
    # Fewer facts the sources contradict or do not back comes next.
    return ((a.passed, -a.fact_penalty(), -len(a.seo_failures()), a.overall_score)
            > (b.passed, -b.fact_penalty(), -len(b.seo_failures()), b.overall_score))


def without_unsupported(pkg: ContentPackage, report: QualityReport, evaluate: Callable[[ContentPackage], QualityReport],
                        settings: QualitySettings) -> tuple[ContentPackage, QualityReport]:
    """The article without the claims and graphics its sources do not back, scored again. Runs on every article written
    from research, passed or not: a claim nobody can show a source for never waits for a reviewer to find it."""
    fc = report.fact_check
    if fc is None or not fc.checked or not fc.flagged():
        return pkg, report
    done = claim_cleanup.clean(pkg, fc)
    if done.too_much:
        # Not saved for review: the whole article would mislead whoever reads it, and trimmed it would say nothing.
        from research import ResearchError

        why = [f"{c.verdict}: {c.claim[:140]}" + (f" ({c.note[:200]})" if c.note else "") for c in fc.flagged_first()[:3]]
        logger.warning("Too much of the article is not backed by its sources, so it is not kept: %s", "; ".join(why))
        raise ResearchError(f"Needs research: {len(fc.flagged())} of {len(fc.claims)} facts in the article are outdated, wrong or in none of its sources, "
                            f"so it was not saved. First: {why[0]}", details=why)
    if not done.changed:
        return pkg, report
    logger.info("Took out what no source backs: %d sentence(s) or row(s), %d graphic(s)%s", len(done.sentences), len(done.graphics),
                f" ({', '.join(done.graphics)})" if done.graphics else "")
    for s in done.sentences:
        logger.info("  taken out: %s", s[:160])
    for c in done.left:
        logger.info("  still there (title or heading): %s", c[:160])
    p = done.package
    with with_marks_of(pkg.blog_html):                 # scored by code, with the judge's marks it already has: no paid call
        scored = evaluate(p)
    new = flag_prompt_leaks(apply_fact_check(scored, done.report, settings),
                            grounding.prompt_leaks(p.blog_title, p.meta_description, p.blog_html))
    logger.info("After the clean-up: %s", new.summary_line())
    _log_reasons(new)
    return p, new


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


def _autofixed(pkg: ContentPackage, request: ContentRequest, attempt: int, humanize: bool = True,
               changed_from: str = "") -> tuple[ContentPackage, list[str]]:
    """Humanize machine-cadence sentences (when the blog text is new), then SEO placement fixes. Never raises.

    changed_from: the article before this revision. Paragraphs it already had were humanized then,
    so only new or changed ones get the (slow) whole-paragraph voice rewrite again.
    Returns (package, fact changes the humanizer made and that were undone).
    """
    undone: list[str] = []
    if humanize:
        before = pkg
        try:
            pkg, rewritten = humanizer.humanize(pkg, _split_keywords(request, pkg)[0], changed_from=changed_from,
                                                sensitive=sensitive_request(request))
            logger.info("Humanizer (attempt %d): %d sentence(s) rewritten", attempt, len(rewritten))
            for change in rewritten:
                logger.debug("Humanizer: %s", change)
        except Exception as exc:  # noqa: BLE001 - a failed rewrite must not sink the gate
            logger.warning("Humanizer skipped on attempt %d: %s", attempt, exc)
        # The humanizer may change wording, never facts: a pass that changed a number, section, Act,
        # date or link is undone whole (each rewrite is checked too; this catches the rest).
        undone = fact_check.rewrite_changes(before.blog_html, pkg.blog_html)
        if undone:
            logger.warning("Humanizer (attempt %d) changed facts, so its rewrite was undone: %s", attempt,
                           "; ".join(undone[:6]))
            pkg = before
    try:
        fixed, changes = seo_autofix.autofix(pkg, request)
    except Exception as exc:  # noqa: BLE001 - a failed fix must not sink the gate
        logger.warning("SEO autofix skipped on attempt %d: %s", attempt, exc)
        return pkg, undone
    for change in changes:
        logger.info("SEO autofix (attempt %d): %s", attempt, change)
    return fixed, undone


FactCheckFn = Callable[[ContentPackage, ContentRequest], "fact_check.FactCheckReport | None"]


def _check_against_pack(pkg: ContentPackage, request: ContentRequest) -> fact_check.FactCheckReport:
    return fact_check.check_article(pkg, request.research_pack or {}, request.experience)


def _log_reasons(report: QualityReport) -> None:
    """Why an attempt did not pass: a good overall score can still fail on one weak criterion or an SEO rule."""
    for reason in report.failure_reasons:
        logger.info("  needs review: %s", reason)


def run_quality_gate(
    pkg: ContentPackage,
    request: ContentRequest,
    settings: QualitySettings | None = None,
    evaluate: EvaluateFn = evaluate_content,
    blog_reviser: ReviseFn = revise_blog_auto,
    social_reviser: ReviseFn = revise_social,
    fact_checker: FactCheckFn | None = None,
) -> QualityOutcome:
    """Evaluate a package and run the bounded revision cycle if it fails.

    fact_checker: (package, request) -> FactCheckReport; default fact_check.check_article when the
    request carries a research pack. Its report is attached to each attempt's quality report.
    """
    settings = settings or load_settings()
    max_revisions = max(0, min(settings.max_revisions, MAX_REVISIONS_HARD_CAP))

    def evaluate_and_check(p: ContentPackage, undone: list[str]) -> QualityReport:
        rep = evaluate(p, request, settings)
        checker = fact_checker or (_check_against_pack if getattr(request, "research_pack", None) else None)
        if checker is None:
            return rep
        fc = checker(p, request)
        if fc is not None:
            rep = apply_fact_check(rep, fc.model_copy(update={"rewrite_changes": undone}), settings)
        return flag_prompt_leaks(rep, grounding.prompt_leaks(p.blog_title, p.meta_description, p.blog_html))

    pkg, undone = _autofixed(pkg, request, 0)
    report = evaluate_and_check(pkg, undone)
    history = [_summary(0, [], report)]
    best_pkg, best_report, best_attempt = pkg, report, 0
    logger.info("Quality attempt 0: %s", report.summary_line())
    _log_reasons(report)

    revisions = failed = 0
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
            failed += 1
            # Attempt N is revision N's result, so a failed revision leaves no attempt N in the log.
            logger.warning("Revision %d (%s) failed, so there is no quality attempt %d: %s",
                           revisions, "+".join(targets), revisions, one_line(exc))
            history.append(_summary(revisions, targets, None, f"revision failed: {exc}"))
            continue

        # A social-only revision leaves the already-humanized blog as it was: don't rewrite it again.
        candidate, undone = _autofixed(candidate, request, revisions, humanize="blog" in targets,
                                       changed_from=getattr(best_pkg, "blog_html", ""))
        new_report = evaluate_and_check(candidate, undone)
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

    best_pkg, best_report = without_unsupported(best_pkg, best_report, lambda p: evaluate(p, request, settings), settings)

    reasons = list(best_report.failure_reasons)
    if not best_report.passed and revisions:
        tried = f"{revisions} automatic revision(s)" + (f", {failed} of which failed" if failed else "")
        reasons.append(f"Still failing after {tried}; flagged for manual review.")
    final = best_report.model_copy(
        update={
            "revision_count": revisions,
            "revisions_failed": failed,
            "selected_attempt": best_attempt,
            "attempts": history,
            "failure_reasons": reasons,
        }
    )
    return QualityOutcome(package=best_pkg, report=final)
