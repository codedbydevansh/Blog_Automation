import json
import logging
import os
import re
from ollama import chat
from pydantic import BaseModel, Field, ValidationError, field_validator

import design as design_mod
import seo
import style
import visuals as vis
from reliability import env_flag
from visuals import VisualDraft


logger = logging.getLogger("content-generator")

NO_EM_DASH_RULE = (
    "Never use em dashes (—) anywhere; use a comma, colon, period or parentheses instead."
)

# An em dash (or its HTML entities), or an en dash used as one between spaces.
# Only spaces/tabs around it are consumed, so line breaks survive.
_EM_DASH_RE = re.compile(
    r"[ \t]*(?:—|&mdash;|&#8212;|&#x2014;)[ \t]*|[ \t]+–[ \t]+", re.IGNORECASE
)


def strip_em_dashes(text: str) -> str:
    """Replace em dashes the model still wrote with a comma.

    Small local models do not reliably follow the prompt rule, so this runs on
    every generated field. A dash that opens a line or an HTML element is
    dropped rather than turned into a comma.
    """

    def repl(m: re.Match) -> str:
        before = text[: m.start()].rstrip(" \t")
        if not before or before[-1] in "\n>":
            return ""
        return "," if text[m.end() : m.end() + 1] in ("\r", "\n") else ", "

    out = _EM_DASH_RE.sub(repl, text)
    # "word, ." or "word, </p>" left by a trailing dash: drop the stray comma.
    return re.sub(r",[ \t]*(?=[.,;:!?]|</)", "", out)


# Non-breaking hyphens and odd spaces some models emit.
_ODD_CHARS = str.maketrans({"‑": "-", "‐": "-", " ": " ", " ": " ", " ": " "})


def normalize_model_text(text: str) -> str:
    """Every model reply's text goes through this: plain hyphens/spaces and no em dashes."""
    return strip_em_dashes(text.translate(_ODD_CHARS))


def _clean_plain(val: str, *, allow_html: bool = False) -> str:
    text = normalize_model_text(val.strip())
    if not text:
        raise ValueError("Field cannot be empty")
    if allow_html:
        return text
    text = re.sub(r"</?strong\b[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text).strip()
    if not text:
        raise ValueError("Social field cannot be empty")
    return text


def _count_words(html_str: str) -> int:
    text = " ".join(re.sub(r"<[^>]+>", " ", html_str).split())
    return len(re.findall(r"\b\w+\b", text))


class BlogDraft(BaseModel):
    blog_title: str = Field(..., description="Compelling, specific blog title")
    seo_title: str = Field(
        default="",
        description="Search engine title under 60 characters",
    )
    meta_description: str = Field(
        default="",
        description="Search engine meta description under 155 characters",
    )
    blog_html: str = Field(
        ...,
        description="The full article in clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>, <a>) without <h1> or ```",
    )
    lsi_keywords: list[str] = Field(
        default_factory=list,
        description="5-8 synonyms / related phrases of the focus keyword that the article actually uses",
    )
    focus_keyword: str = Field(
        default="",
        description="The 2-4 word focus keyword the article targets (the given one, or the best one you chose)",
    )
    image_alt: str = Field(
        default="",
        description="Alt text for the featured image, which is also the scene the image is drawn from: a "
        "concrete scene that shows the article's main idea at a glance, so someone who sees only the picture "
        "can tell the topic (the specific tool, task, problem or outcome, not a generic person at a laptop; no "
        "words or text in the scene; under 125 characters, focus keyword at most once, no 'image of')",
    )
    image_caption: str = Field(default="", description="One short, human caption for the featured image")
    visuals: list[VisualDraft] = Field(
        default_factory=list,
        description="Specs for the graphics marked [[visual:id]] in blog_html (tables go inline as HTML instead)",
    )

    @field_validator("blog_title", "blog_html")
    @classmethod
    def not_blank(cls, v: str) -> str:
        return _clean_plain(v, allow_html=True)

    @field_validator("seo_title", "meta_description")
    @classmethod
    def clean_seo(cls, v: str) -> str:
        return _clean_plain(v, allow_html=False) if v.strip() else ""


class SectionPlan(BaseModel):
    h2: str = Field(..., description="H2 heading text")
    h3: list[str] = Field(default_factory=list, description="Optional H3 sub-points under this H2")
    point: str = Field(default="", description="The one thing this section must get across")


class VisualPlan(BaseModel):
    kind: str = Field(..., description="'table' or a graphic: " + vis.KIND_HELP)
    purpose: str = Field(default="", description="What the reader grasps faster with this visual")
    after_h2: str = Field(default="", description="The H2 section it belongs in")


class AuthorityItem(BaseModel):
    kind: str = Field(..., description="'statute' (a section of an Act) or 'case' (a court decision)")
    name: str = Field(..., description="Act name, e.g. 'Hindu Marriage Act, 1955', or case name, e.g. 'Amardeep Singh v. Harveen Kaur'")
    cite: str = Field(default="", description="Statute: the section number, e.g. '13B'. Case: the year")
    point: str = Field(default="", description="What it decides or says, in one line, as the research pack states it")
    source_id: str = Field(default="", description="The research pack document id it comes from, e.g. 'S3'")


class ScopePlan(BaseModel):
    covers: list[str] = Field(default_factory=list, description="The laws the article covers, e.g. 'Hindu Marriage Act, 1955'")
    communities: list[str] = Field(default_factory=list, description="Religions or communities those laws apply to")
    states: list[str] = Field(default_factory=list, description="States or regions, or 'all of India'")
    not_covered: list[str] = Field(default_factory=list, description="Laws, communities or states the article leaves out")
    statement: str = Field(default="", description="One plain sentence for the reader saying what the article covers and leaves out")


class ArticlePlan(BaseModel):
    """Outline stage output: decided before drafting, so the draft has one search intent."""

    search_intent: str = Field(..., description="informational, how-to, comparison, commercial or opinion, plus a one-line description of what the searcher wants")
    focus_keyword: str = Field(..., description="2-4 word phrase the reader would type into Google")
    long_tail_keyword: str = Field(default="", description="A longer, more specific search phrase for the same intent")
    audience: str = Field(default="", description="Who the article is for")
    tone: str = Field(default="", description="How it should sound")
    angle: str = Field(default="", description="The honest point of view the article argues")
    sections: list[SectionPlan] = Field(default_factory=list, description="5-8 H2 sections in order, at least half phrased as the searcher's questions")
    visuals: list[VisualPlan] = Field(default_factory=list, description="2-5 visuals that genuinely aid understanding")
    # Legal topics only (PLAN.md step 3): filled from the research pack, checked by the quality gate.
    authorities: list[AuthorityItem] = Field(default_factory=list, description="Legal topics: every statute section and leading case the article must cover")
    scope: ScopePlan | None = Field(default=None, description="Legal topics: which laws, communities and states the article covers")


class SocialPosts(BaseModel):
    linkedin_post: str = Field(
        ...,
        description="Emoji hook, short paragraphs, 3-4 '✅ Label: detail' bullets, CTA with 👇, 4-5 hashtags. Plain text only.",
    )
    x_post: str = Field(
        ...,
        description="Question hook + emoji, 2-line setup, 1️⃣/2️⃣/3️⃣ points, 🧵 CTA. Plain text only, <260 chars.",
    )
    instagram_caption: str = Field(
        ...,
        description="Hook with ✍️✨, short context, ✅/❌ bullets, question CTA with 👇/🔗, 6-8 hashtags. Plain text only.",
    )

    @field_validator("linkedin_post", "x_post", "instagram_caption")
    @classmethod
    def plain_text(cls, v: str) -> str:
        return _clean_plain(v, allow_html=False)


class ContentPackage(BaseModel):
    blog_title: str
    seo_title: str
    meta_description: str
    estimated_ai_cost: str
    blog_html: str
    linkedin_post: str
    x_post: str
    instagram_caption: str
    # True when social generation returned nothing and template posts were
    # used instead; the quality evaluator flags these as generic.
    social_is_fallback: bool = False
    # SEO standard (src/seo.py). Defaults keep packages saved before it loadable.
    slug: str = ""
    lsi_keywords: list[str] = Field(default_factory=list)
    focus_keyword: str = ""
    image_alt: str = ""
    image_caption: str = ""
    # Graphic specs (visuals.VisualSpec dicts) for the [[visual:id]] placeholders in blog_html.
    visuals: list[dict] = Field(default_factory=list)
    # Outline stage output (ArticlePlan dict): search intent, keywords, audience/tone defaults, outline.
    plan: dict = Field(default_factory=dict)
    # Per-article look (design.pick_design): graphic colour theme, layouts, table style.
    design: dict = Field(default_factory=dict)


def social_posts_enabled() -> bool:
    """GENERATE_SOCIAL_POSTS (default off, TK-1524): LinkedIn / X / Instagram captions.

    Off: no caption call, the quality gate scores the blog alone, and no caption
    cells are written. On: everything works as before.
    """
    return env_flag("GENERATE_SOCIAL_POSTS", False)


def ollama_settings() -> dict:
    """Generation settings shared by the generator and the revision workflow."""
    return {
        "model": os.environ.get("OLLAMA_MODEL", "qwen3.5:4b"),
        "num_ctx": int(os.environ.get("OLLAMA_NUM_CTX", "8192")),
        "blog_predict": int(os.environ.get("OLLAMA_BLOG_NUM_PREDICT", "8192")),
        "social_predict": int(os.environ.get("OLLAMA_SOCIAL_NUM_PREDICT", "2048")),
        # The outline is a long JSON plan (sections, visuals, FAQs): 2048 tokens cut it off mid-string.
        "outline_predict": int(os.environ.get("OUTLINE_NUM_PREDICT", "6144")),
        "temperature": float(os.environ.get("OLLAMA_TEMPERATURE", "0.45")),
        "blog_temperature": float(os.environ.get("BLOG_TEMPERATURE", "0.85")),
        # Off by default: the draft is JSON wrapping HTML, and a penalty on repeated tokens also hits
        # <p> tags, JSON keys and the focus keyword. Try 0.2-0.3 and watch the SEO/keyword checks.
        "blog_frequency_penalty": float(os.environ.get("BLOG_FREQUENCY_PENALTY", "0")),
        "min_words": int(os.environ.get("OLLAMA_MIN_BLOG_WORDS", "400")),
    }


def plain_text(html_str: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html_str).split())


