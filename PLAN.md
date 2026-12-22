# PLAN: legal posts must rest on the controlling authorities

## Context

A "mutual consent divorce India" post passed research, fact check and the gate with eight failures (missed SC
authorities, procedure contrary to the SC, a case rule credited to the statute, a tag page cited, unverified
URLs, repeated sentences, first-person advice and a lowercase keyword, wrong scope). Reading the code, each has
a cause in the pipeline:

| Failure | Cause in the code |
|---|---|
| Sureshta Devi / Amardeep Singh / Shilpa Sailesh missing | `research.build_queries` only builds "<topic> <year> latest / amendment" queries; `research_topic` drops any non-official source older than `max_age_months_by_category.legal` = 6 (indiankanoon.org is "trusted", so a 1991 judgment there is dropped; only sci.gov.in is exempt). |
| Waiver "with first motion" | `fact_check.SYSTEM` says "Skip advice", so procedural instructions are never checked; no notion of court hierarchy. |
| "Section 13B gives an unqualified right" | No verdict for a statute/case mix-up; the checker can only say supported / unsupported / contradicted / outdated. |
| LiveLaw `/tags/` page as authority; label ≠ page | No URL-type filter in `research_topic`; titles kept raw (`<u>…</u>`, a URL as title); no anchor/title check. |
| indiacode.gov.in URLs not in the pack | `grounding.allowed_external` also allows `legal_checks.OFFICIAL_SOURCES` (hand-verified Act pages), and `content_reviser.revise_blog_targeted` tells the model to add "an official page you are certain exists". |
| Sentence 3× / linked copy appended | The targeted reviser may `insert_after` a new block; for "too few internal links" it restates a paragraph with a link. Duplicates only cost originality points (`check_originality`), never fail. |
| "I'd file…" | `style.py:19` invites first-person opinions ("I'd start with…") on every topic, legal included. |
| Lowercase "india" | `seo_autofix.keyword_prominence` asks for the sheet keyword "word for word" and checks it lower-cased. |
| "In India" but only HMA | The outline (`content_generator.ArticlePlan`) has no scope or authorities field; nothing checks coverage. |

Decisions taken: every new check is a **gate failure** (the pipeline revises; if still failing the post reaches
Discord marked needs review with the reasons; nothing is ever published without a person). Requirements 6-8
below are added for the three failures the request did not number.

## Changes, in reviewable commits

### 1. Source quality (req. 4a) — `src/research.py`, `config/grounding.json`
- New `listing_page(url, title)` rejects tag / category / search / archive / listing pages: path segments
  `tag(s)`, `topic(s)`, `category`, `categories`, `search`, `archive(s)`, `page/<n>`, query `s=`/`q=`/`search=`,
  and titles like "Read all Latest Updates on and about …". Dropped with reason "listing page, not a source".
- `clean_title()`: strip HTML tags and entities from search titles; when the title is a URL or empty, use the
  page `<title>`/first `<h1>` from the fetched HTML, else the domain. (Fixes `<u>TRANSFER PETITION…</u>` and URL titles.)
- Each `Source` gains `issuer` (e.g. "Supreme Court of India", "Delhi High Court", "India Code", "LiveLaw")
  and `authority` rank: `supreme_court` > `high_court` > `statute` > `government` > `commentary/news`.
  Rank from domain (sci.gov.in, digiscr.sci.gov.in, indiacode.*, *highcourt*/HC domains) or, for
  indiankanoon.org, the court line in the judgment text.

### 2. Legal research: two query sets + overruling checks (req. 1) — `src/research.py`, config
- For a `legal` topic, `research_topic` runs two sets instead of `build_queries`:
  - **(a) leading authorities, no date filter**: "<topic> Supreme Court landmark judgment",
    "<section> leading case", "<topic> Constitution Bench"; `include_domains` = sci.gov.in,
    digiscr.sci.gov.in, indiankanoon.org, indiacode.gov.in, indiacode.nic.in and High Court domains (new
    config list `court_domains`). `<section>` comes from a small, cheap planning call (the research step's
    own model chain, the one fact extraction uses, so tests use the same fake) that returns the statute(s) and section(s) the topic turns on (e.g. HMA s.13B,
    SMA s.28) and candidate leading cases; falls back to the topic text.
  - **(b) current status, last 12 months**: "<topic> amendment <year>", "<topic> Supreme Court <year>
    overruled OR modified" over official + trusted domains, filtered to 12 months (Tavily date filter if the
    docs confirm one — read docs.tavily.com first per CLAUDE.md — otherwise the existing date filter).
  - **Overruling checks**: after (a) is fetched, the planning call names the leading authorities found
    (case name, year, court); for each (cap: 5) one query "<case name> overruled OR modified OR referred to
    larger bench" on court domains + LiveLaw/SC Observer.
