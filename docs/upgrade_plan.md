# SEO upgrade plan

Branch `seo-upgrade`. Order: Gap 3, 2, 1, 4, 5, then the auto-fix pass. One commit per gap.

## How the pipeline works today

| Stage | Where |
|---|---|
| Topics from Google Sheets | `sheets_client.py`, `runner.run_batch` |
| Topic planning | `topic_planner.py` (`_plan_topics`, `_idea_problem`, `TopicIndex`) |
| Research, writing, fact check | `research.py`, `content_generator.py`, `fact_check.py` |
| Humanizer, revisions, gate (75/100) | `humanizer.py`, `content_reviser.py`, `content_evaluator.py` |
| Images | `image_generator.py`, `image_style.py`, `branding.py`, `visuals.py` |
| WordPress draft and Rank Math fields | `wp_publisher.py`, `wp_blocks.py`, `client_wordpress.py`, `blog_actions.py` |
| Discord approval | `discord_approval_bot.py`, `notifier.py` |
| After publishing | `interlinker.py`, `recheck.py`, `client_wordpress.sync` |

There are two modes. Registry clients get drafts on their own site, and a person publishes them in
WordPress. The older single-site mode (`WP_SITE_URL`) publishes from the Discord button. New
"after publishing" work must run in both.

## What already exists and is kept

| Gap | Exists | Missing |
|---|---|---|
| 3 | Word-based repeat check in the planner; unique titles and keywords in the database | Index of human posts, embeddings, ALLOW / REVIEW / BLOCK |
| 2 | Nothing | Everything |
| 1 | Rank Math title, description and focus keyword; Rank Math itself outputs the schema | Validation before and after publishing; fixes for gaps |
| 4 | 90 s timeout, retries, decode check, WebP featured image, alt text | Size check, second model, offline template, 2x graphics, block width/height |
| 5 | Automatic links between the agent's own posts; page titles as "backlink suggestions" | Exact sentence, status, page strength, Discord and sheet log |

Posts were filtered by author when they were *read*, but the functions that *write* to WordPress did
not check the author. A guard before every update is part of Gap 3's commit.

## Live structured data (read only, 2026-12-22)

- bakshiandassociates.com (5 posts): Rank Math outputs one BlogPosting, one BreadcrumbList and the
  author as a Person with a URL. The theme adds nothing. No second Article is needed.
- synapsetechsolution.com (2 posts): one BlogPosting, **no BreadcrumbList**, and the author's `sameAs`
  is `http://localhost/synapse-tech`.
- Small faults on Bakshi: names contain doubly escaped entities (`&#038;`, `&amp;`).
- No saved post on Bakshi contains a Rank Math FAQ block, so there is no real sample to copy.

## Decisions

1. New state lives in one SQLite file (`logs/seo.sqlite`, `SEO_DB_PATH`). No Supabase migration.
2. Settings live in `config/seo.json`; `SEO_<SECTION>_ENABLED` in `.env` overrides each switch.
3. A REVIEW topic is held, not queued. A person presses "Queue it" or "Drop it" in Discord; an approved
   topic is used by the next planning run.
4. A topic a person typed into the sheet is not blocked. The overlap is shown on the approval card.
5. Focus keywords of human posts are read from the page's own Rank Math markup, because WordPress does
   not expose them over REST.
6. Search Console and rewrites are off until access is granted.

## Per gap

- **Gap 3**: `seo_store.py`, `seo_config.py`, `content_index.py`, `embeddings.py`, `cannibalization.py`.
- **Gap 2**: `search_console.py`, `search_signals.py`, `rewrites.py`.
- **Gap 1**: `structured_data.py`, `wordpress-plugin/`.
- **Gap 4**: `image_fallback.py`, `svg_graphics.py`, changes in `visuals.py` and `wp_blocks.py`.
- **Gap 5**: `link_suggestions.py`.