def count_words(html_str: str) -> int:
    return _count_words(html_str)


def trim_x_post(x_post: str) -> str:
    if len(x_post) <= 280:
        return x_post
    trimmed = x_post[:265].rsplit(" ", 1)[0].rstrip(".,;:-")
    return f"{trimmed} 🧵"


_DANGLING = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "of", "on", "or", "the",
             "to", "with", "your", "you", "is", "are", "that", "this", "their", "our"}


def _cut(text: str, limit: int) -> str:
    """Shorten without leaving a broken phrase.

    Prefer ending at the last full sentence that keeps at least 60% of the
    limit; otherwise cut at a word boundary and drop dangling words such as
    "in", "and", "the" so the text never ends mid-phrase.
    """
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    end = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if end >= int(limit * 0.6):
        return head[: end + 1]
    words = head.rsplit(" ", 1)[0].split()
    while len(words) > 3 and words[-1].lower().strip(",;:-") in _DANGLING:
        words.pop()
    return " ".join(words).rstrip(",;:-") or text[:limit]


def cut_meta(text: str, limit: int = seo.META_MAX_CHARS) -> str:
    """A meta description that fits and still reads as a finished sentence.

    A plain word cut left Bakshi's post 1280 ending "... evidence and realistic". When the
    text is too long and no full sentence fits, cut back to the last clause (comma, colon,
    semicolon or dash) that keeps at least META_MIN_CHARS, and close it with a full stop.
    """
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = _cut(text, limit - 1)          # room for the closing full stop
    if cut.endswith((".", "!", "?")):
        return cut
    ends = [cut.rfind(m) for m in (",", ":", ";", " - ", " – ")]
    end = max(ends)
    if end >= seo.META_MIN_CHARS:
        cut = cut[:end]
    words = cut.split()
    while len(words) > 3 and words[-1].lower().strip(",;:-–") in _DANGLING:
        words.pop()
    return " ".join(words).rstrip(",;:-– ") + "."


def finalize_seo_fields(blog: "BlogDraft", audience: str) -> tuple[str, str]:
    seo_title = _cut(blog.seo_title or blog.blog_title, seo.TITLE_MAX_CHARS)
    meta_description = cut_meta(
        blog.meta_description or f"Practical guide on {blog.blog_title} for {audience}."
    )
    return seo_title, meta_description