- Sources carry `query_set` = `authority` | `current` | `overruling`. The age limit never applies to `authority`
  sources (they are the law until overruled); `current` sources keep the 12-month rule. Slots are reserved so
  authorities cannot be crowded out (legal topics: `max_sources` 12, at least 4 authority sources).
- Fact extraction (`FACT_SYSTEM`) also extracts holdings and procedure: each fact gets `kind`
  (statute / holding / procedure / other), and for holdings the case name, year and court. Judgments get a
  larger text budget (`max_source_chars_judgment`, ~40k) so holdings past the first pages are seen.
- `indiacode.nic.in` results are dropped, not rewritten: India Code moved and its old deep links open the home
  page (`legal_checks.MOVED_HOSTS`), so a rewritten URL would be unverified. Authorities search `indiacode.gov.in`.
- Cost: about 9–12 Tavily credits per legal post (was 4) plus one Haiku planning call (~$0.002).

### 3. Brief: authorities checklist + scope, and a coverage gate (req. 2) — `src/content_generator.py`, `src/content_evaluator.py`
- `ArticlePlan` gains `authorities: list[{kind: statute|case, name, cite, point, source_id}]` and
  `scope: {personal_laws, religions, states, not_covered}`. For a legal pack both are required: the outline
  prompt builds the checklist only from pack sources (every leading case and every statute section found),
  and scope names which laws the article covers and which it leaves out (e.g. "Hindu Marriage Act s.13B,
  Special Marriage Act s.28; Muslim, Christian and Parsi law not covered; Uttarakhand UCC not covered").
  A plan that comes back without them is retried once, then the row fails "needs research".
- `outline_block` passes both to the draft and revisions ("mention each, attributed correctly").
- New gate rule **"Authorities covered"** (`check_authorities`): every checklist item must appear in the
  draft (case: a party name + year; statute: Act + section). Missing → failure naming the items.
- New gate rule **"Scope stated"**: when the title says "in India" (or a country/state) the article must either
  cover each personal law in scope or state plainly what it covers ("This guide covers divorce under the Hindu
  Marriage Act and the Special Marriage Act…"). The plan and checklist are stored in the report for the card.

### 4. Fact check: misattributed, superseded, procedure, hierarchy (req. 3) — `src/fact_check.py`, `src/content_evaluator.py`
- `Verdict` adds `misattributed` (a rule credited to the wrong authority: statute vs case, wrong court or
  case) and `superseded` (contradicted by a higher court, or a later ruling changed it). `WRONG_VERDICTS`
  = contradicted, outdated, misattributed, superseded: each fails the article.
- `ClaimKind` adds `procedure` (timing, forum, filing order, waiting periods, who may apply), counted as legal.
  The prompt no longer skips advice: every procedural instruction is a claim, checked against the leading
  authority; on a sensitive topic an unsupported procedure fails like an unsupported legal claim.
- Sources go to the checker with `issuer` and `authority`; rule: on conflict the higher authority wins
  (SC > HC > statute text read alone > government > news/commentary), and a claim supported only by a lower
  source but contradicted by a higher one is `superseded`. After `verify()`, a deterministic pass enforces it:
  a `supported` claim whose source is news/commentary is downgraded to `unsupported` when an
  authority-ranked source on the same point exists but was not cited.
- `fact_problems` gives the fix per verdict ("credit this to <case>, not Section 13B"; "follow <SC case>:
  <what it says>").
- Display: Discord `_VERDICT_MARK`, the report markdown, `dry_run`, `recheck`, and the panel
  (`admin_panel/blogs.js` `VERDICT_LABEL`, counts, headline; bump `?v=`).

### 5. Link allowlist + anchor check (req. 4b, 5) — `src/grounding.py`, `src/content_generator.py`, `src/content_evaluator.py`, `src/legal_checks.py`
- External links: only pack URLs. `allowed_external` no longer adds `OFFICIAL_SOURCES`; instead, for a legal
  topic research fetches the matching `OFFICIAL_SOURCES` Act pages into the pack as `statute` sources (so the
  links stay, now with text the checker can read). `legal_checks.writing_rules` lists only pack URLs.
- Internal links: only URLs in the site's real post list (`link_pool.known_urls()` for clients,
  `related_posts` / the WordPress post list otherwise), for every article, not just when the host matches.
- New gate rule **"Links verified"** runs on every attempt, before any unwrapping: any external URL not in the
  pack or internal URL not on the site → failure listing them. As built: writing and revisions no longer
  unwrap invented links, so the gate sees each one and the reviser gets the URL to fix; `finalize_links` /
  `keep_pack_links` run once after the gate (runner) as the last safety net.
- New gate rule **"Link labels"**: each external anchor must share meaningful words with the source's cleaned
  title or name its issuer ("Supreme Court", "India Code", "Hindu Marriage Act"); otherwise failure with the
  anchor, URL and page title.
- The targeted reviser's "add an official page you are certain exists" line becomes "link a research-pack
  source on existing anchor words".

### 6. Duplicates and append-instead-of-replace (req. 6, added) — `src/content_reviser.py`, `src/content_evaluator.py`
- `apply_block_edits` drops an `insert_after` block whose text (links removed) repeats ≥ 80% of any existing
  block, and the prompt says link fixes use `replace` on the block that holds the words.
- New gate rule **"No repeated sentences"**: any sentence (≥ 6 words, links ignored) that appears twice fails,
  quoting it (today it only costs originality points).

### 7. No first-person advice on sensitive topics (req. 7, added) — `src/style.py`, humanizer/reviser prompts, gate
- `style.voice_rules(sensitive=True)` drops the "I'd start with…" line and adds "no first-person advice or
  opinions; state what the law or court says". Used by draft, revision and humanizer when the pack is sensitive.
- Gate rule **"No first-person advice"** (sensitive topics): `I'd`, `I would`, `I recommend`, `if I were you`,
  `my advice` in body text fails, quoting the sentence. (OUR EXPERIENCE material keeps "we/our".)

### 8. Keyword case (req. 8, added) — `src/seo_autofix.py`, `src/content_evaluator.py`
- `display_keyword(keyword, html)`: proper nouns take the case they have elsewhere in the article or a small
  list (India, Hindu, Muslim, Supreme Court, state names…): "mutual consent divorce in India".
  `keyword_prominence` and `keyword_heading` use it; the keyword match stays case-insensitive.
- Gate check: a known proper noun written lower-case in body text ("india") fails "Keyword case".

### 9. Regression tests from this post
`tests/test_legal_authorities.py` with fakes only: the divorce topic builds both query sets and overruling
queries; an old indiankanoon SC judgment is kept as an authority; a `/tags/` page is dropped; the checklist
and scope are required; a draft missing Amardeep Singh fails "Authorities covered"; "waiver with the first
motion" vs an SC source → `superseded`; "Section 13B gives an unqualified right" with the rule in a judgment →
`misattributed`; an indiacode URL not in the pack fails "Links verified"; a mismatched anchor fails "Link
labels"; an appended linked copy is dropped; "I'd file" fails; "india" is recased. Existing tests updated where
labels, verdict sets or the query builder change.

## Files touched
`src/research.py`, `config/grounding.json`, `src/grounding.py`, `src/legal_checks.py`, `src/fact_check.py`,
`src/content_generator.py`, `src/content_evaluator.py`, `src/content_reviser.py`, `src/seo_autofix.py`,
`src/style.py`, `src/humanizer.py`, `src/discord_approval_bot.py`, `src/dry_run.py`, `src/recheck.py`,
`admin_panel/blogs.js` (+ `app.js`/`index.html` `?v=`), tests. No Supabase migration (fact_check is jsonb).

## Verification
1. `.venv/Scripts/python -m pytest -q` (the new tests plus the full suite) and `ruff check` on changed files:
   no new findings; `npm test` in `admin_panel/`.
2. Dry run on the failing topic (writes only to `logs/dry_runs/`; ~12 Tavily credits, ~$0.05):
   `python src/runner.py --dry-run-topic "Mutual consent divorce in India" --keywords "mutual consent divorce india, section 13b"`.
   Check `research.json` has Sureshta Devi, Amardeep Singh and Shilpa Sailesh as `authority` sources plus
   their overruling checks; no listing pages; `report.md` shows the checklist and scope, 0 links outside the
   pack, and any waiver/timing or 13B claim labelled correctly.
3. One non-legal dry run to confirm ordinary topics are unchanged (same 4 searches, no new rules firing).
4. `python src/runner.py --recheck-published` to see which published legal posts now fail.
Each commit is shown to you before committing; nothing is pushed without asking.
