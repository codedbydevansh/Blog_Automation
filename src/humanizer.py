"""Sentence-level humanizer: rewrite only the sentences that read as machine-written.

style.ai_patterns() finds sentences with machine cadence ("X, not Y"
contrasts, slogans, rhythmic triplets, "That gap..." openers, repeated
sentence templates...). This module sends just those sentences, with
their paragraph for context, to the writer model and swaps each rewrite
into the article HTML.

Surgical on purpose: headings, links, tables, keyword placement and every
other sentence stay exactly as they were, so SEO checks are unaffected.
A rewrite is used only if it passes its own checks:
- it no longer matches any AI pattern,
- it keeps the focus keyword when the original had it,
- it introduces no new numbers (no invented data),
- it keeps a sensible length.
Anything else keeps the original sentence. Never raises.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import AliasChoices, BaseModel, Field, ValidationError, field_validator

import claim_match
import fact_check
import style
import visuals as vis
from content_generator import normalize_model_text
from reliability import env_flag, env_float, one_line

logger = logging.getLogger("humanizer")

MAX_SENTENCES = 25

SYSTEM_PROMPT = """You are a senior human editor. You rewrite individual sentences from a blog post so they read like a real person wrote them, not a language model.

How the rewrite must sound (these sentences were judged human by AI detectors):
- "You publish a post, views trickle in, and then nothing."
- "If your open rate rises while your reply rate, saves and returning visitors fall, you've optimized for the wrong number."
- "A beginner doesn't need a complete funnel guide; they need their first 100 subscribers."
- "Track the ratio of readers who finish a post, or who come back within a month."

Rules for every rewrite:
- Keep the meaning and every fact. Do not add numbers, names, studies or claims that are not in the original or its paragraph.
- Make it concrete and specific to the situation in the paragraph (who does what, where, when), in plain conversational words. Address the reader as "you" where natural.
- Remove the problem named for that sentence:
  * "X, not Y" contrast or "It's not X. It's Y." pair: state the point once, positively.
  * slogan / aphorism: turn the generalisation into a concrete observation or an instruction with a reason.
  * rhythmic triplet / parallel repeat: use two items, or rewrite as a plain sentence without the parallel rhythm.
  * "That X ..." back-reference opener: name the thing directly or merge with the previous idea.
  * ", which means ..." chain: split it or say the consequence directly.
  * repeated sentence template: start the sentence a completely different way than "A headline like..." / the template.
  * label-colon reveal or "Here's the thing": just say it.
  * run of short fragments: one natural sentence.
  * signposting ("The table below compares...", "This post explains..."): replace it with the actual point, e.g. "Secondary sales are usually quickest, but they need board approval." Never mention the table, the post or the guide itself.
  * superlative ("the fastest way", "pays the most, but ... the least"): describe the trade-off concretely without ranking words.
  * model-favourite phrase ("no matter what", "actually means", "the criteria that matter most"): drop it or say it plainly.
  * "Label: explanation" list template: rewrite the item as a plain instruction or sentence with no label and colon (keep the same facts).
  * "Picture / Imagine" invitation: state the situation directly ("Say you hold one stock you can't sell...", or just describe it).
  * superlative verdict ("the most common mistake"): describe what goes wrong and when, without ranking it.
  * "Its job is to..." framing: say what it does ("The base keeps you from selling in a downturn").
  * model-favourite word (quietly, seamlessly, ultimately): drop the word or use a plainer one.
  * "First, ... Second, ... Third, ..." enumeration: merge the points into flowing sentences without ordinal openers.
  * repeated "Instead, ..." / "Also, ..." opener: start this sentence another way.
  * echo slogan ("The number you find is the number you can fix", "X beats pretending Y"): replace it with the concrete next action.
  * "is the real cost / problem" verdict: say what actually happens and to whom.
