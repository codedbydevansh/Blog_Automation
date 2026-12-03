import asyncio
import logging
import os
import re
from pathlib import Path
import discord

from sheets_client import (
    expire_stale_approvals,
    finalize_audit_status,
    get_audit_record,
)
from wp_publisher import publish_wordpress_post_by_id, revert_wordpress_post_to_draft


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


_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
_load_env_override(_ENV_PATH)

logger = logging.getLogger("discord-approver")

# Serialises every Audit_Log state change made by this bot process (approve,
# reject, expiry) so the check-PENDING -> act -> finalize sequence cannot
# interleave with another decision on the same record.
_decision_lock = asyncio.Lock()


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


def build_approval_embed(
    approval_id: str,
    blog_title: str,
    source_url: str,
    preview_url: str,
    seo_title: str,
    meta_description: str,
    ai_cost: str,
) -> discord.Embed:
    embed = discord.Embed(
        title="✅ Draft Generated — Approval Required",
        description=f"**{blog_title}**",
        color=discord.Color.gold(),
    )
    embed.add_field(name="Blog Title", value=blog_title[:1024], inline=False)
    embed.add_field(name="Source Social Post URL", value=source_url or "N/A", inline=False)
    embed.add_field(name="WordPress Preview URL", value=preview_url, inline=False)
    embed.add_field(name="SEO Title", value=seo_title[:1024], inline=True)
    embed.add_field(name="Estimated AI Cost", value=ai_cost[:256], inline=True)
    embed.add_field(name="Meta Description", value=meta_description[:1024], inline=False)
    embed.set_footer(text=f"Approval ID: {approval_id} • Expires in 72 hours")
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


class ApprovalView(discord.ui.View):
    def __init__(self, approval_id: str, wp_post_id: int | None):
        super().__init__(timeout=None)
        self.approval_id = approval_id
        # The post ID is baked into the button so a later edit to the
        # Audit_Log sheet cannot redirect the approval to a different post.
        self.wp_post_id = wp_post_id
        suffix = f":{wp_post_id}" if wp_post_id is not None else ""

        approve_btn = discord.ui.Button(
            label="Approve & Publish",
            style=discord.ButtonStyle.success,
            custom_id=f"approve:{approval_id}{suffix}",
        )
        reject_btn = discord.ui.Button(
            label="Reject",
            style=discord.ButtonStyle.danger,
            custom_id=f"reject:{approval_id}{suffix}",
        )
        approve_btn.callback = self._on_approve
        reject_btn.callback = self._on_reject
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
        if self.wp_post_id is None or sheet_post_id != str(self.wp_post_id):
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
                f"This draft is already **{current_status}** (decided by {rec.get('decided_by') or 'N/A'}). Duplicate action ignored.",
                ephemeral=True,
            )
            return False, None

        return True, rec

    async def _on_approve(self, interaction: discord.Interaction) -> None:
        ok, rec = await self._validate_and_lock(interaction)
        if not ok or not rec:
            return

        wp_post_id = self.wp_post_id
        if wp_post_id is None:  # already refused by _validate_and_lock; narrows the type
            return
        blog_title = rec.get("blog_title") or f"Post #{wp_post_id}"
        actor = f"{interaction.user} ({interaction.user.id})"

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
                # The post went live but the audit record could not be marked
                # APPROVED (another decision won, or Sheets failed). Put the post
                # back to draft so WordPress matches the audit log.
                reverted = await self._revert_to_draft(wp_post_id)
                await _safe_followup_send(
                    interaction,
                    "Could not record the approval in the Audit_Log (already decided, or Sheets error). "
                    + ("The post was returned to draft." if reverted
                       else f"**Post #{wp_post_id} is still live and could not be reverted — check WordPress.**"),
                    ephemeral=True,
                )
                return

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

            if isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
                await interaction.channel.send(
                    f"🚀 **Successfully Published:** **{blog_title}**\nLive URL: {published_url}"
                )

            await _safe_followup_send(
                interaction,
                f"Published WordPress post #{wp_post_id}: {published_url}",
                ephemeral=True,
            )
        except Exception as exc:
            logger.exception("Approve & Publish failed for %s", self.approval_id)
            await _safe_followup_send(
                interaction,
                f"Failed to publish: {exc}",
                ephemeral=True,
            )

    async def _revert_to_draft(self, wp_post_id: int) -> bool:
        try:
            await asyncio.to_thread(revert_wordpress_post_to_draft, wp_post_id)
            logger.error(
                "Reverted post %s to draft: approval %s could not be finalized",
                wp_post_id, self.approval_id,
            )
            return True
        except Exception:
            logger.critical(
                "Post %s is LIVE but approval %s was not recorded, and reverting to draft failed",
                wp_post_id, self.approval_id, exc_info=True,
            )
            return False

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
                    f"❌ **Approval Decision (Rejected):** **{blog_title}** by {actor} (kept as draft)."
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

    async def setup_hook(self) -> None:
        self._expiry_task = asyncio.create_task(self._expiry_loop())

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type == discord.InteractionType.component and interaction.data:
            custom_id = str(interaction.data.get("custom_id", ""))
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
        while not self.is_closed():
            try:
                async with _decision_lock:
                    await asyncio.to_thread(expire_stale_approvals, timeout_hours)
            except Exception:
                logger.exception("Error while checking 72-hour expirations")
            await asyncio.sleep(900)


async def _send_channel_message(
    content: str | None = None,
    embed: discord.Embed | None = None,
    view: discord.ui.View | None = None,
) -> None:
    _load_env_override(_ENV_PATH)
    token = os.environ["DISCORD_BOT_TOKEN"].strip()
    target_channel_id = _channel_id()
    intents = discord.Intents.default()
    client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())

    @client.event
    async def on_ready():
        try:
            ch = client.get_channel(target_channel_id) or await client.fetch_channel(target_channel_id)
            if isinstance(ch, (discord.TextChannel, discord.Thread)):
                kwargs: dict[str, object] = {}
                if content is not None:
                    kwargs["content"] = content
                if embed is not None:
                    kwargs["embed"] = embed
                if view is not None:
                    kwargs["view"] = view
                if kwargs:
                    await ch.send(**kwargs)  # type: ignore[arg-type]
        finally:
            await client.close()

    await client.start(token)


def send_discord_approval_request(
    approval_id: str,
    wp_post_id: int,
    blog_title: str,
    source_url: str,
    preview_url: str,
    seo_title: str,
    meta_description: str,
    ai_cost: str,
) -> None:
    embed = build_approval_embed(
        approval_id=approval_id,
        blog_title=blog_title,
        source_url=source_url,
        preview_url=preview_url,
        seo_title=seo_title,
        meta_description=meta_description,
        ai_cost=ai_cost,
    )
    view = ApprovalView(approval_id=approval_id, wp_post_id=int(wp_post_id))
    asyncio.run(_send_channel_message(embed=embed, view=view))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    bot = ApprovalBotClient()
    bot.run(os.environ["DISCORD_BOT_TOKEN"].strip())