def primary_keyword(keywords: str, topic: str = "") -> str:
    parts = [k.strip() for k in re.split(r"[,;\n]", keywords or "") if k.strip()]
    return parts[0] if parts else topic.strip()


def post_slug(blog_title: str) -> str:
    """URL slug from the title (which starts with the focus keyword), sized so the URL stays under 115 chars."""
    return seo.make_slug(blog_title, max_chars=seo.slug_budget(seo.site_url()))


def blog_seo_rules(
    keywords: str, topic: str, internal_links: "list[dict] | None" = None, long_tail: str = "",
    grounded: bool = False,
) -> str:
    """The SEO standard as prompt rules, shared by first drafts and revisions.

    grounded: the article is written from a research pack, whose SOURCE RULES set the external links.
    """
    kw = primary_keyword(keywords, "")
    year = seo.current_year()
    if kw:
        focus = f"- Focus keyword: \"{kw}\". Return it in focus_keyword."
        shown = seo.display_keyword(kw)
        if shown != kw:
            # The keyword match ignores case; the reader does not (PLAN.md step 8).
            focus += (f" In the article, write it with its proper nouns capitalised: \"{shown}\" "
                      "(never \"india\", \"hindu\" or \"section 13b\" in lower case).")
    else:
        # No keyword in the sheet: pick one from the topic instead of using a long title as the "keyword".
        focus = (
            "- No focus keyword was given: choose the 2-4 word phrase a reader would type into Google to find "
            "this article (one clear search intent), use it as the focus keyword and return it in focus_keyword."
        )
    lines = [
        "SEO RULES (follow all, invisibly: the reader should never notice them):",
        focus,
        f"- blog_title: start with the focus keyword (within the first {seo.TITLE_KEYWORD_WITHIN_WORDS} words), "
        f"max {seo.TITLE_MAX_CHARS} characters and {seo.TITLE_MAX_WORDS} words; add one modifier when it fits "
        f"naturally (e.g. {year}, guide, checklist, best, tips). No keyword repetition.",
        f"- seo_title: same rules, max {seo.TITLE_MAX_CHARS} characters.",
        f"- meta_description: {seo.META_MIN_CHARS}-{seo.META_MAX_CHARS} characters, active voice, actionable, "
        "contains the focus keyword"
        + (f" and the long-tail phrase \"{long_tail}\" (or a close variant)" if long_tail else " and a long-tail variant")
        + ", and accurately summarises the article.",
        "- Headings: no <h1>. Use at least 4 <h2> sections; put the focus keyword in at least one <h2> and related "
        "terms in others; use <h3> for sub-points. Headings answer the reader's search intent.",
        f"- Use the focus keyword in the first {seo.KEYWORD_FIRST_WORDS} words, and say it naturally once more "
        f"in the final paragraph (the last {seo.KEYWORD_LAST_WORDS} words). Keep density natural "
        f"({seo.DENSITY_MIN * 100:.1f}-{seo.DENSITY_MAX * 100:.1f}%); never stuff it.",
        f"- Use at least {seo.MIN_KEYWORD_VARIATIONS} different synonyms / related phrases (LSI keywords) of the focus "
        "keyword, each written out word-for-word in the text, and list exactly those in lsi_keywords.",
        f"- Links: at least {seo.required_links(len(internal_links or []))} contextual <a href> links in total. Each "
        "sits inside a sentence, at the point where the linked topic comes up, on descriptive 2-6 word anchor text "
        "(never 'click here' or 'read more'); every anchor different; spread across the article "
        f"(max {seo.MAX_LINKS_PER_BLOCK} per paragraph). Never add a 'further reading' or 'for more on' "
        "paragraph or list of links.",
        ("- External: link the research-pack sources as the SOURCE RULES say, and no other external pages."
         if grounded else
         f"- External: {seo.EXTERNAL_LINKS[0]}-{seo.EXTERNAL_LINKS[1]} links to trusted, authoritative sources "
         "(official documentation, standards bodies such as OWASP or NIST, government or research sites, major "
         "publications), placed where you rely on them. Link the specific page that supports the sentence, never "
         "a site's bare home page; only use URLs you are certain exist (when a verified list is given below, "
         "use those exact URLs)."),
        FIGURES_RULE,
        "- Image: write image_alt, the scene the featured image is drawn from. It must show the article's main "
        "idea at a glance to someone who has not read it: the specific tool, task, problem or outcome the focus "
        "keyword names, shown through objects, actions and setting, not a generic person at a laptop, and with "
        "no words, signs or screen text in it. Under 125 characters, focus keyword at most once. Also write a "
        "short image_caption.",
    ]
    if internal_links:
        lines.append(
            f"- Internal: link {min(seo.INTERNAL_LINKS[0], len(internal_links))}-"
            f"{min(seo.INTERNAL_LINKS[1], len(internal_links))} of these related posts from this site, each where "
            "its topic comes up in the text, using the exact URL. Do not invent other URLs on this site:"
        )
        lines += [f"  * {link['title']}: {link['url']}" for link in internal_links]
    else:
        lines.append("- Internal: no related pages are available; do not invent links to this site.")
    import legal_checks

    legal = legal_checks.writing_rules(f"{topic} {keywords}", links=not grounded)
    if legal:
        lines.append(legal)
    return "\n".join(lines)


# Audit row 96: the draft stated statistics with no source, and its chart was dropped for them.
FIGURES_RULE = (
    "- Figures: every statistic, percentage, price, cost range, count or time saving you state must come from "
    "the notes given above or carry a link, in the same sentence, to the trusted source that publishes it. "
    "Without one, say it in words ('most small firms', 'within a few weeks'), never with a number you made up "
    "or estimated. A figure you cannot source is worse than no figure."
)


def _site_hosts() -> tuple[str, str]:
    """(the client's site, the WordPress site drafts are stored on when it is another one)."""
    site_host = seo.link_host()   # the client's site while a client's article is written (TK-1526)
    # A client's article never links to the WordPress site its draft is stored on (a shared test site).
    return site_host, (seo.site_host() if site_host != seo.site_host() else "")


