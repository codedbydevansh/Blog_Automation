# Blog Content Workflow: Design

This document describes how one row in the Google Sheet becomes a reviewed WordPress draft. It covers:

- the trigger and the order of the stages
- the data passed between stages
- the defaults the workflow applies when the brief is incomplete
- how duplicate runs are prevented
- what happens when a stage fails

The SEO rules applied at each stage are in [seo-standard.md](seo-standard.md). A real article produced by this workflow is in [samples/review-ai-generated-code-sample.md](samples/review-ai-generated-code-sample.md).

---

## 1. Trigger

| Trigger | How | Status the row needs |
|---|---|---|
| **Scheduled run** | `python src/runner.py --mode daily` or `--mode interval --interval-minutes 30` | Blank / `NEW` |
| **Automatic retry** | The next scheduled run picks up rows a transient error left in `RETRY_REQUIRED` | `RETRY_REQUIRED` |
| **Manual retry** | A person types `RETRY` in the Status cell, runs the retry CLI, or presses **Retry** on a Discord alert | `RETRY` |
| **Resume** | The next run finishes a row whose previous run was interrupted mid-stage | any in-progress status |

Only one run can work at a time. An OS file lock (`logs/agent.lock`) makes overlapping runs exit immediately, and the lock is released automatically if a run crashes. `MAX_REQUESTS_PER_RUN` caps how many rows one run processes. Rows past the cap wait for the next run.

---

## 2. Stages and the data passed between them

```mermaid
flowchart TD
    A[1 Intake & validation] --> B[2 Outline]
    B --> C[3 Draft]
    C --> D[4 SEO optimisation]
    D --> E[5 Quality gate & final checks]
    E -->|fails, max 2x| R[Targeted revision] --> E
    E --> F[6 Featured image]
    F --> G[7 Visual creation]
    G --> H[8 WordPress draft]
    H --> I[9 Audit log]
    I --> J[10 Discord approval card]
    J --> K[Human approves → publish]
    K --> L[11 Interlinking: related older posts link to it]
```

| # | Stage | Input | What it does | Output (passed on) | Checkpoint |
|---|---|---|---|---|---|
| 1 | **Intake & validation** | Sheet row: topic, audience, tone, keywords, website, source URL | Validates every cell and reports all problems at once. Assigns a permanent `request_id`, fingerprints the brief, and blocks duplicates (section 4). Loads related published posts from WordPress as internal-link candidates (a post counts only if its title shares a real topic word with the article). | `RequestInput`, internal-link candidates | Request store: status `READY` |
| 2 | **Outline** | Brief, possibly incomplete | One LLM call fixes **one search intent**, the focus and long-tail keywords, audience and tone defaults (section 3), the honest angle, 4–7 H2s with H3s, and 1–3 planned visuals with their purpose and section. | `ArticlePlan` | Stored with the content |
| 3 | **Draft** | Brief, outline, SEO rules, voice rules, visual rules, link candidates | Writes title, SEO title, meta description, article HTML with inline tables and `[[visual:id]]` placeholders, LSI keywords, featured image alt text and caption, and graphic specs. Then, only with `GENERATE_SOCIAL_POSTS=true`, writes the social posts from the finished article. | `BlogDraft`, `SocialPosts` | n/a |
| 4 | **SEO optimisation** | Draft | Builds the URL slug (lowercase, hyphens, no stop words or repeats, URL under 115 characters). Shortens title and meta description at a sentence or word boundary if they are too long. Removes invented internal links. Keeps only graphics that can be drawn honestly and have a placeholder. | `ContentPackage` | n/a |
| 5 | **Quality gate & final checks** | `ContentPackage` | Scores 13 blog criteria (automatic rules plus an AI judge), and the social posts when they are on. Builds the **SEO checklist** (PASS/FAIL per rule, plus MANUAL lines for Grammarly, WordCounter and SmallSEOTools). Any FAIL or low score triggers a targeted revision, at most 2. The best version is kept. | `ContentPackage` + `QualityReport` | Status `CONTENT_GENERATED` |
| 6 | **Featured image** | Title, alt-text scene, slug | Generates the image from the alt-text scene (so alt text matches the picture), resizes it for the web, and uploads it as `<keywords>-<request>-<hash>.jpg` with alt text, title and caption. | Media ID | Image file + media ID |
| 7 | **Visual creation** | Graphic specs | Draws each graphic with Pillow (flow, timeline, checklist, comparison, cards, rating, and bar/donut/stats charts whose numbers must be stated in the article; exact text, no invented data). Uploads it as `<focus-keyword>-<words>-diagram.png` with alt text, title and caption. Replaces each placeholder with a `<figure>`. Tables are already in the HTML. | Article HTML with figures | Media ID per graphic (keyed by its content) |
| 8 | **WordPress draft** | Final HTML, slug, meta description, featured media | Sanitises the HTML to an allow-list (tables, figures, own-site images only; external links get `nofollow`), converts it to WordPress blocks so the theme lays it out properly, and creates a **draft**, never a published post. The meta description becomes the excerpt. | Post ID, preview URL | Status `WP_DRAFT_CREATED` |
| 9 | **Audit log** | IDs, SEO fields, quality report | Appends one Audit_Log row, including the full quality report and the SEO checklist. | Approval ID | Audit record |
| 10 | **Discord approval card** | Preview, quality summary, linked domains, image | Posts the card with Approve and Reject buttons. The approver runs the MANUAL checks. | Approval status `PENDING_APPROVAL` or `NEEDS_REVIEW` | Status `COMPLETED` |
| 11 | **Interlinking** (after approval) | Published post, its keywords from the request checkpoint | Finds the agent's own related published posts and wraps a natural phrase in one of their body paragraphs (focus, long-tail or LSI keyword, or a title phrase) in a link to the new post, up to 3 sources. Rules: [seo-standard.md](seo-standard.md) 6.2.4–6.2.6. | Links added, listed in Discord | `logs/interlinks.jsonl` |

