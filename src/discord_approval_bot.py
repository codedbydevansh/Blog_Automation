import asyncio
import io
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
import discord
from discord.utils import escape_markdown

from sheets_client import (
    expire_stale_approvals,
    finalize_audit_status,
    get_audit_record,
    list_audit_records,
    request_retry,
)
import seo_store
from wp_publisher import publish_wordpress_post_by_id
from interlinker import link_new_post
from content_evaluator import QualityReport
from fact_check import WRONG_VERDICTS
from image_generator import featured_image_enabled
from blog_status import CardCheck, check_card, record_decision, withdraw_site_approval
import client_wordpress


def _load_env_override(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip()
        if len(clean_val) >= 2 and clean_val[0] == clean_val[-1] and clean_val[0] in {'"', "'"}:
            clean_val = clean_val[1:-1]
        if clean_key:
            os.environ[clean_key] = clean_val


_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ENV_PATH = _PROJECT_ROOT / ".env"
_load_env_override(_ENV_PATH)

logger = logging.getLogger("discord-approver")

# Serialises every Audit_Log state change made by this bot process (approve,
# reject, expiry) so the check-PENDING -> act -> finalize sequence cannot
# interleave with another decision on the same record.
_decision_lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# Decision ledger
#
# Audit_Log lives in a spreadsheet that other people can edit, so its status
# column cannot be the only record of what was decided: someone could set a
# REJECTED/EXPIRED row back to PENDING and re-use the old Discord card. The
# bot therefore keeps its own append-only ledger on local disk and refuses to
# act on any approval_id it has already decided, whatever the sheet says.
# All writes happen under _decision_lock.
# ---------------------------------------------------------------------------
def _ledger_path() -> Path:
    raw = os.environ.get("DECISION_LEDGER_PATH", "logs/decisions.jsonl").strip()
    p = Path(raw)
    return p if p.is_absolute() else _PROJECT_ROOT / p


def _ledger_lookup(approval_id: str) -> dict | None:
    path = _ledger_path()
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("approval_id") == approval_id:
                return entry
    return None


def _ledger_record(approval_id: str, status: str, actor: str) -> None:
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "approval_id": approval_id,
        "status": status,
        "actor": actor,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _ledger_seed_from_sheet() -> int:
    """Record every already-decided Audit_Log row the ledger does not know yet."""
    path = _ledger_path()
    known: set[str] = set()
    if path.exists():
        with path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    known.add(json.loads(line).get("approval_id", ""))
                except ValueError:
                    continue
    added = 0
    for rec in list_audit_records():
        aid = rec.get("approval_id", "")
        status = rec.get("status", "").upper()
        if aid and status and status != "PENDING" and aid not in known:
            _ledger_record(aid, status, rec.get("decided_by") or "SEEDED_FROM_SHEET")
            known.add(aid)
            added += 1
    return added


def _md(text: str) -> str:
    """Escape untrusted text (model output, sheet cells) for Discord markdown."""
    return escape_markdown(text or "", as_needed=False)


_PLAIN_URL_RE = re.compile(r"^https?://[^\s<>\[\]()`*_~|]+$")


def _safe_url(url: str) -> str:
    """Show a URL only if it is a plain http(s) URL; otherwise escape it as text."""
    url = (url or "").strip()
    if _PLAIN_URL_RE.match(url):
        return url
    return _md(url) or "N/A"


def _no_test_site() -> bool:
    """With the client registry (the admin panel) nothing is published on the WordPress test
    site: each client's blogs are previewed in the panel and go to its own WordPress."""
    import client_registry

    return client_registry.configured()


def _draft_on_test_site(preview_url: str) -> bool:
    """Is the draft behind this preview link on the test site (WP_SITE_URL)? A record
    without a link (made before links were stored) counts as the test site, as before."""
    from urllib.parse import urlsplit

    import seo

    host = (urlsplit((preview_url or "").strip()).hostname or "").lower().removeprefix("www.")
    return not host or host == seo.site_host()


def _allowed_user_ids() -> set[int]:
    raw = os.environ.get("DISCORD_APPROVER_IDS", "")
    ids: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def _channel_id() -> int:
    val = os.environ.get("DISCORD_APPROVAL_CHANNEL_ID", "").strip()
    if not val.isdigit():
        raise RuntimeError("DISCORD_APPROVAL_CHANNEL_ID must be a numeric Discord channel ID")
    return int(val)


def _alert_channel_id() -> int:
    """Channel for failure / manual-intervention alerts (defaults to the approval channel)."""
    val = os.environ.get("DISCORD_ALERT_CHANNEL_ID", "").strip()
    if val:
        if not val.isdigit():
            raise RuntimeError("DISCORD_ALERT_CHANNEL_ID must be a numeric Discord channel ID")
        return int(val)
    return _channel_id()


def _bullet_list(items: list[str], limit_chars: int = 1000, item_chars: int = 180) -> str:
    """Markdown-escaped bullets that fit one embed field, with an overflow count."""
    lines: list[str] = []
    used = 0
    for i, item in enumerate(items):
        text = item if len(item) <= item_chars else item[: item_chars - 1].rstrip() + "…"
        line = f"• {_md(text)}"
        more = len(items) - i - 1
        reserve = len(f"\n…and {more} more") if more else 0
        if used + len(line) + 1 + reserve > limit_chars:
            lines.append(f"…and {len(items) - i} more (see attached report)")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines) or "None"


def _add_quality_fields(embed: discord.Embed, report: "QualityReport") -> None:
    # Overall score only: per-criterion scores, issues and suggestions live in the attached report.
    thr = report.threshold
    verdict = "✅ Passed" if report.passed else "⚠️ **Failed — manual review required**"
    revisions = f"{report.revision_count} automatic revision{'s' if report.revision_count != 1 else ''}"
    if getattr(report, "revisions_failed", 0):
        revisions += f" ({report.revisions_failed} failed)"
    embed.add_field(
        name="Quality Score",
        value=f"**{report.overall_score}/100** — {verdict}\nThreshold {thr} · {revisions}"
        + ("" if report.ai_judge_available else "\n⚠️ AI judge unavailable: relevance/tone/accuracy not assessed"),
        inline=False,
    )
    if report.failure_reasons:
        embed.add_field(name="Why It Was Flagged", value=_bullet_list(report.failure_reasons, 700), inline=False)
    if report.fact_check is not None:
        _add_fact_fields(embed, report.fact_check)


SOURCES_FIELD = "📚 Sources"
FACT_FIELD = "🔎 Fact Check"
_VERDICT_MARK = {"contradicted": "❌ Contradicted", "outdated": "🕰️ Outdated", "misattributed": "🔀 Wrong authority",
                 "superseded": "⚖️ Overruled by a higher court", "unsupported": "❓ Unsupported"}


