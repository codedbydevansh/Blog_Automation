<div align="center">
# 🤖 AI Content & Social Media Agent
 
**From a row in Google Sheets to a live WordPress post, with a human approval step in Discord.**
 
![Python](https://img.shields.io/badge/python-3.10+-3776AB?logo=python&logoColor=white)
![Ollama](https://img.shields.io/badge/LLM-Ollama%20(local)-000000?logo=ollama&logoColor=white)
![WordPress](https://img.shields.io/badge/CMS-WordPress%20REST%20API-21759B?logo=wordpress&logoColor=white)
![Discord](https://img.shields.io/badge/approval-Discord%20bot-5865F2?logo=discord&logoColor=white)
![Google Sheets](https://img.shields.io/badge/data-Google%20Sheets-34A853?logo=googlesheets&logoColor=white)
![Pydantic](https://img.shields.io/badge/validation-Pydantic%20v2-E92063?logo=pydantic&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-yellow)
 
</div>
---
 
A Python automation pipeline that reads blog topics from Google Sheets and uses a local **Ollama** model to write an SEO-ready article plus **LinkedIn, X and Instagram** posts. It saves the article as a **WordPress draft**, logs everything to an audit sheet and sends a **Discord approval card**. One click on **Approve & Publish** makes the post live. If someone clicks **Reject**, or nobody responds within 72 hours, the post stays a draft.
 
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
- 🤖 **Local AI writing with Ollama.** The default model is `qwen3.5:4b`, so the estimated cost is **$0.00**.
- 🧱 **Structured output** enforced with Pydantic JSON schemas.
- 🔁 **Self-healing generation.** Separate retries for empty output, failed JSON validation and articles that are too short.
- 📝 **800–1,200 word SEO article** in clean HTML, with an SEO title (≤60 chars) and meta description (≤155 chars).
- 📣 **Social posts for LinkedIn, X and Instagram.** X posts are trimmed to ≤280 chars, and template posts are used if generation fails.
- 🗂️ **WordPress drafts** created through the REST API using Application Passwords.
- 🧾 **Full audit trail** in an `Audit_Log` worksheet, which is created automatically.
- ✅ **One-click Discord approval** with an approver allow-list.
- ⏳ **Auto-expiry.** Drafts nobody reviews expire after 72 hours (configurable).
- 🔒 **Run lock.** An OS file lock prevents overlapping scheduled runs and is released automatically if a run crashes.
- ⏰ **Built-in scheduler** that runs daily, at an interval, or once.
---
 
## 🏗 Architecture
 
```mermaid
flowchart LR
    A[📊 Google Sheets<br/>topic rows] --> B[🐍 runner.py<br/>scheduler + lock]
    B --> C[🧠 content_generator.py<br/>Ollama + Pydantic]
    C --> D[📝 wp_publisher.py<br/>WordPress DRAFT]
    C --> E[🧾 sheets_client.py<br/>Audit_Log: PENDING]
    D --> F{💬 Discord Approval Bot}
    F -- Approve & Publish --> G[🚀 Publish LIVE<br/>status: PUBLISHED]
    F -- Reject --> H[📄 Stays a WordPress draft<br/>status: REJECTED]
    E -. 72h timeout .-> I[⏳ Stays a draft<br/>status: EXPIRED]
```
 
---
 
## 🔄 Workflow Stages
 
| # | Stage | Component | What happens |
|---|-------|-----------|--------------|
| 1 | **Trigger** | Google Sheets | Each row holds a topic, audience, tone and an optional source URL. Rows whose status is empty, `PENDING` or `ERROR` are picked up, so failed rows are retried automatically. |
| 2 | **Automated Execution** | `runner.py` | Loads `.env` and takes a run lock. It then marks each eligible row `PROCESSING` and runs it through the pipeline. |
| 3 | **Content Generation** | `content_generator.py` | Calls Ollama with a Pydantic JSON schema to write the title, SEO title, meta description, HTML article and three social posts. It retries on empty output, invalid JSON and articles that are too short. |
| 4 | **Drafting & Logging** | `wp_publisher.py` + `sheets_client.py` | Creates a WordPress draft and writes a `PENDING` audit record with a unique ID (`apr_xxxxxxxxxx`). It then saves the content back to the sheet as `PENDING_APPROVAL`. |
| 5 | **Approval** | `discord_approval_bot.py` | Posts an embed showing the title, preview URL, SEO fields and AI cost, with **Approve & Publish** / **Reject** buttons. Only allow-listed users can act. |
| 6 | **Publishing & Status Update** | `wp_publisher.py` + `sheets_client.py` | **Approve** publishes the post, saves the live URL and marks the row `PUBLISHED`. **Reject** or a timeout keeps the post as a draft and marks it `REJECTED` or `EXPIRED`. |
 
---
 
## 🚦 Status Lifecycle
 
**Main sheet**
 
```
'' | PENDING | ERROR  →  PROCESSING  →  PENDING_APPROVAL  →  PUBLISHED | REJECTED | EXPIRED
```
 
| Status | Meaning |
|--------|---------|
| `''` / `PENDING` | Ready to be processed |
| `PROCESSING` | Currently being generated |
| `PENDING_APPROVAL` | WordPress draft created, waiting for a Discord decision |
| `PUBLISHED` | Approved; column **F** holds the live URL |
| `REJECTED` | Rejected in Discord; post kept as a draft |
| `EXPIRED` | No decision within the timeout; post kept as a draft |
| `ERROR` | Something failed; message in column **J**; retried on the next run |
 
**Audit log:** `PENDING → APPROVED | REJECTED | EXPIRED`. The `decided_by` column records the Discord user, or `SYSTEM_TIMEOUT` for expired drafts. All timestamps are UTC ISO-8601.
 
---
 
## 🧰 Tech Stack
 
| Layer | Technology |
|-------|------------|
| Runtime | Python 3.10+ |
| LLM | Ollama (local): `qwen3.5:4b` by default |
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
│   └── decisions.jsonl         # bot's append-only approval ledger — do not delete
└── src/
    ├── runner.py               # entry point, scheduler, batch loop
    ├── content_generator.py    # Ollama + Pydantic content generation
    ├── wp_publisher.py         # WordPress draft + publish
    ├── sheets_client.py        # Sheets read/write, audit log, expiry
    └── discord_approval_bot.py # approval embed, buttons, expiry loop
```
 
---
 
## 📊 Google Sheets Layout
 
### Main worksheet (default: `Sheet1`, header in row 1)
 
| Col | Field | Filled by | Default |
|-----|-------|-----------|---------|
| A | Topic | **You** (required) | — |
| B | Audience | **You** | `creators` |
| C | Tone | **You** | `Practical and clear` |
| D | Status | Agent | — |
| E | Blog Title | Agent | — |
| F | WordPress URL (preview → live) | Agent | — |
| G | LinkedIn Post | Agent | — |
| H | X Post | Agent | — |
| I | Instagram Caption | Agent | — |
| J | Error Message | Agent | — |
| K | Source Social Post URL | **You** | `N/A` |
 
### Audit worksheet (default: `Audit_Log`, created automatically)
 
`approval_id` · `sheet_row` · `wp_post_id` · `blog_title` · `source_url` · `preview_url` · `seo_title` · `meta_description` · `ai_cost` · `status` · `decided_by` · `decided_at` · `created_at`
 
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
 
#### Discord
| Variable | Required | Default | Notes |
|----------|:-------:|---------|-------|
| `DISCORD_BOT_TOKEN` | ✅ | — | |
| `DISCORD_APPROVAL_CHANNEL_ID` | ✅ | — | Numeric channel ID |
| `DISCORD_APPROVER_IDS` | ✅ | — | Comma-separated user IDs allowed to approve or reject. **If empty, every click is refused.** Clicks from any channel other than `DISCORD_APPROVAL_CHANNEL_ID` are also refused. |
| `DISCORD_APPROVAL_TIMEOUT_HOURS` | | `72` | |
 
#### Runner
| Variable | Default |
|----------|---------|
| `LOCK_FILE_PATH` | `logs/agent.lock` |
| `DECISION_LEDGER_PATH` | `logs/decisions.jsonl` |
 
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
 
# Ollama
OLLAMA_MODEL=qwen3.5:4b
OLLAMA_TEMPERATURE=0.45
OLLAMA_MIN_BLOG_WORDS=400
 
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
- [Ollama](https://ollama.com) installed and running locally
- A WordPress site with the REST API enabled, and a dedicated user with the **Author** role plus an **Application Password** for it. Do not use an Administrator or Editor account: those roles have `unfiltered_html`, so WordPress would not filter scripts out of generated content, and an admin previewing the draft could have their session hijacked. Authors can still publish their own posts, which is all the pipeline needs.
- A Google Cloud **service account** with the Google Sheets API enabled
- A **Discord bot** in your server with permission to send messages and embeds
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
 
# 4. Pull the model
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
 
---
 
## 🛡️ Reliability & Safety
 
**Content generation**
- Empty response → retried with a larger token budget, higher temperature and plain JSON mode.
- Invalid JSON or schema mismatch → retried with a stricter "output only valid JSON" prompt.
- Article too short → retried with an instruction to write 5+ sections; fails with a clear error if it's still too short.
- Social generation empty → template fallback posts are used.
- HTML is stripped from SEO fields and social posts, and the X post is trimmed to 280 characters.
**Infrastructure**
- **Google Sheets:** network errors are retried 3 times with linear backoff (0.8s × attempt).
- **WordPress:** 45-second request timeout, with clear errors that include the endpoint and a response excerpt.
- **Concurrency:** a lock file stops a run from starting while another is active.
- **Error isolation:** a failed row is marked `ERROR` with its message, other rows continue, and the failed row is retried next run.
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
| `Skipping scheduled run: Another agent run is active` | Another `runner.py` process is genuinely running (its PID is in `logs/agent.lock`). Crashed runs release the lock automatically, so deleting the file is not needed. |
| WordPress `HTTP 401` / `403` | Check `WP_USERNAME` and `WP_APP_PASSWORD`, and make sure a security plugin isn't blocking the REST API. |
| `SpreadsheetNotFound` / permission error | Share the sheet with the service-account email as an Editor and check `GOOGLE_SHEET_ID`. |
| `Generated blog_html too short` | Use a larger model, raise `OLLAMA_BLOG_NUM_PREDICT`, or lower `OLLAMA_MIN_BLOG_WORDS`. |
| Discord buttons do nothing | Make sure `discord_approval_bot.py` is running and your user ID is in `DISCORD_APPROVER_IDS`. |
| `DISCORD_APPROVAL_CHANNEL_ID must be numeric` | Enable Developer Mode in Discord, right-click the channel and choose **Copy Channel ID**. |
 
---
 
## 🗺️ Roadmap
 
- [ ] **OpenRouter API** as an automatic fallback when Ollama fails
- [ ] Push `seo_title` / `meta_description` to Yoast or Rank Math
- [ ] Auto-post approved social content to LinkedIn, X and Instagram
- [ ] Featured-image generation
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
