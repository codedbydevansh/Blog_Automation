import os
import re
from ollama import chat
from pydantic import BaseModel, Field, ValidationError, field_validator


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


def _clean_plain(val: str, *, allow_html: bool = False) -> str:
    text = strip_em_dashes(val.strip())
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
        description="800-1,200 word article in clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>) without <h1> or ```",
    )

    @field_validator("blog_title", "blog_html")
    @classmethod
    def not_blank(cls, v: str) -> str:
        return _clean_plain(v, allow_html=True)

    @field_validator("seo_title", "meta_description")
    @classmethod
    def clean_seo(cls, v: str) -> str:
        return _clean_plain(v, allow_html=False) if v.strip() else ""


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


def ollama_settings() -> dict:
    """Generation settings shared by the generator and the revision workflow."""
    return {
        "model": os.environ.get("OLLAMA_MODEL", "qwen3.5:4b"),
        "num_ctx": int(os.environ.get("OLLAMA_NUM_CTX", "8192")),
        "blog_predict": int(os.environ.get("OLLAMA_BLOG_NUM_PREDICT", "8192")),
        "social_predict": int(os.environ.get("OLLAMA_SOCIAL_NUM_PREDICT", "2048")),
        "temperature": float(os.environ.get("OLLAMA_TEMPERATURE", "0.45")),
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


def finalize_seo_fields(blog: "BlogDraft", audience: str) -> tuple[str, str]:
    seo_title = (blog.seo_title or blog.blog_title)[:60].strip()
    meta_description = (
        blog.meta_description or f"Practical guide on {blog.blog_title} for {audience}."
    )[:155].strip()
    return seo_title, meta_description


SOCIAL_SYSTEM_PROMPT = (
    "You are a social media strategist. Output plain text only, zero HTML tags or ```.\n"
    f"{NO_EM_DASH_RULE}\n"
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


def generate_content_package(topic: str, audience: str, tone: str, keywords: str) -> ContentPackage:
    cfg = ollama_settings()
    model = cfg["model"]
    num_ctx = cfg["num_ctx"]
    blog_predict = cfg["blog_predict"]
    social_predict = cfg["social_predict"]
    temp = cfg["temperature"]
    estimated_ai_cost = os.environ.get("ESTIMATED_AI_COST", "$0.00 (Local Ollama)")
    min_words = cfg["min_words"]

    blog_system = (
        "You are a senior editorial writer. Write sharp, practical, non-repetitive content.\n"
        "Rules: 800-1,200 words; clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>) with no <h1> or ```; "
        "include a hook, real-world examples, actionable fixes, and a strong takeaway; "
        "also provide a concise seo_title (<=60 chars) and meta_description (<=155 chars).\n"
        f"{NO_EM_DASH_RULE}"
    )
    blog_user = (
        f"Topic: {topic}\nAudience: {audience}\nTone: {tone}\nKeywords: {keywords}\n"
        "Write blog_title, seo_title, meta_description, and blog_html."
    )

    blog_raw = _ask_ollama(
        model=model,
        system=blog_system,
        user=blog_user,
        schema=BlogDraft.model_json_schema(),
        opts={"num_ctx": num_ctx, "num_predict": blog_predict, "temperature": temp},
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
                "Keep the article concise (~750-900 words) in clean HTML (<h2>, <h3>, <p>, <ul>, <ol>, <li>) "
                "with no <h1> or ```; include seo_title (<=60 chars) and meta_description (<=155 chars).\n"
                f"{NO_EM_DASH_RULE}"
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
            extra_instruction=f"Write at least {max(800, min_words)} words of HTML content.",
        )
        if blog_raw_len_retry:
            blog = BlogDraft.model_validate_json(blog_raw_len_retry)
            words = _count_words(blog.blog_html)

    if words < min_words:
        raise ValueError(f"Generated blog_html too short ({words} words); expected ~800-1,200 words.")

    article_text = plain_text(blog.blog_html)
    seo_title, meta_description = finalize_seo_fields(blog, audience)

    social_raw = _ask_ollama(
        model=model,
        system=SOCIAL_SYSTEM_PROMPT,
        user=(
            f"Title: {blog.blog_title}\nAudience: {audience}\nTone: {tone}\n"
            f"Summary: {article_text[:1500]}\nGenerate linkedin_post, x_post, and instagram_caption."
        ),
        schema=SocialPosts.model_json_schema(),
        opts={"num_ctx": num_ctx, "num_predict": social_predict, "temperature": temp},
    )
    social_is_fallback = not social_raw
    social = SocialPosts.model_validate_json(social_raw) if social_raw else _fallback_social(blog.blog_title, keywords)

    x_post = trim_x_post(social.x_post)

    return ContentPackage(
        blog_title=blog.blog_title,
        seo_title=seo_title,
        meta_description=meta_description,
        estimated_ai_cost=estimated_ai_cost,
        blog_html=blog.blog_html,
        linkedin_post=social.linkedin_post,
        x_post=x_post,
        instagram_caption=social.instagram_caption,
        social_is_fallback=social_is_fallback,
    )