def _fit_lines(lines: list[str], limit_chars: int, what: str) -> str:
    """Lines that fit one embed field, with a count of the ones left out."""
    out: list[str] = []
    used = 0
    for i, line in enumerate(lines):
        more = len(lines) - i - 1
        reserve = len(f"\n…and {more} more {what} (see attached report)") if more else 0
        if used + len(line) + 1 + reserve > limit_chars:
            out.append(f"…and {len(lines) - i} more {what} (see attached report)")
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def _source_line(src) -> str:
    from grounding import long_date

    name = _md(src.domain or src.title or src.id)[:80]
    link = f"[{name}]({src.url})" if _PLAIN_URL_RE.match(src.url or "") else name
    when = (f"updated {long_date(src.updated)}" if src.updated
            else long_date(src.published) if src.published else "no date shown")
    tags = [src.kind] if src.kind != "web" else []
    if src.cited:
        tags.append("cited")
    return f"`{src.id}` {link} · {when}" + (f" · {', '.join(tags)}" if tags else "")


def _add_fact_fields(embed: discord.Embed, fc) -> None:
    """The research sources with their dates, and the fact check's counts and flagged claims."""
    if fc.sources:
        official = sum(1 for s in fc.sources if s.kind == "official")
        cited = sum(1 for s in fc.sources if s.cited)
        embed.add_field(
            name=f"{SOURCES_FIELD} ({len(fc.sources)} · {official} official · {cited} cited)",
            value=_fit_lines([_source_line(s) for s in fc.sources], 1000, "sources"),
            inline=False,
        )
    if not fc.checked:
        value = f"⚠️ Did not run: {_md(fc.error or 'unknown error')[:300]}"
    else:
        lines = []
        for c in fc.flagged_first():
            line = f"{_VERDICT_MARK.get(c.verdict, c.verdict)}{' (legal)' if c.is_legal else ''}: “{_md(c.claim)[:160]}”"
            if c.verdict in WRONG_VERDICTS and c.source_id:
                line += f" — {c.source_id} says “{_md(c.note or c.evidence)[:140]}”"
            lines.append(line)
        value = f"**{fc.summary_line()}**"
        if lines:
            value += "\n" + _fit_lines(lines, 1000 - len(value) - 1, "claims")
    stale = fc.dates_warning()
    if stale and len(value) < 850:
        value += f"\n🕰️ {_md(stale)[:170]}"
    if fc.rewrite_changes and len(value) < 900:
        value += f"\n↩️ A humanizer pass changed facts or links and was undone ({len(fc.rewrite_changes)} change(s))."
    embed.add_field(name=FACT_FIELD, value=value[:1024], inline=False)


EMBED_BUDGET = 5700


def build_approval_embed(
    approval_id: str,
    blog_title: str,
    source_url: str,
    preview_url: str,
    seo_title: str,
    meta_description: str,
    ai_cost: str,
    link_domains: list[str] | None = None,
    quality_report: "QualityReport | None" = None,
    content_sheet_url: str = "",
    request_id: str = "",
    featured_image: dict | None = None,
    image_attachment_name: str | None = None,
    has_draft: bool = True,
    notes: list[dict] | None = None,
) -> discord.Embed:
    needs_review = quality_report is not None and not quality_report.passed
    embed = discord.Embed(
        title=(
            "⚠️ Quality Check Failed — Manual Review Required"
            if needs_review
            else "✅ Draft Generated — Approval Required"
        ),
        description=f"**{_md(blog_title)[:300]}**",
        color=discord.Color.orange() if needs_review else discord.Color.gold(),
    )
    embed.add_field(name="Blog Title", value=_md(blog_title)[:1024] or "N/A", inline=False)
    embed.add_field(name="Source Social Post URL", value=_safe_url(source_url)[:1024], inline=False)
    if has_draft:
        embed.add_field(name="WordPress Preview URL", value=_safe_url(preview_url)[:1024], inline=False)
    else:
        # No WordPress draft yet: the team sends it from the blog's page in the admin panel.
        embed.add_field(name="Blog in the Admin Panel",
                        value=(_safe_url(preview_url) if preview_url else "Open Blogs in the admin panel")[:1024]
                        + "\nNo WordPress draft yet: use **Send to WordPress as draft** on the blog's page.",
                        inline=False)
    if content_sheet_url:
        embed.add_field(
            name="Social Posts & Request Row (Google Sheet)",
            value=_safe_url(content_sheet_url)[:1024],
            inline=False,
        )
    embed.add_field(name="SEO Title", value=_md(seo_title)[:1024] or "N/A", inline=True)
    embed.add_field(name="Estimated AI Cost", value=_md(ai_cost)[:256] or "N/A", inline=True)
    embed.add_field(name="Meta Description", value=_md(meta_description)[:1024] or "N/A", inline=False)
    domains = ", ".join(_md(d) for d in (link_domains or []))
    embed.add_field(
        name="External Links in Article",
        value=(domains[:1000] + ("…" if len(domains) > 1000 else "")) if domains else "None",
        inline=False,
    )
    if featured_image:
        media_url = _safe_url(featured_image.get("media_url", ""))
        lines = [f"Alt text: {_md(featured_image.get('alt_text', ''))[:400] or 'N/A'}"]
        if featured_image.get("model"):
            lines.append(f"Source: {_md(str(featured_image['model']))[:120]}")
        if featured_image.get("note"):
            lines.append(f"⚠️ Used because: {_md(str(featured_image['note']))[:300]}")
        if featured_image.get("media_id"):
            lines.append(f"Media Library ID: {int(featured_image['media_id'])} (set as the draft's featured image)")
        if media_url and media_url != "N/A":
            lines.append(f"Image URL: {media_url[:400]}")
        embed.add_field(name="🖼️ Featured Image", value="\n".join(lines)[:1024], inline=False)
        if image_attachment_name:
            embed.set_image(url=f"attachment://{image_attachment_name}")
        elif _PLAIN_URL_RE.match(featured_image.get("media_url", "") or ""):
            embed.set_image(url=featured_image["media_url"])
    elif featured_image_enabled():
        embed.add_field(name="🖼️ Featured Image", value="⚠️ No featured image is attached to this draft.", inline=False)
    if quality_report is not None:
        _add_quality_fields(embed, quality_report)
    # SEO notes (runner._card_notes): [{"name", "value"}], plain text.
    note_names = []
    for note in (notes or [])[:4]:
        if note.get("value"):
            note_names.append(str(note["name"])[:200])
            embed.add_field(name=note_names[-1], value=_md(str(note["value"]))[:900], inline=False)
    footer = f"Approval ID: {approval_id}"
    if request_id:
        footer += f" • Request ID: {request_id}"
    embed.set_footer(text=f"{footer} • Expires in 72 hours")
    # Discord rejects embeds over 6,000 characters in total. Trim free-text
    # fields to EMBED_BUDGET, which leaves room for the "Approval Decision"
    # field the approve/reject handlers append later.
    for name in ("Why It Was Flagged", "Meta Description", "External Links in Article", SOURCES_FIELD, FACT_FIELD,
                 "🖼️ Featured Image", *note_names):
        if len(embed) <= EMBED_BUDGET:
            break
        for i, field in enumerate(embed.fields):
            if (field.name or "").startswith(name) and field.value:
                over = len(embed) - EMBED_BUDGET
                keep = max(20, len(field.value) - over - 2)
                embed.set_field_at(i, name=field.name, value=field.value[:keep] + "…", inline=field.inline)
                break
    return embed