---

## 3. Defaults for an incomplete brief

| Missing | Default | Where |
|---|---|---|
| **Topic** | Built from the keywords. A row needs a topic **or** keywords. | Validation, runner |
| **Focus keyword** | The 2–4 word phrase a reader would type into Google for this topic, chosen by the outline stage. A keyword in the sheet always wins. | Outline |
| **Long-tail keyword** | A longer phrase with the same intent, chosen by the outline stage. It goes into the meta description. | Outline |
| **Audience** | The most likely reader, inferred from the topic. | Outline |
| **Tone** | A tone that fits the topic and audience. | Outline |
| **Website** | The configured `WP_SITE_URL`. | Validation |

The outline stage also fixes **one search intent** (how-to, comparison, informational, commercial or opinion). The draft and every revision are held to it, and revisions keep the same focus keyword so they never drift to a new one.

Set `REQUIRE_FULL_BRIEF=true`, `REQUIRE_KEYWORDS=true` or `REQUIRE_WEBSITE=true` to make those cells mandatory instead.

If the outline call itself fails, drafting continues from the brief alone, with the same rules and defaults. A failed outline never fails the article.

---

## 4. Duplicate protection: the same article is never generated twice

| Layer | Protects against |
|---|---|
| **Run lock** | Two runs processing the sheet at the same time. |
| **Fingerprint** (topic + audience + tone + keywords + site) | The same brief typed on two rows. The second row is marked as a duplicate of the first and is not generated. |
| **Permanent `request_id`** | The ID is written to the row on first sight, and every later run of that row reuses it. A `COMPLETED` row is never regenerated. |
| **Stage checkpoints** | A retry repeating finished work. Content, image, graphics, draft, audit row and card are each produced once; a retry resumes after the last finished stage. |
| **WordPress markers** | A lost response causing a second post or upload. The draft carries an invisible request marker, and uploads carry the request ID and image hash; both are searched before creating again. |
| **Discord dedupe** | Posting the same approval card twice. The channel is checked for the card's approval ID first. |

---

## 5. When a stage fails

Errors are classified as **transient**, meaning retrying can help (network, timeout, 429, 5xx, provider outage), or **permanent** (bad config, auth, invalid row, content refused).