def site_pages(html: str, internal_links: "list[dict] | None" = None) -> set[str]:
    """The pages on the site an article may link to (normalised): the prompt's shortlist plus every page
    the client's link pool knows (its pages, posts, published blogs, home page)."""
    import link_pool

    site_host, _ = _site_hosts()
    allowed = {seo.normalize_url(link["url"]) for link in internal_links or []}
    if site_host and any(seo.host_of(h) == site_host for h in re.findall(r'href="([^"]+)"', html)):
        allowed |= link_pool.known_urls()   # read only when the article links to the site
    return allowed


def finalize_links(html: str, internal_links: "list[dict] | None" = None, *, unwrap_invented: bool = True) -> str:
    """Remove links to the draft-storage site, and (unwrap_invented) internal links the model invented:
    URLs on this site that are not real pages. The anchor words stay in the text; only the <a> goes.

    Writing and revisions pass unwrap_invented=False, so the quality gate sees an invented link and fails
    it ("Links verified", unverified_links); the runner unwraps whatever is left after the gate.
    """
    site_host, draft_host = _site_hosts()
    allowed = site_pages(html, internal_links) if unwrap_invented else set()

    def keep(href: str) -> bool:
        host = seo.host_of(href)
        if not host or (draft_host and host == draft_host):
            return False
        if unwrap_invented and site_host and host == site_host:
            return seo.normalize_url(href) in allowed
        return True

    html, removed = seo.unwrap_links(html, keep)
    if removed:
        logger.warning("Removed %d internal link(s) to pages not on the site: %s", len(removed), ", ".join(h[:80] for h in removed[:5]))
    return html


def unverified_links(html: str, internal_links: "list[dict] | None" = None, pack: "dict | None" = None) -> list[str]:
    """Links the article may not have: an internal URL that is not a real page on the site, and (when the
    article is written from a research pack) an external URL that is not one of the pack's sources."""
    import grounding

    site_host, draft_host = _site_hosts()
    pages = site_pages(html, internal_links)
    sources = grounding.allowed_external(pack) if pack else None
    out: list[str] = []
    for href in dict.fromkeys(link["href"] for link in seo.extract_links(html)):
        host = seo.host_of(href)
        if not host:
            continue
        if host in (site_host, draft_host):
            if host == draft_host or seo.normalize_url(href) not in pages:
                out.append(f"{href} (not a page on this site)")
        elif sources is not None and grounding.url_key(href) not in sources:
            out.append(f"{href} (not one of the research sources)")
    return out


SOCIAL_SYSTEM_PROMPT = (
    "You are a social media strategist. Output plain text only, zero HTML tags or ```.\n"
    f"{NO_EM_DASH_RULE}\n"
    "Sound like a real person sharing something they believe, not a brand account: one specific insight or "
    "example from the article, an honest opinion, contractions, varied sentence length. "
    f"Never use: {style.banned_phrase_list(15)}.\n"
    "- linkedin_post: emoji hook, short paragraphs, 3-4 '✅ Label: detail' bullets, '👇' CTA, 4-5 hashtags.\n"
    "- x_post: question hook + emoji, 2-line setup, 1️⃣/2️⃣/3️⃣ points, '🧵' CTA, under 260 chars.\n"
    "- instagram_caption: hook with '✍️✨', 1-2 short paragraphs, '✅'/'❌' bullets, question CTA with '👇'/'🔗', 6-8 hashtags."
)


def _reply_text(resp) -> str:
    return ((resp.message.content or "") or (getattr(resp.message, "thinking", None) or "")).strip()


def _ask_ollama(
    model: str,
    system: str,
    user: str,
    schema: dict,
    opts: dict,
    extra_instruction: str = "",
) -> str | None:
    """Generation call routed by LLM_PROVIDER (ollama / openrouter / auto with fallback)."""
    from llm_client import call_with_fallback, openrouter_chat, openrouter_model

    prompt_user = f"{user}\n\n{extra_instruction}".strip() if extra_instruction else user
    return call_with_fallback(
        "generator",
        {
            "ollama": lambda: _ask_ollama_local(model, system, user, schema, opts, extra_instruction),
            "openrouter": lambda: openrouter_chat(
                system,
                prompt_user,
                schema,
                model=openrouter_model("generator"),
                temperature=opts.get("temperature", 0.45),
                max_tokens=int(opts.get("num_predict", 8192)),
                schema_name=str(schema.get("title", "response")),
                frequency_penalty=opts.get("frequency_penalty"),
            ),
        },
    )


def _ollama_chat(model: str, **kwargs):
    """ollama.chat that records model and token usage for the execution log."""
    from llm_client import record_usage

    resp = chat(model=model, **kwargs)
    record_usage(
        "ollama",
        str(getattr(resp, "model", "") or model),
        int(getattr(resp, "prompt_eval_count", 0) or 0),
        int(getattr(resp, "eval_count", 0) or 0),
        0.0,
    )
    return resp


def _ask_ollama_local(
    model: str,
    system: str,
    user: str,
    schema: dict,
    opts: dict,
    extra_instruction: str = "",
) -> str | None:
    prompt_user = f"{user}\n\n{extra_instruction}".strip() if extra_instruction else user
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt_user}]
    text = _reply_text(_ollama_chat(model, messages=messages, format=schema, options=opts))
    if text:
        return text

    retry_opts = {
        **opts,
        "num_predict": max(opts["num_predict"], 4096),
        "temperature": min(opts["temperature"] + 0.15, 0.9),
    }
    retry_msgs = [
        messages[0],
        {"role": "user", "content": f"{prompt_user}\n\nReturn ONLY valid JSON matching the required fields."},
    ]
    return _reply_text(_ollama_chat(model, messages=retry_msgs, format="json", options=retry_opts)) or None


def _fallback_social(title: str, keywords: str) -> SocialPosts:
    tag = re.sub(r"[^A-Za-z0-9]", "", keywords.split(",")[0].title()) or "Content"
    return SocialPosts(
        linkedin_post=f"🚀 {title}\n\n✅ Key takeaway: Practical steps you can apply right away.\n\nRead the full guide 👇\n\n#{tag} #Guide #Tips #Workflow",
        x_post=f"💡 {title}\n\n1️⃣ Practical breakdown\n2️⃣ Real examples\n3️⃣ Actionable next steps\n\nFull post 🧵",
        instagram_caption=f"✍️✨ {title}\n\nPractical tips and clear takeaways for your next step.\n\n✅ Simple steps you can start today\n\nWhich part stood out most to you? 👇\n\n#{tag} #Tips #Guide #Productivity #Learning #Creators #Growth",
    )