async def _safe_followup_send(
    interaction: discord.Interaction,
    content: str,
    ephemeral: bool = True,
) -> None:
    try:
        await interaction.followup.send(content, ephemeral=ephemeral)
    except discord.NotFound:
        logger.warning("Interaction token expired before followup could be sent")


_CUSTOM_ID_RE = re.compile(r"^(approve|reject):([A-Za-z0-9_]+)(?::(\d+))?$")
_RETRY_ID_RE = re.compile(r"^retry:(req_[A-Za-z0-9]{6,40})$")


class RetryView(discord.ui.View):
    """The Retry button on a failure alert. Handled by ApprovalBotClient.on_interaction."""

    def __init__(self, request_id: str, disabled: bool = False):
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Button(
                label="Retry request",
                emoji="🔁",
                style=discord.ButtonStyle.primary,
                custom_id=f"retry:{request_id}",
                disabled=disabled,
            )
        )


async def handle_retry_interaction(interaction: discord.Interaction, request_id: str) -> None:
    """Queue a FAILED request for another run on the same sheet row."""
    allowed_channels: set[int] = set()
    for getter in (_channel_id, _alert_channel_id):
        try:
            allowed_channels.add(getter())
        except RuntimeError:
            pass
    if interaction.channel_id not in allowed_channels:
        await _safe_followup_send(interaction, "Retries can only be requested in the configured channels.")
        return
    allowed = _allowed_user_ids()
    if not allowed or interaction.user.id not in allowed:
        await _safe_followup_send(interaction, "You are not authorized to retry requests.")
        return

    actor = f"{interaction.user} ({interaction.user.id})"
    try:
        row, _, previous = await asyncio.to_thread(request_retry, request_id, actor)
    except (LookupError, ValueError) as exc:
        await _safe_followup_send(interaction, f"Retry not queued: {_md(str(exc))}")
        return
    except Exception as exc:
        logger.exception("Retry request failed for %s", request_id)
        await _safe_followup_send(interaction, f"Retry not queued (Google Sheets error): {_md(str(exc))[:300]}")
        return

    logger.info("Retry of %s (row %d, was %s) requested by %s", request_id, row, previous, actor)
    if interaction.message and interaction.message.embeds:
        emb = interaction.message.embeds[0].copy()
        emb.add_field(name="Retry", value=f"🔁 Queued by {_md(actor)}", inline=False)
        try:
            await interaction.message.edit(embed=emb, view=RetryView(request_id, disabled=True))
        except discord.HTTPException:
            logger.warning("Could not update the alert message for %s", request_id)
    await _safe_followup_send(
        interaction,
        f"Request `{request_id}` (row {row}) is queued with status RETRY. "
        "It runs on the next scheduled batch, reusing the same row and any draft already created.",
    )


_TOPIC_ID_RE = re.compile(r"^topic:(queue|drop):(\d{1,12})$")


class TopicReviewView(discord.ui.View):
    """Queue it / Drop it on a topic held by the cannibalization check."""

    def __init__(self, review_id: int, disabled: bool = False):
        super().__init__(timeout=None)
        for action, label, style in (("queue", "Queue it", discord.ButtonStyle.success),
                                     ("drop", "Drop it", discord.ButtonStyle.danger)):
            self.add_item(discord.ui.Button(label=label, style=style, custom_id=f"topic:{action}:{int(review_id)}",
                                            disabled=disabled))


def build_topic_review_embed(review: dict) -> discord.Embed:
    embed = discord.Embed(
        title="🔎 Topic may compete with an existing page",
        description=f"**{_md(review['title'])[:250]}**\nFocus keyword: {_md(review['focus_keyword'])[:120]}"
                    f"\nSite: {_md(review['host'])}\n\n{_md(review['reason'])[:600]}",
        color=discord.Color.orange())
    for c in (review.get("conflicts") or [])[:5]:
        scores = [f"Keyword match: {float(c.get('keyword_score') or 0):.2f}"]
        if c.get("similarity") is not None:
            scores.append(f"Similarity: {float(c['similarity']):.2f}")
        if c.get("impressions"):
            scores.append(f"Google impressions: {int(c['impressions'])}")
        where = _safe_url(c["url"]) if c.get("url") else _md(c.get("status") or "planned topic")
        embed.add_field(name=_md(c.get("title", ""))[:250] or "Untitled",
                        value=f"{where[:500]}\n{_md(c.get('why', ''))[:200]}\n{' · '.join(scores)}", inline=False)
    embed.add_field(name="What happens next", inline=False,
                    value="**Queue it**: the next planning run uses this topic. **Drop it**: it is not proposed again.")
    embed.set_footer(text=f"Topic review {int(review['id'])}")
    return embed


def send_topic_review(review: dict) -> str:
    return asyncio.run(_send_channel_message(
        embed=build_topic_review_embed(review), view=TopicReviewView(int(review["id"])), channel_id=_alert_channel_id()))


_LINK_ID_RE = re.compile(r"^link:(done|dismissed):(\d{1,12})$")


class LinkSuggestionView(discord.ui.View):
    """Done / Dismiss for each internal link suggestion of one message (link_suggestions.py)."""

    def __init__(self, ids: list[int]):
        super().__init__(timeout=None)
        for n, sid in enumerate(ids[:5]):
            for action, label, style in (("done", f"{n + 1}: link added", discord.ButtonStyle.success),
                                         ("dismissed", f"{n + 1}: dismiss", discord.ButtonStyle.secondary)):
                self.add_item(discord.ui.Button(label=label, style=style, custom_id=f"link:{action}:{int(sid)}", row=n))


def build_link_suggestions_embed(rows: list[dict]) -> discord.Embed:
    first = rows[0]
    embed = discord.Embed(
        title="🔗 Posts that could link to the new article",
        description=f"**{_md(first['target_title'])[:250]}**\n{_safe_url(first['target_url'])[:400]}\n\n"
                    "These posts were written by people, so please add the links by hand.",
        color=discord.Color.blurple())
    for n, s in enumerate(rows[:5], 1):
        embed.add_field(name=f"{n}. {_md(s['source_title'])[:200]}", inline=False, value=(
            f"[Edit post]({_safe_url(s['edit_link'])})\nSentence: “{_md(s['sentence'])[:420]}”\n"
            f"Link these words: **{_md(s['anchor'])[:120]}**\n{_md(s['reason'])[:200]}")[:1024])
    return embed


def send_link_suggestions(rows: list[dict]) -> str:
    return asyncio.run(_send_channel_message(
        embed=build_link_suggestions_embed(rows), view=LinkSuggestionView([s["id"] for s in rows]), channel_id=_alert_channel_id()))


