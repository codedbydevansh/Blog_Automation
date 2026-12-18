"""Site research once per client, saved in Supabase (site_profiles) and shown in the admin panel.

What is saved for each client:
  profile    niche, audience, tone of voice, content pillars, offerings, ... (the site profile
             the topic planner uses), built from one crawl of the client's website and one
             model call
  logo_url   the logo the website declares (schema.org logo, header logo image, else its
             apple-touch-icon), '' when it has none
  image_style  the look of the featured images already on the client's blog, described by a
             vision model (image_style.py), {} when the blog shows none; new featured
             images are generated in that style, never copied

Research runs for a client that has none saved yet: a new client is researched on the
next batch run (active clients only), and `python src/runner.py --research-clients` does it
for every client now. The saved profile is then reused by every planning run (it no longer
expires, see TOPIC_PLANNER_PROFILE_DAYS) until `--research-clients --refresh-profile`
rebuilds it, or until the team changes a content profile setting in the admin panel (niche,
tone, audience, pillars, keywords or the website: clients.profile_changed_at). Then the
profile is researched again with those settings as fixed facts, so the rest of it (what the
business does, offerings, the reader's next step) agrees with them; runner.ProfileWatch does
it within seconds, and a batch or Generate blog does it first if the watch has not. A changed
website is researched again in full (logo and image style too). A setting filled in on the
client's page always wins over what research found.

Settings (.env):
  CLIENT_RESEARCH_AUTO  true | false (default true): research new active clients in the batch run
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from collections.abc import Callable

from reliability import env_flag

logger = logging.getLogger("client_research")

# A website searched without finding a logo is searched again after this long.
LOGO_RECHECK = timedelta(days=7)
# A blog where no featured images were found (or the look could not be read) is looked at again after this long.
IMAGE_STYLE_RECHECK = timedelta(days=30)
# The batch run retries a client whose research failed after this long (this process only).
RETRY_AFTER_S = 6 * 3600
_failed_at: dict[str, float] = {}


@dataclass
class Outcome:
    client_id: str
    profile: str = ""     # "saved", "kept" or "" (failed: see error)
    logo_url: str = ""
    logo: str = ""        # "found", "none found", "kept", "skipped" or "" (failed)
    image_style: str = "" # "found", "none found", "kept", "off" or "" (failed)
    error: str = ""

    def describe(self) -> str:
        parts = [f"profile {self.profile}" if self.profile else "",
                 f"logo {self.logo}" + (f" ({self.logo_url})" if self.logo == "found" else "") if self.logo else "",
                 f"image style {self.image_style}" if self.image_style else ""]
        text = ", ".join(p for p in parts if p) or "nothing done"
        return f"{text}; problem: {self.error}" if self.error else text


def auto_enabled() -> bool:
    return env_flag("CLIENT_RESEARCH_AUTO", True)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def profile_missing(row: dict | None) -> bool:
    from topic_planner import PROFILE_VERSION

    return not row or not isinstance(row.get("profile"), dict) or (row.get("profile_version") or 1) < PROFILE_VERSION


def logo_missing(row: dict | None, now: datetime | None = None) -> bool:
    if not row:
        return True
    if str(row.get("logo_url") or "").strip():
        return False
    checked = _parse(row.get("logo_checked_at"))
    return checked is None or (now or _now()) - checked >= LOGO_RECHECK


def image_style_missing(row: dict | None, now: datetime | None = None) -> bool:
    """No image style saved yet, or none found and the recheck time has passed."""
    import image_style

    if not image_style.research_enabled():
        return False
    if not row:
        return True
    found = row.get("image_style")
    if isinstance(found, dict) and str(found.get("style") or "").strip():
        # Saved before brand colours were added: look again (only this step runs).
        return int(found.get("version") or 1) < image_style.STYLE_VERSION
    checked = _parse(row.get("image_style_checked_at"))
    return checked is None or (now or _now()) - checked >= IMAGE_STYLE_RECHECK


def profile_outdated(row: dict | None, client: Any) -> bool:
    """The team changed a content profile setting after the saved profile was built."""
    changed = _parse(getattr(client, "profile_changed_at", ""))
    if changed is None or not row:
        return False
    built = _parse(row.get("profile_updated_at"))
    return built is None or changed > built


def website_changed(row: dict | None, client: Any) -> bool:
    """The saved research is of another website than the client's current one."""
    cache = (row or {}).get("crawl_cache")
    saved = str(cache.get("publish_host") or "") if isinstance(cache, dict) else ""
    host = str(getattr(client, "host", "") or "")
    return bool(saved and host) and saved.removeprefix("www.") != host.removeprefix("www.")


def needs_research(row: dict | None) -> bool:
    return profile_missing(row) or logo_missing(row) or image_style_missing(row)


def _valid_logo_url(url: str) -> str:
    url = (url or "").strip()
    bad = any(ch.isspace() or ch in "\"'<>" for ch in url)
    return url if url.startswith("https://") and len(url) <= 1000 and not bad else ""