SOCIAL_FIELDS = ("linkedin_post", "x_post", "instagram_caption")

# A backslash escape: valid JSON ones are kept, any other is a stray backslash.
_ESCAPE_RE = re.compile(r'\\(u[0-9a-fA-F]{4}|["\\/bfnrt]|.?)', re.DOTALL)

SOCIAL_RETRY_INSTRUCTION = (
    "Return ONLY one JSON object with all three non-empty string fields: "
    "linkedin_post, x_post and instagram_caption. Use no backslash escapes other than \\n and \\\"."
)


def _repair_escapes(text: str) -> str:
    """Drop stray backslashes (e.g. before an emoji or apostrophe) that make JSON invalid."""

    def repl(m: re.Match) -> str:
        esc = m.group(1)
        if esc and (esc[0] in '"\\/bfnrt' or len(esc) == 5):
            return m.group(0)
        return esc

    return _ESCAPE_RE.sub(repl, text)


def parse_social_fields(raw: str | None) -> dict[str, str]:
    """Best-effort parse of a social-posts reply.

    Tolerates code fences, text around the JSON object, stray backslash
    escapes and raw newlines inside strings. Returns only the fields that are
    present and usable, so a reply missing one post still yields the others.
    """
    if not raw:
        return {}
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return {}
    text = raw[start : end + 1]
    data = None
    for candidate in (text, _repair_escapes(text)):
        try:
            data = json.loads(candidate, strict=False)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(data, dict):
        return {}
    fields: dict[str, str] = {}
    for name in SOCIAL_FIELDS:
        value = data.get(name)
        if not isinstance(value, str):
            continue
        try:
            fields[name] = _clean_plain(value)
        except ValueError:
            continue
    return fields


def ask_social_fields(model: str, system: str, user: str, opts: dict) -> dict[str, str]:
    """Ask for the three social posts, retrying the social call once if any is missing.

    Only this call is retried, so a bad social reply never throws away a blog
    that was already written. The result may still be incomplete; callers fill
    the gaps.
    """
    schema = SocialPosts.model_json_schema()
    fields = parse_social_fields(_ask_ollama(model=model, system=system, user=user, schema=schema, opts=opts))
    missing = [f for f in SOCIAL_FIELDS if f not in fields]
    if missing:
        logger.warning("Social posts reply unusable or missing %s; retrying social call once", ", ".join(missing))
        retry = parse_social_fields(
            _ask_ollama(
                model=model,
                system=system,
                user=user,
                schema=schema,
                opts={**opts, "temperature": max(float(opts.get("temperature", 0.45)) - 0.1, 0.2)},
                extra_instruction=SOCIAL_RETRY_INSTRUCTION,
            )
        )
        fields = {**fields, **retry}
    return fields


PLAN_SYSTEM_PROMPT = (
    "You are a senior content strategist planning one blog article before it is written.\n"
    "Decide, for ONE clear search intent:\n"
    "- search_intent: the type (informational, how-to, comparison, commercial, opinion) and what the searcher wants.\n"
    "- focus_keyword: keep the given keyword if there is one; otherwise the 2-4 word phrase a reader would type "
    "into Google to find this article.\n"
    "- long_tail_keyword: a longer, more specific phrase with the same intent.\n"
    "- audience and tone: keep the given ones; if missing, infer the most likely reader and a fitting tone from the topic.\n"
    "- angle: the honest, specific point of view the article will argue (not a neutral summary).\n"
    "- sections: 5-8 H2 sections that answer the query's sub-questions (the follow-up questions a searcher "
    "would ask next) in a logical order. Phrase at least half of the H2s as those questions (\"What is X?\", "
    "\"How does X work?\", \"How do I ...?\"). A section about steps, methods or options lists each one as a "
    "numbered H3 (\"1. ...\", \"2. ...\"). Include an FAQs section of 3-4 H3 questions before the final "
    "next-steps section. Headings are specific and scannable; the focus keyword appears in at least one H2.\n"
    f"- visuals: {vis.MIN_VISUALS}-{vis.MAX_GRAPHICS} visuals, about one for every second section, ONLY where they make information easier to grasp. Choose the kind "
    "that fits the content: 'table' (comparisons, specifications, summaries), 'flow' (ordered process, 3-7 steps), "
    "'timeline' (phases or time slots), 'checklist' (things to do or check), 'comparison' (two sides: before/after, "
    "myth/fact, do/don't), 'cards' (2-6 key points or habits), 'rating' (2-8 items on a 1-5 scale, an editorial "
    "judgement, never invented measurements), 'bar' (2-8 amounts compared: fees, limits, durations, costs), "
    "'donut' (2-6 shares of one whole), 'stats' (2-4 key figures the reader must remember). Look at what each "
    "section actually explains and pick the kind that shows it best: numbers and amounts -> bar or stats; parts of "
    "a whole -> donut; steps -> flow; dates or stages -> timeline; who/what qualifies -> cards or table; options "
    "side by side -> table or comparison. Plan a data graphic (bar, donut, stats) only where the article will state "
    "those exact figures and they are well established (laws, official rates, published figures); never for "
    "guesses. Use different kinds within one article. No decorative visuals.\n"
    "Return JSON only."
)

LEGAL_PLAN_RULES = (
    "\nThis is a LEGAL topic. Also fill, from the research pack only (never from memory):\n"
    "- authorities: the checklist the article must cover: every statute section the pack gives for the topic "
    "(kind 'statute', name = the Act, cite = the section) and every leading court decision in the pack, Supreme "
    "Court first (kind 'case', name = 'A v. B', cite = the year). point = what it says or decided, as the pack "
    "states it; source_id = the document id. Credit each rule to where it comes from: a time limit or waiver a "
    "court laid down belongs to that case, not to the Act.\n"
    "- scope: which personal laws or Acts the article covers (covers), which religions or communities they apply "
    "to (communities), which states (states), and what it leaves out (not_covered), e.g. other personal laws or a "
    "state's own code. statement = one plain sentence telling the reader the scope. A title that says 'in India' "
    "must either cover every law that applies in India or say plainly which ones it covers.\n"
    "Plan a section for the leading cases and keep the scope statement near the start."
)