async def handle_link_suggestion(interaction: discord.Interaction, status: str, suggestion_id: int) -> None:
    import link_suggestions

    if not await _may_decide(interaction):
        return
    row = await asyncio.to_thread(link_suggestions.decide, suggestion_id, status, f"{interaction.user} ({interaction.user.id})")
    text = "This suggestion was already decided." if row is None else f"Marked as {status}: {row['source_title']}"
    if row is not None and interaction.message:
        view = discord.ui.View.from_message(interaction.message, timeout=None)
        for child in view.children:
            if isinstance(child, discord.ui.Button) and (child.custom_id or "").endswith(f":{suggestion_id}"):
                child.disabled = True
        try:
            await interaction.message.edit(view=view)
        except discord.HTTPException:
            logger.warning("Could not update link suggestion message for %s", suggestion_id)
    await _safe_followup_send(interaction, _md(text))


_REWRITE_ID_RE = re.compile(r"^rewrite:(approve|reject):(\d{1,12})$")


class RewriteView(discord.ui.View):
    """Approve / Reject on a rewrite of a live post (rewrites.py)."""

    def __init__(self, rewrite_id: int, disabled: bool = False):
        super().__init__(timeout=None)
        for action, label, style in (("approve", "Approve & update live post", discord.ButtonStyle.success),
                                     ("reject", "Reject", discord.ButtonStyle.danger)):
            self.add_item(discord.ui.Button(label=label, style=style, custom_id=f"rewrite:{action}:{int(rewrite_id)}",
                                            disabled=disabled))


def build_rewrite_embed(row: dict) -> discord.Embed:
    embed = discord.Embed(title="♻️ Improved version of a live post: approval required",
                          description=f"**{_md(row['title'])[:250]}**\n{_safe_url(row['url'])[:500]}", color=discord.Color.gold())
    embed.add_field(name="Why", value=_md(row["reason"])[:1000] or "N/A", inline=False)
    embed.add_field(name="Quality score", value=f"{int(row['score'])}/100, facts checked again", inline=True)
    before = row.get("before_metrics") or {}
    if before:
        embed.add_field(name="Last 28 days in Google", inline=True,
                        value=f"{before['clicks']} clicks, {before['impressions']} impressions, position {before['position']}")
    for name, used in (("Search queries used", True), ("Search queries left out", False)):
        lines = [f"• {_md(q['query'])}: {_md(q['reason'])}" for q in row.get("queries") or [] if bool(q.get("used")) is used]
        embed.add_field(name=name, value=_fit_lines(lines, 1000, "queries") if lines else "None", inline=False)
    embed.add_field(name="Compare", value="before.html and after.html are attached. The live post changes only when you approve.",
                    inline=False)
    embed.set_footer(text=f"Rewrite {int(row['id'])}")
    return embed


def send_rewrite_request(row: dict) -> str:
    return asyncio.run(_send_channel_message(
        embed=build_rewrite_embed(row), view=RewriteView(int(row["id"])),
        attachments=[("before.html", row["previous_content"].encode()), ("after.html", row["new_content"].encode())]))


async def handle_rewrite(interaction: discord.Interaction, action: str, rewrite_id: int) -> None:
    import rewrites
    import seo_jobs

    if not await _may_decide(interaction):
        return
    actor = f"{interaction.user} ({interaction.user.id})"

    def decide() -> str:
        if action == "reject":
            return "Rejected: the live post stays as it is." if rewrites.reject(rewrite_id, actor) else "Already decided."
        row = rewrites.get(rewrite_id)
        if row is None:
            raise rewrites.RewriteError("this rewrite no longer exists")
        site = seo_jobs.site_for(row["host"], row["client_id"])
        if site is None or site.login is None:
            raise rewrites.RewriteError("there is no tested WordPress login for this site")
        return f"Live post updated: {rewrites.apply(rewrite_id, actor, site.login)}"

    try:
        message = await asyncio.to_thread(decide)
    except Exception as exc:
        logger.warning("Rewrite %s: %s failed: %s", rewrite_id, action, type(exc).__name__, exc_info=True)
        await _safe_followup_send(interaction, f"Not done: {_md(str(exc))[:500]}")
        return
    if interaction.message and interaction.message.embeds and message != "Already decided.":
        emb = interaction.message.embeds[0].copy()
        emb.add_field(name="Decision", value=f"{'✅ Approved' if action == 'approve' else '❌ Rejected'}: {_md(actor)}", inline=False)
        try:
            await interaction.message.edit(embed=emb, view=RewriteView(rewrite_id, disabled=True))
        except discord.HTTPException:
            logger.warning("Could not update the rewrite message %s", rewrite_id)
    await _safe_followup_send(interaction, _md(message))


async def _may_decide(interaction: discord.Interaction) -> bool:
    """Only an approver, in a configured channel. Tells anyone else why nothing happened."""
    channels: set[int] = set()
    for getter in (_channel_id, _alert_channel_id):
        try:
            channels.add(getter())
        except RuntimeError:
            pass
    if interaction.channel_id not in channels:
        await _safe_followup_send(interaction, "This can only be decided in the configured channels.")
        return False
    if interaction.user.id not in _allowed_user_ids():
        await _safe_followup_send(interaction, "You are not authorized to decide this.")
        return False
    return True


async def handle_topic_review(interaction: discord.Interaction, action: str, review_id: int) -> None:
    import cannibalization

    if not await _may_decide(interaction):
        return
    state = "approved" if action == "queue" else "dropped"
    actor = f"{interaction.user} ({interaction.user.id})"
    try:
        changed, review = await asyncio.to_thread(cannibalization.decide_review, review_id, state, actor)
    except Exception as exc:
        logger.exception("Topic review %s could not be saved", review_id)
        await _safe_followup_send(interaction, f"Not saved, try again: {type(exc).__name__}")
        return
    if review is None:
        await _safe_followup_send(interaction, "This topic review no longer exists.")
        return
    if not changed:
        await _safe_followup_send(interaction, f"Already {_md(review['state'])} by {_md(review['decided_by'] or 'someone')}.")
        return
    if interaction.message and interaction.message.embeds:
        emb = interaction.message.embeds[0].copy()
        emb.add_field(name="Decision", value=f"{'✅ Queue it' if state == 'approved' else '🗑️ Drop it'}: {_md(actor)}", inline=False)
        try:
            await interaction.message.edit(embed=emb, view=TopicReviewView(review_id, disabled=True))
        except discord.HTTPException:
            logger.warning("Could not update the topic review message %s", review_id)
    await _safe_followup_send(interaction, "Saved: the next planning run for this site uses it." if state == "approved"
                              else "Saved: this topic will not be proposed again.")


