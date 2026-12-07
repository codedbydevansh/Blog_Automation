<div align="center">
# 🤖 AI Content & Social Media Agent
 
**From a row in Google Sheets to a live WordPress post, with a human approval step in Discord.**
 
![Python](https://img.shields.io/badge/python-3.10+-3776AB?logo=python&logoColor=white)
![Ollama](https://img.shields.io/badge/LLM-Ollama%20(local)-000000?logo=ollama&logoColor=white)
![OpenRouter](https://img.shields.io/badge/LLM-OpenRouter%20(hosted)-6566F1)
![WordPress](https://img.shields.io/badge/CMS-WordPress%20REST%20API-21759B?logo=wordpress&logoColor=white)
![Discord](https://img.shields.io/badge/approval-Discord%20bot-5865F2?logo=discord&logoColor=white)
![Google Sheets](https://img.shields.io/badge/data-Google%20Sheets-34A853?logo=googlesheets&logoColor=white)
![Pydantic](https://img.shields.io/badge/validation-Pydantic%20v2-E92063?logo=pydantic&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-yellow)
 
</div>
---
 
A Python automation pipeline that reads blog topics from Google Sheets and uses a local **Ollama** model, a hosted **OpenRouter** model, or both (Ollama first with automatic OpenRouter fallback) to write an SEO-ready article plus **LinkedIn, X and Instagram** posts. An **automated quality gate** scores every article and social post out of 100, revises content that falls short a limited number of times, and flags anything that still fails for manual review. The agent then saves the article as a **WordPress draft**, logs everything to an audit sheet and sends a **Discord approval card**. One click on **Approve & Publish** makes the post live. If someone clicks **Reject**, or nobody responds within 72 hours, the post stays a draft.
 
## 📑 Table of Contents
 
- [Highlights](#-highlights)
- [Architecture](#-architecture)
- [Workflow Stages](#-workflow-stages)
- [Status Lifecycle](#-status-lifecycle)
- [Tech Stack](#-tech-stack)
- [Project Structure](#-project-structure)
- [Google Sheets Layout](#-google-sheets-layout)
- [Configuration](#%EF%B8%8F-configuration-env)
- [Installation](#-installation)
- [Usage](#-usage)
- [Reliability & Safety](#%EF%B8%8F-reliability--safety)
- [Generated Output](#-generated-output)
- [Troubleshooting](#-troubleshooting)
- [Roadmap](#%EF%B8%8F-roadmap)
- [Contributing](#-contributing)
- [License](#-license)
---
 
## ✨ Highlights
 
- 📊 **Google Sheets is the control panel.** Add a topic row and the agent picks it up.
- 🤖 **Local or hosted AI.** Ollama (default `qwen3.5:4b`, **$0.00**), OpenRouter (any hosted model), or `auto`: Ollama first, OpenRouter when Ollama is down or returns nothing.
- 💰 **Real AI cost per article.** Every OpenRouter call's tokens and dollar cost are recorded and shown on the approval card and in the execution log.
- 🧱 **Structured output** enforced with Pydantic JSON schemas.
- 🔁 **Self-healing generation.** Separate retries for empty output, failed JSON validation and articles that are too short.
- 📝 **800–1,200 word SEO article** in clean HTML, with an SEO title (≤60 chars) and meta description (≤155 chars).
- 📣 **Social posts for LinkedIn, X and Instagram.** X posts are trimmed to ≤280 chars, and template posts are used if generation fails.
- 🧪 **Automated quality gate.** Every article is scored on 10 blog criteria and 5 social criteria. Content under 75/100 is revised automatically (at most 3 times) and flagged `NEEDS_REVIEW` if it still fails. See [docs/quality-evaluation.md](docs/quality-evaluation.md).
- 🗂️ **WordPress drafts** created through the REST API using Application Passwords.
- 🖼️ **Generated featured image** for every draft (OpenRouter, default `bytedance-seed/seedream-5-0-flash`). It is uploaded to the Media Library with alt text taken from the title, set as the draft's featured image, and shown on the approval card.
- 🧾 **Full audit trail** in an `Audit_Log` worksheet, which is created automatically.
- ✅ **One-click Discord approval** with an approver allow-list.
- ⏳ **Auto-expiry.** Drafts nobody reviews expire after 72 hours (configurable).
- 🔒 **Run lock.** An OS file lock prevents overlapping scheduled runs and is released automatically if a run crashes.
- ⏰ **Built-in scheduler** that runs daily, at an interval, or once.
- 🛟 **Runs unattended.** Validation before any AI call, a clear `NEW → … → COMPLETED` lifecycle, automatic retries for transient failures, checkpoints so retries never duplicate drafts or cards, per-execution cost/token/timing logs, and Discord alerts with a one-click **Retry**.
---
 
## 🏗 Architecture
 
```mermaid
flowchart LR
    A[📊 Google Sheets<br/>topic rows] --> B[🐍 runner.py<br/>scheduler + lock]
    B --> C[🧠 content_generator.py<br/>Ollama / OpenRouter + Pydantic]
    C --> Q{🧪 Quality gate<br/>content_evaluator.py}
    Q -- below 75 --> R[✏️ content_reviser.py<br/>limited revisions]
    R --> Q
    Q --> M[🖼️ image_generator.py<br/>featured image via OpenRouter]
    M --> D[📝 wp_publisher.py<br/>Media Library + WordPress DRAFT]
    Q --> E[🧾 sheets_client.py<br/>Audit_Log: PENDING + quality report]
    D --> F{💬 Discord Approval Bot}
    F -- Approve & Publish --> G[🚀 Publish LIVE<br/>status: PUBLISHED]
    F -- Reject --> H[📄 Stays a WordPress draft<br/>status: REJECTED]
    E -. 72h timeout .-> I[⏳ Stays a draft<br/>status: EXPIRED]
```
 
---
 
## 🔄 Workflow Stages
 
| # | Stage | Component | What happens |
|---|-------|-----------|--------------|
| 1 | **Trigger** | Google Sheets | Each row holds a title, audience, tone, keywords, website and an optional source URL. Rows that are `NEW` (or empty), `RETRY_REQUIRED`, `RETRY`, or left mid-flight by a crashed run are picked up. |
| 2 | **Validation & Execution** | `runner.py` + `pipeline.py` | Checks the configuration once, takes a run lock, then runs each eligible row in isolation. Every row is validated (required fields, website, duplicates) before any AI call, gets a stable **Request ID**, and every attempt gets a unique **Execution ID**. See [Reliability](#%EF%B8%8F-reliability--safety). |
| 3 | **Content Generation** | `content_generator.py` + `llm_client.py` | Calls the configured LLM provider (Ollama, OpenRouter, or Ollama with OpenRouter fallback) with a Pydantic JSON schema to write the title, SEO title, meta description, HTML article and three social posts. It retries on empty output, invalid JSON and articles that are too short. |
| 3b | **Quality Gate** | `content_evaluator.py` + `content_reviser.py` | Scores the article and social posts (automatic checks + an AI judge on Ollama or OpenRouter) and builds a quality report. Content below the threshold is revised and re-evaluated, up to `QUALITY_MAX_REVISIONS` times. If it still fails it is flagged `NEEDS_REVIEW`. It is never discarded or silently marked complete. |
| 3c | **Featured Image** | `image_generator.py` + `wp_publisher.py` | Generates a 16:9 header image from the blog title and meta description (no text in the image), resizes it to a ≤1600px JPEG, uploads it to the WordPress **Media Library** with alt text built from the title (`Illustration for <title>`), and keeps it as a checkpoint so a retry never generates or uploads it twice. If the image cannot be generated, the request is retried; no draft is created without one. |
| 4 | **Drafting & Logging** | `wp_publisher.py` + `sheets_client.py` | Creates a WordPress draft (status `draft`, `featured_media` set to the uploaded image) and writes a `PENDING` audit record with a unique ID (`apr_xxxxxxxxxx`). The quality score, status, revision count and full report are stored with the audit record. The content is saved back to the sheet as `PENDING_APPROVAL`, or as `NEEDS_REVIEW` if the quality gate failed, with the score in column **L**. |
| 5 | **Approval** | `discord_approval_bot.py` | Posts an embed showing the **featured image inline** (with its alt text and Media Library ID), the title, preview URL, a link to the sheet row with the social posts, SEO fields, AI cost (including the image), the **overall quality score** and, if it failed, why it was flagged. Per-criterion blog and social scores, issues and suggestions are in the attached full quality report. Failed content gets an orange **Manual Review Required** card. Both have **Approve & Publish** / **Reject** buttons; a human always decides. Only allow-listed users can act. |
| 6 | **Publishing & Status Update** | `wp_publisher.py` + `sheets_client.py` | **Approve** publishes the post, saves the live URL and sets Approval Status (column **S**) to `PUBLISHED`. **Reject** or a timeout keeps the post as a draft and sets it to `REJECTED` or `EXPIRED`. |
 
---
 
## 🚦 Status Lifecycle
 
**Main sheet, column D: processing lifecycle**
 
```
NEW → READY → PROCESSING → CONTENT_GENERATED → WP_DRAFT_CREATED → COMPLETED
                    └──────────── on error ────────────┘
                 RETRY_REQUIRED (transient: retried automatically on the next run)
                 FAILED         (permanent, or automatic retries used up: needs a person)
```
 
| Status | Meaning | Picked up by the next run? |
|--------|---------|:---:|
| `NEW` / empty | Not processed yet (legacy `PENDING` is treated the same) | ✅ |
| `READY` | Validated, Request ID assigned | resumed if left behind |
| `PROCESSING` | Generating content and running the quality gate | resumed if left behind |
| `CONTENT_GENERATED` | Article, social posts and quality score saved to the row | resumed if left behind |
| `WP_DRAFT_CREATED` | WordPress draft exists (column **F**) | resumed if left behind |
| `COMPLETED` | Audit record written and approval card posted; see column **S** | — |
| `RETRY_REQUIRED` | A transient error (timeout, network, 5xx, rate limit). Retried automatically, up to `MAX_EXECUTION_ATTEMPTS` | ✅ |
| `FAILED` | Validation error, duplicate, permanent error (bad credentials, ...), or attempts used up. Error in column **J**, Discord alert sent | ❌ until you retry it |
| `RETRY` | **Typed by you** (or set by `--retry` / the Discord **Retry** button) to run a FAILED request again with a fresh attempt budget | ✅ |
 
A row is only "left behind" in an in-flight status when a run was killed mid-request; the run lock guarantees nothing else is working on it, so the next run resumes it from its last checkpoint.
 
**Main sheet, column S: approval status** (after `COMPLETED`)

`PENDING_APPROVAL` (passed the quality gate) or `NEEDS_REVIEW` (failed it after automatic revisions) → `PUBLISHED` | `REJECTED` | `EXPIRED`
 
**Audit log:** `PENDING → APPROVED | REJECTED | EXPIRED`. The `decided_by` column records the Discord user, or `SYSTEM_TIMEOUT` for expired drafts. All timestamps are UTC ISO-8601.

> **Upgrading:** rows from before this lifecycle keep their old column-D values (`PUBLISHED`, `PENDING_APPROVAL`, ...) and are left alone. Rows only need Topic, Audience and Tone; Keywords (M) and Website (N) are optional.
 
---
 
## 🧰 Tech Stack
 
| Layer | Technology |
|-------|------------|
| Runtime | Python 3.10+ |
| LLM | Ollama (local, `qwen3.5:4b` by default) and/or OpenRouter (hosted, any model) via the REST API |
| Validation | `pydantic` 2.10.3 |
| Google Sheets | `gspread` 6.1.2 + `google-auth` 2.36.0 (service account) |
| CMS | WordPress REST API via `requests` 2.32.3 |
| Approval | `discord.py` (buttons + embeds) |
| Scheduler | `schedule` 1.2.2 |
 
---
 
## 📁 Project Structure
 
> The scripts load `.env` from the folder **one level above them**, so keep them in a subfolder such as `src/`.
 
```
ai-content-agent/
├── .env                        # your secrets and settings (never commit)
├── credentials.json            # Google service-account key (never commit)
├── requirements.txt
├── logs/
│   ├── agent.lock              # run lock (file persists; PID of current holder)
│   ├── decisions.jsonl         # bot's append-only approval ledger — do not delete
│   ├── requests/               # per-request checkpoints (req_*.json) — keep for safe retries
│   ├── executions.jsonl        # one record per execution, with tracebacks
│   ├── agent.log               # rotating application log
│   └── quality_benchmark/      # benchmark outputs (tests/quality_benchmark.py)
├── docs/
│   ├── quality-evaluation.md   # quality gate design + testing results
│   └── reliability-test-report.md  # reliability scenarios + execution log
├── tests/                      # pytest suite + quality benchmark samples
└── src/
    ├── runner.py               # entry point, scheduler, batch loop, retry CLI
    ├── pipeline.py             # one request through the lifecycle, with checkpoints
    ├── validation.py           # row parsing, validation, duplicate detection
    ├── reliability.py          # statuses, IDs, error classification, retry/backoff
    ├── request_store.py        # per-request checkpoints (logs/requests/)
    ├── execution_log.py        # execution records (logs/executions.jsonl + sheet)
    ├── notifier.py             # Discord failure / manual-intervention alerts
    ├── llm_client.py           # provider routing, usage + cost tracking
    ├── content_generator.py    # Ollama + Pydantic content generation
    ├── content_evaluator.py    # quality scoring: automatic checks + AI judge
    ├── content_reviser.py      # bounded revise -> re-evaluate workflow
    ├── image_generator.py      # featured image via OpenRouter + alt text
    ├── wp_publisher.py         # WordPress media upload, draft + publish
    ├── sheets_client.py        # Sheets read/write, audit log, expiry
    └── discord_approval_bot.py # approval embed, buttons, expiry loop
```
 
---
 
## 📊 Google Sheets Layout
 
### Main worksheet (default: `Sheet1`, header in row 1)
 
Blank header cells for the agent's columns are named automatically.

| Col | Field | Filled by | Validation |
|-----|-------|-----------|------------|
| A | Blog Title / Topic | **You** | Required, ≤ 200 characters |
| B | Audience | **You** | Required |
| C | Tone | **You** | Required |
| D | Status (lifecycle, see above) | Agent (you may type `RETRY`) | — |
| E | Generated Blog Title | Agent | — |
| F | WordPress URL (preview → live) | Agent | — |
| G | LinkedIn Post | Agent | — |
| H | X Post | Agent | — |
| I | Instagram Caption | Agent | — |
| J | Error / Note (`[stage] kind: message`) | Agent | — |
| K | Source Social Post URL | **You** (optional) | `http(s)://` URL or empty |
| L | Quality Score (e.g. `82/100 PASSED, 1 revision`) | Agent | — |
| M | Keywords, comma-separated | **You** (optional) | ≤ 15; blank = the title is used as the keyword. Set `REQUIRE_KEYWORDS=true` to make it mandatory |
| N | Website | **You** (optional) | If given, must be the `WP_SITE_URL` site (`www.` and paths ignored); blank = that site. Set `REQUIRE_WEBSITE=true` to make it mandatory |
| O | Request ID (`req_…`) | Agent | Stable for the life of the row — do not copy it into new rows |
| P | Last Execution ID (`exe_…`) | Agent | — |
| Q | Attempts | Agent | — |
| R | Last Updated (UTC) | Agent | — |
| S | Approval Status | Agent / bot | — |

**Duplicates:** a row asking for the same title, audience, tone, keywords and website as another row (case, punctuation and keyword order ignored), or as an earlier request that already has a WordPress draft, is marked `FAILED` as a duplicate instead of generating a second article.
 
### Audit worksheet (default: `Audit_Log`, created automatically)
 
`approval_id` · `sheet_row` · `wp_post_id` · `blog_title` · `source_url` · `preview_url` · `seo_title` · `meta_description` · `ai_cost` · `status` · `decided_by` · `decided_at` · `created_at` · `quality_score` · `quality_status` · `revision_count` · `quality_report` (JSON) · `request_id` · `execution_id`

Existing Audit_Log sheets get the new columns added automatically. The `approval_id` is derived from the Request ID, so a retried request can never get a second audit record.

### Execution log worksheet (default: `Execution_Log`, created automatically)

One row per execution: `execution_id` · `request_id` · `sheet_row` · `attempt` · `trigger` (`new` / `auto_retry` / `manual_retry` / `resume`) · `started_at` · `ended_at` · `duration_s` · `status` · `stage_reached` · `models` · `llm_calls` · `prompt_tokens` · `completion_tokens` · `total_tokens` · `cost_usd` · `wp_post_id` · `approval_id` · `error_stage` · `error_kind` · `error_retryable` · `error_message`.

The same records, plus per-stage timings, reused checkpoints, notifications sent and the full traceback, are appended to `logs/executions.jsonl`.
 
> 🔑 Share the spreadsheet with your service account's email address as an **Editor**.
 
---
 
## ⚙️ Configuration (`.env`)
 
The agent loads `.env` at startup and again before each batch. Values in it **override** existing environment variables, and surrounding quotes are stripped.
 
<details>
<summary><b>📋 Full variable reference</b></summary>
#### Google Sheets
| Variable | Required | Default | Notes |
|----------|:-------:|---------|-------|
| `GOOGLE_CREDS_FILE` | ✅ | — | Service-account JSON; relative paths resolve from the project root |
| `GOOGLE_SHEET_ID` | ✅ | — | ID from the spreadsheet URL |
| `GOOGLE_WORKSHEET_NAME` | | `Sheet1` | |
| `GOOGLE_AUDIT_WORKSHEET_NAME` | | `Audit_Log` | |
 
#### WordPress
| Variable | Required | Default | Notes |
|----------|:-------:|---------|-------|
| `WP_SITE_URL` | ✅ | — | Must be `https://` (added if no scheme given); `http://` is refused |
| `WP_USERNAME` | ✅ | — | A dedicated user with the **Author** role — **not** an Administrator or Editor (see Prerequisites) |
| `WP_APP_PASSWORD` | ✅ | — | Application Password; spaces removed automatically |
 
#### LLM provider (Ollama / OpenRouter)
| Variable | Default | Notes |
|----------|---------|-------|
| `LLM_PROVIDER` | `ollama` | `ollama` (local only), `openrouter` (hosted only) or `auto` (Ollama first, then `LLM_FALLBACK_PROVIDER`) |
| `LLM_FALLBACK_PROVIDER` | — | `openrouter`, `ollama` or `none`. Used when the first provider errors or returns nothing |
| `QUALITY_JUDGE_PROVIDER` | `LLM_PROVIDER` | Same values; lets the quality judge use a different provider from the writer |
| `OPENROUTER_API_KEY` | — | Required whenever OpenRouter is used. Keep it only in `.env`; it is masked in all logs |
| `OPENROUTER_MODEL` | — | Required with OpenRouter, e.g. `deepseek/deepseek-v4.1-flash-1017` (see [openrouter.ai/models](https://openrouter.ai/models)) |
| `OPENROUTER_JUDGE_MODEL` | `OPENROUTER_MODEL` | Model for the quality judge |
| `OPENROUTER_REASONING` | `off` | `off`, `low`, `medium` or `high`. Reasoning costs more tokens; reasoning text is never returned |
| `OPENROUTER_SITE_URL` / `OPENROUTER_APP_NAME` | — | Optional attribution headers shown in your OpenRouter dashboard |
| `OLLAMA_HOST` | `localhost:11434` | Ollama server address |

#### Featured image
| Variable | Default | Notes |
|----------|---------|-------|
| `FEATURED_IMAGE_ENABLED` | `true` | When on, every draft gets a generated featured image and needs `OPENROUTER_API_KEY` (checked before each run). `false` skips the image stages |
| `IMAGE_MODEL` | `bytedance-seed/seedream-5-0-flash` | Any OpenRouter model with image output |
| `IMAGE_ASPECT_RATIO` | `16:9` | Sent as `image_config.aspect_ratio` |
| `IMAGE_STYLE` | modern editorial illustration | One sentence appended to the prompt, e.g. your brand's visual style |
| `IMAGE_MAX_WIDTH` | `1600` | The image is resized to this width and saved as JPEG (needs Pillow) |

The image is generated after the quality gate and before the draft. Its cost is added to the article's cost (e.g. `$0.0050 (OpenRouter, 4 calls) + $0.0180 image`). The file is kept in `logs/requests/assets/` and uploaded once to the Media Library as `featured-<request id>-<image hash>.jpg`, with the blog title as its title and `Illustration for <blog title>` as its alt text. The WordPress user needs the `upload_files` capability; the **Author** role has it.

How the providers behave:
- **Cost:** OpenRouter returns the real cost of every call; it is added up per article and shown as e.g. `$0.0050 (OpenRouter, 4 calls)` on the approval card, and logged per execution with prompt/completion tokens and the `provider:model` used. Ollama calls are logged with tokens at `$0.00`.
- **Retries:** each OpenRouter call is retried 3 times on timeouts, network errors, 429 and 5xx. `401`/`403` (bad key) and `402` (no credit) are not retried: the request is marked `FAILED` with an alert naming `OPENROUTER_API_KEY`.
- **Structured output:** JSON-schema output is requested; if the model refuses it, the call is repeated in JSON mode with the schema in the prompt.
- **Ollama down in `auto` mode:** after one refused connection Ollama is skipped for 10 minutes and OpenRouter serves the calls, so a stopped Ollama does not slow every request.

#### Ollama
| Variable | Default |
|----------|---------|
| `OLLAMA_MODEL` | `qwen3.5:4b` |
| `OLLAMA_NUM_CTX` | `8192` |
| `OLLAMA_BLOG_NUM_PREDICT` | `8192` |
| `OLLAMA_SOCIAL_NUM_PREDICT` | `2048` |
| `OLLAMA_TEMPERATURE` | `0.45` |
| `OLLAMA_MIN_BLOG_WORDS` | `400` |
| `ESTIMATED_AI_COST` | `$0.00 (Local Ollama)` |
 
#### Quality gate
| Variable | Default | Notes |
|----------|---------|-------|
| `QUALITY_THRESHOLD` | `75` | Minimum overall score (0-100) to pass |
| `QUALITY_CRITERION_FLOOR` | `50` | Any single criterion below this fails the content, whatever the average |
| `QUALITY_MAX_REVISIONS` | `2` | Automatic revision attempts; clamped to 0-3 |
| `QUALITY_BLOG_WEIGHT` | `0.75` | Blog share of the overall score (social = the rest) |
| `QUALITY_JUDGE_MODEL` | `OLLAMA_MODEL` | Model for the AI judge; a larger model (e.g. `gemma4:12b`) grades more reliably |
| `QUALITY_JUDGE_NUM_PREDICT` | `3072` | |
| `QUALITY_JUDGE_TEMPERATURE` | `0.1` | |

#### Discord
| Variable | Required | Default | Notes |
|----------|:-------:|---------|-------|
| `DISCORD_BOT_TOKEN` | ✅ | — | |
| `DISCORD_APPROVAL_CHANNEL_ID` | ✅ | — | Numeric channel ID |
| `DISCORD_APPROVER_IDS` | ✅ | — | Comma-separated user IDs allowed to approve or reject. **If empty, every click is refused.** Clicks from any channel other than `DISCORD_APPROVAL_CHANNEL_ID` are also refused. |
| `DISCORD_APPROVAL_TIMEOUT_HOURS` | | `72` | |
| `DISCORD_ALERT_CHANNEL_ID` | | approval channel | Where failure and manual-intervention alerts go. The bot also accepts **Retry** clicks here. |
 
#### Runner & reliability
| Variable | Default | Notes |
|----------|---------|-------|
| `LOCK_FILE_PATH` | `logs/agent.lock` | |
| `DECISION_LEDGER_PATH` | `logs/decisions.jsonl` | |
| `MAX_EXECUTION_ATTEMPTS` | `3` | Executions per request before a transient failure becomes `FAILED` (1-10) |
| `GENERATION_STEP_ATTEMPTS` | `2` | In-run tries of generation + quality gate on a transient error |
| `STEP_RETRY_ATTEMPTS` | `3` | In-run tries of the Audit_Log and Discord steps |
| `WP_RETRY_ATTEMPTS` | `3` | Tries of each WordPress call on timeouts, network errors, 429 and 5xx |
| `LLM_RETRY_ATTEMPTS` | `3` | Tries of a local Ollama call when no fallback provider is configured |
| `MAX_REQUESTS_PER_RUN` | `25` | Requests executed per batch (`0` = unlimited). Bounds LLM spend if the sheet is flooded; the rest wait for the next run |
| `MAX_ALERTS_PER_RUN` | `25` | Discord alerts per batch; any beyond it are logged and summarised in one message |
| `ALERT_ON_RETRY` | `false` | Post a Discord alert when a request fails and will be **retried automatically**. Off by default: those are only logged. Requests that end `FAILED` and need a person always alert |
| `REQUIRE_KEYWORDS` | `false` | Make Keywords (column M) mandatory |
| `REQUIRE_WEBSITE` | `false` | Make Website (column N) mandatory |
| `REQUEST_STATE_DIR` | `logs/requests` | Per-request checkpoints. Keep with the server: they make retries skip finished stages |
| `EXECUTION_LOG_PATH` | `logs/executions.jsonl` | |
| `EXECUTION_LOG_TO_SHEET` | `true` | Mirror execution records to the `Execution_Log` worksheet |
| `GOOGLE_EXECUTION_LOG_WORKSHEET_NAME` | `Execution_Log` | |
| `LOG_FILE_PATH` | `logs/agent.log` | Rotating application log (5 MB × 5) |
 
</details>
### Example `.env`
 
```env
# Google Sheets
GOOGLE_CREDS_FILE=credentials.json
GOOGLE_SHEET_ID=your_sheet_id
GOOGLE_WORKSHEET_NAME=Sheet1
GOOGLE_AUDIT_WORKSHEET_NAME=Audit_Log
 
# WordPress
WP_SITE_URL=https://yourblog.com
WP_USERNAME=blog-automation-author
WP_APP_PASSWORD=xxxx xxxx xxxx xxxx xxxx xxxx
 
# LLM: Ollama first, OpenRouter when Ollama fails
LLM_PROVIDER=auto
LLM_FALLBACK_PROVIDER=openrouter
OPENROUTER_API_KEY=sk-or-v1-your-key
OPENROUTER_MODEL=deepseek/deepseek-v4.1-flash-1017
OPENROUTER_APP_NAME=Content Agent

# Featured image (uses OPENROUTER_API_KEY)
FEATURED_IMAGE_ENABLED=true
IMAGE_MODEL=bytedance-seed/seedream-5-0-flash

# Ollama
OLLAMA_MODEL=qwen3.5:4b
OLLAMA_TEMPERATURE=0.45
OLLAMA_MIN_BLOG_WORDS=400

# Quality gate
QUALITY_THRESHOLD=75
QUALITY_MAX_REVISIONS=2
 
# Discord
DISCORD_BOT_TOKEN=your_bot_token
DISCORD_APPROVAL_CHANNEL_ID=123456789012345678
DISCORD_APPROVER_IDS=123456789012345678
DISCORD_APPROVAL_TIMEOUT_HOURS=72
```
 
---
 
## 📦 Installation
 
### Prerequisites
 
- Python **3.10+**
- An LLM: [Ollama](https://ollama.com) installed and running locally, and/or an [OpenRouter](https://openrouter.ai) account with an API key and some credit (needed for `LLM_PROVIDER=openrouter` or `auto` fallback)
- A WordPress site with the REST API enabled, and a dedicated user with the **Author** role plus an **Application Password** for it. Do not use an Administrator or Editor account: those roles have `unfiltered_html`, so WordPress would not filter scripts out of generated content, and an admin previewing the draft could have their session hijacked. Authors can still publish their own posts, which is all the pipeline needs.
- A Google Cloud **service account** with the Google Sheets API enabled
- A **Discord bot** in your server with permission to send messages, embeds and files, and to **read message history** (used to avoid posting an approval card twice)
### Setup
 
```bash
# 1. Clone
git clone https://github.com/<your-username>/ai-content-agent.git
cd ai-content-agent
 
# 2. Virtual environment
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
 
# 3. Dependencies
pip install -r requirements.txt
 
# 4. Pull the model (skip if you only use OpenRouter)
ollama pull qwen3.5:4b
```
 
5. Put `credentials.json` in the project root and share your sheet with the service-account email.
6. Create `.env` from the example above and fill in your values.
---
 
## 🚀 Usage
 
> **Start the Discord bot first** so button clicks are handled, then start the runner.
 
```bash
# Discord approval bot (handles buttons and expires stale drafts every 15 minutes)
python src/discord_approval_bot.py
 
# Process the sheet once and exit
python src/runner.py --once
 
# Run every day at 09:00 (default)
python src/runner.py --mode daily --daily-time 09:00
 
# Run every 30 minutes, starting immediately
python src/runner.py --mode interval --interval-minutes 30 --run-on-start
```
 
| Option | Description | Default |
|--------|-------------|---------|
| `--once` | Run one batch immediately and exit | — |
| `--mode` | `daily` or `interval` | `daily` |
| `--daily-time` | `HH:MM`, 24-hour | `09:00` |
| `--interval-minutes` | Minutes between runs in interval mode | `30` |
| `--run-on-start` | Run one batch before the schedule starts | — |
| `--list-failed` | List `FAILED` / `RETRY_REQUIRED` rows with Request ID, attempts and error | — |
| `--retry ID_OR_ROW` | Re-run a failed request on its existing row (repeatable), then exit | — |
| `--retry-failed` | Re-run every `FAILED` request, then exit | — |

**Retrying a failed request** (same row, same Request ID, nothing new in the sheet). Pick one:

1. Press **🔁 Retry request** on its Discord alert (allow-listed users only). It runs on the next scheduled batch.
2. Type `RETRY` in its Status cell (column D).
3. Run `python src/runner.py --retry req_1a2b3c4d5e6f` (or `--retry 7` for row 7, or `--retry-failed`).

Fix the cause first (the alert's **Next Step** says what). A retry gets a fresh attempt budget and resumes from the last checkpoint: content that was already generated is reused, and an existing WordPress draft, audit record or approval card is never created twice. If you edit the row's inputs before a draft exists, the content is regenerated.

**Tests**

```bash
python -m pytest tests                                   # unit + reliability tests (no network)
python tests/reliability_harness.py                      # reliability scenarios -> docs/reliability-test-report.md
python tests/quality_benchmark.py samples                # 18 labelled samples, live AI judge
python tests/quality_benchmark.py live --topics tests/quality_samples/live_topics.csv
```
 
---
 
## 🛡️ Reliability & Safety
 
**Content generation**
- Empty response → retried with a larger token budget, higher temperature and plain JSON mode.
- Invalid JSON or schema mismatch → retried with a stricter "output only valid JSON" prompt.
- Article too short → retried with an instruction to write 5+ sections; fails with a clear error if it's still too short.
- Social generation empty → template fallback posts are used.
- HTML is stripped from SEO fields and social posts, and the X post is trimmed to 280 characters.
**Quality gate**
- Every article is evaluated; there is no switch to skip it.
- Revisions are hard-capped (max 3), the best-scoring version is kept, and a worse revision is discarded.
- If the AI judge is unreachable or returns invalid output twice, the content is flagged `NEEDS_REVIEW` (never passed on automatic checks alone).
- Judge calls disable model "thinking" so reasoning models return JSON instead of spending the token budget.

**Execution reliability**
- **Validation first:** required fields, website, source URL and duplicates are checked before any AI call. All problems in a row are reported together.
- **Preflight:** missing or invalid configuration stops the batch before any row is touched and sends one Discord alert, so a bad `.env` cannot burn every request's retry budget.
- **Error classification:** every error is labelled (`timeout`, `network`, `rate_limit`, `server`, `auth`, `billing`, `config`, `llm_output`, `validation`, `duplicate`, `internal`) and marked retryable or not. Only retryable errors are retried; secrets are redacted from logs and alerts.
- **Two retry layers:** in-run retries with exponential backoff and jitter (LLM, WordPress, Sheets incl. quota 429s, Audit_Log, Discord), then cross-run retries via `RETRY_REQUIRED`, up to `MAX_EXECUTION_ATTEMPTS`.
- **Idempotency:** each stage saves a checkpoint in `logs/requests/<request_id>.json` before the next starts. In addition, the WordPress post carries an invisible `<!-- content-agent:request=req_… -->` marker that is searched for before creating a post (covers a create whose response was lost), the approval ID is derived from the Request ID and only appended when absent, and the approval card is only posted when the channel does not already hold it. Social posts are written to the request's own cells, never appended.
- **Crash recovery:** a run killed mid-request leaves the row in an in-flight status; the next run resumes it from its checkpoints.
- **Isolation:** each row runs in its own error boundary. A failure, a Sheets write error on that row, or a Discord outage never stops the other rows.
- **Observability:** every execution is logged with Request ID, row, start/end, duration, models, tokens, cost, status and error (Execution_Log sheet + `logs/executions.jsonl`), and the application log rotates in `logs/agent.log`.
- **Alerts:** Discord gets the approval card when a draft is created, a red alert when an execution fails and will be retried, and a **Manual Intervention Required** alert (with a **Retry** button) for validation errors, duplicates, permanent errors and exhausted retries. Alerts carry the Request/Execution IDs, a link to the row, the failed stage, the error type and message, the attempt count and the next step.
- **Concurrency:** a lock file stops a run from starting while another is active.

**Security**
- **Secrets never leave the machine in logs:** every log line, stored traceback, sheet error cell and Discord alert is passed through a redactor that masks OpenRouter keys, Discord bot tokens, WordPress Application Passwords, PEM private keys, `Authorization` values and `user:pass@` URL credentials.
- **Sheet cells are untrusted input:** all writes use `RAW` (no formula injection), Request IDs are format-checked before they are used in file paths or WordPress queries, free-text cells are length-limited before they reach a prompt, control characters are rejected, and malformed or credential-bearing URLs fail validation instead of crashing.
- **Draft reuse is authenticated:** a WordPress post is only reused for a retry if it is a *draft* written by the agent's own WordPress user, so another author cannot plant a post carrying a request's marker and have it sent for approval.
- **Decisions are not reversible from the sheet:** typing `RETRY` on a completed row repeats nothing and never resets a `PUBLISHED` / `REJECTED` approval status; the bot's decision ledger still guards the buttons.
- **Abuse limits:** `MAX_REQUESTS_PER_RUN` caps spend per batch and `MAX_ALERTS_PER_RUN` caps Discord alerts; Retry buttons only work for allow-listed users in the configured channels.

Test evidence: [docs/reliability-test-report.md](docs/reliability-test-report.md).
**Approvals**
- Approver allow-list via `DISCORD_APPROVER_IDS`.
- The bot keeps its own append-only decision ledger (`logs/decisions.jsonl`), so resetting a decided row to `PENDING` in the sheet cannot re-open it. Back this file up with the server; on startup it is re-seeded from already-decided Audit_Log rows.
- Model- and sheet-supplied text on approval cards is Markdown-escaped, and the card lists every external link domain in the article.
- Status is re-checked before every action, so double clicks and late clicks are ignored.
- Stable button IDs keep the buttons working after the bot restarts.
- Drafts expire automatically after `DISCORD_APPROVAL_TIMEOUT_HOURS`.
---
 
## 📝 Generated Output
 
| Field | Format |
|-------|--------|
| `blog_title` | Compelling, specific title |
| `seo_title` | ≤ 60 characters |
| `meta_description` | ≤ 155 characters |
| `blog_html` | 800–1,200 words; `<h2>`, `<h3>`, `<p>`, `<ul>`, `<ol>`, `<li>` (no `<h1>`) |
| `linkedin_post` | Emoji hook, ✅ bullets, 👇 CTA, 4–5 hashtags |
| `x_post` | Question hook, 1️⃣ 2️⃣ 3️⃣ points, 🧵 CTA, ≤ 280 chars |
| `instagram_caption` | ✍️✨ hook, ✅/❌ bullets, question CTA, 6–8 hashtags |
| `estimated_ai_cost` | Shown in the Discord approval card |
 
---
 
## 🔧 Troubleshooting
 
| Problem | Fix |
|---------|-----|
| A row is `FAILED` | Read column **J** or run `python src/runner.py --list-failed`; the Discord alert's **Next Step** says what to fix. Then retry it (see [Usage](#-usage)). |
| Row `FAILED` as a duplicate | Another row (or an earlier request with a draft) asks for the same content. Delete the row, or change its title/keywords and set Status to `RETRY`. |
| `Blog automation is misconfigured` alert | The preflight check found a missing or invalid `.env` value; no rows were touched. |
| `Skipping run: Another agent run is active` | Another `runner.py` process is genuinely running (its PID is in `logs/agent.lock`). Crashed runs release the lock automatically, so deleting the file is not needed. |
| WordPress `HTTP 401` / `403` | Check `WP_USERNAME` and `WP_APP_PASSWORD`, and make sure a security plugin isn't blocking the REST API. |
| `SpreadsheetNotFound` / permission error | Share the sheet with the service-account email as an Editor and check `GOOGLE_SHEET_ID`. |
| `Generated blog_html too short` | Use a larger model, raise `OLLAMA_BLOG_NUM_PREDICT`, or lower `OLLAMA_MIN_BLOG_WORDS`. |
| Every card says "AI judge unavailable" | The judge provider is unreachable. For Ollama check `ollama list` and `QUALITY_JUDGE_MODEL`; for OpenRouter check `OPENROUTER_API_KEY` and `OPENROUTER_JUDGE_MODEL`. |
| `OpenRouter HTTP 401` / `403` | The API key is wrong or revoked. Create a new key at openrouter.ai → Keys and update `OPENROUTER_API_KEY`, then retry the row. |
| `OpenRouter HTTP 402` | The OpenRouter account is out of credit. Add credit, then retry the row. |
| `LLM provider is openrouter but OPENROUTER_API_KEY is not set` | Add the key to `.env`, or set `LLM_PROVIDER=ollama`. |
| Cost on the card says `$0.00 (Local Ollama)` with `auto` | Ollama served every call, so nothing was spent on OpenRouter. |
| Too many drafts flagged `NEEDS_REVIEW` | Read the attached quality report; tune `QUALITY_THRESHOLD` / `QUALITY_CRITERION_FLOOR`, or use a stronger generation model. Run `python tests/quality_benchmark.py samples` after any change. |
| Row `FAILED` at `featured_image` | The image model refused the prompt or the model ID is wrong. Check `IMAGE_MODEL`, then retry the row; or set `FEATURED_IMAGE_ENABLED=false` to draft without images. Timeouts and 5xx are retried automatically. |
| WordPress `HTTP 401`/`403` at `wordpress_media` | The WordPress user cannot upload files. Give it the Author role (which has `upload_files`), or check that a security plugin allows `POST /wp/v2/media`. |
| WordPress `HTTP 413` on the image upload | The server's upload limit is too small. Lower `IMAGE_MAX_WIDTH` or raise `upload_max_filesize` / `client_max_body_size`. |
| Discord buttons do nothing | Make sure `discord_approval_bot.py` is running and your user ID is in `DISCORD_APPROVER_IDS`. |
| `DISCORD_APPROVAL_CHANNEL_ID must be numeric` | Enable Developer Mode in Discord, right-click the channel and choose **Copy Channel ID**. |
 
---
 
## 🗺️ Roadmap
 
- [x] **OpenRouter API** as an automatic fallback when Ollama fails
- [ ] Push `seo_title` / `meta_description` to Yoast or Rank Math
- [ ] Auto-post approved social content to LinkedIn, X and Instagram
- [x] Featured-image generation
- [ ] Docker Compose setup for the runner, bot and Ollama
---
 
## 🤝 Contributing
 
1. Fork the repository
2. Create a branch: `git checkout -b feature/my-feature`
3. Commit: `git commit -m "Add my feature"`
4. Push: `git push origin feature/my-feature`
5. Open a pull request
> ⚠️ **Never commit** `.env`, `credentials.json` or any tokens. Add them to `.gitignore`.
 
---
