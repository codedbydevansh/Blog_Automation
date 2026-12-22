"""End-to-end reliability scenarios for the blog automation pipeline.

Runs the real runner.run_batch -> pipeline -> wp_publisher / validation /
quality evaluator / execution log code against in-memory fakes of the
external services (Google Sheets, WordPress REST, LLM, Discord), with
failures injected at the boundaries. No network calls are made.

    python tests/reliability_harness.py            # run all, write the report
    python -m pytest tests/test_reliability.py     # same scenarios under pytest

The report goes to docs/reliability-test-report.md and the raw execution
log to docs/test-evidence/reliability-executions.jsonl.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from collections.abc import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

# The humanizer calls the live LLM. tests/conftest.py turns it off under pytest; do the
# same here so a standalone run (python tests/reliability_harness.py) stays offline too.
os.environ["HUMANIZER_ENABLED"] = "false"

import requests  # noqa: E402

import reliability  # noqa: E402
import runner  # noqa: E402
import wp_publisher  # noqa: E402
from content_evaluator import BlogJudgement, ContentRequest, evaluate_content, load_settings  # noqa: E402
from content_generator import ContentPackage  # noqa: E402
from content_reviser import run_quality_gate  # noqa: E402
from execution_log import ExecutionLogger  # noqa: E402
from llm_client import record_usage, reset_usage, usage_snapshot  # noqa: E402
from notifier import Notifier  # noqa: E402
from pipeline import Generated, PipelineConfig, Services  # noqa: E402
from request_store import RequestStore  # noqa: E402
from sheets_client import COLUMNS, MAIN_COLUMNS  # noqa: E402
from validation import ValidationSettings  # noqa: E402

SITE = "https://blog.example.com"
reliability.set_sleep(lambda _s: None)  # backoff without waiting


class SimulatedCrash(BaseException):
    """Stands in for the Python process dying mid-execution (not an Exception)."""


# ---------------------------------------------------------------------------
# Fake Google Sheet
# ---------------------------------------------------------------------------
def make_row(
    title: str = "How small teams ship reliable automations",
    audience: str = "operations managers",
    tone: str = "Practical and clear",
    keywords: str = "workflow automation, reliability",
    website: str = SITE,
    source: str = "",
    status: str = "",
    request_id: str = "",
) -> list[str]:
    row = [""] * len(MAIN_COLUMNS)
    for key, val in {
        "topic": title, "audience": audience, "tone": tone, "keywords": keywords,
        "website": website, "source_url": source, "status": status, "request_id": request_id,
    }.items():
        row[COLUMNS[key]] = val
    return row


class FakeSheet:
    def __init__(self, rows: list[list[str]]):
        self.data = [[name for _, name in MAIN_COLUMNS]] + [list(r) for r in rows]
        self.update_calls = 0
        self.fail_plan: list[tuple[int, str]] = []  # (row, status being written) -> raise once

    def rows(self) -> list[list[str]]:
        return [list(r) for r in self.data]

    def ensure_headers(self, rows) -> None:
        pass

    def update(self, row: int, fields: dict[str, str]) -> None:
        self.update_calls += 1
        for i, (r, status) in enumerate(self.fail_plan):
            if r == row and fields.get("status") == status:
                self.fail_plan.pop(i)
                raise requests.ConnectionError("Simulated Google Sheets outage (connection reset)")
        line = self.data[row - 1]
        for key, val in fields.items():
            line[COLUMNS[key]] = str(val)

    def row_url(self, row: int) -> str:
        return f"https://docs.google.com/spreadsheets/d/FAKE/edit#gid=0&range=A{row}"

    def get(self, row: int, key: str) -> str:
        return self.data[row - 1][COLUMNS[key]]

    def set(self, row: int, key: str, value: str) -> None:
        self.data[row - 1][COLUMNS[key]] = value

    def append(self, row: list[str]) -> int:
        self.data.append(list(row))
        return len(self.data)


# ---------------------------------------------------------------------------
# Fake WordPress REST API (patched in as wp_publisher.requests)
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(self, status_code: int, data: Any = None, text: str = "", url: str = ""):
        self.status_code = status_code
        self._data = data
        self.text = text or (json.dumps(data) if data is not None else "")
        self.url = url
        self.headers: dict[str, str] = {}

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeWordPress:
    AGENT_USER_ID = 7
    RequestException = requests.RequestException
    Timeout = requests.Timeout
    ConnectionError = requests.ConnectionError

    def __init__(self):
        self.posts: dict[int, dict] = {}
        self.next_id = 101
        self.create_plan: list[str] = []
        self.create_calls = 0
        self.search_calls = 0
        self.media: dict[int, dict] = {}
        self.upload_plan: list[str] = []
        self.upload_calls = 0

    def post(self, url, auth=None, headers=None, json: dict | None = None, timeout=None, data=None,  # noqa: A002
             params=None):
        body: dict = json or {}
        if url.endswith("/wp-json/wp/v2/media"):
            self.upload_calls += 1
            action = self.upload_plan.pop(0) if self.upload_plan else "ok"
            if action.isdigit():
                return FakeResponse(int(action), {"code": "simulated", "message": "Simulated media error"}, url=url)
            disposition = (headers or {}).get("Content-Disposition", "")
            filename = disposition.split('filename="', 1)[-1].rstrip('"')
            mid = self.next_id
            self.next_id += 1
            self.media[mid] = {
                "id": mid, "author": self.AGENT_USER_ID, "title": filename.rsplit(".", 1)[0],
                # Like WordPress: a raw-body upload takes its description from the query string.
                "description": str((params or {}).get("description") or ""),
                "alt_text": "", "mime": (headers or {}).get("Content-Type", ""), "bytes": len(data or b""),
                "source_url": f"{SITE}/wp-content/uploads/{filename}",
            }
            if action == "timeout_after":
                raise requests.Timeout("Read timed out (the server stored the upload; the response was lost)")
            return FakeResponse(201, {"id": mid, "source_url": self.media[mid]["source_url"]}, url=url)
        if "/wp-json/wp/v2/media/" in url:
            mid = int(url.rstrip("/").rsplit("/", 1)[-1])
            self.media[mid].update(body)
            return FakeResponse(200, {"id": mid}, url=url)
        if "/wp-json/rankmath/" in url:
            return FakeResponse(404, {"code": "rest_no_route"}, url=url)   # a site without Rank Math
        if url.endswith("/wp-json/wp/v2/posts"):
            self.create_calls += 1
            action = self.create_plan.pop(0) if self.create_plan else "ok"
            if action == "timeout_before":
                raise requests.Timeout("HTTPSConnectionPool: Read timed out. (read timeout=45)")
            if action.isdigit():
                code = int(action)
                return FakeResponse(code, {"code": f"simulated_{code}", "message": "Simulated WordPress error"}, url=url)
            pid = self.next_id
            self.next_id += 1
            self.posts[pid] = {
                "id": pid, "title": body["title"], "content": body["content"],
                "status": body["status"], "author": self.AGENT_USER_ID,
                "featured_media": int(body.get("featured_media") or 0),
            }
            if action == "timeout_after":
                raise requests.Timeout("Read timed out (the server accepted the post; the response was lost)")
            return FakeResponse(201, {
                "id": pid, "status": "draft", "link": f"{SITE}/?p={pid}&preview=true",
                "featured_media": self.posts[pid]["featured_media"],
            }, url=url)
        pid = int(url.rstrip("/").rsplit("/", 1)[-1])
        self.posts[pid].update(body)
        return FakeResponse(200, {"id": pid, "link": f"{SITE}/?p={pid}"}, url=url)

    def get(self, url, auth=None, headers=None, params=None, timeout=None):
        if url.endswith("/wp-json/wp/v2/users/me"):
            return FakeResponse(200, {"id": self.AGENT_USER_ID, "name": "harness"}, url=url)
        if url.endswith("/wp-json/wp/v2/media"):
            term = (params or {}).get("search", "")
            hits = [
                {
                    "id": m["id"], "author": m["author"], "source_url": m["source_url"],
                    "title": {"raw": m["title"]}, "description": {"raw": m["description"]},
                }
                for m in self.media.values()
                if term in m["title"] or term in m["description"]
            ]
            return FakeResponse(200, hits, url=url)
        last = url.rstrip("/").rsplit("/", 1)[-1]
        if last.isdigit():                     # one post by ID, like the real API
            one = self.posts.get(int(last))
            if one is None:
                return FakeResponse(404, {"code": "rest_post_invalid_id"}, url=url)
            return FakeResponse(200, {"id": one["id"], "status": one["status"], "author": one["author"],
                                      "link": f"{SITE}/?p={one['id']}"}, url=url)
        self.search_calls += 1
        term = (params or {}).get("search", "")
        # Deliberately ignores the author/status filters, like a site whose
        # plugins drop them, so the client-side re-check is what is tested.
        hits = [
            {
                "id": p["id"], "status": p["status"], "author": p["author"],
                "link": f"{SITE}/?p={p['id']}", "content": {"raw": p["content"]},
                "featured_media": p.get("featured_media", 0),
            }
            for p in self.posts.values()
            if term in p["content"] or term in p["title"]
        ]
        return FakeResponse(200, hits, url=url)

    def plant(self, content: str, author: int, status: str = "draft") -> int:
        """A post written by someone else on the site."""
        pid = self.next_id
        self.next_id += 1
        self.posts[pid] = {
            "id": pid, "title": "Planted", "content": content, "status": status, "author": author, "planted": True,
        }
        return pid


# ---------------------------------------------------------------------------
# Fake LLM generation (+ the real quality gate with a deterministic judge)
# ---------------------------------------------------------------------------
def _article(title: str, keywords: list[str]) -> str:
    kw = keywords[0] if keywords else "automation"
    sections = ["Why this matters now", "A real example", "Step-by-step fixes", "Common mistakes", "Measuring results"]
    parts = [f"<p>{title} is a question many teams face. This guide shows how {kw} works in practice, "
             f"with examples you can apply this week.</p>"]
    for i, heading in enumerate(sections):
        parts.append(f"<h2>{heading}</h2>")
        for j in range(3):
            parts.append(
                f"<p>Teams that treat {kw} as a process rather than a project see fewer surprises. "
                f"In case {i + 1}.{j + 1}, a five person team logged every failure, grouped them by cause, "
                f"and fixed the top cause first. Within two weeks the queue was stable, and the on-call "
                f"rotation stopped waking people at night. Start small, write down what broke, and review it weekly.</p>"
            )
        parts.append("<ul><li>Write down the failure.</li><li>Fix the most common cause.</li><li>Review weekly.</li></ul>")
    parts.append(f"<h2>Conclusion</h2><p>The takeaway: make {kw} boring and visible, and it stays reliable.</p>")
    return "".join(parts)


def _fake_judge(system: str, user: str, schema: dict, settings) -> str:
    def crit(score: int = 8) -> dict:
        return {"issues": [], "suggestions": [], "score": score}

    props = schema.get("properties", {})
    if "linkedin" in props:
        plat = {k: crit() for k in ("platform_suitability", "engagement", "tone_consistency", "relevance", "call_to_action")}
        return json.dumps({"linkedin": plat, "x": plat, "instagram": plat})
    return json.dumps({k: crit() for k in BlogJudgement.model_fields})


class FakeLLM:
    MODEL = "deepseek/deepseek-v4.1-flash"

    def __init__(self):
        self.calls = 0
        self.plan: list[BaseException | None] = []

    def generate(self, req) -> Generated:
        self.calls += 1
        if self.plan:
            exc = self.plan.pop(0)
            if exc is not None:
                record_usage("openrouter", self.MODEL, 900, 0, 0.0003)  # the failed call still cost something
                raise exc
        record_usage("openrouter", self.MODEL, 1450, 2100, 0.0041)
        record_usage("openrouter", self.MODEL, 820, 310, 0.0009)
        pkg = ContentPackage(
            blog_title=f"{req.title}: a practical guide",
            seo_title=req.title[:60],
            meta_description=f"A practical guide to {req.title} for {req.audience}."[:155],
            estimated_ai_cost="",
            blog_html=_article(req.title, list(req.keywords)),
            linkedin_post=f"🚀 {req.title}\n\n✅ Log failures: see patterns\n✅ Fix the top cause\n✅ Review weekly\n\nRead more 👇\n#Automation #Reliability #Ops #Teams",
            x_post="Is your automation flaky? 🤔\n\n1️⃣ Log failures\n2️⃣ Fix top cause\n3️⃣ Review weekly\n\nThread 🧵",
            instagram_caption=f"✍️✨ {req.title}\n\n✅ Log it\n✅ Fix it\n❌ Ignore it\n\nWhat breaks most for you? 👇\n#automation #ops #teams #reliability #workflow #tips",
        )
        request = ContentRequest(topic=req.title, audience=req.audience, tone=req.tone, keywords=req.keywords_text)
        settings = dataclasses.replace(load_settings(), max_revisions=0, judge_model="fake-judge")
        outcome = run_quality_gate(
            pkg, request, settings=settings,
            evaluate=lambda p, r, s: evaluate_content(p, r, s, judge=_fake_judge),
        )
        return Generated(package=outcome.package, report=outcome.report)


# ---------------------------------------------------------------------------
# Fake Audit_Log and Discord
# ---------------------------------------------------------------------------
class FakeAudit:
    def __init__(self):
        self.records: dict[str, dict] = {}
        self.appends = 0
        self.plan: list[str] = []  # "crash" | "timeout"

    def get(self, approval_id: str):
        return self.records.get(approval_id)

    def create(self, **kw) -> None:
        if self.plan:
            action = self.plan.pop(0)
            if action == "crash":
                raise SimulatedCrash("process killed while writing the Audit_Log")
            if action == "timeout":
                raise requests.Timeout("Google Sheets append timed out")
        self.appends += 1
        self.records[kw["approval_id"]] = kw


class FakeDiscord:
    def __init__(self):
        self.cards: list[dict] = []
        self.send_attempts = 0
        self.plan: list[str] = []  # "error_before" | "error_after_send"

    def send_card(self, **kw) -> str:
        self.send_attempts += 1
        if any(c["approval_id"] == kw["approval_id"] for c in self.cards):
            return "already_sent"  # mirrors the channel-history check
        action = self.plan.pop(0) if self.plan else "ok"
        if action == "error_before":
            raise requests.ConnectionError("Discord gateway connection reset")
        self.cards.append(kw)
        if action == "error_after_send":
            raise requests.ConnectionError("Connection lost after the message was posted")
        return "sent"


class FakeImageGen:
    MODEL = "bytedance-seed/seedream-5-0-flash"
    # A valid 1x1 PNG.
    PNG = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
        "0000000c49444154789c63e0aa38010001da014b10fbf1000000000049454e44ae426082"
    )

    def __init__(self):
        self.calls = 0
        self.plan: list[BaseException | None] = []

    def __call__(self, title: str, summary: str = "", *, scene: str = "", keyword: str = ""):
        from image_generator import GeneratedImage, alt_text_for, build_prompt

        self.calls += 1
        if self.plan:
            exc = self.plan.pop(0)
            if exc is not None:
                raise exc
        record_usage("openrouter", self.MODEL, 30, 4096, 0.0177)
        return GeneratedImage(
            data=self.PNG, mime="image/png", alt_text=alt_text_for(title, scene),
            prompt=build_prompt(title, summary, scene, keyword), model=self.MODEL, cost_usd=0.0177,
        )


class FakeAlerts:
    def __init__(self):
        self.sent: list[dict] = []
        self.fail_always = False

    def __call__(self, embed, retry_request_id):
        if self.fail_always:
            raise requests.ConnectionError("Discord unreachable")
        self.sent.append({
            "title": embed.title,
            "description": embed.description,
            "fields": {f.name: f.value for f in embed.fields},
            "footer": embed.footer.text if embed.footer else "",
            "retry_button": retry_request_id,
        })


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
class Env:
    def __init__(self, workdir: Path, rows: list[list[str]], max_attempts: int = 3):
        self.dir = workdir
        self.sheet = FakeSheet(rows)
        self.wp = FakeWordPress()
        self.llm = FakeLLM()
        self.audit = FakeAudit()
        self.discord = FakeDiscord()
        self.images = FakeImageGen()
        self.images_enabled = True
        self.alerts = FakeAlerts()
        self.store = RequestStore(workdir / "requests")
        self.log = ExecutionLogger(workdir / "executions.jsonl")
        self.config = PipelineConfig(
            max_attempts=max_attempts,
            generation_attempts=2,
            step_attempts=3,
            validation=ValidationSettings(
                require_keywords=True, require_website=True, require_full_brief=True, wp_site_host="blog.example.com"
            ),
        )
        self.records: list = []
        self.notifier_limit = 25
        self.notify_retries = False
        self.site_key = ""   # '' = the test site; a host = a client's own site (client_wordpress.draft_site)

    def services(self) -> Services:
        return Services(
            generate=self.llm.generate,
            create_draft=lambda t, h, rid, media, **seo_fields: wp_publisher.create_wordpress_draft(
                t, h, request_id=rid, featured_media=media, **seo_fields
            ),
            get_audit=self.audit.get,
            create_audit=self.audit.create,
            send_card=self.discord.send_card,
            link_domains=wp_publisher.external_link_domains,
            usage_reset=reset_usage,
            usage_snapshot=usage_snapshot,
            generate_image=self.images if self.images_enabled else None,
            upload_image=wp_publisher.upload_featured_image if self.images_enabled else None,
            set_featured_media=wp_publisher.set_post_featured_media if self.images_enabled else None,
            site_key=lambda: self.site_key,
        )

    def run(self) -> list:
        saved_env = {k: os.environ.get(k) for k in ("WP_SITE_URL", "WP_USERNAME", "WP_APP_PASSWORD", "WP_RETRY_ATTEMPTS")}
        os.environ.update(WP_SITE_URL=SITE, WP_USERNAME="harness", WP_APP_PASSWORD="fake pass word", WP_RETRY_ATTEMPTS="3")
        real_requests = wp_publisher.requests
        setattr(wp_publisher, "requests", self.wp)  # noqa: B010 - module swapped for a fake; setattr keeps mypy quiet
        recs: list[Any]
        try:
            recs = runner.run_batch(
                services=self.services(),
                sheet=self.sheet,
                store=self.store,
                exec_log=self.log,
                notifier=Notifier(
                    transport=self.alerts, attempts=2, max_alerts=self.notifier_limit,
                    notify_retries=self.notify_retries,
                ),
                config=self.config,
                use_lock=False,
                load_env=False,
            )
        except SimulatedCrash:
            seen = {x.execution_id for x in self.records}
            recs = [_RecordView(r) for r in self.log.read_all() if r["execution_id"] not in seen]
        finally:
            setattr(wp_publisher, "requests", real_requests)  # noqa: B010
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.records.extend(recs)
        return recs

    def status(self, row: int) -> str:
        return self.sheet.get(row, "status")


class _RecordView:
    """Attribute access over a logged record dict (used after a simulated crash)."""

    def __init__(self, d: dict):
        self.__dict__.update(d)


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
def _plain(text: str) -> str:
    """Undo Discord markdown escaping for assertions."""
    return (text or "").replace("\\", "")


class Checks:
    def __init__(self):
        self.failures: list[str] = []
        self.passed: list[str] = []

    def __call__(self, cond: bool, msg: str) -> None:
        (self.passed if cond else self.failures).append(msg)


SCENARIOS: list[tuple[str, str, str, Callable[[Path, Checks], Env]]] = []


def scenario(name: str, category: str, description: str):
    def deco(fn):
        SCENARIOS.append((name, category, description, fn))
        return fn
    return deco


@scenario("happy_path", "success", "One valid request goes NEW -> COMPLETED with a draft, audit record and approval card.")
def s_happy(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    [r] = env.run()
    ok(r.status == "COMPLETED", "status COMPLETED")
    ok(env.status(2) == "COMPLETED", "sheet status COMPLETED")
    ok(env.sheet.get(2, "approval_status") in {"PENDING_APPROVAL", "NEEDS_REVIEW"}, "approval status set")
    ok(env.sheet.get(2, "request_id").startswith("req_"), "request id written to sheet")
    ok(len(env.wp.posts) == 1 and len(env.audit.records) == 1 and len(env.discord.cards) == 1, "one draft, one audit, one card")
    ok(
        r.cost_usd > 0 and r.total_tokens > 0
        and r.models == [f"openrouter:{FakeLLM.MODEL}", f"openrouter:{FakeImageGen.MODEL}"],
        "cost, tokens and models (text + image) recorded",
    )
    ok(bool(env.sheet.get(2, "linkedin")) and bool(env.sheet.get(2, "x")), "social posts written to the row")
    ok(not env.alerts.sent, "no failure alerts")
    [post] = env.wp.posts.values()
    [media] = env.wp.media.values()
    ok(post["status"] == "draft" and post["featured_media"] == media["id"], "draft created with featured_media set")
    ok(env.sheet.get(2, "wp_post_id") == str(post["id"]) and bool(env.sheet.get(2, "wp_url")),
       "WordPress post ID and draft URL written to the row")
    ok(media["alt_text"].startswith("Illustration for ") and post["title"] in media["alt_text"], "alt text built from the blog title")
    ok(media["title"] == post["title"] and wp_publisher.request_marker(r.request_id) in media["description"]
       and wp_publisher.image_digest(FakeImageGen.PNG) in media["description"], "media titled and tagged with request + image hash")
    card = env.discord.cards[0]
    fi = card.get("featured_image") or {}
    ok(fi.get("media_id") == media["id"] and bool(fi.get("path")) and Path(fi["path"]).read_bytes() == FakeImageGen.PNG,
       "approval card carries the image file and media id")
    # Text: 0.0041 + 0.0009 over 2 calls; image: 0.0177 -> one combined total.
    ok(card["ai_cost"] == "$0.0227 (OpenRouter, 3 calls)", f"card shows one combined cost (got {card['ai_cost']!r})")
    return env


@scenario("batch_of_five", "success", "Five valid requests in one batch all complete with unique request and execution IDs.")
def s_batch(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title=f"Topic number {i}: scaling content ops") for i in range(5)])
    recs = env.run()
    ok(len(recs) == 5 and all(r.status == "COMPLETED" for r in recs), "5 COMPLETED")
    ok(len({r.request_id for r in recs}) == 5, "5 unique request IDs")
    ok(len({r.execution_id for r in recs}) == 5, "5 unique execution IDs")
    ok(len(env.wp.posts) == 5 and len(env.discord.cards) == 5, "5 drafts, 5 cards")
    return env


@scenario("validation_empty_title", "validation", "A row with audience/tone but no title is FAILED before any LLM call.")
def s_empty_title(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title="")])
    [r] = env.run()
    ok(r.status == "FAILED" and r.error_kind == "validation", "FAILED with kind validation")
    ok(env.llm.calls == 0 and not env.wp.posts, "no LLM call, no draft")
    ok(len(env.alerts.sent) == 1 and "Manual Intervention" in env.alerts.sent[0]["title"], "manual-intervention alert sent")
    ok("Blog title" in env.alerts.sent[0]["fields"].get("Problems Found", ""), "alert names the empty title")
    ok(env.sheet.get(2, "request_id").startswith("req_"), "failed request is identifiable by request id")
    return env


@scenario("validation_missing_tone_audience", "validation", "Missing tone and audience are both reported in one alert.")
def s_missing_tone(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(tone="", audience="")])
    [r] = env.run()
    problems = env.alerts.sent[0]["fields"].get("Problems Found", "") if env.alerts.sent else ""
    ok(r.status == "FAILED", "FAILED")
    ok("Audience" in problems and "Tone" in problems, "both fields listed")
    ok("column D" in env.alerts.sent[0]["fields"].get("Next Step", ""), "alert tells the person how to retry")
    return env


@scenario("validation_missing_keywords", "validation", "A request without keywords is rejected.")
def s_missing_keywords(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(keywords="")])
    [r] = env.run()
    ok(r.status == "FAILED" and "keyword" in r.error_message.lower(), "FAILED: keywords required")
    return env


@scenario("validation_website", "validation", "Missing website and a website that is not the configured WordPress site are rejected.")
def s_website(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title="Row with no website", website=""), make_row(title="Row for another site", website="https://other-site.org")])
    r1, r2 = env.run()
    ok(r1.status == "FAILED" and "Website" in r1.error_message, "missing website rejected")
    ok(r2.status == "FAILED" and "does not match" in r2.error_message, "mismatched website rejected")
    return env


@scenario("validation_bad_source_url", "validation", "A source URL that is not http(s) is rejected.")
def s_bad_source(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(source="javascript:alert(1)")])
    [r] = env.run()
    ok(r.status == "FAILED" and "Source URL" in r.error_message, "bad source URL rejected")
    return env


@scenario("duplicate_rows_same_batch", "duplicate", "Two identical rows: the first completes, the second is flagged as a duplicate.")
def s_dup_rows(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(), make_row(title="  How small teams ship RELIABLE automations! ")])
    r1, r2 = env.run()
    ok(r1.status == "COMPLETED", "first row completes")
    ok(r2.status == "FAILED" and r2.error_kind == "duplicate" and "row 2" in r2.error_message, "second row FAILED as duplicate of row 2")
    ok(len(env.wp.posts) == 1, "only one draft created")
    return env


@scenario("duplicate_of_finished_request", "duplicate", "Re-adding a finished request (its row deleted) is detected from stored request state.")
def s_dup_store(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.run()
    env.sheet.data[1] = make_row(title="", audience="", tone="", keywords="", website="")  # row cleared
    env.sheet.append(make_row())
    [r] = env.run()
    ok(r.status == "FAILED" and r.error_kind == "duplicate" and "already has WordPress draft" in r.error_message, "duplicate of stored request")
    ok(len(env.wp.posts) == 1, "still one draft")
    return env


@scenario("llm_timeout_recovers_in_run", "llm_failure", "LLM times out once; the in-run retry succeeds in the same execution.")
def s_llm_timeout(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.llm.plan = [requests.Timeout("OpenRouter read timed out (240s)")]
    [r] = env.run()
    ok(r.status == "COMPLETED" and env.llm.calls == 2, "completed after 2 generation calls")
    ok(r.llm_calls == 4, "failed call counted in usage (1 failed + 2 successful + 1 image)")
    return env


@scenario("llm_failures_across_runs", "llm_failure", "LLM fails twice in run 1 (RETRY_REQUIRED + alert); run 2 completes on the same row and request ID.")
def s_llm_runs(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.llm.plan = [requests.ConnectionError("Connection refused"), requests.Timeout("timed out")]
    [r1] = env.run()
    rid = env.sheet.get(2, "request_id")
    ok(r1.status == "RETRY_REQUIRED" and env.status(2) == "RETRY_REQUIRED", "run 1 RETRY_REQUIRED")
    ok(not env.alerts.sent and "retry_scheduled(not posted)" in r1.notifications, "automatic retry is logged, not posted to Discord")
    [r2] = env.run()
    ok(r2.status == "COMPLETED" and r2.request_id == rid and r2.attempt == 2, "run 2 completes, same request id, attempt 2")
    ok(r2.trigger == "auto_retry", "trigger auto_retry")
    ok(len(env.sheet.data) == 2 and len(env.wp.posts) == 1, "no new sheet row, one draft")
    return env


@scenario("retry_alerts_opt_in", "retry", "With ALERT_ON_RETRY on, an automatic retry posts a Discord alert without a Retry button.")
def s_retry_alert_opt_in(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.notify_retries = True
    env.llm.plan = [requests.ConnectionError("Connection refused"), requests.Timeout("timed out")]
    [r1] = env.run()
    ok(r1.status == "RETRY_REQUIRED", "RETRY_REQUIRED")
    ok(bool(env.alerts.sent) and "Retrying Automatically" in env.alerts.sent[0]["title"], "retry alert posted")
    ok(bool(env.alerts.sent) and env.alerts.sent[0]["retry_button"] is None, "no Retry button while automatic retries remain")
    return env


@scenario("llm_auth_error_permanent", "llm_failure", "An LLM 401 is permanent: FAILED at once, alert with auth guidance and a Retry button.")
def s_llm_auth(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.llm.plan = [RuntimeError("OpenRouter HTTP 401: {\"error\":\"invalid api key sk-or-v1-abcdef123456\"}")]
    [r] = env.run()
    ok(r.status == "FAILED" and r.error_kind == "auth" and env.llm.calls == 1, "FAILED without retrying")
    alert: dict[str, Any] = env.alerts.sent[0] if env.alerts.sent else {"fields": {}}
    ok("OPENROUTER_API_KEY" in _plain(alert["fields"].get("Next Step", "")), "guidance names the credential")
    ok(alert.get("retry_button") == r.request_id, "Retry button attached")
    ok("abcdef123456" not in json.dumps(alert) and "abcdef123456" not in r.error_message, "API key redacted from alert and log")
    return env


@scenario("llm_invalid_output_recovers", "llm_failure", "Model returns invalid JSON once (pydantic ValidationError); regenerated in the same run.")
def s_llm_invalid(d: Path, ok: Checks) -> Env:
    from pydantic import ValidationError

    from content_generator import BlogDraft

    err: ValidationError | None = None
    try:
        BlogDraft.model_validate_json('{"blog_title": ""}')
    except ValidationError as exc:
        err = exc
    if err is None:
        raise AssertionError("expected BlogDraft to reject an empty title")
    env = Env(d, [make_row()])
    env.llm.plan = [err]
    [r] = env.run()
    ok(r.status == "COMPLETED" and env.llm.calls == 2, "completed after regenerating")
    return env


@scenario("wp_response_lost_after_create", "wordpress_failure", "WordPress creates the post but the response times out; the retry finds it by marker, no duplicate.")
def s_wp_lost(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.create_plan = ["timeout_after"]
    [r] = env.run()
    ok(r.status == "COMPLETED", "completed")
    ok(len(env.wp.posts) == 1 and env.wp.create_calls == 1, "exactly one post; no second create call")
    ok(any("marker" in c for c in r.reused_checkpoints), "draft recovered by marker")
    return env


@scenario("wp_server_errors_recover", "wordpress_failure", "WordPress returns 500 then 503, then succeeds within the in-call retry.")
def s_wp_500(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.create_plan = ["500", "503"]
    [r] = env.run()
    ok(r.status == "COMPLETED" and len(env.wp.posts) == 1 and env.wp.create_calls == 3, "completed on 3rd create call, one post")
    return env


@scenario("wp_down_across_runs", "wordpress_failure", "WordPress is down for a whole run; the next run reuses the generated content (no second LLM run).")
def s_wp_down(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.create_plan = ["503", "503", "503"]
    [r1] = env.run()
    ok(r1.status == "RETRY_REQUIRED" and r1.error_stage == "wordpress_draft", "run 1 RETRY_REQUIRED at wordpress_draft")
    ok(env.sheet.get(2, "linkedin") != "", "social posts already saved after run 1")
    [r2] = env.run()
    ok(r2.status == "COMPLETED" and "content" in r2.reused_checkpoints, "run 2 completes from the content checkpoint")
    ok(env.llm.calls == 1 and r2.llm_calls == 0 and r2.cost_usd == 0, "LLM called once in total; run 2 cost nothing")
    ok(len(env.wp.posts) == 1, "one post")
    return env


@scenario("wp_auth_error_permanent", "wordpress_failure", "WordPress 401 is permanent: FAILED with the error details in the alert.")
def s_wp_401(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.create_plan = ["401"]
    [r] = env.run()
    alert: dict[str, Any] = env.alerts.sent[0] if env.alerts.sent else {"fields": {}}
    ok(r.status == "FAILED" and r.error_kind == "auth" and env.wp.create_calls == 1, "FAILED after one call")
    ok("401" in alert["fields"].get("Error", "") and "WP_APP_PASSWORD" in _plain(alert["fields"].get("Next Step", "")), "alert shows HTTP 401 and what to check")
    ok(alert["fields"].get("Failed Stage") == "wordpress\\_draft", "alert names the failed stage")
    return env


@scenario("process_crash_after_draft", "service_failure", "The Python process dies after the draft exists; the next run resumes without a second draft or generation.")
def s_crash(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.audit.plan = ["crash"]
    [r1] = env.run()
    ok(r1.status == "INTERRUPTED" and env.status(2) == "WP_DRAFT_CREATED", "row left in WP_DRAFT_CREATED")
    [r2] = env.run()
    ok(r2.status == "COMPLETED" and r2.trigger == "resume", "resumed and completed")
    ok(len(env.wp.posts) == 1 and env.llm.calls == 1 and len(env.discord.cards) == 1, "one draft, one generation, one card")
    return env


@scenario("draft_site_switched_before_review", "idempotency", "A client's WordPress login is tested while a request is mid-way: its image and draft are made again on the new site; a request already sent for review stays where it is.")
def s_site_switch(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.audit.plan = ["crash"]
    [r1] = env.run()
    ok(r1.status == "INTERRUPTED" and env.status(2) == "WP_DRAFT_CREATED", "draft made on the test site, then the process died")
    env.site_key = "client.example"
    [r2] = env.run()
    state = env.store.load(r2.request_id) or {}
    ok(r2.status == "COMPLETED" and state.get("wp_site") == "client.example", "finished on the client's site")
    ok("wordpress_draft" not in r2.reused_checkpoints and "wordpress_media" not in r2.reused_checkpoints,
       "image and draft were not reused from the test site")
    ok(env.llm.calls == 1, "the article was not written again")
    env.site_key = ""
    env.sheet.set(2, "status", "RETRY")
    [r3] = env.run()
    state = env.store.load(r3.request_id) or {}
    ok(state.get("wp_site") == "client.example" and "wordpress_draft" in r3.reused_checkpoints,
       "after review started, the draft stays on the site it was sent from")
    return env


@scenario("discord_ack_lost", "service_failure", "The approval card is posted but the connection drops; the retry detects it, no second card.")
def s_discord_ack(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.discord.plan = ["error_after_send"]
    [r] = env.run()
    ok(r.status == "COMPLETED" and len(env.discord.cards) == 1 and env.discord.send_attempts == 2, "one card after 2 attempts")
    ok("approval_card(already posted)" in r.notifications, "second attempt saw the card already posted")
    return env


@scenario("retries_exhausted", "retry", "A request that fails every time goes RETRY_REQUIRED twice, then FAILED with a manual-intervention alert.")
def s_exhausted(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.llm.plan = [requests.Timeout("timed out")] * 6
    statuses = [env.run()[0].status for _ in range(3)]
    ok(statuses == ["RETRY_REQUIRED", "RETRY_REQUIRED", "FAILED"], f"statuses {statuses}")
    last: dict[str, Any] = env.alerts.sent[-1] if env.alerts.sent else {"fields": {}, "title": ""}
    ok("Manual Intervention" in last["title"] and "3 of 3" in last["fields"].get("Attempt", ""), "final alert: manual intervention, attempt 3 of 3")
    ok(bool(last.get("retry_button")), "Retry button attached")
    ok(env.run() == [], "FAILED row is not retried automatically")
    return env


@scenario("manual_retry_same_row", "retry", "After retries are exhausted, a person sets RETRY: same row and request ID, fresh attempt budget, no duplicates.")
def s_manual(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()], max_attempts=2)
    env.llm.plan = [requests.Timeout("timed out")] * 4
    env.run()
    env.run()
    rid = env.sheet.get(2, "request_id")
    ok(env.status(2) == "FAILED", "FAILED after 2 attempts")
    env.sheet.set(2, "status", "RETRY")  # what request_retry / the Discord button / --retry write
    [r] = env.run()
    ok(r.status == "COMPLETED" and r.request_id == rid and r.trigger == "manual_retry" and r.attempt == 1, "completed, same id, attempt reset")
    ok(len(env.sheet.data) == 2 and len(env.wp.posts) == 1 and len(env.discord.cards) == 1, "no new row, one draft, one card")
    return env


@scenario("failure_isolated_in_batch", "isolation", "Row 3 hits a permanent WordPress error; rows 2, 4 and 5 still complete.")
def s_isolation(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title=f"Isolation topic {i}") for i in range(4)])
    env.wp.create_plan = ["ok", "403"]
    recs = env.run()
    ok([r.status for r in recs] == ["COMPLETED", "FAILED", "COMPLETED", "COMPLETED"], f"statuses {[r.status for r in recs]}")
    ok(len(env.wp.posts) == 3, "three drafts")
    return env


@scenario("stale_processing_resumed", "service_failure", "A row left in PROCESSING with saved content is resumed without regenerating.")
def s_stale(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.create_plan = ["503", "503", "503"]
    env.run()
    env.sheet.set(2, "status", "PROCESSING")  # as if the process died during the next attempt
    [r] = env.run()
    ok(r.status == "COMPLETED" and r.trigger == "resume" and "content" in r.reused_checkpoints, "resumed from checkpoint")
    ok(env.llm.calls == 1, "content generated once")
    return env


@scenario("alert_outage_does_not_block", "isolation", "Discord alerts are down: failures are still recorded and the batch continues.")
def s_alert_outage(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title=""), make_row(title="Valid topic during alert outage")])
    env.alerts.fail_always = True
    r1, r2 = env.run()
    ok(r1.status == "FAILED" and "manual_intervention(not delivered)" in r1.notifications, "failure recorded, alert marked undelivered")
    ok(r2.status == "COMPLETED", "next row completes")
    return env


@scenario("sheet_write_failure_recovers", "service_failure", "A Google Sheets outage mid-request fails only that request; the next run finishes it from checkpoints.")
def s_sheet_fail(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title="Sheet outage topic A"), make_row(title="Sheet outage topic B")])
    env.sheet.fail_plan = [(2, "CONTENT_GENERATED")]
    r1, r2 = env.run()
    ok(r1.status == "RETRY_REQUIRED" and r1.error_kind == "network", "row 2 RETRY_REQUIRED (network)")
    ok(r2.status == "COMPLETED", "row 3 unaffected")
    [r3] = env.run()
    ok(r3.status == "COMPLETED" and "content" in r3.reused_checkpoints and env.llm.calls == 2, "row 2 completes without regenerating")
    return env


@scenario("fixed_row_manual_retry", "retry", "A row FAILED for a missing tone is fixed by a person and retried on the same row.")
def s_fixed(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(tone="")])
    [r1] = env.run()
    rid = env.sheet.get(2, "request_id")
    env.sheet.set(2, "tone", "Friendly and direct")
    env.sheet.set(2, "status", "RETRY")
    [r2] = env.run()
    ok(r1.status == "FAILED" and r2.status == "COMPLETED" and r2.request_id == rid, "same request completes after the fix")
    return env


@scenario("state_lost_recovery", "idempotency", "Local checkpoints are wiped after a crash; the WordPress marker, deterministic approval ID and card check still prevent duplicates.")
def s_state_lost(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.discord.plan = ["error_before"] * 3
    [r1] = env.run()
    ok(r1.status == "RETRY_REQUIRED" and r1.error_stage == "discord_approval_card", "run 1 fails at the card")
    shutil.rmtree(env.store.root)
    [r2] = env.run()
    ok(r2.status == "COMPLETED" and r2.attempt == 2, "run 2 completes; attempt count kept from the sheet")
    ok(len(env.wp.posts) == 1 and len(env.audit.records) == 1 and env.audit.appends == 1, "one draft, one audit record")
    ok(len(env.discord.cards) == 1, "one card")
    ok(any("marker" in c for c in r2.reused_checkpoints) and "audit_log(found)" in r2.reused_checkpoints, "recovered by marker and audit lookup")
    return env


@scenario("copied_row_request_id", "duplicate", "A row copied together with its Request ID is refused instead of sharing the request.")
def s_copied(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.run()
    rid = env.sheet.get(2, "request_id")
    env.sheet.append(make_row(title="A different topic, copied row", request_id=rid))
    [r] = env.run()
    ok(r.status == "FAILED" and "same Request ID" in r.error_message, "copied request id refused")
    original = env.store.load(rid)
    ok(
        original is not None and original["status"] == "COMPLETED" and original["sheet_row"] == 2,
        "original request's state untouched",
    )
    return env


@scenario("planted_marker_ignored", "security", "Another WordPress author plants a post carrying the request's marker; the agent ignores it and creates its own draft.")
def s_planted(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.create_plan = ["503", "503", "503"]  # run 1 stops before a draft exists
    env.run()
    rid = env.sheet.get(2, "request_id")
    planted = env.wp.plant(f"<p>Buy now!</p>{wp_publisher.request_marker(rid)}", author=99)
    planted_by_agent_but_published = env.wp.plant(f"<p>x</p>{wp_publisher.request_marker(rid)}", author=7, status="publish")
    [r] = env.run()
    ok(r.status == "COMPLETED", "request completes")
    ok(r.wp_post_id not in (planted, planted_by_agent_but_published), "planted posts were not reused")
    ok(bool(env.discord.cards) and env.discord.cards[0]["wp_post_id"] == r.wp_post_id, "approval card points at the agent's own draft")
    return env


@scenario("rerun_keeps_approval_decision", "security", "Typing RETRY on a COMPLETED, already-published row does not reset its approval status or repeat any step.")
def s_rerun_decision(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.run()
    env.sheet.set(2, "approval_status", "PUBLISHED")  # what the bot writes after approval
    env.sheet.set(2, "status", "RETRY")
    [r] = env.run()
    ok(r.status == "COMPLETED" and env.sheet.get(2, "approval_status") == "PUBLISHED", "PUBLISHED kept")
    ok(len(env.wp.posts) == 1 and len(env.discord.cards) == 1 and env.llm.calls == 1, "nothing repeated")
    return env


@scenario("alert_flood_capped", "security", "Twenty invalid rows post at most the per-run alert limit plus one summary, and every row is still marked FAILED.")
def s_alert_cap(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row(title=f"Bad row {i}", tone="") for i in range(20)])
    env.notifier_limit = 5
    recs = env.run()
    ok(len(recs) == 20 and all(r.status == "FAILED" for r in recs), "all 20 FAILED")
    ok(len(env.alerts.sent) == 6, f"5 alerts + 1 summary posted (got {len(env.alerts.sent)})")
    ok("More requests need attention" in env.alerts.sent[-1]["title"], "summary alert last")
    return env


@scenario("oversized_and_malformed_cells", "security", "Oversized cells and malformed URLs are rejected as validation errors, not crashes.")
def s_malformed(d: Path, ok: Checks) -> Env:
    env = Env(d, [
        make_row(title="Huge audience", audience="x" * 5000),
        make_row(title="Broken website", website="https://[::1"),
        make_row(title="Credentials in source URL", source="https://user:pass@example.com/post"),
        make_row(title="Control chars\x07 here"),
    ])
    recs = env.run()
    ok(all(r.status == "FAILED" and r.error_kind == "validation" for r in recs), f"all validation failures: {[(r.status, r.error_kind) for r in recs]}")
    ok(env.llm.calls == 0, "no LLM spend")
    return env


@scenario("image_failure_retried_across_runs", "image_failure", "Image generation times out for a whole run: no draft is created without an image; the next run reuses the content and completes with one.")
def s_image_runs(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.images.plan = [requests.Timeout("image read timed out"), requests.Timeout("image read timed out")]
    [r1] = env.run()
    ok(r1.status == "RETRY_REQUIRED" and r1.error_stage == "featured_image", "run 1 RETRY_REQUIRED at featured_image")
    ok(not env.wp.posts and not env.wp.media, "no draft and no upload without an image")
    [r2] = env.run()
    ok(r2.status == "COMPLETED" and "content" in r2.reused_checkpoints and env.llm.calls == 1, "run 2 completes from the content checkpoint")
    ok(env.images.calls == 3 and len(env.wp.media) == 1, "image generated once successfully, one upload")
    return env


@scenario("image_refused_permanent", "image_failure", "The image model refuses the prompt (HTTP 400): FAILED at once with image guidance.")
def s_image_refused(d: Path, ok: Checks) -> Env:
    from image_generator import ImageGenerationError

    env = Env(d, [make_row()])
    env.images.plan = [ImageGenerationError("Image model refused the request (HTTP 400)", retryable=False)]
    [r] = env.run()
    alert: dict[str, Any] = env.alerts.sent[0] if env.alerts.sent else {"fields": {}}
    ok(r.status == "FAILED" and r.error_kind == "image_generation" and env.images.calls == 1, "FAILED without retrying")
    ok("FEATURED_IMAGE_ENABLED" in _plain(alert["fields"].get("Next Step", "")), "guidance explains the switch")
    ok(not env.wp.posts, "no draft without an image")
    return env


@scenario("media_upload_response_lost", "wordpress_failure", "WordPress stores the image but the upload response is lost; the retry finds it by request ID, no duplicate upload.")
def s_media_lost(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.wp.upload_plan = ["timeout_after"]
    [r] = env.run()
    ok(r.status == "COMPLETED", "completed")
    ok(len(env.wp.media) == 1 and env.wp.upload_calls == 1, "exactly one media item; no second upload")
    ok(any("found by request id" in c for c in r.reused_checkpoints), "upload recovered by request id")
    return env


@scenario("planted_media_not_reused", "security", "Media uploaded by another author with the request's filename is never used as the featured image.")
def s_planted_media(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.images.plan = [requests.Timeout("t"), requests.Timeout("t")]
    env.run()  # assigns the request ID, stops before uploading
    rid = env.sheet.get(2, "request_id")
    env.wp.media[999] = {
        "id": 999, "author": 99, "title": f"featured-{rid}-{wp_publisher.image_digest(FakeImageGen.PNG)}",
        "description": "", "alt_text": "",
        "mime": "image/png", "bytes": 1, "source_url": f"{SITE}/evil.png",
    }
    [r] = env.run()
    [post] = env.wp.posts.values()
    ok(r.status == "COMPLETED" and post["featured_media"] not in (0, 999), "agent's own upload used")
    return env


@scenario("existing_draft_gets_featured_image", "image_failure", "A draft created before featured images were enabled gets one attached when the request resumes.")
def s_existing_draft(d: Path, ok: Checks) -> Env:
    env = Env(d, [make_row()])
    env.images_enabled = False
    env.audit.plan = ["crash"]
    env.run()
    [post] = env.wp.posts.values()
    ok(post["featured_media"] == 0, "draft starts without an image")
    env.images_enabled = True
    [r] = env.run()
    ok(r.status == "COMPLETED" and len(env.wp.posts) == 1, "resumed, still one draft")
    ok(post["featured_media"] in env.wp.media, "featured image attached to the existing draft")
    return env


# ---------------------------------------------------------------------------
# Runner + report
# ---------------------------------------------------------------------------
def _invariants(env: Env, ok: Checks) -> None:
    recs = env.log.read_all()
    ok(len({r["execution_id"] for r in recs}) == len(recs), "invariant: execution IDs unique")
    ok(all(r["started_at"] and r["ended_at"] and r["status"] for r in recs), "invariant: every execution has start, end and status")
    markers: Counter[str] = Counter()
    for post in env.wp.posts.values():
        if post.get("planted"):
            continue  # written by "someone else" in the security scenarios
        for rid in {r["request_id"] for r in recs}:
            if wp_publisher.request_marker(rid) in post["content"]:
                markers[rid] += 1
    ok(all(v == 1 for v in markers.values()), "invariant: at most one WordPress post per request")
    ok(len({c["approval_id"] for c in env.discord.cards}) == len(env.discord.cards), "invariant: at most one approval card per request")
    if env.images_enabled:
        ok(
            all(
                env.wp.posts[c["wp_post_id"]]["status"] == "draft"
                and env.wp.posts[c["wp_post_id"]]["featured_media"] in env.wp.media
                and env.wp.media[env.wp.posts[c["wp_post_id"]]["featured_media"]]["alt_text"]
                and (c.get("featured_image") or {}).get("media_id") == env.wp.posts[c["wp_post_id"]]["featured_media"]
                for c in env.discord.cards
            ),
            "invariant: every draft sent for approval has a featured image with alt text, shown on its card",
        )


def run_scenario(name: str, fn, workdir: Path) -> dict:
    ok = Checks()
    env = None
    error = ""
    try:
        env = fn(workdir, ok)
        _invariants(env, ok)
    except Exception as exc:  # a broken scenario is a failed scenario
        import traceback

        error = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-1500:]
        ok(False, f"scenario raised {type(exc).__name__}: {exc}")
    return {
        "name": name,
        "passed": not ok.failures,
        "checks_passed": ok.passed,
        "checks_failed": ok.failures,
        "error": error,
        "executions": env.log.read_all() if env else [],
        "alerts": env.alerts.sent if env else [],
    }


def run_all(names: list[str] | None = None) -> list[dict]:
    results = []
    base = Path(tempfile.mkdtemp(prefix="reliability-"))
    try:
        for name, category, description, fn in SCENARIOS:
            if names and name not in names:
                continue
            res = run_scenario(name, fn, base / name)
            res.update(category=category, description=description)
            results.append(res)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return results


def _md_cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def write_report(results: list[dict], out_md: Path, out_jsonl: Path) -> None:
    execs = [dict(e, scenario=r["name"]) for r in results for e in r["executions"]]
    passed = sum(r["passed"] for r in results)
    failure_scenarios = [r for r in results if r["category"] != "success"]
    statuses = Counter(e["status"] for e in execs)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with out_jsonl.open("w", encoding="utf-8") as f:
        for e in execs:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    L: list[str] = []
    L.append("# Reliability Test Report\n")
    L.append(f"Generated {now} by `python tests/reliability_harness.py`.\n")
    L.append(
        "The scenarios run the real runner, pipeline, validation, WordPress client, quality evaluator and "
        "execution logger. Google Sheets, the WordPress REST API, the LLM and Discord are replaced by in-memory "
        "fakes that inject the failures listed below, so no network calls are made and no real drafts are created.\n"
    )
    L.append("## Summary\n")
    L.append("| Measure | Result |\n|---|---|")
    L.append(f"| Scenarios passed | **{passed} / {len(results)}** |")
    L.append(f"| Failure / edge-case scenarios | {len(failure_scenarios)} |")
    L.append(f"| Executions run | **{len(execs)}** |")
    L.append(f"| Unique execution IDs | {len({e['execution_id'] for e in execs})} |")
    L.append(f"| Execution outcomes | {', '.join(f'{k}: {v}' for k, v in sorted(statuses.items()))} |")
    L.append(f"| Checks passed | {sum(len(r['checks_passed']) for r in results)} / {sum(len(r['checks_passed']) + len(r['checks_failed']) for r in results)} |")
    L.append(f"| Total simulated LLM cost logged | ${sum(e['cost_usd'] for e in execs):.4f} |")
    L.append("")
    L.append("## Acceptance criteria\n")
    crit = [
        ("Failed jobs are visible and identifiable", "validation_*, retries_exhausted, wp_auth_error_permanent: FAILED in column D, error in J, Request ID in O, Execution_Log row, Discord alert"),
        ("Retry works without duplicate content", "llm_failures_across_runs, wp_down_across_runs, process_crash_after_draft, manual_retry_same_row, state_lost_recovery + the one-post / one-card invariants"),
        ("Every request has a unique execution ID", "invariant checked in every scenario; batch_of_five"),
        ("API costs and execution times are recorded", "happy_path, wp_down_across_runs; cost/tokens/duration columns below"),
        ("Discord alerts contain useful error details", "llm_auth_error_permanent, wp_auth_error_permanent, retries_exhausted, validation_missing_tone_audience"),
        ("One failed request does not interrupt others", "failure_isolated_in_batch, alert_outage_does_not_block, sheet_write_failure_recovers"),
        ("At least 20 test executions, including failures", f"{len(execs)} executions across {len(results)} scenarios, {len(failure_scenarios)} of them failure scenarios"),
    ]
    L.append("| Criterion | Evidence |\n|---|---|")
    for criterion, evidence in crit:
        L.append(f"| {criterion} | {evidence} |")
    L.append("")
    L.append("## Scenarios\n")
    L.append("| # | Scenario | Category | What it proves | Executions | Result |\n|---|---|---|---|---|---|")
    for i, r in enumerate(results, 1):
        flow = " → ".join(e["status"] for e in r["executions"])
        L.append(f"| {i} | `{r['name']}` | {r['category']} | {_md_cell(r['description'])} | {flow} | {'✅ pass' if r['passed'] else '❌ FAIL'} |")
    L.append("")
    failing = [r for r in results if not r["passed"]]
    if failing:
        L.append("### Failed checks\n")
        for r in failing:
            L.append(f"- `{r['name']}`: " + "; ".join(r["checks_failed"]))
        L.append("")
    L.append("<details><summary>Every check</summary>\n")
    for r in results:
        L.append(f"**{r['name']}**")
        for c in r["checks_passed"]:
            L.append(f"- ✅ {c}")
        for c in r["checks_failed"]:
            L.append(f"- ❌ {c}")
        L.append("")
    L.append("</details>\n")
    L.append("## Execution log\n")
    L.append("Every execution the scenarios produced (raw records with tracebacks: "
             f"[{out_jsonl.name}](test-evidence/{out_jsonl.name})).\n")
    L.append("| Scenario | Execution ID | Request ID | Row | Trigger | Attempt | Status | Stage reached | Error | Reused | Tokens | Cost | Duration |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for e in execs:
        err = f"{e['error_kind']}: {e['error_message'][:70]}" if e["error_kind"] else ""
        L.append(
            f"| {e['scenario']} | `{e['execution_id']}` | `{e['request_id']}` | {e['sheet_row']} | {e['trigger']} | "
            f"{e['attempt']} | {e['status']} | {e['stage_reached']} | {_md_cell(err)} | {_md_cell(', '.join(e['reused_checkpoints']))} | "
            f"{e['total_tokens']} | ${e['cost_usd']:.4f} | {e['duration_s']:.2f}s |"
        )
    L.append("")
    L.append("## Sample Discord alerts\n")
    samples = []
    for want in ("llm_auth_error_permanent", "llm_failures_across_runs", "validation_missing_tone_audience"):
        for r in results:
            if r["name"] == want and r["alerts"]:
                samples.append((want, r["alerts"][0]))
    for name, a in samples:
        L.append(f"**{name}** — {a['title']}\n")
        lines = [a["description"] or ""] + [f"{k}: {v}" for k, v in a["fields"].items()]
        lines += [f"[footer] {a['footer']}", f"[Retry button] {a['retry_button'] or 'none'}"]
        for line in "\n".join(lines).splitlines():
            L.append(f"    {line}")  # indented block: the alert text contains ``` itself
        L.append("")
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(L), encoding="utf-8")


def main() -> int:
    import logging

    logging.getLogger().setLevel(logging.ERROR)
    results = run_all(sys.argv[1:] or None)
    write_report(
        results,
        ROOT / "docs" / "reliability-test-report.md",
        ROOT / "docs" / "test-evidence" / "reliability-executions.jsonl",
    )
    for r in results:
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['name']:<36} {len(r['executions'])} execution(s)")
        for c in r["checks_failed"]:
            print(f"      x {c}")
    n_exec = sum(len(r["executions"]) for r in results)
    print(f"\n{sum(r['passed'] for r in results)}/{len(results)} scenarios passed, {n_exec} executions")
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
