# Blog Automation

An AI content agent that turns topics from a Google Sheet into full blog posts and social media copy, saves each post as a WordPress draft, and publishes it only after someone approves it in Discord.

Text is generated locally with [Ollama](https://ollama.com), so there are no paid AI API costs.

## How it works

```
Google Sheet (topics)
        │
        ▼
  runner.py ──► Ollama: blog post + SEO title + meta description
        │                + LinkedIn / X / Instagram copy
        ▼
  WordPress draft (REST API)
        │
        ▼
  Audit_Log tab (status: PENDING) ──► Discord message with
        │                              [Approve & Publish] [Reject]
        ▼
  discord_approval_bot.py
     ├─ Approve → publishes the WordPress post, sheet status → PUBLISHED
     ├─ Reject  → leaves it as a draft,         sheet status → REJECTED
     └─ No action within 72h →                  sheet status → EXPIRED
```

1. The runner reads every row in the worksheet whose status is empty, `PENDING` or `ERROR`.
2. For each row, Ollama writes an 800–1,200 word HTML article, an SEO title (60 characters or fewer) and a meta description (155 characters or fewer). Then it writes a LinkedIn post, an X post and an Instagram caption. The output is checked against Pydantic schemas, and the runner retries when the output is invalid or too short.
3. The article is saved as a WordPress draft.
4. An approval record goes into the `Audit_Log` tab, and an approval request with buttons is posted to a Discord channel.
5. The generated title, preview URL and social posts are written back to the sheet, and the row's status becomes `PENDING_APPROVAL`.
6. The Discord bot handles button clicks, publishes approved posts, and marks requests nobody has acted on as expired.

## Project structure

```
src/
├── runner.py                # Entry point: scheduler and batch processing
├── content_generator.py     # Ollama prompts, Pydantic schemas, retries
├── wp_publisher.py          # WordPress REST API: create drafts, publish
├── sheets_client.py         # Google Sheets I/O and the Audit_Log table
└── discord_approval_bot.py  # Discord approval buttons and expiry loop
```

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) running locally, with a model pulled (default: `qwen3.5:4b`)
- A Google Cloud service account with the Sheets and Drive APIs enabled
- A WordPress site with the REST API enabled and an [Application Password](https://make.wordpress.org/core/2020/11/05/application-passwords-integration-guide/)
- A Discord bot added to your server

## Setup

### 1. Clone and install

```bash
git clone <repo-url>
cd Blog_Automation
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
pip install discord.py
```

### 2. Pull an Ollama model

```bash
ollama pull qwen3.5:4b
```

### 3. Google Sheets

1. Create a service account in Google Cloud, download its JSON key, and save it in the project root as `service_account.json`.
2. Share your Google Sheet with the service account's email address and give it **Editor** access.
3. Put a header row in the main worksheet, using these columns:

| Column | Field | Filled by |
|---|---|---|
| A | Topic | You |
| B | Audience (default: `creators`) | You |
| C | Tone (default: `Practical and clear`) | You |
| D | Status | Agent |
| E | Blog title | Agent |
| F | WordPress URL (preview, or live once published) | Agent |
| G | LinkedIn post | Agent |
| H | X post | Agent |
| I | Instagram caption | Agent |
| J | Error message | Agent |
| K | Source social post URL (optional) | You |

The `Audit_Log` tab is created automatically the first time the agent runs.

### 4. Discord bot

1. Create an application and a bot in the [Discord Developer Portal](https://discord.com/developers/applications), and copy the bot token.
2. Invite the bot to your server with permission to send messages, embed links and read message history in the approval channel.
3. Turn on Developer Mode in Discord, then copy the approval channel ID and the user IDs of the people allowed to approve.

### 5. Environment variables

Create a `.env` file in the project root. It is listed in `.gitignore`, so it won't be committed.

```ini
# Google Sheets
GOOGLE_SHEET_ID=your_sheet_id
GOOGLE_WORKSHEET_NAME=Sheet1
GOOGLE_AUDIT_WORKSHEET_NAME=Audit_Log
GOOGLE_CREDS_FILE=service_account.json

# Ollama
OLLAMA_MODEL=qwen3.5:4b
OLLAMA_NUM_CTX=8192
OLLAMA_TEMPERATURE=0.45

# WordPress
WP_SITE_URL=https://your-site.com
WP_USERNAME=your_username
WP_APP_PASSWORD=xxxx xxxx xxxx xxxx xxxx xxxx
WP_POST_STATUS=draft

# Discord
DISCORD_BOT_TOKEN=your_bot_token
DISCORD_APPROVAL_CHANNEL_ID=123456789012345678
DISCORD_APPROVER_IDS=111111111111111111,222222222222222222
DISCORD_APPROVAL_TIMEOUT_HOURS=72

# Runtime
LOCK_FILE_PATH=logs/agent.lock
```

<details>
<summary>All configuration options</summary>

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_SHEET_ID` | (required) | ID of the Google Sheet, taken from its URL |
| `GOOGLE_WORKSHEET_NAME` | `Sheet1` | Tab that holds the topics |
| `GOOGLE_AUDIT_WORKSHEET_NAME` | `Audit_Log` | Tab that holds approval records |
| `GOOGLE_CREDS_FILE` | (required) | Path to the service account JSON, absolute or relative to the project root |
| `OLLAMA_MODEL` | `qwen3.5:4b` | Ollama model to use |
| `OLLAMA_NUM_CTX` | `8192` | Context window size |
| `OLLAMA_TEMPERATURE` | `0.45` | Sampling temperature |
| `OLLAMA_BLOG_NUM_PREDICT` | `8192` | Maximum tokens for the blog |
| `OLLAMA_SOCIAL_NUM_PREDICT` | `2048` | Maximum tokens for the social posts |
| `OLLAMA_MIN_BLOG_WORDS` | `400` | Minimum word count before a post is rejected |
| `ESTIMATED_AI_COST` | `$0.00 (Local Ollama)` | Cost label shown in the Discord message |
| `WP_SITE_URL` | (required) | WordPress site URL |
| `WP_USERNAME` | (required) | WordPress username |
| `WP_APP_PASSWORD` | (required) | WordPress Application Password |
| `WP_POST_STATUS` | `draft` | Status for new posts: `draft`, `pending`, `private` or `publish` |
| `DISCORD_BOT_TOKEN` | (required) | Discord bot token |
| `DISCORD_APPROVAL_CHANNEL_ID` | (required) | Channel where approval requests are posted |
| `DISCORD_APPROVER_IDS` | (empty: anyone can approve) | Comma-separated user IDs allowed to approve or reject |
| `DISCORD_APPROVAL_TIMEOUT_HOURS` | `72` | Hours before a pending approval expires |
| `LOCK_FILE_PATH` | `logs/agent.lock` | Lock file that stops runs from overlapping |

</details>

## Usage

Run both processes from the `src/` directory.

**1. Start the Discord approval bot.** Keep it running so it can handle button clicks:

```bash
cd src
python discord_approval_bot.py
```

**2. Run the content agent:**

```bash
cd src

# Process all pending rows once, then exit
python runner.py --once

# Run every day at 09:00 (the default)
python runner.py --mode daily --daily-time 09:00

# Run every 30 minutes, starting with an immediate run
python runner.py --mode interval --interval-minutes 30 --run-on-start
```

| Flag | Default | Description |
|---|---|---|
| `--once` | off | Run one batch, then exit |
| `--mode` | `daily` | `daily` or `interval` |
| `--daily-time` | `09:00` | Time of day for daily mode, in 24-hour HH:MM |
| `--interval-minutes` | `30` | Minutes between runs in interval mode |
| `--run-on-start` | off | Also run a batch as soon as the scheduler starts |

## Row status lifecycle

```
(empty) / PENDING ──► PROCESSING ──► PENDING_APPROVAL ──┬──► PUBLISHED
                           │                            ├──► REJECTED
                           ▼                            └──► EXPIRED
                         ERROR  (picked up again on the next run)
```

## Reliability

- **Run lock:** a lock file stops two batches from running at the same time.
- **Retries:** Google Sheets calls are retried when the network fails, and Ollama calls are retried when the output is empty, invalid or too short.
- **Errors are contained:** a failure on one row is written to that row's column J, and the batch moves on to the next row.
- **No double decisions:** an approval record can only move out of `PENDING` once, so clicking a button twice has no effect.
- **Buttons survive restarts:** each button's ID includes its approval ID, so buttons on older messages still work after the bot restarts.

## Security

Never commit `.env`, `service_account.json` or other credential files. `.gitignore` already excludes them. If a secret is ever committed by mistake, rotate it straight away.