class ApprovalView(discord.ui.View):
    def __init__(self, approval_id: str, wp_post_id: int | None):
        super().__init__(timeout=None)
        self.approval_id = approval_id
        # The post ID is baked into the button so a later edit to the
        # Audit_Log sheet cannot redirect the approval to a different post.
        self.wp_post_id = wp_post_id
        suffix = f":{wp_post_id}" if wp_post_id is not None else ""

        # Post 0: no WordPress draft when the card was posted (sent later from the admin panel).
        approve_btn: discord.ui.Button[ApprovalView] = discord.ui.Button(
            label="Approve" if wp_post_id == 0 else "Approve & Publish",
            style=discord.ButtonStyle.success,
            custom_id=f"approve:{approval_id}{suffix}",
        )
        reject_btn: discord.ui.Button[ApprovalView] = discord.ui.Button(
            label="Reject",
            style=discord.ButtonStyle.danger,
            custom_id=f"reject:{approval_id}{suffix}",
        )
        # discord.py's documented way to attach a callback to a Button.
        approve_btn.callback = self._on_approve  # type: ignore[method-assign]
        reject_btn.callback = self._on_reject  # type: ignore[method-assign]
        self.add_item(approve_btn)
        self.add_item(reject_btn)

    async def _validate_and_lock(
        self, interaction: discord.Interaction
    ) -> tuple[bool, dict[str, str] | None]:
        if not interaction.response.is_done():
            try:
                await interaction.response.defer(ephemeral=True)
            except discord.NotFound:
                logger.warning("Interaction expired before defer for %s", self.approval_id)
                return False, None

        try:
            expected_channel = _channel_id()
        except RuntimeError:
            expected_channel = None
        if expected_channel is None or interaction.channel_id != expected_channel:
            logger.warning(
                "Rejected interaction for %s from channel %s (user %s)",
                self.approval_id, interaction.channel_id, interaction.user.id,
            )
            await _safe_followup_send(
                interaction,
                "Approvals can only be made in the configured approval channel.",
                ephemeral=True,
            )
            return False, None

        # Fail closed: with no approvers configured, nobody may approve or reject.
        allowed = _allowed_user_ids()
        if not allowed or interaction.user.id not in allowed:
            if not allowed:
                logger.warning(
                    "DISCORD_APPROVER_IDS is empty; refusing interaction for %s",
                    self.approval_id,
                )
            await _safe_followup_send(
                interaction,
                "You are not authorized to approve or reject blog drafts.",
                ephemeral=True,
            )
            return False, None

        found = await asyncio.to_thread(get_audit_record, self.approval_id)
        if not found:
            await _safe_followup_send(
                interaction,
                f"Approval record `{self.approval_id}` was not found.",
                ephemeral=True,
            )
            return False, None

        _, rec = found
        sheet_post_id = rec.get("wp_post_id", "").strip()
        # A card posted before its draft existed (post 0) follows the Audit_Log, which the
        # admin panel's "Send to WordPress as draft" points at the draft.
        if self.wp_post_id is None or (self.wp_post_id != 0 and sheet_post_id != str(self.wp_post_id)):
            logger.error(
                "Post ID mismatch for %s: card has %s, Audit_Log has %r. Refusing action.",
                self.approval_id, self.wp_post_id, sheet_post_id,
            )
            await _safe_followup_send(
                interaction,
                "This approval card does not match the Audit_Log record "
                "(the WordPress post ID differs or is missing). Nothing was changed.",
                ephemeral=True,
            )
            return False, None

        current_status = rec.get("status", "").upper()
        if current_status != "PENDING":
            await _safe_followup_send(
                interaction,
                f"This draft is already **{_md(current_status)}** (decided by {_md(rec.get('decided_by') or 'N/A')}). Duplicate action ignored.",
                ephemeral=True,
            )
            return False, None

        prior = await asyncio.to_thread(_ledger_lookup, self.approval_id)
        if prior:
            logger.error(
                "Audit_Log shows %s as PENDING but the bot ledger has it %s by %s at %s; "
                "the sheet was edited. Refusing action.",
                self.approval_id, prior.get("status"), prior.get("actor"), prior.get("at"),
            )
            await _safe_followup_send(
                interaction,
                f"This draft was already **{_md(str(prior.get('status')))}** according to the bot's own records. "
                "The spreadsheet appears to have been edited; nothing was changed.",
                ephemeral=True,
            )
            return False, None

        return True, rec

    read = CardCheck()          # set by _on_approve: the version this approval covers

    def _read_version(self) -> dict[str, int]:
        return {} if self.read.version is None else {"version": self.read.version}

    async def _on_approve(self, interaction: discord.Interaction) -> None:
        ok, rec = await self._validate_and_lock(interaction)
        if not ok or not rec:
            return

        wp_post_id = self.wp_post_id
        if wp_post_id is None:  # already refused by _validate_and_lock; narrows the type
            return
        if wp_post_id == 0:
            sheet_post = rec.get("wp_post_id", "").strip()
            wp_post_id = int(sheet_post) if sheet_post.isdigit() else 0
        blog_title = rec.get("blog_title") or (f"Post #{wp_post_id}" if wp_post_id else self.approval_id)
        actor = f"{interaction.user} ({interaction.user.id})"

        # The approval covers the text this card was made from, not what someone made of it since.
        self.read = await asyncio.to_thread(check_card, rec.get("request_id", ""),
                                            interaction.message.created_at if interaction.message else None)
        if self.read.problem:
            logger.warning("Approval of %s refused: %s", self.approval_id, self.read.problem)
            await _safe_followup_send(interaction, self.read.problem, ephemeral=True)
            return

        # A WordPress client with a saved login (TK-1527): the blog goes to the client's own
        # site, as a draft or scheduled post, instead of being published on the test site.
        try:
            target = await asyncio.to_thread(client_wordpress.target_for_request, rec.get("request_id", ""))
        except client_wordpress.TargetLookupError:
            # Unknown is not "no client site": never fall back to publishing on the test site (#31).
            logger.warning("Approval of %s refused: the client registry lookup failed", self.approval_id)
            await _safe_followup_send(
                interaction, "Could not check where this blog goes (client registry error). Nothing was "
                "published or recorded; the card is still open, so try again in a moment.", ephemeral=True)
            return
        if target is not None:
            await self._approve_for_client_site(interaction, rec, target, blog_title, actor)
            return
        if wp_post_id == 0 or _no_test_site():
            # With the client registry there is no test site: a blog without the client's own
            # tested WordPress is approved in the record only, and sent from the admin panel.
            await self._approve_without_draft(interaction, rec, blog_title, actor)
            return
        # Publishing below is for drafts on the test site only. A draft made on a client's
        # own site (its login was removed since) must never be published from here: its post
        # ID means another post on the test site, and client posts are published by people.
        if not _draft_on_test_site(rec.get("preview_url", "")):
            logger.warning("Approval of %s refused: its draft is not on the test site", self.approval_id)
            await _safe_followup_send(
                interaction, "This draft is on the client's own WordPress site, but the client has no "
                "tested WordPress login now. Nothing was published or recorded: save and test the login "
                "in the admin panel, then approve again.", ephemeral=True)
            return

        try:
            published_url = await asyncio.to_thread(publish_wordpress_post_by_id, wp_post_id)
            try:
                updated = await asyncio.to_thread(
                    finalize_audit_status,
                    self.approval_id,
                    "APPROVED",
                    actor,
                    published_url,
                )
            except Exception:
                logger.exception(
                    "Post %s published but Audit_Log update failed for %s",
                    wp_post_id, self.approval_id,
                )
                updated = False
            if not updated:
                # The post went live but the audit record could not be marked APPROVED (another
                # decision won, or Sheets failed). A live post is never taken offline by the agent:
                # the approver is told, and decides.
                logger.critical("Post %s is LIVE but approval %s was not recorded", wp_post_id, self.approval_id)
                await _safe_followup_send(
                    interaction,
                    "Could not record the approval in the Audit_Log (already decided, or Sheets error). "
                    + f"**Post #{wp_post_id} is live.** If it should not be, change it in WordPress: {_safe_url(published_url)}",
                    ephemeral=True,
                )
                return

            await asyncio.to_thread(_ledger_record, self.approval_id, "APPROVED", actor)
            # Blog library status (TK-1525): In Review -> Approved -> Published, with the live URL.
            await asyncio.to_thread(record_decision, rec.get("request_id", ""), "APPROVED", actor, published_url,
                                    **self._read_version())

            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True

            if interaction.message and interaction.message.embeds:
                emb = interaction.message.embeds[0].copy()
                emb.color = discord.Color.green()
                emb.add_field(
                    name="Approval Decision",
                    value=f"✅ APPROVED by {actor}",
                    inline=False,
                )
                await interaction.message.edit(embed=emb, view=self)

            # One confirmation only: the public "Successfully Published" message.
            # The private follow-up is sent only if that message could not be posted.
            announced = False
            if isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
                try:
                    await interaction.channel.send(
                        f"🚀 **Successfully Published:** **{_md(blog_title)}**\nLive URL: {_safe_url(published_url)}",
                        suppress_embeds=True,  # no link-preview card under the message
                    )
                    announced = True
                except discord.HTTPException:
                    logger.warning("Could not post the publish announcement for %s", self.approval_id)
            if not announced:
                await _safe_followup_send(
                    interaction,
                    f"🚀 Successfully Published: {_md(blog_title)}\nLive URL: {_safe_url(published_url)}",
                    ephemeral=True,
                )
            await asyncio.to_thread(seo_store.note_published, published_url, wp_post_id, blog_title)
            await self._interlink(interaction, wp_post_id, published_url, blog_title, rec.get("request_id", ""))
        except Exception as exc:
            logger.exception("Approve & Publish failed for %s", self.approval_id)
            await _safe_followup_send(
                interaction,
                f"Failed to publish: {exc}",
                ephemeral=True,
            )

    async def _approve_without_draft(
        self, interaction: discord.Interaction, rec: dict[str, str], blog_title: str, actor: str,
    ) -> None:
        """Approve a blog that has no WordPress draft yet: record the decision only. Nothing is
        published; the team sends the draft from the blog's page and publishes it in WordPress."""
        in_library = self.read.version is not None
        if in_library and not await asyncio.to_thread(record_decision, rec.get("request_id", ""), "APPROVED_NO_DRAFT", actor,
                                                      **self._read_version()):
            # The blog library decides (as in _approve_for_client_site): it may have changed just now.
            await _safe_followup_send(
                interaction, "Could not mark the blog **Approved** in the blog library (it changed just now, its status does "
                "not allow it, or Supabase failed). Nothing was recorded; check it in the admin panel.", ephemeral=True)
            return
        try:
            updated = await asyncio.to_thread(finalize_audit_status, self.approval_id, "APPROVED", actor, "", "APPROVED")
        except Exception:
            logger.exception("Audit_Log update failed for %s", self.approval_id)
            updated = False
        if not updated:
            undone = (not in_library or self.read.status in ("approved", "scheduled")
                      or await asyncio.to_thread(withdraw_site_approval, self.read.blog_id, actor))
            await _safe_followup_send(
                interaction, "Could not record the approval in the Audit_Log (already decided, or Sheets error). "
                + ("Nothing was changed." if undone else
                   "**The blog is still Approved in the blog library: send it back to review in the admin panel.**"), ephemeral=True)
            return
        await asyncio.to_thread(_ledger_record, self.approval_id, "APPROVED", actor)
        if not in_library:
            await asyncio.to_thread(record_decision, rec.get("request_id", ""), "APPROVED_NO_DRAFT", actor)
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if interaction.message and interaction.message.embeds:
            emb = interaction.message.embeds[0].copy()
            emb.color = discord.Color.green()
            emb.add_field(name="Approval Decision", value=f"✅ APPROVED by {actor} (no WordPress draft yet)", inline=False)
            await interaction.message.edit(embed=emb, view=self)
        line = (f"✅ **Approved:** **{_md(blog_title)}**. Nothing was published: it has no WordPress draft yet. "
                "Send it with **Send to WordPress as draft** on the blog's page in the admin panel.")
        announced = False
        if isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            try:
                await interaction.channel.send(line, suppress_embeds=True)
                announced = True
            except discord.HTTPException:
                logger.warning("Could not post the approval message for %s", self.approval_id)
        if not announced:
            await _safe_followup_send(interaction, line, ephemeral=True)

    async def _approve_for_client_site(
        self, interaction: discord.Interaction, rec: dict[str, str], target: "client_wordpress.Target",
        blog_title: str, actor: str,
    ) -> None:
        """Approve a WordPress client's blog: record it, then send it to the client's site.

        The test-site draft stays a draft. Nothing is published: the post is a draft (or
        scheduled, when the team scheduled the blog) on the client's site, and the blog's
        status follows what happens to it there (client_wordpress.sync).

        The blog is moved to Approved in Supabase first (#30): that move is what queues it
        for the client's site (database trigger). Only when it worked are the Audit_Log and
        the ledger finalized; when it fails, nothing is recorded and the card stays usable.
        """
        blog_id = str(target.blog.get("blog_id") or "")
        was_approved = str(target.blog.get("status") or "") in ("approved", "scheduled")
        moved = await asyncio.to_thread(record_decision, rec.get("request_id", ""), "APPROVED_FOR_SITE", actor,
                                        **self._read_version())
        if not moved:
            logger.warning("Blog %s of %s could not be moved to Approved; approval not recorded",
                           blog_id, self.approval_id)
            await _safe_followup_send(
                interaction, "Could not mark the blog **Approved** in the blog library (Supabase error, or its "
                f"status does not allow it). Nothing was recorded or sent to {_md(target.host)}; "
                "the card is still open, so you can try again. If it keeps failing, check the blog's "
                "status in the admin panel.", ephemeral=True)
            return
        try:
            updated = await asyncio.to_thread(
                finalize_audit_status, self.approval_id, "APPROVED", actor, "", "SENT_TO_SITE")
        except Exception:
            logger.exception("Audit_Log update failed for %s", self.approval_id)
            updated = False
        if not updated:
            # Undo the move, which also cancels the queued delivery, unless the blog was
            # already approved (in the panel) before this click.
            undone = was_approved or await asyncio.to_thread(withdraw_site_approval, blog_id, actor)
            if not undone:
                logger.error("Blog %s is Approved in Supabase but %s was not recorded in the Audit_Log, "
                             "and the approval could not be withdrawn", blog_id, self.approval_id)
            await _safe_followup_send(
                interaction, "Could not record the approval in the Audit_Log (already decided, or Sheets error). "
                + ("Nothing was sent to the client's site." if undone else
                   f"**The blog is still Approved in the blog library and may be sent to {_md(target.host)}: "
                   "send it back to review in the admin panel.**"), ephemeral=True)
            return
        await asyncio.to_thread(_ledger_record, self.approval_id, "APPROVED", actor)
        try:
            result = await asyncio.to_thread(client_wordpress.deliver, str(target.blog["blog_id"]))
        except Exception as exc:  # noqa: BLE001 - the approval stands; the bot's sync loop retries
            logger.exception("Sending %s to %s failed", target.blog.get("blog_id"), target.host)
            result = client_wordpress.Result(str(target.blog.get("blog_id")), "failed", host=target.host,
                                             error=type(exc).__name__)

        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if interaction.message and interaction.message.embeds:
            emb = interaction.message.embeds[0].copy()
            emb.color = discord.Color.green()
            emb.add_field(name="Approval Decision", value=f"✅ APPROVED by {actor} — for {target.host}", inline=False)
            await interaction.message.edit(embed=emb, view=self)

        if result.state == "sent":
            line = f"✅ **Approved:** **{_md(blog_title)}**: {_md(result.summary())}"
            if result.link:
                line += f"\nOn the client's site: {_safe_url(result.link)}"
        elif result.state == "sending":
            line = (f"✅ **Approved:** **{_md(blog_title)}**. It is already being sent to {_md(target.host)} "
                    "by the WordPress sync; the admin panel shows when it is there.")
        elif result.state == "failed":
            line = (f"✅ **Approved:** **{_md(blog_title)}**, but sending it to {_md(target.host)} failed: "
                    f"{_md(result.error[:300])}\nIt is retried automatically; check the client's WordPress "
                    "login in the admin panel (Test connection).")
        else:
            line = f"✅ **Approved:** **{_md(blog_title)}**. Not sent to {_md(target.host)}: {_md(result.error[:300])}"
        announced = False
        if isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            try:
                await interaction.channel.send(line, suppress_embeds=True)
                announced = True
            except discord.HTTPException:
                logger.warning("Could not post the approval message for %s", self.approval_id)
        if not announced:
            await _safe_followup_send(interaction, line, ephemeral=True)

    async def _interlink(
        self, interaction: discord.Interaction, wp_post_id: int, url: str, title: str, request_id: str
    ) -> None:
        """Link related older posts to the post just published. Never fails the approval."""
        try:
            links = await asyncio.to_thread(link_new_post, wp_post_id, url, title, request_id)
        except Exception:
            logger.exception("Interlinking failed for post %s", wp_post_id)
            return
        if not links or not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            return
        lines = [
            f"• {_md(link['source_title'][:120])} (anchor: “{_md(link['anchor'][:60])}”)"
            for link in links
        ]
        try:
            await interaction.channel.send(
                f"🔗 **Internal links added:** {len(links)} related post(s) now link to **{_md(title)}**\n"
                + "\n".join(lines),
                suppress_embeds=True,
            )
        except discord.HTTPException:
            logger.warning("Could not post the interlink summary for %s", self.approval_id)

    async def _on_reject(self, interaction: discord.Interaction) -> None:
        ok, rec = await self._validate_and_lock(interaction)
        if not ok or not rec:
            return

        blog_title = rec.get("blog_title") or self.approval_id
        actor = f"{interaction.user} ({interaction.user.id})"

        try:
            updated = await asyncio.to_thread(
                finalize_audit_status,
                self.approval_id,
                "REJECTED",
                actor,
            )
            if not updated:
                await _safe_followup_send(
                    interaction,
                    "Already processed by another action.",
                    ephemeral=True,
                )
                return

            await asyncio.to_thread(_ledger_record, self.approval_id, "REJECTED", actor)
            await asyncio.to_thread(record_decision, rec.get("request_id", ""), "REJECTED", actor)

            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True

            if interaction.message and interaction.message.embeds:
                emb = interaction.message.embeds[0].copy()
                emb.color = discord.Color.red()
                emb.add_field(
                    name="Approval Decision",
                    value=f"❌ REJECTED by {actor} (left as WordPress draft)",
                    inline=False,
                )
                await interaction.message.edit(embed=emb, view=self)

            if isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
                await interaction.channel.send(
                    f"❌ **Approval Decision (Rejected):** **{_md(blog_title)}** by {_md(actor)} (kept as draft)."
                )

            await _safe_followup_send(
                interaction,
                "Draft marked as REJECTED and left unpublished.",
                ephemeral=True,
            )
        except Exception as exc:
            logger.exception("Reject failed for %s", self.approval_id)
            await _safe_followup_send(
                interaction,
                f"Failed to reject: {exc}",
                ephemeral=True,
            )