- Vary structure between rewrites; start them in different ways (a condition, a time, the reader, the object).
- Use contractions. Never use an em dash or en dash. Keep any quoted example text exactly as written.
- Keep roughly the same length (it may be a little longer or shorter). Return one rewrite per id."""


_VOICE_FIRST_PERSON = '4. Sound like one experienced person talking to the reader ("you"). At most one first-person opinion per paragraph ("I\'d...", "I think..."), and only in some paragraphs; never invent something you did, saw or measured.'
VOICE_PROMPT = """Rewrite this blog post so it reads like an experienced practitioner wrote it.
- Vary sentence length; mix short punchy lines with longer ones.
- Cut filler: "In today's world", "delve", "crucial", "it's important to note", "In conclusion", "landscape", "unlock".
- No em dashes, no triple-adjective lists, no summary paragraph at the end.
- Use contractions and plain, conversational words. Write like you're explaining to a colleague.
- Keep all facts, headings, links and HTML/Markdown formatting unchanged.
- Where a claim is generic, make it concrete with an example.

How you receive the post: as numbered paragraphs and list items (headings, tables and images are kept out so they stay unchanged). Rewrite each one in place; the rewrites must also read as human-written to AI detectors and be original wording, not phrasing copied from other websites.

Examples you add must use only figures already in that paragraph, or none (say "a two-person team", "a modest salary"); never introduce a new number, name or study. A short punchy line states a fact or an instruction, never a slogan.

AI detectors flag text whose next word is easy to predict and whose sentences are all about the same length. So in every rewrite:
1. Mix sentence lengths sharply. Include one short sentence (4-9 words) that states a fact or instruction, and one longer sentence (22-35 words) carrying a reason or a condition, when the paragraph has enough content. Never three sentences of similar length in a row.
2. Choose the less predictable but still plain wording: concrete verbs, everyday phrases ("eats into", "on paper", "a rough rule", "the catch is small"), specific nouns. Rephrase textbook lines such as "X is the Y that Z", "This means that", "It is important to", "can help you".
3. Reorder ideas: open with the reader's situation, a condition, a consequence or a number rather than a definition. Don't start the paragraph the way the original does.
4. Sound like one experienced person talking to the reader ("you"). At most one first-person opinion per paragraph ("I'd...", "I think..."), and only in some paragraphs; never invent something you did, saw or measured.
5. In some paragraphs (not all) add a short aside in parentheses or a direct question to the reader.
6. Explain definitions and well-known rules in your own words; never the stock wording other websites use.
7. Items of kind "list item" are bullets: keep each one short (one or two sentences) and make sibling items start and run differently from each other. Never give every item the same template ("Doing X. Instead, do Y.", "Label: explanation", all starting with a verb). Mix an instruction, a condition ("If..."), a plain fact with a number.

Detector-bait to remove whenever you see it: "First, ... Second, ... Third, ..." enumerations (write it as flowing sentences), closing aphorisms ("The number you find is the number you can fix.", "Seeing the gap beats pretending..."), "Here's the math / the plan / the contrast" lead-ins, "That false sense of security is the real cost" verdicts, and "This reframe / That approach..." back-references.

