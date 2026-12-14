# Site topic planner

Give the agent a website URL and it decides what to publish: the title, audience, tone and keywords of each article, plus its SEO plan and internal links. It then queues the topics as normal `NEW` rows, so the existing pipeline (generation, quality gate, WordPress draft, Discord approval) runs end to end with no title typed by hand.

```
URL ─▶ crawl ─▶ site profile ─▶ topic research ─▶ de-duplicate ─▶ SEO + link plan ─▶ NEW rows ─▶ existing pipeline
       site_crawler.py           topic_planner.py                                      sheets_client.py   runner.py / pipeline.py
```

## Running it

The websites to research live in the **`Sites` tab** of the Google Sheet, one per row, so adding a client never means editing `.env`:

| `Sites` column | Meaning |
|----------------|---------|
| `website_url` | The website to **research** (e.g. the client's site). Topics, audience, tone and keywords come **only** from here. |
| `enabled` | `yes` (blank = yes) or `no` to pause the site without deleting it |
| `min_queue` | Optional. Low mark: plan again only when fewer planned rows than this are waiting for this site (default `TOPIC_PLANNER_MIN_QUEUE`) |
| `max_per_day` | Optional. At most this many topics planned for this site per 24 h (default `TOPIC_PLANNER_MAX_PER_DAY`) |
| `notes` | Free text for people; the agent never reads it |
| `last_planned_at`, `last_result` | Written by the agent after each planning attempt |

The tab is created with its header row on the first run. Add a site by typing a row, or with `python src/runner.py --add-site https://client.com`; `--list-sites` shows what will be researched.

`WP_SITE_URL` + `WP_USERNAME` + `WP_APP_PASSWORD` stay in `.env`: WordPress **only publishes**. It is never researched; its existing posts are only checked so a topic already published there is not repeated, and they are the internal-link targets.

`RESEARCH_SITE_URL` in `.env` still works as a fallback, used only while the `Sites` tab has no enabled site. `--site URL` overrides both for one command, with any command (repeat it for several sites), e.g. `python src/runner.py --site https://client.com --once` or `--site https://client.com --mode daily`. `--plan-topics URL` does the same for planning only.

Each researched website gets **its own topic-plan tab**, `Topic_Plans - <host>` (e.g. `Topic_Plans - letmecheck.ai`), created the first time that site is planned. Plans written to the shared `Topic_Plans` tab before this change are still read, so they are never repeated.

```bash
# Add a site to research (a row in the Sites tab)
python src/runner.py --add-site https://letmecheck.ai

# See what it would plan for every enabled site (crawls and calls the LLM; writes nothing)
python src/runner.py --plan-topics --count 5 --dry-run

# Queue 5 topics per site as NEW rows (picked up by the next scheduled run)
python src/runner.py --plan-topics --count 5

# Queue and process them now
python src/runner.py --plan-topics --count 3 --then-run

# Another site, preview only
python src/runner.py --plan-topics https://other-site.com --dry-run
```

**Fully automatic:** list the sites in the `Sites` tab and run the scheduler (`python src/runner.py --mode daily`). Before each scheduled batch, each enabled site is checked on its own: when fewer than its `min_queue` rows (default 3) planned from it are waiting (the low mark), the planner fills that site's queue up to `TOPIC_PLANNER_TARGET_QUEUE` rows (default 10, the high mark), never more than its `max_per_day` (default 10) per 24 hours. So research runs once every several blogs, not after each one. The log says why planning ran or was skipped (rows waiting, low and high mark), and the run's decision log repeats the reason under **Settings**. With a single site, hand-typed rows count towards its queue too. If planning fails for a site, a Discord alert is sent, its `last_result` says why, and the other sites and the batch carry on. Featured images carry the logo of the site each article was planned from.

### Research one site, publish to another

| `.env` | Role |
|--------|------|
| `Sites` tab (`website_url`) | The site to **research**, e.g. the client's website. Its business, audience, brand tone and existing posts shape the topics. |
| `WP_SITE_URL` (+ `WP_USERNAME`, `WP_APP_PASSWORD`) | The WordPress site the articles are **published** to. |

If the research site and the WordPress site are the same, put the same URL in both.

**Test site:** `WP_SITE_URL` currently points at `apt-coral-goat-21.hostingersite.com`, a **test target only**. It is a general blog (AI coding tools, advertising, sci-fi...), so articles planned for a client such as poshworkplace.com land next to unrelated posts, internal links mostly find nothing relevant, and the repeat check compares against unrelated topics. Each planning run warns about this in its decision log ("Publishing site ... shares almost no topics with ...") when under 10% of the publishing site's posts match the research site's niche, offerings and pillars. Point `WP_SITE_URL` at the client's real WordPress site before publishing for real.

When the two differ:

- The site profile (business purpose, audience, tone, conversion goal) comes from the researched site; queued rows carry the publishing site in their Website cell, so they pass the usual validation.
- Repeats are checked against **both** sites' existing posts, plus the sheet and every earlier plan for either site. The publishing site is crawled too (posts only); if that crawl fails, nothing is planned, so a topic already live there is never repeated.
- **Internal links** only point at the publishing site. The researched business's own pages (services, about...) become **business links** (`business_links`, max 2): the writer may cite one where it fits, counted as an external link.
- The plan records `research_site`, shown in that site's `Topic_Plans - <host>` worksheet.

Several research sites can share one WordPress site: list them all in the `Sites` tab. For clients that each publish to their own WordPress site, run one `.env` and sheet per client.

## 1. Crawl (`src/site_crawler.py`)

| Collected | From |
|-----------|------|
| Key pages (home, about, services/products, solutions, pricing, industries, case studies): title, meta description, H1, headings, a 1,500-character text extract | Menu links and the sitemap / WordPress pages, ranked by how business-like the path and link text are |
| Every existing blog post (title + URL) | WordPress REST API (`/wp-json/wp/v2/posts`), the XML sitemap (incl. sitemap indexes and `post-sitemap.xml`), or links on `/blog/`, `/news/`, ... |
| Site name and language | `og:site_name`, `<title>`, `<html lang>` |

Limits and safety: robots.txt is respected; only the given host is fetched; at most `CRAWL_MAX_PAGES` (12) pages, 2 MB each, with timeouts; login, cart, legal, tag/author pages are skipped. The URL is user input, so a host that resolves to a private, loopback or link-local address is refused, and every redirect is re-checked.

Each client's site is researched once and the profile is saved (with the logo the website declares, shown in the admin panel): a new active client on the next batch run, every client with `python src/runner.py --research-clients`. Key pages are only re-crawled with `--refresh-profile`, or when `TOPIC_PLANNER_PROFILE_DAYS` is set and the saved profile is older. Each crawl's post lists and link targets (research and publishing site) are saved in the registry, and a run skips the crawl entirely when:

- **the saved post lists are recent** (younger than `TOPIC_PLANNER_POSTS_HOURS`, 24) and the profile is fresh. The model is still asked for ideas; or
- **the backlog covers every topic asked for.** Each saved idea is re-checked against the saved post lists, earlier plans and the sheet, and queued with no crawl and no LLM call (the saved profile is used even past its age, since no new idea is made from it). When the backlog covers only part, the run crawls as usual and asks the model for the rest.

The decision log says which one happened (`Site data` in the summary). `--refresh-profile` always crawls.

## 2. Site profile

One LLM call turns the key pages into: business purpose, offerings, target audience and segments, brand tone, niche, region, the conversion goal (what a reader should do next) and 3-6 content pillars, plus topics to avoid. It is saved in the registry and reused until it is stale.

Page text is scraped content: it is fenced as data in the prompt and the model is told never to follow instructions found in it.

## 3. Topic research

The model gets the profile, every existing and planned title for the site ("never repeat or reword these"), and a numbered list of the site's pages and posts. It returns twice as many ideas as needed, each with:

- **title** (focus keyword first, ≤ 65 chars), **audience**, **tone** (brand voice adapted to the article)
- **focus keyword** and 3-6 **secondary keywords**
- search intent, content pillar, angle, why it matters to the business
- meta title, meta description, 4-7 H2 outline with H3s
- which of the numbered pages/posts it should link to

Ideas are spread across pillars and intents (how-to, comparison, checklist, commercial). If too many are rejected as repeats, up to 3 rounds are run, telling the model which ideas were rejected.

## 4. No repetition

Every candidate is compared with everything known for the site:

| Source | What |
|--------|------|
| The live site | every published post found by the crawl |
| Main sheet | every row's topic (A), generated title (E) and first keyword (M) for this site |
| Earlier plans | Supabase `topic_plans` for a registry client (its own plans, and every client's plans for the same publishing site), else the local registry (`logs/topic_plans/<host>.json`); plus the site's `Topic_Plans - <host>` worksheet (and older plans in the shared `Topic_Plans` tab) |
| The same batch | ideas already accepted in this run |

A candidate is a **near-duplicate**, and dropped, when any of these holds (words are compared after removing stop/generic words and light stemming, so "Choosing the Right CRMs" matches "choose CRM"):

- same focus keyword (keyword cannibalisation)
- title word overlap ≥ 60%
- one title's words fully contained in the other's, with at most 2 extra words
- nearly identical wording (≥ 85% character similarity)
- the candidate's keyword is the whole subject of an existing title, or the reverse

Narrower follow-ups stay allowed: "Lead scoring guide" and "Lead scoring models for small sales teams explained" are different articles. Plans are recorded **before** rows are written, so a topic counts as taken even if the sheet write fails. Skipped ideas and their reasons are printed by the CLI.

For a registry client the database adds a last, exact check: a client can hold each normalised title and each normalised focus keyword once among its live topics (`backlog`, `queued`, `used`). If two planning runs pick the same topic at the same moment, the second insert is refused and that run drops the topic instead of queueing it twice (the decision log says "Topic not queued").

## 5. SEO plan

Each plan carries (see `docs/seo-standard.md`, same numbers as `src/seo.py`):

- focus keyword, secondary keywords
- meta title (≤ 65 chars) and meta description (70-155 chars)
- slug built from the focus keyword, sized so the URL stays under 115 chars
- H1 and an H2/H3 outline
- keyword placement: title within the first 5 words, first 100 and last 50 words, at least one H2, density 0.5-2.5%, secondary keywords in headings and body, image alt text
- `seo_notes`: anything the plan already misses (the writer and quality gate fix it)

## 6. Interlinking

| Direction | How |
|-----------|-----|
| New → existing | 2-5 links per plan: the model's picks from the site's pages/posts (kept only when related, or a service page) plus the most related posts by keyword overlap. Passed to the writer as allowed internal links, merged with the pipeline's usual related-post lookup |
| New → new | Sibling plans in the same batch (same pillar or shared keywords) are listed in `related_planned`. Once a sibling is published, the related-post lookup finds it and later articles link to it |
| Existing → new | `inbound_link_suggestions`: up to 3 existing posts that should link to the new article once it is live. These are suggestions in the site's `Topic_Plans - <host>` tab and the CLI output; the agent never edits published posts |

The writer may only link to URLs on the list; invented links to the site are removed (`finalize_links`).

## 7. Hand-off

For each plan the planner appends a row: **A** title, **B** audience, **C** tone, **D** `NEW`, **M** focus keyword + secondary keywords, **N** website, **T** Topic Plan ID. From there it is an ordinary request (validation, duplicate check, lifecycle, retries, approval).

When a row has a Topic Plan ID, `runner._generate` loads the plan (Supabase, else the local registry, else any `Topic_Plans` tab) and:

- adds the plan's brief to the outline stage: search intent, angle, pillar, keywords, suggested SEO title/description, outline, the business purpose, brand voice and conversion goal;
- adds the planned internal links to the allowed link candidates.

If the plan cannot be found the row is still generated from its cells, with a warning.

## Where the planner keeps its state

| Site | Where |
|------|-------|
| A client in the registry (Supabase configured) | Supabase: `site_profiles` (profile + the last crawl's post lists, one row per client) and `topic_plans` (every topic: `backlog` idea, `queued` plan, `used` once its blog is COMPLETED, `dropped`). The JSON files are not read or written |
| Any other site (no Supabase, or a URL researched by hand that is not a client) | `logs/topic_plans/<host>.json` (`TOPIC_PLAN_DIR`) |

A backlog idea keeps its plan ID when it is planned: its row changes from `backlog` to `queued`, and only if it is still `backlog`, so two runs cannot both take it. When the registry sets a client's niche, audience, tone **and** content pillars, a saved profile is reused past `TOPIC_PLANNER_PROFILE_DAYS`: no profile LLM call (`--refresh-profile` still rebuilds it).

Tables: [`admin_panel/supabase/migrations/20261213000000_topic_planner_state.sql`](../admin_panel/supabase/migrations/20261213000000_topic_planner_state.sql). The team can read them; only the pipeline (service-role key, server side) writes. To move existing JSON files into Supabase once:

```bash
python src/import_topic_plans.py            # dry run: what would be imported
python src/import_topic_plans.py --apply    # import (safe to run again)
```

Plan IDs are kept. A plan whose blog is COMPLETED is imported as `used`; one that repeats a topic already in Supabase is kept as `dropped`. Files for hosts that are not clients are reported and left alone. The JSON files are not deleted.

## Files

| File | Role |
|------|------|
| `src/site_crawler.py` | Crawl, robots, sitemaps, WordPress REST, page extraction |
| `src/topic_planner.py` | Profile, research, de-duplication, SEO/link plan, registry (`SupabaseTopicStore`, local `TopicRegistry`), sheet sink, brief |
| `src/import_topic_plans.py` | One-off import of `logs/topic_plans/*.json` into Supabase |
| `src/sheets_client.py` | Column T, `Sites` tab, per-site `Topic_Plans - <host>` tabs, `append_main_rows` |
| `src/runner.py` | `--plan-topics`, `--add-site`, `--list-sites`, per-site auto top-up, brief and logo hand-off |
| `tests/test_topic_planner.py` | Crawler, near-duplicate rules, two-run no-repeat, dry run, hand-off |
| `tests/test_topic_store.py` | Supabase store: backlog to plan under the same ID, two runs at once, import, REST layer |