class ApprovalBotClient(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self._expiry_task: asyncio.Task | None = None
        self._wordpress_task: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        self._expiry_task = asyncio.create_task(self._expiry_loop())
        self._wordpress_task = asyncio.create_task(self._wordpress_loop())

    async def _wordpress_loop(self) -> None:
        """TK-1527: send approved blogs to their clients' WordPress sites (and retry failed
        sends), and keep each blog's status in step with its post, every WP_SYNC_MINUTES."""
        await self.wait_until_ready()
        while not self.is_closed():
            if client_wordpress.enabled():
                try:
                    for line in await asyncio.to_thread(client_wordpress.run):
                        logger.info("WordPress: %s", line)
                except Exception:
                    logger.exception("WordPress send/sync pass failed")
            await asyncio.sleep(client_wordpress.sync_minutes() * 60)

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type == discord.InteractionType.component and interaction.data:
            custom_id = str(interaction.data.get("custom_id", ""))
            retry_match = _RETRY_ID_RE.match(custom_id)
            if retry_match:
                if not interaction.response.is_done():
                    try:
                        await interaction.response.defer(ephemeral=True)
                    except discord.NotFound:
                        return
                await handle_retry_interaction(interaction, retry_match.group(1))
                return
            topic_match = _TOPIC_ID_RE.match(custom_id)
            if topic_match:
                if not interaction.response.is_done():
                    try:
                        await interaction.response.defer(ephemeral=True)
                    except discord.NotFound:
                        return
                await handle_topic_review(interaction, topic_match.group(1), int(topic_match.group(2)))
                return
            link_match = _LINK_ID_RE.match(custom_id)
            if link_match:
                if not interaction.response.is_done():
                    try:
                        await interaction.response.defer(ephemeral=True)
                    except discord.NotFound:
                        return
                await handle_link_suggestion(interaction, link_match.group(1), int(link_match.group(2)))
                return
            rewrite_match = _REWRITE_ID_RE.match(custom_id)
            if rewrite_match:
                if not interaction.response.is_done():
                    try:
                        await interaction.response.defer(ephemeral=True)
                    except discord.NotFound:
                        return
                async with _decision_lock:
                    await handle_rewrite(interaction, rewrite_match.group(1), int(rewrite_match.group(2)))
                return
            match = _CUSTOM_ID_RE.match(custom_id)
            if match:
                approval_id = match.group(2)
                post_id = int(match.group(3)) if match.group(3) else None
                view = ApprovalView(approval_id, post_id)
                # Acknowledge within Discord's 3-second window before waiting
                # on the lock, which may be held by a slow publish.
                if not interaction.response.is_done():
                    try:
                        await interaction.response.defer(ephemeral=True)
                    except discord.NotFound:
                        logger.warning("Interaction expired before defer for %s", approval_id)
                        return
                async with _decision_lock:
                    if match.group(1) == "approve":
                        await view._on_approve(interaction)
                    else:
                        await view._on_reject(interaction)
                return

    async def _expiry_loop(self) -> None:
        await self.wait_until_ready()
        timeout_hours = float(os.environ.get("DISCORD_APPROVAL_TIMEOUT_HOURS", "72"))
        try:
            async with _decision_lock:
                added = await asyncio.to_thread(_ledger_seed_from_sheet)
            if added:
                logger.info("Seeded decision ledger with %d already-decided approvals", added)
        except Exception:
            logger.exception("Could not seed decision ledger from Audit_Log")
        while not self.is_closed():
            try:
                async with _decision_lock:
                    expired = await asyncio.to_thread(expire_stale_approvals, timeout_hours)
                    for rec in expired:
                        aid = rec.get("approval_id", "")
                        if aid:
                            await asyncio.to_thread(_ledger_record, aid, "EXPIRED", "SYSTEM_TIMEOUT")
                            await asyncio.to_thread(record_decision, rec.get("request_id", ""), "EXPIRED", "SYSTEM_TIMEOUT")
            except Exception:
                logger.exception("Error while checking 72-hour expirations")
            await asyncio.sleep(900)


DISCORD_SEND_TIMEOUT = 60.0


async def _send_channel_message(
    content: str | None = None,
    embed: discord.Embed | None = None,
    view: discord.ui.View | None = None,
    attachment: tuple[str, bytes] | None = None,
    channel_id: int | None = None,
    attachments: list[tuple[str, bytes]] | None = None,
    dedupe_marker: str | None = None,
) -> str:
    """Post one message and return "sent", or "already_sent" when a recent
    message in the channel already carries dedupe_marker in its embed footer.

    Errors raised while sending are re-raised to the caller (discord.py
    would otherwise only log them from inside its event handler).
    """
    _load_env_override(_ENV_PATH)
    token = os.environ["DISCORD_BOT_TOKEN"].strip()
    target_channel_id = channel_id or _channel_id()
    intents = discord.Intents.default()
    client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())
    outcome: dict[str, object] = {}

    @client.event
    async def on_ready():
        try:
            ch = client.get_channel(target_channel_id) or await client.fetch_channel(target_channel_id)
            if not isinstance(ch, (discord.TextChannel, discord.Thread)):
                raise RuntimeError(f"Discord channel {target_channel_id} is not a text channel or thread")
            if dedupe_marker:
                try:
                    me = client.user
                    async for msg in ch.history(limit=100):
                        if me is not None and msg.author.id == me.id and any(
                            dedupe_marker in ((e.footer.text if e.footer else "") or "") for e in msg.embeds
                        ):
                            outcome["result"] = "already_sent"
                            return
                except discord.Forbidden:
                    logger.warning("No Read Message History permission; cannot check for an earlier card")
            kwargs: dict[str, object] = {}
            if content is not None:
                kwargs["content"] = content
            if embed is not None:
                kwargs["embed"] = embed
            if view is not None:
                kwargs["view"] = view
            files = list(attachments or []) + ([attachment] if attachment is not None else [])
            if files:
                kwargs["files"] = [discord.File(io.BytesIO(data), filename=name) for name, data in files]
            if kwargs:
                await ch.send(**kwargs)  # type: ignore[call-overload]
            outcome["result"] = "sent"
        except Exception as exc:  # noqa: BLE001 - handed back to the caller
            outcome["error"] = exc
        finally:
            await client.close()

    try:
        await asyncio.wait_for(client.start(token), timeout=DISCORD_SEND_TIMEOUT)
    except asyncio.TimeoutError:
        if not client.is_closed():
            await client.close()
        raise TimeoutError(f"Discord send timed out after {DISCORD_SEND_TIMEOUT:.0f}s") from None
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    if "result" not in outcome:
        raise RuntimeError("Discord client closed before the message was sent")
    return str(outcome["result"])


