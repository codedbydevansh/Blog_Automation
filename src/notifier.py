"""Discord alerts for failed executions and requests that need a person.

The "draft created" notification is the approval card itself
(discord_approval_bot.send_discord_approval_request). This module covers the
other two cases:

* execution failed, will retry automatically (RETRY_REQUIRED)
* manual intervention required: validation errors, duplicates, permanent
  errors, or automatic retries exhausted (FAILED) - with a Retry button

Alerts are best effort: a Discord outage is logged, never raised, so it can
never fail a request or stop the batch.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from collections.abc import Callable, Iterator

import discord
from discord.utils import escape_markdown

from reliability import ErrorInfo, redact, retry_call

logger = logging.getLogger("notifier")

# The client whose request is running: its Discord switch in the admin panel
# (clients.discord_notifications). Off = no approval card and no failure alert about it.
_client_discord: ContextVar[bool] = ContextVar("client_discord", default=True)


@contextmanager
def discord_for_client(client) -> Iterator[bool]:
    """Inside it, Discord messages about this request follow the client's switch. A client whose
    switch is unset counts as off (the default); no client at all (the shared site) stays on."""
    on = getattr(client, "discord_notifications", False) is True if client is not None else True
    token = _client_discord.set(on)
    try:
        yield on
    finally:
        _client_discord.reset(token)


def discord_on() -> bool:
    """False while a request of a client with Discord notifications switched off runs."""
    return _client_discord.get()

_GUIDANCE = {
    "validation": "Fix the fields listed above in the sheet row, then set Status (column D) to RETRY.",
    "research": ("Research found too few current sources, so the post was not written. Add trusted sites to "
                 "config/grounding.json or make the topic more specific, then set Status (column D) to RETRY."),
    "duplicate": "This asks for content that already exists. Delete the row, or change it and set Status to RETRY.",
    "auth": "Credentials were rejected. Check WP_USERNAME / WP_APP_PASSWORD or OPENROUTER_API_KEY in .env, then retry.",
    "billing": "The LLM account is out of credit. Top it up, then retry.",
    "config": "Configuration problem. Fix .env as the error describes, then retry.",
    "content": "The generated article was empty after HTML sanitising. Retry to generate it again.",
    "wordpress_state": "WordPress changed the post status on create. Check the site's plugins before retrying.",
    "image_generation": "The featured image could not be generated. Retry; if it persists, check IMAGE_MODEL or set FEATURED_IMAGE_ENABLED=false.",
    "llm_output": "The model kept returning unusable output. Retry; if it persists, switch model or provider.",
    "timeout": "A service did not answer in time.",
    "network": "A service could not be reached.",
    "rate_limit": "A service is rate-limiting the agent.",
    "server": "A service returned a server error.",
    "internal": "Unexpected error inside the agent. The traceback is in logs/executions.jsonl under this execution ID.",
}


@dataclass
class Alert:
    kind: str                       # "retry_scheduled" | "manual_intervention"
    request_id: str
    execution_id: str
    sheet_row: int
    blog_title: str = ""
    stage: str = ""
    error: ErrorInfo | None = None
    attempt: int = 0
    max_attempts: int = 0
    final_status: str = ""
    reason: str = ""                # why a person is needed (manual_intervention)
    details: list[str] = field(default_factory=list)
    sheet_url: str = ""
    models: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    duration_s: float = 0.0
    wp_post_id: int | None = None

    @property
    def retry_button(self) -> bool:
        return self.kind == "manual_intervention" and bool(self.request_id)


def _md(text: str) -> str:
    return escape_markdown(text or "", as_needed=False)


def next_step(alert: Alert) -> str:
    kind = alert.error.kind if alert.error else ""
    guidance = _GUIDANCE.get(kind, "")
    if kind == "auth":
        if "wordpress" in alert.stage:
            guidance = "WordPress rejected the credentials. Check WP_USERNAME / WP_APP_PASSWORD in .env and the user's role, then retry."
        elif "content" in alert.stage:
            guidance = "The LLM provider rejected the API key. Check OPENROUTER_API_KEY in .env, then retry."
    if alert.kind == "retry_scheduled":
        return (
            f"{guidance} Will retry automatically on the next run "
            f"(attempt {alert.attempt + 1} of {alert.max_attempts}); completed steps are not repeated."
        ).strip()
    if kind in ("timeout", "network", "rate_limit", "server", "internal", "llm_output") and alert.attempt >= alert.max_attempts:
        guidance = f"{guidance} All {alert.max_attempts} automatic attempts failed. Check the service, then press Retry."
    return guidance or "Investigate the error, then press Retry or set Status to RETRY."


def build_alert_embed(alert: Alert) -> discord.Embed:
    if alert.kind == "retry_scheduled":
        title = "❌ Execution Failed — Retrying Automatically"
        color = discord.Color.red()
    else:
        title = "🛑 Manual Intervention Required"
        color = discord.Color.dark_red()
    desc = f"**{_md(alert.blog_title)[:300]}**" if alert.blog_title else "*(no title)*"
    if alert.reason:
        desc += f"\n{_md(alert.reason)[:500]}"
    embed = discord.Embed(title=title, description=desc, color=color)

    embed.add_field(name="Request ID", value=f"`{alert.request_id or 'n/a'}`", inline=True)
    embed.add_field(name="Execution ID", value=f"`{alert.execution_id}`", inline=True)
    row = f"Row {alert.sheet_row}"
    if alert.sheet_url.startswith("https://"):
        row = f"[{row}]({alert.sheet_url})"
    embed.add_field(name="Sheet Row", value=row, inline=True)
    embed.add_field(name="Status", value=f"`{alert.final_status}`", inline=True)
    if alert.max_attempts:
        embed.add_field(name="Attempt", value=f"{alert.attempt} of {alert.max_attempts}", inline=True)
    if alert.stage:
        embed.add_field(name="Failed Stage", value=_md(alert.stage), inline=True)
    if alert.error:
        err = alert.error
        embed.add_field(
            name="Error",
            value=(
                f"**{_md(err.type)}** · kind `{err.kind}` · "
                f"{'retryable' if err.retryable else 'not retryable'}\n"
                f"```{redact(err.message)[:900].replace('`', chr(39))}```"
            )[:1024],
            inline=False,
        )
    if alert.details:
        lines = "\n".join(f"• {_md(d)[:200]}" for d in alert.details[:10])
        embed.add_field(name="Problems Found", value=lines[:1024], inline=False)
    if alert.wp_post_id:
        embed.add_field(name="WordPress Draft", value=f"Post #{alert.wp_post_id} already exists and will be reused", inline=False)
    embed.add_field(name="Next Step", value=_md(next_step(alert))[:1024], inline=False)
    usage = f"{alert.duration_s:.1f}s"
    if alert.models:
        usage += f" · {_md(', '.join(alert.models))[:300]}"
    usage += f" · ${alert.cost_usd:.4f}"
    embed.add_field(name="Execution", value=usage, inline=False)
    embed.set_footer(text=f"Request ID: {alert.request_id} • Execution ID: {alert.execution_id}")
    return embed


Transport = Callable[[discord.Embed, "str | None"], object]


def _default_transport(embed: discord.Embed, retry_request_id: str | None) -> object:
    from discord_approval_bot import send_alert_embed

    return send_alert_embed(embed, retry_request_id)


def _env_alert_limit() -> int:
    import os

    raw = os.environ.get("MAX_ALERTS_PER_RUN", "").strip()
    return max(1, min(int(raw), 500)) if raw.isdigit() else 25


class Notifier:
    """One instance per batch. At most max_alerts request alerts are posted,
    so a sheet full of bad rows cannot flood the channel; the rest are logged
    and counted in a single summary (see flush_suppressed)."""

    def __init__(
        self,
        transport: Transport | None = None,
        attempts: int = 3,
        enabled: bool = True,
        max_alerts: int | None = None,
        notify_retries: bool | None = None,
    ):
        self.transport = transport or _default_transport
        self.attempts = attempts
        self.enabled = enabled
        self.max_alerts = max_alerts if max_alerts is not None else _env_alert_limit()
        # "Retrying automatically" alerts need nobody, so they are only logged
        # unless ALERT_ON_RETRY=true. Requests that need a person always alert.
        if notify_retries is None:
            notify_retries = os.environ.get("ALERT_ON_RETRY", "false").strip().lower() in {"1", "true", "yes", "on"}
        self.notify_retries = notify_retries
        self.sent = 0
        self.suppressed = 0
        # Requests whose failure this run already dealt with: posted, or deliberately not
        # posted (ALERT_ON_RETRY off). The per-client alert pass (alerts.py) does not post them again.
        self.handled_requests: set[str] = set()

    def wants(self, alert: Alert) -> bool:
        """Whether this kind of alert is posted to Discord at all."""
        return self.enabled and (alert.kind != "retry_scheduled" or self.notify_retries)

    def send(self, alert: Alert) -> bool:
        if not discord_on():
            # The client's Discord notifications are off: the failure stays in the sheet and the panel.
            logger.info("Not posting %s alert for %s: Discord notifications are off for its client",
                        alert.kind, alert.request_id)
            if alert.request_id:
                self.handled_requests.add(alert.request_id)
            return False
        if not self.wants(alert):
            if alert.request_id:
                self.handled_requests.add(alert.request_id)
            return False
        if self.sent >= self.max_alerts:
            self.suppressed += 1
            logger.warning(
                "Alert limit (%d) reached; not posting %s alert for %s (%s)",
                self.max_alerts, alert.kind, alert.request_id, alert.execution_id,
            )
            return False
        try:
            embed = build_alert_embed(alert)
            retry_call(
                lambda: self.transport(embed, alert.request_id if alert.retry_button else None),
                attempts=self.attempts,
                base_delay=2.0,
                label="Discord alert",
            )
            self.sent += 1
            if alert.request_id:
                self.handled_requests.add(alert.request_id)
            return True
        except Exception as exc:
            logger.error(
                "Could not send Discord %s alert for %s (%s): %s",
                alert.kind, alert.request_id, alert.execution_id, redact(str(exc))[:300],
            )
            return False

    def flush_suppressed(self) -> bool:
        """Post one summary for the alerts held back by the per-run limit."""
        if not self.suppressed:
            return False
        count, self.suppressed = self.suppressed, 0
        return self.system_alert(
            "More requests need attention",
            f"{count} more alert(s) were not posted this run (limit {self.max_alerts}). "
            "Run `python src/runner.py --list-failed` or filter column D for FAILED / RETRY_REQUIRED.",
            next_step="Review the listed rows; details are in the Execution_Log sheet.",
        )

    def system_alert(self, title: str, message: str, next_step: str = "") -> bool:
        """A problem that blocks the whole batch (e.g. bad configuration)."""
        if not self.enabled:
            return False
        try:
            embed = discord.Embed(title=f"🛑 {title}", description=_md(redact(message))[:3500], color=discord.Color.dark_red())
            embed.add_field(
                name="Next Step",
                value=next_step or "Fix the configuration in .env; no requests were processed or marked failed.",
            )
            retry_call(lambda: self.transport(embed, None), attempts=self.attempts, base_delay=2.0, label="Discord alert")
            return True
        except Exception as exc:
            logger.error("Could not send Discord system alert: %s", redact(str(exc))[:300])
            return False

    def client_alert(self, title: str, message: str, *, client: str = "", blog_id: str = "",
                     next_step: str = "", color: discord.Color | None = None) -> bool:
        """One per-client alert (TK-1529, alerts.py): it names the client and the blog. True = posted."""
        if not self.enabled:
            return False
        try:
            embed = discord.Embed(title=f"⚠️ {_md(title)[:200]}", description=_md(redact(message))[:3500],
                                  color=color or discord.Color.orange())
            if client:
                embed.add_field(name="Client", value=_md(client)[:1024], inline=True)
            if blog_id:
                embed.add_field(name="Blog ID", value=f"`{blog_id[:200]}`", inline=True)
            if next_step:
                embed.add_field(name="Next Step", value=_md(next_step)[:1024], inline=False)
            retry_call(lambda: self.transport(embed, None), attempts=self.attempts, base_delay=2.0, label="Discord alert")
            return True
        except Exception as exc:
            logger.error("Could not send Discord client alert %r: %s", title[:80], redact(str(exc))[:300])
            return False