def research(client: Any, registry: Any, *, refresh: bool = False, ask: Callable | None = None,
             crawl: Callable | None = None, find_logo: Callable | None = None,
             find_style: Callable | None = None) -> Outcome:
    """Research one client's website and save what was found. Does only what is missing
    (refresh: rebuild all of it). Never raises: problems are in the outcome's error."""
    import topic_planner as tp

    out = Outcome(client.client_id)
    errors: list[str] = []
    try:
        row = registry.get_site_profile(client.client_id)
    except Exception as exc:  # noqa: BLE001 - reported in the outcome
        out.error = f"could not read the saved research: {exc}"
        return out

    if website_changed(row, client):
        logger.info("%s's website changed to %s: researching it again in full (profile, logo, image style)",
                    client.client_id, client.host)
        refresh = True
    outdated = profile_outdated(row, client)
    if refresh or profile_missing(row) or outdated:
        try:
            if outdated:
                logger.info("%s's content profile settings changed in the admin panel: researching the profile "
                            "again with them", client.client_id)
            base = tp.normalize_site_url(client.website_url)
            snap = (crawl or tp.crawl_site)(base, deep=True)
            profile = tp.build_profile(snap, ask or tp.default_ask(), settings=tp.team_settings_text(client))
            # Never before the edit it answers (the database's clock), or a slow clock here would
            # make the new profile look outdated again.
            changed = _parse(getattr(client, "profile_changed_at", ""))
            built = max(_now(), changed) if changed else _now()
            at = built.isoformat(timespec="microseconds")
            registry.save_site_profile(client.client_id, {
                "profile": profile.model_dump(), "profile_version": tp.PROFILE_VERSION, "profile_updated_at": at,
                # The planner reuses these post lists when it plans for the same site.
                "crawl_saved_at": at, "crawl_cache": {"saved_at": at, "publish_host": snap.host,
                                                      "research": tp._snapshot_to_cache(snap), "publish": None}})
            out.profile = "updated with the new settings" if outdated and not refresh else "saved"
        except Exception as exc:  # noqa: BLE001 - one client's site must not stop the others
            errors.append(f"site profile: {str(exc)[:200]}")
    else:
        out.profile = "kept"

    if client.has_logo:
        out.logo = "skipped"   # the logo set in the admin panel is used
    elif refresh or logo_missing(row):
        import branding

        try:
            found = (find_logo or branding.fetch_website_logo)(client.website_url)
            url = _valid_logo_url(found[1]) if found else ""
            registry.save_site_profile(client.client_id, {"logo_url": url, "logo_checked_at": _now().isoformat(timespec="seconds")})
            out.logo_url, out.logo = url, ("found" if url else "none found")
        except Exception as exc:  # noqa: BLE001 - reported in the outcome
            errors.append(f"logo: {str(exc)[:200]}")
    else:
        out.logo, out.logo_url = "kept", str((row or {}).get("logo_url") or "")

    import image_style

    if not image_style.research_enabled():
        out.image_style = "off"
    elif refresh or image_style_missing(row):
        try:
            found = (find_style or image_style.research)(client.website_url)
            registry.save_site_profile(client.client_id, {
                "image_style": found or {}, "image_style_checked_at": _now().isoformat(timespec="seconds")})
            out.image_style = "found" if found else "none found"
        except Exception as exc:  # noqa: BLE001 - reported in the outcome; retried on a later run
            errors.append(f"image style: {str(exc)[:200]}")
    else:
        out.image_style = "kept"

    out.error = "; ".join(errors)
    return out


def research_new_clients(registry: Any, clients: list | None = None, *, limit: int = 2) -> list[Outcome]:
    """Batch run: research active clients that have nothing saved yet (at most `limit` a run,
    so a run with many new clients does not stall). A failed client waits RETRY_AFTER_S."""
    if not auto_enabled():
        return []
    clients = clients if clients is not None else registry.active_clients()
    outcomes: list[Outcome] = []
    for client in clients:
        if len(outcomes) >= limit:
            break
        if time.monotonic() - _failed_at.get(client.client_id, -RETRY_AFTER_S) < RETRY_AFTER_S:
            continue
        try:
            row = registry.get_site_profile(client.client_id)
        except Exception as exc:  # noqa: BLE001 - the table may be missing; try next run
            logger.warning("Client research skipped: %s", str(exc)[:200])
            return outcomes
        if not (profile_missing(row) or profile_outdated(row, client) or website_changed(row, client)
                or (not client.has_logo and logo_missing(row)) or image_style_missing(row)):
            continue
        outcome = research(client, registry)
        outcomes.append(outcome)
        if outcome.error:
            _failed_at[client.client_id] = time.monotonic()
            logger.warning("Site research for %s (%s): %s", client.client_id, client.host, outcome.describe())
        else:
            _failed_at.pop(client.client_id, None)
            logger.info("Site research for %s (%s): %s", client.client_id, client.host, outcome.describe())
    return outcomes


def refresh_if_changed(client: Any, registry: Any) -> Outcome | None:
    """Research `client` again now if its profile settings or website changed since its profile
    was built (None: nothing to do, or the saved research could not be read). Never raises."""
    try:
        row = registry.get_site_profile(client.client_id)
    except Exception as exc:  # noqa: BLE001 - the planner then uses what is saved
        logger.warning("Could not check %s's saved research: %s", client.client_id, str(exc)[:200])
        return None
    if not row or not (profile_outdated(row, client) or website_changed(row, client)):
        return None
    outcome = research(client, registry)
    if outcome.error:
        logger.warning("Site research for %s (%s): %s", client.client_id, client.host, outcome.describe())
    else:
        logger.info("Site research for %s (%s): %s", client.client_id, client.host, outcome.describe())
    return outcome
