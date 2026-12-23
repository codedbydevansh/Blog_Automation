# SEO features

Settings are in [`config/seo.json`](../config/seo.json). Every section has an `enabled` switch, and
`SEO_<SECTION>_ENABLED=true|false` in `.env` overrides it. State is kept in `logs/seo.sqlite`
(`SEO_DB_PATH`); deleting it costs a re-sync, plus the held topics, rewrite history and link decisions.

## Keyword cannibalization check

Before a topic is queued, the planner compares it with every published, draft and planned page on the
publishing site, posts written by people included (read only).

| Result | When | What happens |
|---|---|---|
| ALLOW | No keyword or meaning overlap, and both checks ran | Queued |
| REVIEW | Close topic, overlapping keyword, already shown in Google for the keyword, or a check could not run | Held; Discord shows the pages and scores with **Queue it** / **Drop it** |
| BLOCK | Same focus keyword, or nearly the same topic | Not queued; the decision log names the page to update instead |

A topic a person types into the sheet is never blocked: the approval card lists the similar pages.
A topic that is on hold stays on hold when the same keyword comes back in other words, whatever it scores, and new
ideas are compared with the topics on hold too. Planned topics are compared by title and keyword only.
When the embeddings service is down the keyword check still runs and the result is REVIEW, never ALLOW.

### How the thresholds were set

From 115 real posts and planned topics of bakshiandassociates.com (6,555 pairs), with
`openai/text-embedding-3-small`, on 2026-12-22. Median similarity of two pages is 0.34; the top 0.5% is
above 0.76.

| Score | Pair | Same topic? |
|---|---|---|
| 0.91 | Procedure for Applying Bail / Procedure For Applying Bail (two live posts) | Yes |
| 0.88 | Anticipatory Bail in Faridabad: 2026 Guide / Anticipatory Bail in Faridabad: Process | Yes |
| 0.87 | Contested Divorce in India: 2026 Grounds / Contested Divorce in India: Grounds & Procedure | Yes |
| 0.85 | Section 138 Notice: Reply Guide / Section 138 Cheque Bounce Defence | Close, not the same |
| 0.82 | Contract Review Checklist / Contract Drafting Checklist | Different |
| 0.78 | Rent Control Act for Landlords / Tenant Rights | Different |
| 0.75 | Divorce Filing in Faridabad / Mutual Consent Divorce in India | Close |
| 0.70 | Child Custody After Divorce in India / Child Custody in Faridabad | Close (caught by the keyword) |
| 0.63 | Legal Notice for Consumer Complaint / RERA Complaint Filing | Different |

So `similarity_block` is 0.86 (every pair above it is a real repeat) and `similarity_review` is 0.75. Run
against the live posts, the 46 planned topics give 31 ALLOW, 12 REVIEW and 3 BLOCK.

The thresholds belong to one model (`calibrated_for`). After changing the model, set them again;
until then nothing is allowed without review.

## Only the agent's own posts are changed

Every function that changes an existing WordPress post first reads its author
(`wp_publisher.require_own_post`) and refuses unless it is the agent's own user. If a person changes a
post's author in WordPress, the agent treats the post as theirs from then on.

## Search Console

Off until access is granted. To switch it on:

1. In the Google Cloud project of the service account, enable **Google Search Console API**.
2. In Search Console, open each property, **Settings > Users and permissions**, and add the service
   account's email (`client_email` in the file `GOOGLE_CREDS_FILE` points to) with **Restricted** access.
3. In `config/seo.json`, set `search_console.properties`, for example
   `{"bakshiandassociates.com": "sc-domain:bakshiandassociates.com"}`, and `search_console.enabled` to true.
4. Run `python src/runner.py --seo-jobs` once. The first run reads 60 days.

Only final data is stored, by day. The scheduler repeats the job every `SEO_JOBS_HOURS` (6). Google
reports the top rows only, so a query that is not listed is treated as unknown, never as zero demand.

| Signal | Default rule |
|---|---|
| Low-hanging query | Position 8-20 and 50+ impressions in 28 days |
| Low click rate | 200+ impressions, and under half the click rate of this site's other pages at that position |
| Decay | 200+ impressions in the 28 days before, and 30% fewer impressions or clicks since |
| Shared query | Two or more of our pages each hold 20%+ of a query's impressions |

These defaults are not calibrated: there was no access to real data. Check them after the first month.

The planner shows the signals to the model, puts the best-scoring ideas first, and saves
"Search priority 72/100: reason" in the topic's SEO notes.

## Rewrites of live posts

Off by default (`rewrites.enabled`). When on, each pass prepares at most one rewrite per site: the topic is
researched again, the page's low-hanging queries are offered to the writer, and the result goes through
the fact check and the 75/100 gate. A version that fails is never offered. One that passes is posted to
Discord with the queries used and left out, and both versions attached.

The live post changes only on **Approve**, and only when the agent's own user is still its author, it is
at least 28 days old, and nobody edited it in the meantime. Undo with
`python src/runner.py --rollback-rewrite ID`. The numbers for the 28 days before and after are kept.

