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