Hard rules:
- Keep the meaning, every fact and every number exactly (same figures, no new ones). No new names, studies or claims.
- Keep each link token such as [L1] exactly once, unchanged; it stands for the linked or bold words given in `tokens`. Those words are already in the text: never write them yourself, and keep the sentence readable with them in it.
- Keep the focus keyword phrase word for word as often as the original uses it.
- Keep roughly the same length (within about 20%; a little longer when you add an example). Plain, simple words; easy to read.
- Use contractions. Never use an em dash or en dash.
- Never use: crucial, essential, significant, leverage, robust, comprehensive, navigate, landscape, journey, empower, streamline, ensure, foster, delve, various, numerous, additionally, furthermore, moreover, overall, ultimately, quietly, seamlessly, "plays a role", "it's worth noting", "it's important to note", "when it comes to", "in today's", "in conclusion".
- Never turn the last paragraph into a summary of the post; end on a concrete point or the next action.
- No "X, not Y" contrasts, no slogans or aphorisms, no groups of three, no "Here's the thing", no label-colon reveals ("The catch:"), no "Picture/Imagine".
Return one rewrite per id."""


class Rewrite(BaseModel):
    id: int = Field(..., description="The id of the sentence being rewritten")
    # Models sometimes answer under the input's own key ("paragraph" for voice batches, seen
    # 2026-12-15..17: one such reply failed the whole batch and benched the model for 15 minutes).
    rewrite: str = Field("", description="The rewritten sentence(s)",
                         validation_alias=AliasChoices("rewrite", "paragraph", "sentence", "text"))


class SentenceRewrites(BaseModel):
    rewrites: list[Rewrite] = Field(default_factory=list)

    @field_validator("rewrites", mode="before")
    @classmethod
    def _drop_unusable(cls, value: Any) -> Any:
        """One malformed item (no id, not an object) is skipped instead of failing the batch."""
        if not isinstance(value, list):
            return value
        return [v for v in value if isinstance(v, dict) and isinstance(v.get("id"), int | str)
                and str(v.get("id")).strip().lstrip("-").isdigit()]


def enabled() -> bool:
    return env_flag("HUMANIZER_ENABLED", True)


def _body_paragraphs(html: str) -> list[str]:
    from content_evaluator import ArticleView

    return [b.text for b in ArticleView.from_html(vis.strip_placeholders(html)).body_blocks()]


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", text))


def _variants(text: str) -> list[str]:
    """How a plain-text sentence may appear in the HTML."""
    out = []
    for t in (text, text.replace("'", "’")):
        for v in (t, html_lib.escape(t, quote=False), t.replace("'", "&#8217;"), html_lib.escape(t, quote=True)):
            if v not in out:
                out.append(v)
    return out


def _adds_first_person(original: str, rewrite: str) -> bool:
    """The rewrite gives more first-person advice ("I'd file...") than the original did."""
    return len(style.FIRST_PERSON_ADVICE_RE.findall(rewrite)) > len(style.FIRST_PERSON_ADVICE_RE.findall(original))


def _acceptable(original: str, rewrite: str, keyword: str, sensitive: bool = False) -> bool:
    rewrite = rewrite.strip()
    if not rewrite or (sensitive and _adds_first_person(original, rewrite)):
        return False
    n_old, n_new = len(original.split()), len(rewrite.split())
    if not (0.5 * n_old - 2 <= n_new <= 1.8 * n_old + 6):
        return False
    if not fact_check.same_facts(original, rewrite) or claim_match.meaning_changed(original, rewrite):
        return False  # every number, section, Act, month, court, case and "not" kept: no fact may change
    if keyword and keyword.lower() in original.lower() and keyword.lower() not in rewrite.lower():
        return False
    if len(style.repeated_phrases(rewrite)) > len(style.repeated_phrases(original)):
        return False  # a rewrite that restates its own clause is worse than the original
    return not style.ai_patterns([rewrite])


def _context(paragraphs: list[str], sentence: str) -> str:
    probe = sentence.replace("’", "'")[:40]
    for p in paragraphs:
        if probe in p.replace("’", "'"):
            return p[:600]
    return ""


def humanize_html(html: str, keyword: str = "", ask=None, sensitive: bool = False) -> tuple[str, list[str]]:
    """Rewrite the flagged sentences in html. Returns (html, changes). ask: LLM call (for tests)."""
    paragraphs = _body_paragraphs(html)
    flagged = style.ai_patterns(paragraphs)
    if not flagged:
        return html, []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kind, sentence in flagged:
        if sentence in seen:
            continue
        seen.add(sentence)
        items.append({"id": len(items), "problem": kind, "sentence": sentence,
                      "paragraph": _context(paragraphs, sentence)})
        if len(items) >= MAX_SENTENCES:
            break
    by_id = _rewrites(ask or _ask_sentences, items, keyword)
    changes: list[str] = []
    for item in items:
        original = item["sentence"]
        new = by_id.get(item["id"], "")
        if _same_text(original, new) or not _acceptable(original, new, keyword, sensitive):
            continue
        for variant in _variants(original):
            if html.count(variant) == 1:
                changed = html.replace(variant, html_lib.escape(new, quote=False))
                if _stutter_count(changed) > _stutter_count(html):
                    break                 # the rewrite repeats the words before it
                html = changed
                changes.append(f"[{item['problem']}] {original[:70]} -> {new[:70]}")
                break
    return html, changes


def _stutter_count(html: str) -> int:
    return sum(len(style.stutters(p)) for p in _body_paragraphs(html))


def _rewrites(ask, items: list[dict], keyword: str) -> dict[int, str]:
    """{id: cleaned rewrite} from one model call; {} (originals kept) when the call or its JSON fails."""
    try:
        raw = ask(json.dumps(items, ensure_ascii=False), keyword)
        rewrites = SentenceRewrites.model_validate_json(raw or "").rewrites
    except (ValidationError, ValueError, RuntimeError) as exc:
        logger.warning("Humanizer skipped a batch: %s", one_line(exc, 160))
        return {}
    return {r.id: " ".join(normalize_model_text(r.rewrite).split()) for r in rewrites if r.rewrite.strip()}


def _same_text(a: str, b: str) -> bool:
    """An echo of the original (quotes and spacing aside) is not a rewrite."""
    def norm(s: str) -> str:
        return " ".join(s.replace("’", "'").split()).lower()
    return norm(a) == norm(b)


VOICE_BATCH = 30   # paragraphs per voice call: a whole article in one request, so the model can vary them against each other
VOICE_MIN_WORDS = 18
VOICE_MIN_ITEM_WORDS = 9   # list items
_P_RE = re.compile(r"(<(p|li)\b[^>]*>)(.*?)(</\2>)", re.DOTALL | re.IGNORECASE)   # (open tag)(tag)(inner)(close tag)
_INLINE_RE = re.compile(r"<(a|strong|em|b|i|code)\b[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_TOKEN_RE = re.compile(r"\[L(\d+)\]")
_VOICE_BANNED_RE = re.compile(
    r"\b(?:crucial|essential|significant(?:ly)?|leverag\w*|robust|comprehensive|navigat\w*|landscape|journey|"
    r"empower\w*|streamlin\w*|unlock\w*|ensur\w*|foster\w*|delve\w*|various|numerous|additionally|furthermore|moreover|"
    r"overall|ultimately|quietly|seamlessly|plays? a (?:key |vital |crucial )?role|it'?s worth noting|"
    r"when it comes to|in today'?s)\b", re.IGNORECASE)


MODEL_COOLDOWN = 900   # seconds a failed rewrite model is skipped
_down_until: dict[str, float] = {}
_JSON_ONLY = '\n\nReturn ONLY a JSON object, no preamble or notes: {"rewrites": [{"id": 0, "rewrite": "..."}]}'


def rewrite_models() -> list[str]:
    """OpenRouter models for the rewrite, tried in order.

    Default: the drafting model (OPENROUTER_MODEL), which is fast and reliable. HUMANIZER_MODELS
    (comma-separated) overrides it, e.g. to rewrite with a different model family.
    """
    raw = os.environ.get("HUMANIZER_MODELS", "").strip() or os.environ.get("OPENROUTER_MODEL", "")
    return [m.strip() for m in raw.split(",") if m.strip()]


def _json_text(text: str | None) -> str:
    """The JSON object inside a reply that may carry code fences or a preamble."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