## Structured data

Rank Math already prints everything needed, so the agent adds no schema. What the live pages had on
2026-12-22:

| Site | Printed by Rank Math | Missing or wrong |
|---|---|---|
| bakshiandassociates.com (5 posts) | One BlogPosting, BreadcrumbList, WebPage, WebSite, ImageObject, author with URL, publisher | Some names escaped twice (`&#038;`) |
| synapsetechsolution.com (2 posts) | One BlogPosting, WebPage, WebSite, ImageObject, author, publisher | No BreadcrumbList; publisher has no logo; author links to `http://localhost/synapse-tech` |

The themes add no schema on either site. To fix the gaps:

1. synapsetechsolution.com: **Rank Math > General Settings > Breadcrumbs**: switch on. Upload a logo under
   **Titles & Meta > Local SEO**. Correct **Website** in the author's WordPress profile.
2. Both sites: install `wordpress-plugin/content-agent-schema` (zip the folder, then **Plugins > Add New >
   Upload**). It uses Rank Math's `rank_math/json_ld` filter to undo the double escaping and drop
   localhost links. It adds no entities. Try it on a staging copy first: it has not been run in WordPress.

The checker (`src/structured_data.py`) runs twice. The approval card lists what is wrong before approval,
including faults on the site's newest live post. After publishing, the rendered page is checked within
about five minutes, and a fault is posted to Discord. It never changes or unpublishes a post.

**FAQ block: not built.** The Rank Math FAQ block's saved format must be copied from a real post, and none of
the 69 posts read has one. Google also stopped showing FAQ rich results in May 2026, so there is little to
gain. FAQs stay as visible headings and text. If a page does have FAQPage markup, the checker compares it
with the visible text.

## Images

**Featured image.** Sources are tried in order: `IMAGE_MODEL` (Seedream), then
`image_fallback.second_model` (or `IMAGE_FALLBACK_MODEL`; empty = none), then a picture drawn by our own code
with the client's colours, the headline and the logo. The last one needs no network. Timeouts, 429 and 5xx
are tried again with a growing wait. A picture must open, be at least 1000x500 and have the asked shape. The
approval card shows the source and why an earlier one failed. With `image_fallback.enabled` false, a failed
image stops the draft, as before.

**In-article graphics.** One drawing (`src/svg_graphics.py`) gives an SVG and a WebP at twice the display
size. No text is under 12 px on a 360 px phone. WebP is uploaded by default. `graphics.upload_svg` sends
SVG instead, only where the Safe SVG plugin is active; a refused SVG becomes a WebP. The SVG has a title,
description, `role="img"` and unique ids.

**Size, loading and alt text.** The article HTML has width and height. In WordPress blocks the image has its
media id (`wp-image-N`), from which WordPress adds width, height and srcset. The featured image is printed by
the theme and we never mark it lazy; both checked sites load it eagerly. Alt text goes on the media item and
in the post, and a chart's alt text states its largest value.

## Internal link suggestions

When a post of the agent goes live, up to three human-written posts that should link to it are suggested
in Discord and in the `Link_Suggestions` tab. The agent never edits them. (Automatic links between the
agent's own posts work as before.)

A post is suggested when it is at least 0.50 similar to the new post, does not link to it yet, and has a
sentence with words that fit as the link text. 0.50 comes from the calibration data: pairs above it were
clearly related. Order is 70% similarity and 30% **page strength** (clicks and impressions in Search
Console; 0 when there is no data). Fewer than three is normal.

The message has the edit link, the sentence, the words to link and the reason. **Link added** and
**Dismiss** set the status here and in the sheet: `pending`, `done` or `dismissed`. A pair of posts is
suggested once only. A client with Discord off gets the sheet rows only.

## Commands and environment variables

| | |
|---|---|
| `python src/runner.py --seo-jobs` | One pass now: checks after publishing, index, Search Console, rewrites |
| `python src/runner.py --rollback-rewrite ID` | Put back the version before a rewrite |
| `--dry-run-topic "..."` | Now also saves the graphics, a drawn featured image and `approval.json` |
| `SEO_JOBS_HOURS` | How often the scheduler runs the pass (6; 0 = off) |
| `SEO_DB_PATH` | Where the state is kept (`logs/seo.sqlite`) |
| `IMAGE_FALLBACK_MODEL` | Second OpenRouter image model (empty = none) |
| `GOOGLE_LINK_SUGGESTIONS_WORKSHEET_NAME` | Sheet tab for link suggestions (`Link_Suggestions`) |

## Known limits

- An approved rewrite changes the live post, not the copy in the admin panel's blog library.
- Changing a post's author in WordPress takes it out of the agent's hands: it is then never edited.
- Held topics and rewrites are decided in Discord only, also for clients with Discord notifications off.
- A different embedding model needs new thresholds; until `calibrated_for` is updated every topic is held.