def plan_article(
    topic: str, audience: str, tone: str, keywords: str, model: str, opts: dict, variety: str = "",
    brief: str = "", experience: str = "", research: str = "", pack: "dict | None" = None,
) -> "ArticlePlan | None":
    """Outline stage. Returns None when the plan cannot be produced; drafting then works from the brief alone.

    brief: the topic planner's brief for the row (search intent, outline, brand voice), if any.
    experience: the site owner's first-hand material (sheet column U); the angle and sections use it.
    research: grounding.prompt_block() of the research pack; sections are planned around what it covers.
    pack: the research pack. For a legal topic the plan must carry an authorities checklist and a scope taken
    from it; the outline is asked twice, then research.ResearchError ("needs research") stops the row.
    """
    user = (
        (f"{research}\nPlan sections the research pack can support; leave out what it does not cover.\n\n"
         if research else "")
        + f"Topic: {topic or '(none: infer it from the keywords)'}\n"
        f"Audience: {audience or '(not given: infer)'}\nTone: {tone or '(not given: infer)'}\n"
        f"Keywords: {keywords or '(none given: choose)'}"
        + (f"\n\n{brief}" if brief else "")
        + (f"\n\n{style.experience_block(experience)}\nBase the angle on this material and give it a "
           "section where it fits." if experience.strip() else "")
        + (f"\n\n{variety}" if variety else "")
    )
    legal = "legal" in ((pack or {}).get("categories") or [])
    if not legal:
        plan = _outline(model, PLAN_SYSTEM_PROMPT, user, opts)
        if plan is None:
            return None
    else:
        plan, missing = None, []
        for _ in range(2):
            note = (f"\n\nYour last outline had no {' or '.join(missing)}. Fill it from the research pack."
                    if missing else "")
            plan = _outline(model, PLAN_SYSTEM_PROMPT + LEGAL_PLAN_RULES, user + note, opts)
            if plan is None:
                continue
            plan = _with_checklist(plan, pack)
            missing = [m for m, ok in (("authorities checklist", plan.authorities),
                                       ("scope", plan.scope and plan.scope.covers)) if not ok]
            if not missing:
                break
        if plan is None or missing:
            from research import ResearchError

            what = (f"has no {' or '.join(missing)} from the research pack (statute sections and leading cases)"
                    if plan is not None else "could not be produced")
            raise ResearchError(f"Needs research: the outline of a legal post {what}, so it was not written.",
                                details=missing or ["outline"])
    # Plan text feeds the draft prompt and the report: same no-em-dash rule as the article.
    plan = plan.model_copy(
        update={
            k: normalize_model_text(getattr(plan, k))
            for k in ("search_intent", "focus_keyword", "long_tail_keyword", "audience", "tone", "angle")
        }
    )
    given = primary_keyword(keywords, "")
    if given:  # a keyword from the sheet always wins
        plan = plan.model_copy(update={"focus_keyword": given})
    return plan.model_copy(
        update={
            "audience": audience or plan.audience or "general readers interested in the topic",
            "tone": tone or plan.tone or "clear, friendly and practical",
        }
    )


def _outline(model: str, system: str, user: str, opts: dict) -> "ArticlePlan | None":
    """The outline, asked for a second time when the first reply is cut off or empty."""
    return _one_outline(model, system, user, opts, "asking once more") or _one_outline(
        model, system, user, opts, "drafting from the brief alone")


def _one_outline(model: str, system: str, user: str, opts: dict, then: str) -> "ArticlePlan | None":
    try:
        raw = _ask_ollama(model=model, system=system, user=user, schema=ArticlePlan.model_json_schema(), opts=opts)
        plan = ArticlePlan.model_validate_json(raw or "")
    except (ValidationError, ValueError) as exc:
        logger.warning("Outline stage failed (%s); %s", " ".join(str(exc).split())[:160], then)
        return None
    if not plan.focus_keyword.strip() or not plan.sections:
        logger.warning("Outline stage returned no keyword or sections; %s", then)
        return None
    return plan


def _with_checklist(plan: "ArticlePlan", pack: "dict | None") -> "ArticlePlan":
    """The checklist kept to what the pack holds, plus every Supreme Court judgment the pack found."""
    import authorities

    items = authorities.complete_checklist([a.model_dump() for a in plan.authorities], pack)
    scope = plan.scope
    if scope is not None:
        scope = scope.model_copy(update={
            "covers": [normalize_model_text(c) for c in scope.covers if c.strip()],
            "not_covered": [normalize_model_text(c) for c in scope.not_covered if c.strip()],
            "statement": normalize_model_text(scope.statement)})
    return plan.model_copy(update={"authorities": [AuthorityItem(**i) for i in items], "scope": scope})


def outline_block(plan: "ArticlePlan") -> str:
    lines = [
        "OUTLINE (follow it; improve wording, not structure):",
        f"- Search intent: {plan.search_intent}",
        f"- Angle: {plan.angle}" if plan.angle else "",
        f"- Long-tail keyword: {plan.long_tail_keyword}" if plan.long_tail_keyword else "",
    ]
    for s in plan.sections:
        lines.append(f"- H2: {s.h2}" + (f"  ({s.point})" if s.point else ""))
        lines += [f"    - H3: {h}" for h in s.h3]
    for v in plan.visuals:
        lines.append(f"- Visual ({v.kind}) in '{v.after_h2}': {v.purpose}")
    if plan.authorities or plan.scope:
        import authorities

        lines += authorities.checklist_lines([a.model_dump() for a in plan.authorities],
                                             plan.scope.model_dump() if plan.scope else None)
    return "\n".join(line for line in lines if line)