def send_alert_embed(embed: discord.Embed, retry_request_id: str | None = None) -> str:
    """Post a failure / manual-intervention alert, with a Retry button when given a request ID."""
    view = RetryView(retry_request_id) if retry_request_id else None
    return asyncio.run(_send_channel_message(embed=embed, view=view, channel_id=_alert_channel_id()))


def send_discord_approval_request(
    approval_id: str,
    wp_post_id: int,
    blog_title: str,
    source_url: str,
    preview_url: str,
    seo_title: str,
    meta_description: str,
    ai_cost: str,
    link_domains: list[str] | None = None,
    quality_report: "QualityReport | None" = None,
    content_sheet_url: str = "",
    request_id: str = "",
    featured_image: dict | None = None,
    notes: list[dict] | None = None,
) -> str:
    """Post the approval card once. Returns "sent" or "already_sent".

    featured_image: {"path", "mime", "alt_text", "media_id", "media_url"}. The
    local file is attached and shown inline; without it the Media Library URL
    is used for the preview.
    """
    attachments: list[tuple[str, bytes]] = []
    image_name = None
    if featured_image and featured_image.get("path"):
        try:
            data = Path(featured_image["path"]).read_bytes()
        except OSError:
            logger.warning("Featured image file %s is missing; using the Media Library URL", featured_image["path"])
        else:
            ext = Path(featured_image["path"]).suffix.lower() or ".jpg"
            image_name = f"featured-{approval_id}{ext}"
            attachments.append((image_name, data))
    embed = build_approval_embed(
        approval_id=approval_id,
        blog_title=blog_title,
        source_url=source_url,
        preview_url=preview_url,
        seo_title=seo_title,
        meta_description=meta_description,
        ai_cost=ai_cost,
        link_domains=link_domains,
        quality_report=quality_report,
        content_sheet_url=content_sheet_url,
        request_id=request_id,
        featured_image=featured_image,
        image_attachment_name=image_name,
        has_draft=bool(int(wp_post_id or 0)),
        notes=notes,
    )
    view = ApprovalView(approval_id=approval_id, wp_post_id=int(wp_post_id or 0))
    return asyncio.run(
        _send_channel_message(
            embed=embed,
            view=view,
            attachments=attachments,
            dedupe_marker=f"Approval ID: {approval_id}",
        )
    )


if __name__ == "__main__":
    from reliability import install_discord_voice_filter, install_log_redaction, utf8_console

    utf8_console()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    install_log_redaction()
    install_discord_voice_filter()
    bot = ApprovalBotClient()
    bot.run(os.environ["DISCORD_BOT_TOKEN"].strip())