def _ask_rewriter(system: str, user: str, max_tokens: int) -> str | None:
    """Rewrite call on the HUMANIZER_MODELS chain. None (text kept as drafted) if every model fails."""
    from content_generator import _ask_ollama, ollama_settings

    models = rewrite_models()
    if models:
        if not os.environ.get("OPENROUTER_API_KEY"):
            raise RuntimeError("HUMANIZER_MODELS needs OPENROUTER_API_KEY")
        from llm_client import openrouter_chat

        for model in models:
            if time.monotonic() < _down_until.get(model, 0.0):
                continue  # failed recently: don't stall every batch on a model that is down
            for tries_left in (1, 0):
                try:
                    raw = _json_text(openrouter_chat(
                        system + _JSON_ONLY, user, None, model=model, temperature=temperature(),
                        max_tokens=max_tokens, schema_name="Humanize", top_p=0.95, reasoning_effort=reasoning(),
                        attempts=2, timeout=300,
                    ))
                except RuntimeError as exc:
                    # The call itself failed (network, provider down): bench the model for a while.
                    logger.warning("Humanize model %s failed, skipping it for %ds: %s",
                                   model, MODEL_COOLDOWN, one_line(exc, 160))
                    _down_until[model] = time.monotonic() + MODEL_COOLDOWN
                    break
                try:
                    if not SentenceRewrites.model_validate_json(raw).rewrites:
                        raise ValueError("reply has no usable rewrites")
                except (ValidationError, ValueError) as exc:
                    # A malformed reply is a one-off: ask again, and never bench the model for it.
                    logger.warning("Humanize reply from %s unusable (%s)%s", model, one_line(exc, 160),
                                   "; asking again" if tries_left else "; keeping this batch as drafted")
                    continue
                logger.info("Humanize ok via %s", model)
                return raw
        if os.environ.get("HUMANIZER_FALLBACK", "none").strip().lower() != "draft":
            raise RuntimeError("every humanize model failed or is cooling down; keeping the drafted text")
    cfg = ollama_settings()
    return _ask_ollama(
        model=cfg["model"], system=system, user=user, schema=SentenceRewrites.model_json_schema(),
        opts={"num_ctx": cfg["num_ctx"], "num_predict": max_tokens, "temperature": temperature()},
    )