def visual_rules() -> str:
    return (
        f"VISUALS (only where they make the content easier to grasp, never decoration; at least {vis.MIN_VISUALS} per "
        "article, about one for every second section):\n"
        "- Tables: write them inline as HTML <table> with a header row (<thead><tr><th>...</th></tr></thead>) and "
        "<tbody>. Use them for comparisons, specifications and summaries. Lead into each table or graphic with "
        "a sentence that makes a point it supports (\"Secondary sales are usually quickest, but they need board "
        "approval.\"), never a sentence about the visual itself (\"The table below shows...\", \"Side by side, the "
        "table...\").\n"
        "- Graphics: put a placeholder paragraph <p>[[visual:ID]]</p> exactly where the graphic belongs, and add "
        "its spec to `visuals` with the same id. Kinds (items are label + one short detail line): "
        "'flow' = 3-7 ordered steps; 'timeline' = 3-7 phases, label is the time or phase (e.g. 'Week 1'); "
        "'checklist' = 3-8 things to do or check, detail says why; 'comparison' = 2-7 rows, columns holds the two "
        "headings (e.g. ['Myth', 'Fact']), label is the left cell and detail the right cell; 'cards' = 2-6 key "
        "points; 'rating' = 2-8 items each scored 1-5 in value with a scale_label (editorial judgement, never "
        "invented data).\n"
        "  Data graphics: 'bar' = 2-8 items, label + value (a number) + unit (e.g. '%', 'days', '₹'), to compare "
        "amounts; 'donut' = 2-6 items, label + value, the parts of one whole; 'stats' = 2-4 items, label is the "
        "figure exactly as written in the article (e.g. '60 days', '₹10,000') and detail says what it means. "
        "Every number in a data graphic MUST also be written in the article text, and must be a well-established "
        "figure (statute, official rate, published data); give its origin in `source`. A data graphic with a "
        "number that is not in the text is dropped. No figures you are unsure of: use a text graphic instead.\n"
        "  Pick the kind that fits what the section explains, and use different kinds within one article. "
        "Each graphic needs a title, alt_text describing what it shows (under 125 characters, no keyword "
        "stuffing), a short caption, and filename words starting with the focus keyword.\n"
        f"- Use at most {vis.MAX_GRAPHICS} graphics. Refer to each visual in the text so it adds to the argument."
    )


def generate_content_package(
    topic: str,
    audience: str,
    tone: str,
    keywords: str,
    internal_links: "list[dict] | None" = None,
    brief: str = "",
    experience: str = "",
    research: "dict | None" = None,
) -> ContentPackage:
    """internal_links: published posts/pages on the site ([{"title", "url"}]) the article may link to.

    brief: the topic planner's brief (topic_planner.brief_text) when the row was planned from the website.
    experience: the site owner's first-hand results, data and opinions (sheet column U), if any.
    research: the research pack (research.ResearchPack.to_dict()); facts come only from it.
    """
    import grounding

    research_text = grounding.prompt_block(research) if research else ""
    cfg = ollama_settings()
    model = cfg["model"]
    num_ctx = cfg["num_ctx"]
    blog_predict = cfg["blog_predict"]
    social_predict = cfg["social_predict"]
    temp = cfg["temperature"]
    estimated_ai_cost = os.environ.get("ESTIMATED_AI_COST", "$0.00 (Local Ollama)")
    min_words = cfg["min_words"]

    # -- per-article look: differs from recent posts (theme, layouts, table style and format) -------
    history = design_mod.load_history()
    design = design_mod.pick_design(history)
    variety = design_mod.variety_block(design, history)

    # -- stage: outline (search intent, keyword, audience/tone defaults, sections, visuals) ----------
    plan = plan_article(
        topic, audience, tone, keywords, model,
        {"num_ctx": num_ctx, "num_predict": ollama_settings()["outline_predict"], "temperature": max(temp - 0.15, 0.2)},
        variety,
        brief,
        experience,
        research_text,
        pack=research,
    )
    if plan is not None:
        keywords = keywords or plan.focus_keyword
        audience = plan.audience
        tone = plan.tone
    topic = topic or keywords
    audience = audience or "general readers interested in the topic"
    tone = tone or "clear, friendly and practical"

    # -- stage: draft ------------------------------------------------------------------------------
    import legal_checks

    # Legal, tax, financial, medical or government: no first-person advice ("I'd file...").
    sensitive = bool(research and research.get("sensitive")) or legal_checks.is_legal(f"{topic} {keywords}")
    rules = blog_seo_rules(keywords, topic, internal_links, plan.long_tail_keyword if plan else "",
                           grounded=bool(research))
    blog_system = (
        "You are an experienced practitioner and professional blog writer. You write well-structured, scannable "
        "blog posts that explain things clearly to a smart reader, and you have opinions.\n"
        f"Format: {style.length_rule()}; clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>, "
        "<strong>, <a href>, <table>, <code>) with no <h1> or ```. "
        "The blog_title is the page's only H1. Cover one clear search intent; include concrete examples, "
        "actionable fixes and a strong takeaway. Correct grammar, readable sentences, original wording "
        "(never copy or closely paraphrase existing articles).\n"
        f"{NO_EM_DASH_RULE}\n{style.voice_rules(sensitive)}\n{style.structure_rules()}\n{rules}\n{visual_rules()}"
    )
    blog_user = (
        (f"{research_text}\n\n" if research_text else "")
        + f"Topic: {topic}\nAudience: {audience}\nTone: {tone}\nKeywords: {keywords or '(none given)'}\n"
        + (f"\n{outline_block(plan)}\n\n" if plan else (f"\n{brief}\n\n" if brief else ""))
        + (f"\n{style.experience_block(experience)}\n\n" if experience.strip() else "")
        + f"\n{variety}\n\n"
        + "Write blog_title, seo_title, meta_description, blog_html, lsi_keywords, focus_keyword, "
        "image_alt, image_caption and visuals."
    )

    blog_raw = _ask_ollama(
        model=model,
        system=blog_system,
        user=blog_user,
        schema=BlogDraft.model_json_schema(),
        # Drafting runs warmer than planning/judging: predictable word choice is what AI detectors flag.
        opts={"num_ctx": num_ctx, "num_predict": blog_predict, "temperature": cfg["blog_temperature"],
              **({"frequency_penalty": cfg["blog_frequency_penalty"]} if cfg["blog_frequency_penalty"] else {})},
    )
    if not blog_raw:
        raise ValueError("Ollama returned empty output on both schema and JSON retry for blog.")

    try:
        blog = BlogDraft.model_validate_json(blog_raw)
    except ValidationError:
        retry_opts = {
            "num_ctx": max(num_ctx, 8192),
            "num_predict": max(blog_predict, 8192),
            "temperature": max(temp - 0.1, 0.2),
        }
        blog_raw_retry = _ask_ollama(
            model=model,
            system=(
                "You are a senior editorial writer. Output ONLY valid, complete JSON.\n"
                f"Keep the article concise (~{style.length_range()[0]:,} words) in clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>, <a href>) "
                "with no <h1> or ```.\n"
                f"{NO_EM_DASH_RULE}\n{rules}"
            ),
            user=blog_user,
            schema=BlogDraft.model_json_schema(),
            opts=retry_opts,
            extra_instruction="Ensure all JSON strings and HTML tags are cleanly closed before finishing.",
        )
        if not blog_raw_retry:
            raise
        blog = BlogDraft.model_validate_json(blog_raw_retry)

    words = _count_words(blog.blog_html)
    if words < min_words:
        len_retry_opts = {
            "num_ctx": max(num_ctx, 8192),
            "num_predict": max(blog_predict, 8192),
            "temperature": max(temp, 0.5),
        }
        blog_raw_len_retry = _ask_ollama(
            model=model,
            system=(
                f"{blog_system}\n"
                "CRITICAL: Write a full, detailed article rather than a short summary or outline. "
                "Include at least 5 <h2> sections with multiple <p> paragraphs and bullet lists."
            ),
            user=blog_user,
            schema=BlogDraft.model_json_schema(),
            opts=len_retry_opts,
            extra_instruction=f"Write at least {max(style.length_range()[0], min_words)} words of HTML content.",
        )
        if blog_raw_len_retry:
            blog = BlogDraft.model_validate_json(blog_raw_len_retry)
            words = _count_words(blog.blog_html)

    if words < min_words:
        raise ValueError(f"Generated blog_html too short ({words} words); expected {style.length_rule()}.")

    # Invented links stay for the quality gate to fail; the runner unwraps what is left after it.
    html = finalize_links(blog.blog_html, internal_links, unwrap_invented=False)
    html, visual_specs = settle_visuals(html, blog.visuals)
    blog = blog.model_copy(update={"blog_html": html})
    article_text = plain_text(vis.strip_placeholders(blog.blog_html))
    seo_title, meta_description = finalize_seo_fields(blog, audience)

    social_fields = {f: "" for f in SOCIAL_FIELDS}
    social_is_fallback = False
    if social_posts_enabled():
        fields = ask_social_fields(
            model=model,
            system=SOCIAL_SYSTEM_PROMPT,
            user=(
                f"Title: {blog.blog_title}\nAudience: {audience}\nTone: {tone}\n"
                f"Summary: {article_text[:1500]}\nGenerate linkedin_post, x_post, and instagram_caption."
            ),
            opts={"num_ctx": num_ctx, "num_predict": social_predict, "temperature": temp},
        )
        missing = [f for f in SOCIAL_FIELDS if f not in fields]
        # Template posts fill any gap; the flag makes the quality gate treat them as generic.
        social_is_fallback = bool(missing)
        if missing:
            logger.warning("Using template text for social field(s): %s", ", ".join(missing))
            fallback = _fallback_social(blog.blog_title, keywords)
            fields.update({f: getattr(fallback, f) for f in missing})
        social = SocialPosts(**fields)
        social_fields = {
            "linkedin_post": social.linkedin_post,
            "x_post": trim_x_post(social.x_post),
            "instagram_caption": social.instagram_caption,
        }

    design_mod.record(design, [v.get("kind", "") for v in visual_specs])
    return ContentPackage(
        blog_title=blog.blog_title,
        seo_title=seo_title,
        meta_description=meta_description,
        estimated_ai_cost=estimated_ai_cost,
        blog_html=blog.blog_html,
        **social_fields,
        social_is_fallback=social_is_fallback,
        slug=post_slug(blog.blog_title),
        lsi_keywords=clean_lsi(blog.lsi_keywords),
        **image_and_keyword_fields(blog, keywords, topic),
        visuals=visual_specs,
        plan=plan.model_dump() if plan else {"audience": audience, "tone": tone},
        design=design,
    )