| Stage | Retry in the same run | If it still fails |
|---|---|---|
| Intake & validation | none | **Alert:** row marked `FAILED`, with every problem listed in the Error column. Fix the cells and type `RETRY`. |
| Outline | provider retries (3 per call) | **Skip:** draft from the brief alone. |
| Draft / social / quality gate | provider retries, plus 2 tries of the whole generation stage. Bad social JSON is repaired or re-asked on its own. | Transient: `RETRY_REQUIRED`, picked up by the next run. After `MAX_EXECUTION_ATTEMPTS` (3): `FAILED` + **alert**. |
| Revision | n/a | **Skip:** keep the best version so far. If it still fails a rule: `NEEDS_REVIEW` on the card. |
| Featured image | 2 tries | Same as draft: retry later, then `FAILED` + alert. |
| Visual creation (per graphic) | 3 upload tries | **Skip that graphic:** its placeholder is removed, the article ships, and the stage is logged as `skipped`. |
| WordPress draft / audit / Discord | 3 tries with backoff. Lost responses are recovered by marker. | Transient: `RETRY_REQUIRED`; otherwise `FAILED` + **alert** with a Retry button. |
| Sheets update | 3 tries (an idle-connection reset is reconnected quietly) | Run continues; the next run rewrites the cells. |
| Interlinking | 3 tries per WordPress update | **Skip:** the post stays published; that source gets no link and nothing is logged for it. `--interlink` can add it later. |
| Configuration (missing keys, bad URL) | none | **Alert:** the whole batch is skipped before any row is touched. |

Alerts go to the Discord alert channel, capped per run so an outage can't flood it, plus one summary. Every execution writes a record (stages, timings, models, tokens, cost, outcome) to `logs/executions.jsonl` and the Execution_Log sheet.

---

## 6. Rules applied at each stage

| Rule set | Source | Applied at |
|---|---|---|
| SEO standard | [`src/seo.py`](../src/seo.py), [seo-standard.md](seo-standard.md) | Outline, draft, SEO optimisation, quality gate (as hard requirements) |
| Human voice | [`src/style.py`](../src/style.py), [`src/humanizer.py`](../src/humanizer.py) | Draft and revision prompts; the humanizer rewrites machine-cadence sentences before every quality check; *Human voice* criterion and *AI patterns* checklist line |
| Blog structure | [`src/style.py`](../src/style.py) | Draft and revision prompts (intro, Key takeaways, answer-first sections, lists, next steps); checklist line *Blog structure* (takeaways near the top, at least 3 lists) |
| Visuals | [`src/visuals.py`](../src/visuals.py) | Outline (plan), draft (tables and specs), visual creation (render and upload), checklist (at least one visual; tables have header rows; alt text under 125 characters) |
| Honesty | prompts + *Factual accuracy* criterion | Draft and revision: no invented studies, statistics or quotes; rating charts are labelled as editorial judgement |

Configuration switches: `FEATURED_IMAGE_ENABLED`, `VISUALS_ENABLED`, `WP_BLOCK_MARKUP`, `HUMANIZER_ENABLED`, `HUMANIZER_MODELS` (default: the drafting model `OPENROUTER_MODEL`; set a comma-separated list to rewrite with other OpenRouter models), `HUMANIZER_VOICE_BATCH` (default 30 paragraphs per rewrite call, so a normal article is one request), `HUMANIZER_REASONING` (default off), `HUMANIZER_FALLBACK` (default none: if the humanize model is down the text stays as drafted and the model is skipped for 15 minutes; `draft` rewrites with the main model instead), `HUMANIZER_TEMPERATURE` (default 0.9, top_p 0.95, used by both rewrite passes), `HUMANIZER_VOICE` (default true: runs the practitioner rewrite prompt; before the sentence fixes, every body paragraph of 18+ words is rewritten once for uneven, human sentence rhythm; a rewrite is kept only if it keeps every number, link and keyword use), `BLOG_TEMPERATURE` (default 0.85), `BLOG_TARGET_WORDS` (default 1500: article length target; the writer aims for 87-127% of it and the depth check scores against it), `WP_TOC` (default true: an "In this article" jump-link list before the first section of posts with 4+ H2s), `DESIGN_HISTORY_PATH` (default `logs/design_history.json`, where recent posts' designs are remembered), `INTERLINK_ENABLED` (default true), `INTERLINK_MAX_SOURCES` (default 3), `INTERLINK_MAX_INTERNAL_LINKS` (default 10), `INTERLINK_MAX_NEW_PER_POST` (default 2, backfill only), `INTERLINK_LOG_PATH` (default `logs/interlinks.jsonl`), `QUALITY_THRESHOLD`, `QUALITY_MAX_REVISIONS`, `QUALITY_TARGETED_REVISIONS` (default true: fix only the flagged blocks when the article itself scores well), `MAX_EXECUTION_ATTEMPTS`, `REQUIRE_FULL_BRIEF`, `REQUIRE_KEYWORDS`, `REQUIRE_WEBSITE`.