def reasoning() -> str:
    """Hidden reasoning for rewrite calls (HUMANIZER_REASONING: off/low/medium/high, default off).

    Off is much faster: with reasoning on the model thinks silently before writing, which made each
    call 15-50s. Set low to trade speed for possibly better rewrites.
    """
    return os.environ.get("HUMANIZER_REASONING", "off").strip().lower() or "off"


def parallel_calls() -> int:
    """How many voice batches are sent at once (HUMANIZER_PARALLEL, default 3; 1 = one at a time)."""
    return int(env_float("HUMANIZER_PARALLEL", 3, 1, 8))


def temperature() -> float:
    """Sampling temperature for the rewrite passes (HUMANIZER_TEMPERATURE, default 0.9)."""
    return env_float("HUMANIZER_TEMPERATURE", 0.9, 0.0, 1.5)


def voice_enabled() -> bool:
    return env_flag("HUMANIZER_VOICE", True)


def _words_of(tag: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", "", tag)).split())


def _shown(text: str, kept: list[str]) -> str:
    """The text as a reader sees it: tokens replaced by their words."""
    return _TOKEN_RE.sub(lambda t: _words_of(kept[int(t.group(1)) - 1]) if 0 < int(t.group(1)) <= len(kept) else "", text)


def _tokenise(inner: str) -> tuple[str, list[str]]:
    """Inline elements (links, bold...) become [L1], [L2]... so the model cannot break them."""
    kept: list[str] = []

    def repl(m: re.Match) -> str:
        kept.append(m.group(0))
        return f"[L{len(kept)}]"

    return _INLINE_RE.sub(repl, inner), kept


def _voice_ok(original: str, rewrite: str, n_tokens: int, keyword: str, sensitive: bool = False) -> bool:
    if not rewrite or "<" in rewrite or ">" in rewrite:
        return False
    if sensitive and _adds_first_person(original, rewrite):
        return False  # a legal or other sensitive topic: no "I'd file..." (PLAN.md step 7)
    if sorted(_TOKEN_RE.findall(rewrite)) != sorted(str(i) for i in range(1, n_tokens + 1)):
        return False
    n_old, n_new = len(original.split()), len(rewrite.split())
    if not (0.7 * n_old <= n_new <= 1.45 * n_old + 4):
        return False
    if (_numbers(rewrite) != _numbers(original) or not fact_check.same_facts(original, rewrite)
            or claim_match.meaning_changed(original, rewrite)):
        return False  # every figure, section, Act, month and money word kept, none invented
    if len(style.repeated_phrases(rewrite)) > len(style.repeated_phrases(original)):
        return False  # padding a paragraph by restating a clause (seen in a published post)
    kw = keyword.lower().strip()
    if kw and rewrite.lower().count(kw) < original.lower().count(kw):
        return False
    if len(_VOICE_BANNED_RE.findall(rewrite)) > len(_VOICE_BANNED_RE.findall(original)):
        return False
    if len(style.find_stock_phrases(rewrite)) > len(style.find_stock_phrases(original)):
        return False
    # Rhythm gate: a rewrite may not come back flatter than the original unless it is already uneven
    # enough (sentence-length stdev/mean). Paragraphs under 3 sentences score 1.0 and always pass.
    new_cv = style.voice_metrics([rewrite])["sentence_cv"]
    if new_cv < min(style.voice_metrics([original])["sentence_cv"], min_sentence_cv()):
        return False
    return len(style.ai_patterns([rewrite])) <= len(style.ai_patterns([original]))


def min_sentence_cv() -> float:
    """Sentence-length variation a voice rewrite must reach or not lower (HUMANIZER_MIN_SENTENCE_CV, default 0.45)."""
    return env_float("HUMANIZER_MIN_SENTENCE_CV", 0.45, 0.0, 2.0)


def voice_html(html: str, keyword: str = "", ask=None, changed_from: str = "",
               sensitive: bool = False) -> tuple[str, list[str]]:
    """Rewrite whole body paragraphs for uneven, less predictable human rhythm. Returns (html, changes).

    Only plain <p> paragraphs of VOICE_MIN_WORDS+ words and <li> items of VOICE_MIN_ITEM_WORDS+; links/bold are passed as tokens and put
    back unchanged. Each rewrite must keep every number, link and keyword use, or the original stays.
    changed_from: an earlier, already humanized version; paragraphs it has word for word are left alone.
    """
    already = {m.group(3).strip() for m in _P_RE.finditer(changed_from)} if changed_from else set()
    candidates: dict[int, tuple[str, list[str], bool]] = {}   # match start -> (plain text, inline elements, is list item)
    for m in _P_RE.finditer(html):
        inner, is_item = m.group(3), m.group(2).lower() == "li"
        if vis.PLACEHOLDER_RE.search(inner) or inner.strip() in already:
            continue
        tokenised, kept = _tokenise(inner)
        if "<" in tokenised:
            continue  # other markup (br, img...): leave alone
        text = html_lib.unescape(tokenised).strip()
        if len(text.split()) >= (VOICE_MIN_ITEM_WORDS if is_item else VOICE_MIN_WORDS):
            candidates[m.start()] = (text, kept, is_item)
    ask = ask or (_ask_voice_sensitive if sensitive else _ask_voice)
    accepted: dict[int, str] = {}   # match start -> new inner HTML
    changes: list[str] = []
    starts = list(candidates)
    size = int(env_float("HUMANIZER_VOICE_BATCH", VOICE_BATCH, 1, 60))
    batches = [starts[b:b + size] for b in range(0, len(starts), size)]

    def run(batch: list[int]) -> dict[int, str]:
        # tokens: the words behind [L1]. Hidden, the model wrote them again ("Prompt versioning. Prompt versioning.").
        items = [{"id": s, "kind": "list item" if candidates[s][2] else "paragraph", "paragraph": candidates[s][0],
                  **({"tokens": {f"L{n}": _words_of(tag) for n, tag in enumerate(candidates[s][1], 1)}} if candidates[s][1] else {})}
                 for s in batch]
        return _rewrites(ask, items, keyword)

    # Batches are independent: send them together instead of waiting 15-50s for each in turn.
    def _restore_tokens(text: str, kept: list[str]) -> str:
        return _TOKEN_RE.sub(lambda t: kept[int(t.group(1)) - 1], text)

    with ThreadPoolExecutor(max_workers=max(1, min(parallel_calls(), len(batches) or 1))) as pool:
        results = list(pool.map(run, batches))
    for batch, by_id in zip(batches, results, strict=True):
        for s in batch:
            text, kept, _ = candidates[s]
            new = by_id.get(s, "")
            if (not _same_text(text, new) and _voice_ok(text, new, len(kept), keyword, sensitive)
                    and len(style.stutters(_shown(new, kept))) <= len(style.stutters(_shown(text, kept)))):
                accepted[s] = _restore_tokens(html_lib.escape(new, quote=False), kept)
                changes.append(f"[voice] {text[:50]} -> {new[:50]}")
    if not accepted:
        return html, []
    return _P_RE.sub(lambda m: m.group(1) + accepted[m.start()] + m.group(4) if m.start() in accepted else m.group(0),
                     html), changes


def _asker(prompt: str, keyword_note: str, intro: str, max_tokens: int):
    def ask(items_json: str, keyword: str) -> str | None:
        user = (f"Focus keyword ({keyword_note}): {keyword}\n\n" if keyword else "") + intro + "\n\n" + items_json
        return _ask_rewriter(prompt, user, max_tokens)
    return ask


_ask_voice = _asker(VOICE_PROMPT, "keep the phrase word for word",
                    "Rewrite each paragraph below following the rules.", 16000)
# Legal, tax, financial, medical or government topics: no first-person advice (style.SENSITIVE_VOICE_LINE).
VOICE_PROMPT_SENSITIVE = VOICE_PROMPT.replace(
    _VOICE_FIRST_PERSON,
    '4. Sound like an experienced professional talking to the reader ("you"). No first-person advice or opinions '
    '(never "I\'d...", "I would...", "I think...", "I recommend..."): this is a legal, tax, financial, medical or '
    "government topic, so say what the law, the court or the official rule says and what the reader can do.")
_ask_voice_sensitive = _asker(VOICE_PROMPT_SENSITIVE, "keep the phrase word for word",
                              "Rewrite each paragraph below following the rules.", 16000)
_ask_sentences = _asker(SYSTEM_PROMPT, "keep it wherever the original sentence has it",
                        "Rewrite each sentence below. Each item gives the sentence, the problem to remove and its "
                        "paragraph for context.", 6000)


_PIECES_RE = re.compile(r"(<[^>]+>)")
_QUOTED_RE = re.compile(r"(\"[^\"]*\"|“[^”]*”)")


def contract_html(html: str) -> str:
    """Contractions in paragraph and list text only: never in headings, tags, code or quoted examples."""
    def block(m: re.Match) -> str:
        pieces = _PIECES_RE.split(m.group(3))
        in_code = False
        for i, piece in enumerate(pieces):
            if piece.startswith("<"):
                low = piece.lower()
                in_code = low.startswith("<code") or (in_code and not low.startswith("</code"))
                continue
            if not in_code:
                parts = _QUOTED_RE.split(piece)
                pieces[i] = "".join(p if _QUOTED_RE.fullmatch(p) else style.contract(p) for p in parts)
        return m.group(1) + "".join(pieces) + m.group(4)

    return _P_RE.sub(block, html)


def humanize(pkg, keyword: str = "", rounds: int = 2, changed_from: str = "", sensitive: bool = False):
    """Package with machine-cadence sentences rewritten (up to `rounds` passes). Returns (pkg, changes).

    changed_from: the already humanized article this one was revised from; its unchanged paragraphs
    skip the voice rewrite (flagged sentences anywhere are still fixed).
    sensitive: a legal, tax, financial, medical or government topic: no rewrite may add first-person advice.
    """
    if not enabled():
        return pkg, []
    changes: list[str] = []
    html = contract_html(pkg.blog_html)
    if html != pkg.blog_html:
        changes.append("contractions applied")
    if voice_enabled():
        # Compare against the same contraction pass, so an untouched paragraph matches word for word.
        html, done = voice_html(html, keyword, changed_from=contract_html(changed_from) if changed_from else "",
                                sensitive=sensitive)
        if done:
            html = contract_html(html)
            changes += done
    for _ in range(rounds):
        html, done = humanize_html(html, keyword, sensitive=sensitive)
        changes += done
        if not done or len(style.ai_patterns(_body_paragraphs(html))) <= 1:
            break
    return (pkg.model_copy(update={"blog_html": html}) if changes else pkg), changes