def settle_visuals(html: str, drafts) -> tuple[str, list[dict]]:
    """Keep graphics that can be drawn and have a placeholder; drop the rest and their placeholders."""
    specs = vis.usable_specs(drafts)
    placed = set(vis.placeholder_ids(html))
    # A chart may only show figures the article itself states (and the quality judge checks).
    # A revision that changed the numbers: take the article's new figures for the chart when
    # each one can be read unambiguously (TK-1580); otherwise the chart is dropped.
    for i, spec in enumerate(specs):
        if spec.id in placed and not vis.data_backed(spec, html):
            fixed = vis.rederive(spec, html)
            if fixed is not None:
                logger.info("Data graphic %s: numbers updated to match the article (%s -> %s)", spec.id,
                            sorted(vis.spec_numbers(spec)), sorted(vis.spec_numbers(fixed)))
                specs[i] = fixed
    unbacked = [s.id for s in specs if not vis.data_backed(s, html) or not vis.limits_in_context(s, html)]
    if unbacked:
        logger.info("Data graphic(s) with numbers not stated in the article dropped: %s", ", ".join(unbacked))
    kept = [s for s in specs if s.id in placed and s.id not in unbacked]
    dropped = [s.id for s in specs if s.id not in placed]
    if dropped:
        logger.info("Graphic spec(s) without a placeholder dropped: %s", ", ".join(dropped))
    kept_ids = {s.id for s in kept}
    # Placeholders with no usable spec are removed now, so nothing half-made reaches review.
    html = vis.insert_figures(html, {i: f"[[visual:{i}]]" for i in kept_ids})
    html = re.sub(r"(?<!<p>)\[\[visual:([a-z0-9_-]+)\]\]", r"<p>[[visual:\1]]</p>", html)
    return html, [s.model_dump() for s in kept]


def image_and_keyword_fields(blog: "BlogDraft", keywords: str, topic: str) -> dict:
    """focus_keyword (sheet value wins; else the model's choice; else the topic) and image text."""
    focus = primary_keyword(keywords, "") or " ".join(blog.focus_keyword.split())[:60] or topic.strip()
    def plain(text: str, limit: int) -> str:
        try:
            return _cut(_clean_plain(text), limit)
        except ValueError:  # empty once tags are stripped
            return ""

    return {
        "focus_keyword": focus,
        "image_alt": plain(blog.image_alt, 125),
        "image_caption": plain(blog.image_caption, 160),
    }


def clean_lsi(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items or []:
        text = " ".join(str(item).split())[:60]
        if text and text.lower() not in {o.lower() for o in out}:
            out.append(text)
    return out[:10]