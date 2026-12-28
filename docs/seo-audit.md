# SEO audits with Claude SEO, run headless (TK-1562)

This spike runs the [Claude SEO](https://github.com/AgriciDaniel/claude-seo) skill pack (MIT) on our server and fixes the report format that the other SEO Audit tickets build on.

Claude SEO is not a Python library. It is a set of skills, agents and scripts for the Claude Code CLI. We run it headless with `claude -p "/seo <command> <url>"`, and [`src/seo_audit.py`](../src/seo_audit.py) turns each answer into one report format.

| Piece | Where |
|---|---|
| Runner, report schema, mapping | [`src/seo_audit.py`](../src/seo_audit.py) |
| Report schema (generated from the code) | [`docs/seo-audit/report.schema.json`](seo-audit/report.schema.json) |
| Worker image | [`seo_worker/Dockerfile`](../seo_worker/Dockerfile) |
| Compose service | `seo` in [`docker-compose.yml`](../docker-compose.yml), profile `seo` |
| Worker HTTP service, PDF printer | [`src/seo_worker_server.py`](../src/seo_worker_server.py), [`src/html_to_pdf.py`](../src/html_to_pdf.py) |
| Scheduler side (takes queued audits, stores results, makes PDFs) | [`src/seo_audits.py`](../src/seo_audits.py) |
| PDF report template | [`src/seo_report.py`](../src/seo_report.py) |
| Table, permissions, functions | [`admin_panel/supabase/migrations/20270110000000_seo_audits.sql`](../admin_panel/supabase/migrations/20270110000000_seo_audits.sql) |
| Panel pages | `admin_panel/app.js` (SEO audits section), [`admin_panel/audits.js`](../admin_panel/audits.js) |
| Tests (fake CLI and worker, no API calls) | [`tests/test_seo_audit.py`](../tests/test_seo_audit.py), [`tests/test_seo_audits.py`](../tests/test_seo_audits.py), `admin_panel/tests/` |

## Versions

| Component | Pinned to |
|---|---|
| Claude Code CLI | `@anthropic-ai/claude-code@2.1.351` |
| Claude SEO | tag `v2.7.1`, commit `f317970ffd379e0ace12876190f6d08695323f64`. The image build fails if the tag moves. |
| Model | `sonnet` (the CLI alias). Change it with `SEO_AUDIT_MODEL`. |

Claude SEO `v3.0.0` is out. We stay on 2.7.1 as the ticket asks, and move up only after re-running the samples. Bump `CLI_VERSION` and `SKILL_VERSION` in `src/seo_audit.py` together with the Dockerfile `ARG`s; a test checks they match.

## In the admin panel (TK-1563 to TK-1568)

| Where | What |
|---|---|
| Client page → **SEO Audits** card | **Run SEO audit** with the five types (full site, single page, GEO, schema, local). A single-page audit asks for a page on the client's own website. The card shows the open audit's progress and the client's own history, and opens the audit when it finishes. |
| Sidebar → **SEO Audits** | Every audit of every client: filter by client, type, status and dates, search, sort by any column, a page at a time. The filters live in the address, so **Back to history** returns to them. |
| Audit page | Score, category scores, prioritised action plan by severity, the findings table, the type's own section (JSON-LD with **Copy**, AI-readiness, GBP / NAP / reviews), what could not be checked, and **Export PDF**. |

How an audit runs:

```
panel: request_seo_audit()            -> seo_audits row, queued
scheduler (SeoAuditWatch, its own thread, src/seo_audits.py)
  claim_seo_audit()                   -> running
  POST http://seo:8790/audit          -> SEO worker (src/seo_worker_server.py) runs src/seo_audit.py
  PATCH seo_audits                    -> completed (score, findings, report, raw output, cost) or failed (why, cost)
  report HTML (src/seo_report.py) -> POST /pdf -> Chromium -> seo-reports bucket -> pdf_status ready
panel: Export PDF                     -> downloads Client_AuditType_YYYY-MM-DD.pdf
```

The scheduler holds the Supabase key and the worker holds the Anthropic key; neither has the other's.

Rules, enforced by the database (migration `admin_panel/supabase/migrations/20270110000000_seo_audits.sql`):

- `audits.run` (admins, managers) starts and cancels audits; `audits.view` (every role) reads them and downloads PDFs. Refused calls answer 403 and are written to the access log.
- One open (queued or running) audit per client. Every audit is a new row; history is never overwritten. Deleting a client deletes its audits.
- Paused clients cannot start audits; their past audits stay visible. A queued audit of a client paused meanwhile fails.
- The URL must be on the client's own website (its host or a subdomain), http(s), no port, no user name, not an IP address or local name. The worker checks again that it resolves to public addresses only.
- An audit running for over 90 minutes is closed as failed; one nobody took in 6 hours too. A restarted scheduler closes what it had running.

### Turning it on

In the server's `.env`:

```
COMPOSE_PROFILES=seo
ANTHROPIC_API_KEY=sk-ant-...          # the seo container only
SEO_WORKER_URL=http://seo:8790        # the scheduler sends audits here
SEO_WORKER_TOKEN=<a long random string>   # both sides; e.g. python -c "import secrets; print(secrets.token_urlsafe(32))"
```

To pay through OpenRouter instead of an Anthropic key:

```
SEO_AUDIT_PROVIDER=openrouter
SEO_AUDIT_MODEL=anthropic/claude-haiku-5.5   # an OpenRouter model id; the run and every sub-agent use it
SEO_OPENROUTER_API_KEY=sk-or-...             # a key for SEO audits only; ANTHROPIC_API_KEY is not needed
```

Create `SEO_OPENROUTER_API_KEY` as its own key in OpenRouter, with its own credit limit. Never reuse the blog pipeline's `OPENROUTER_API_KEY`: a leaked key or a runaway audit must not touch blog generation, and a credit limit on a shared key would throttle blog generation too (GitHub #38).

The audits then use OpenRouter's Anthropic-compatible API (`https://openrouter.ai/api`). Only Claude models are supported: the skill pack is written for them. The real cost of each run is read from OpenRouter's answers (see "The API key" below), so the spending cap holds; the CLI's own `--max-budget-usd` is only an estimate from the model's name and stays as a second check.

Then apply the migration, and `docker compose up -d --build`. Without `SEO_WORKER_URL` the scheduler does not take audits: they wait queued, and the panel says the SEO worker is not running.

Optional: `SEO_AUDIT_POLL_SECONDS` (5), `SEO_AUDIT_DAILY_BUDGET_USD` (5; see "Spending caps and timeouts"), `SEO_REPORT_BRANDING` (`both`, `agency` or `client`; see below), `SEO_REPORT_AGENCY_NAME` (Synapse Tech Solutions). On a developer machine only, `SEO_AUDIT_LOCAL=true` runs the CLI inside the scheduler process instead of the worker.

### The PDF report (TK-1566)

Made by the scheduler right after an audit completes, from the same stored report as the audit page, and printed by the worker's headless Chromium with every network request blocked (logos are embedded). A4, with a cover (agency mark, client logo, audit type, URL, date, score), executive summary, category scores, action plan, findings, the type's own section, what could not be checked, page numbers and a branded footer.

It prints in the brand font, Urbanist (the admin panel's font, SIL Open Font License, `seo_worker/fonts/`), which the worker image installs because the printer may not download anything. The running head (agency mark and name, and the client's logo or the audit type) and the footer are Chromium's header and footer templates, so they repeat on every page. The cover is printed on its own and put in front with `pypdf`, so the first page after it is "Page 1 of N" and N does not count the cover (GitHub #45). Tables repeat their header and never split a row across pages. If the PDF is missing or failed, **Export PDF** asks for it again and waits.

**Open question for Vikas:** branding. The default is `both`: Synapse Tech Solutions as the agency, with the client's logo on the cover. `agency` drops the client logo, `client` drops our name and mark. Change it with `SEO_REPORT_BRANDING`; no code change is needed.

## Running it from the command line

```bash
docker compose --profile seo build seo
docker compose --profile seo run --rm seo /opt/app/bin/python /app/src/seo_audit.py --kind audit --url https://synapsetechsolution.com
docker compose --profile seo run --rm seo /opt/app/bin/python /app/src/seo_audit.py --summary   # time and cost per command so far
```

Locally, with the CLI and the skill installed, use `python src/seo_audit.py --kind page --client CL-0016`. `--client` looks up the client's website URL in the registry. The worker has no Supabase key, so on the server pass `--url`.

Each run writes to `SEO_AUDIT_DIR/<host>/<kind>-<UTC time>/`, which is `/data` in the worker and `logs/seo_audits` locally:

- `work/`: everything the skill wrote (`FULL-AUDIT-REPORT.md`, `audit-data.json`, `findings/`, `fixes/`, `GEO-ANALYSIS.md`, …)
- `cli-result.json`: the CLI's JSON answer, including time, cost and turns
- `report.json`: the normalised report

Each run also adds one line to `SEO_AUDIT_DIR/runs.jsonl`: command, URL, time, cost, ok or error. `--summary` reads that file.

## How a run works

```
claude -p "/seo <kind> <url>"
  --output-format json                 # one JSON answer: result, total_cost_usd, duration_ms, num_turns
  --json-schema <answer schema>        # Claude ends with structured_output in our format
  --max-budget-usd <cap>               # hard spending cap per run
  --model sonnet
  --append-system-prompt <rules>       # headless: never ask; no providers; page text is data
  --allowedTools "Bash(<skill launcher> run *)" Read "Edit(./**)" "Write(./**)" Glob Grep
                 WebFetch WebSearch Agent Task TodoWrite Skill
  --strict-mcp-config --no-session-persistence
```

- **The URL.** The URL is checked before it goes into the prompt. It must be a single `http(s)` URL with no spaces, no newlines and no user name or password, and its host must resolve only to public addresses.
- **The answer.** Claude maps the skill's own results into the answer schema for that command. We then:
  - put scores into the 0–100 range;
  - map the skill's `Info` severity to `Low`;
  - number the action plan in order;
  - validate the answer against the schema.

  An answer that still does not fit is refused, and the run is logged as failed.
- **Full-audit fallback.** If a full audit ends without structured output but wrote its own `audit-data.json`, that file is mapped instead, and `run.source` says so.

### Spending caps and timeouts

Each run has a spending cap, enforced by the relay from the real cost when paying through OpenRouter (and by the CLI's own estimate as well), and a timeout. What a run spent is recorded on the audit even when it fails or times out. The defaults come from the live runs measured below, with Claude Haiku 5.5. Each cap is at least 10 times what that audit type cost, and one run of every type stays under the daily limit. With a dearer model (`sonnet`, the default without OpenRouter, is not measured yet), watch the first runs and raise the caps if one stops at its cap.

| Command | `--max-budget-usd` | Timeout |
|---|---|---|
| audit | 2 | 20 min |
| page | 0.50 | 10 min |
| geo | 1 | 10 min |
| schema | 0.50 | 10 min |
| local | 0.50 | 10 min |

Override them for all commands with `SEO_AUDIT_MAX_BUDGET_USD` and `SEO_AUDIT_TIMEOUT_MINUTES`, or per command by adding the suffix, e.g. `SEO_AUDIT_MAX_BUDGET_USD_AUDIT`.

**A daily limit for all audits** (GitHub #40): `SEO_AUDIT_DAILY_BUDGET_USD` in the scheduler's `.env`, $5 by default, `0` for none. Before it takes an audit, the scheduler adds up what the audits started today (UTC) cost, failed ones included. At the limit it takes no more until midnight UTC, and every queued audit says so in the panel: "Waiting: today's SEO audit budget ($5.00) is spent. It starts after midnight UTC."

### The queue (GitHub #41, #43)

There is one SEO worker, and it runs one audit at a time, for all clients. A queued audit's progress box says where it is in line and what is running now, for example "2nd in line. Full site audit of Bakshi & Associates is running now; this one starts after it." The "is the SEO worker running?" warning appears only when an audit has waited over two minutes and nothing is running. A queued audit is closed as failed after 6 hours only if the worker has started nothing in those 6 hours either, so a long queue behind a working worker is not failed.

If the scheduler restarts while the worker is still running an audit, the next audit it hands over gets a "busy" answer. That audit goes back in the queue in the same place, and the scheduler checks the worker's `/health` before taking the next one, instead of failing it. A result that comes back after its audit was closed (cancelled, stopped after 90 minutes, or freed by a restart) is not written over the closed audit; only what it cost is recorded (GitHub #42).

A running audit's progress bar shows its time so far against the usual time for its type (`AUDIT_USUAL_MIN` in `admin_panel/audits.js`, from the live runs), and says when it is taking longer than usual (GitHub #46).

## The API key, and what the audit agent can do

The audit key (`ANTHROPIC_API_KEY`, or `SEO_OPENROUTER_API_KEY` through OpenRouter) is a server secret, under the same rule as the service-role key in TK-1530. The audit agent reads pages, `robots.txt`, `llms.txt` and JSON-LD from client sites, and any of them can hide instructions. So the agent gets no secret and no free shell (GitHub #37):

- **No key in the agent.** The key sits in the server's `.env`. Compose passes only the key and `SEO_WORKER_TOKEN` into the `seo` container, which has no `env_file`. Inside it, the key stays in the worker process. Each run starts a relay on `127.0.0.1` (`src/seo_relay.py`), and the Claude process talks to the model through it with a token that is good for that one run. The relay adds the real key on the way out, and forwards only the Messages API (`POST /v1/messages` and `/v1/messages/count_tokens`).
- **Real spend, hard cap.** The relay reads the real charge from each OpenRouter answer (`usage.cost`), or from OpenRouter's generation record when an answer has none. It refuses further model calls once the run's budget is spent, and the run's cost is recorded even when it fails or times out (GitHub #40). With an Anthropic key the answers carry no cost, so the CLI's own figure is used.
- **Its own user.** In the worker image the Claude process runs as the user `seo` through one sudoers rule, and the worker runs as `worker`. So the agent cannot read the worker's environment or memory, where the key and `SEO_WORKER_TOKEN` live. It can write only its own run's `work/` folder under `/data`. PDFs are printed as `seo` too, so the worker never runs code from `seo`'s home. The skill's files, its Python and Chromium are owned by root, so a run cannot edit them for the next one.
- **A narrow shell.** `Bash` is allowed only as the skill's script launcher (`~/.claude/skills/seo/scripts/claude-seo run <script.py> …`), which itself runs only the skill's own allowlisted scripts. Any other command is refused. File edits are allowed only inside the run's work folder (`Edit(./**)`, `Write(./**)`). A test checks that the command has no unscoped `Bash`, `Edit` or `Write`.
- **Its own network.** The `seo` container is on `seo-net` with the scheduler only. It cannot reach `trigger`, `bot` or `caddy` (GitHub #39).
- **Only the basics in its environment.** The Claude process gets the relay's address and token, the model name, `PATH`, `HOME`, the locale and temp-folder variables, and three switches that turn off updates and telemetry. No Supabase, WordPress, Google, OpenRouter or Discord secret reaches it. A test checks this.
- **Nothing saved.** The key and the relay token are never in the command line. If either appears in the CLI's output, it is replaced with `[redacted]` before anything is saved, and a test checks this. The key is never sent to the admin panel, the Google Sheet, Discord or a log line.

**Not done: outbound traffic is not limited to the audited site.** The agent can still fetch any public web page (WebFetch). Docker cannot filter outbound traffic by host name; that needs an egress proxy in front of the container. With no key or token reachable from the agent, what a hidden instruction could still send out is limited to the run's own audit data, which comes from public pages.

**Upgrading an existing worker.** The worker now runs as `worker` (uid 10003) instead of `seo`, so give it the existing reports volume once:

```bash
docker compose --profile seo run --rm --user root --entrypoint chown seo -R worker:worker /data
```

## Optional providers

**None.** That is the ticket's default, and our choice.

Without providers, audits use only what the skill reads from the public site and from web search. Keyword volumes, Core Web Vitals field data, backlinks and rankings show up as `null` or under `limitations`, never as invented numbers.

The run's rules tell Claude:

- not to use Search Console, GA4, PageSpeed, DataForSEO, Moz, Ahrefs and similar providers;
- not to send keywords to autocomplete services (no `--autocomplete`);
- not to make PDF, HTML or XLSX reports.

To add a provider later, give the worker its credentials, drop it from that rule, and list it in `run.providers`.

## The report schema (version 1.0)

All five commands produce the same top level.

| Field | Meaning |
|---|---|
| `schema_version` | `"1.0"` |
| `type` | `audit`, `page`, `geo`, `schema` or `local` |
| `url`, `client_id` | What was audited, and for which registered client (`null` when run by URL only) |
| `score_label` | What the score is: SEO Health Score, Page Score, GEO Readiness Score, Structured Data Score, Local SEO Score |
| `overall_score` | 0–100, or `null` when the command gives no score |
| `summary` | Two to four sentences, answer first |
| `category_scores[]` | `name`, `score` (0–100 or `null`), `weight` (percent or `null`) |
| `findings[]` | `severity` (Critical, High, Medium, Low), `category`, `title`, `evidence`, `affected_url` (`null` = site-wide), `recommended_fix`, `effort` (Low, Medium, High or `null`) |
| `action_plan[]` | `priority` (1 = first), `title`, `why`, `severity`, `effort`, `timeframe` |
| `limitations[]` | What could not be checked, and why |
| `details` | One block for the command type (below) |
| `run` | `started_at`, `duration_s`, `cost_usd`, `num_turns`, `model`, `cli_version`, `skill_version`, `providers`, `source` (`structured_output` or `audit-data.json`) |

Type-specific `details`:

| Type | `details` |
|---|---|
| audit | `business_type`, `pages_crawled`, `crawl_complete` |
| page | `title`, `meta_description`, `word_count`, `h1_count` |
| schema | `detected_types[]`, `generated_jsonld[]` (`schema_type`, `purpose`, `jsonld` as JSON text, `to_confirm[]`). Verified facts only; anything unverified goes in `to_confirm`. |
| geo | `ai_readiness_score`, `citability_score`, `llms_txt` (Present, Missing, Unknown), `crawlers[]` (`name`, `status` allowed, blocked or unknown, `note`), `platforms[]` (`platform`, `readiness`, `measured`) |
| local | `business_type`, `gbp` (`found`, `url`, `primary_category`, `notes`), `nap` (`name`, `address`, `phone`, `consistent`, `issues[]`), `reviews` (`count`, `rating`, `source`, `notes`) |

`python src/seo_audit.py --print-schema <kind>` prints the schema Claude answers in for one command. `--print-schema` alone prints the stored-report schema, which is the content of `docs/seo-audit/report.schema.json`; a test keeps the two equal.

### How each command's output maps in

| Command | The skill writes | Mapped to |
|---|---|---|
| `/seo audit` | `FULL-AUDIT-REPORT.md`, `ACTION-PLAN.md`, `audit-data.json`, `findings/*.json`, `fixes/` | `summary.health_score` → `overall_score`. `categories[]` → `category_scores` and `findings` (`description` → `evidence`, `recommendation` → `recommended_fix`). `action_plan.phases[].items` → `action_plan` with the phase timeframe. `meta.unavailable` and `limitations` → `limitations`. |
| `/seo page` | Page score card and `page_checks.py` JSON (`facts`, `findings` with `severity` and `evidence`) | Score card → `overall_score`, `category_scores`. Check findings → `findings`. `facts` → `details`. |
| `/seo geo` | `GEO-ANALYSIS.md` (GEO Readiness Score, weighted 25/20/15/20/20, crawler access, llms.txt, platform breakdown) | Readiness score → `overall_score` and `details.ai_readiness_score`. Weighted parts → `category_scores`. Crawlers, llms.txt and platforms → `details`. |
| `/seo schema` | `SCHEMA-REPORT.md`, `generated-schema.json` | Detected and invalid markup → `findings`. Generated JSON-LD → `details.generated_jsonld`. |
| `/seo local` | `LOCAL-SEO-ANALYSIS-<domain>.md` (Local SEO Score with dimensions, GBP, NAP, reviews, top 10 actions) | Score and dimensions → `overall_score`, `category_scores`. GBP, NAP and reviews → `details`. Top 10 actions → `action_plan`. |

All five are mapped by Claude through `--json-schema`. The full audit also has the code fallback from `audit-data.json`, `map_audit_data()`.

## Sample runs, time and cost

Six audits have completed, all on 18 December 2026, from the admin panel through OpenRouter with `anthropic/claude-haiku-5.5`. Every type has run at least once.

| Command | Runs | Avg time | Max time | Avg cost | Max cost |
|---|---|---|---|---|---|
| audit | 1 | 3.1 min | 3.1 min | $0.0182 | $0.0182 |
| page | 1 | 0.7 min | 0.7 min | $0.0119 | $0.0119 |
| geo | 1 | 1.5 min | 1.5 min | $0.0994 | $0.0994 |
| schema | 2 | 1.2 min | 1.6 min | $0.0196 | $0.0240 |
| local | 1 | 0.9 min | 0.9 min | $0.0135 | $0.0135 |

The costs are the CLI's own estimates; the relay that reads OpenRouter's real charge came a day later (GitHub #37). Nothing has run on the worker since that change, so the first audit after the next deploy is also its first live test.

Reports are saved in `docs/seo-audit/samples/<host>-<kind>.json`. The agreed sample is ten: each type on Synapse (WordPress, https://synapsetechsolution.com) and on POSH (other platform, https://poshworkplace.com).

| Command | Synapse | POSH |
|---|---|---|
| audit | not run | not run |
| page | not run | not run |
| geo | not run | not run |
| schema | saved | not run |
| local | saved | not run |

The page and full audits above were on a client's site and the geo audit on another client's, so those reports stay in the admin panel and are not copied here. The eight missing runs would cost about $0.29 at the average costs above. To run them: set `SEO_OPENROUTER_API_KEY`, start the worker, run each from the client's SEO Audits menu, then save the reports and update both tables.
