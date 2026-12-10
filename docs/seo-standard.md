# On-Page SEO Standard for Blog Posts

Every blog post must meet this standard before it is published. It applies to posts written by hand and to posts produced by the blog automation pipeline.

**How to read this document**

- **Rule** = must be met.
- **Guideline** = strongly recommended.
- **Auto** = the pipeline already does or checks this (see the last section).

Search results show three things for every page: the **title**, the **URL** and the **description**. Optimise those three first.

---

## 1. URL (slug)

| # | Rule | Auto |
|---|------|------|
| 1.1 | Full URL is **under 115 characters**. | ✅ |
| 1.2 | **Lowercase** letters only. | ✅ |
| 1.3 | Words separated by **hyphens** (`-`), never underscores or spaces. | ✅ |
| 1.4 | **No stop words** (a, an, and, the, of, or, to, for, in, ...). | ✅ |
| 1.5 | **No repeated words** in the slug. | ✅ |
| 1.6 | Starts with the focus keyword, and every post follows the same structure (`site.com/slug/`). | ✅ |

Example: *"Why You Should Not Use AI in 2027: The AI Reality Check"* → `/not-use-ai-2027-reality-check/`

## 2. Page title

| # | Rule | Auto |
|---|------|------|
| 2.1 | **Max 65 characters and 10 words**, so it is not cut off in search results. | ✅ |
| 2.2 | **Focus keyword within the first 5 words.** | ✅ |
| 2.3 | **Unique** across the site. | Partial (duplicate rows in the sheet are blocked; titles of existing posts are not compared) |
| 2.4 | No keyword stuffing or repetition. | ✅ |
| 2.5 | *Guideline:* add one modifier that fits naturally: the current year, *guide*, *checklist*, *best*, *tips*, *review*, *step-by-step*. | ✅ (suggested) |
| 2.6 | *Guideline:* write for the click. The title must make the searcher want to open the page. | AI judge |

## 3. Meta description

| # | Rule | Auto |
|---|------|------|
| 3.1 | **70–155 characters.** | ✅ |
| 3.2 | Contains the **focus keyword** and, where natural, a long-tail variation. | ✅ |
| 3.3 | **Active voice**, actionable ("Learn how to…", "Use this checklist to…"). | prompt |
| 3.4 | **Accurately summarises** the article, with no bait. | prompt |

## 4. Headings

| # | Rule | Auto |
|---|------|------|
| 4.1 | **Exactly one H1**: the post title. The body contains no H1 (WordPress renders the title as H1). | ✅ |
| 4.2 | **At least 2 H2 sections**. The pipeline aims for 5–8, in an article of about 1,500 words (1,300–1,900; `BLOG_TARGET_WORDS`), long enough to answer the searcher's follow-up questions. | ✅ |
| 4.3 | **Focus keyword in at least one H2**, with related terms and long-tail keywords in the others. | ✅ |
| 4.4 | **H3 only under an H2**, for sub-points that make the section easy to scan. | ✅ |
| 4.5 | Headings answer the reader's **search intent** and cover the sub-topics the query needs. **At least half the H2s are phrased as the searcher's questions** (*What is X?*, *How does X work?*, *How do I…?*). A section about steps, methods or options gives each one a **numbered H3** (*1. Turn on RLS*). | AI judge + prompt |
| 4.6 | No empty, duplicate or overly long (over 12 words) headings. | ✅ |
| 4.7 | **Blog layout, not a story:** a short intro (under 90 words) that names the problem and what the post covers, then a **Key takeaways** list of 3–5 points before the first main section. | ✅ |
| 4.8 | Each H2 starts with a 1–2 sentence direct answer. Steps, options, tips and requirements are written as lists: **at least 3 lists** per post. | ✅ (lists counted) |
| 4.9 | **Short paragraphs: 1–2 sentences, under 45 words** (most 15–30), one idea each. Before the final section, an **FAQs** H2 with 3–4 questions people also ask, each answered in its first words (*No. …*, *Yes, if …*). The post ends with a *Next steps* section (a short numbered list). | prompt |
| 4.10 | Posts with 4+ H2s get an **"In this article" contents list** of jump links before the first section, added when the post is converted to WordPress blocks (each H2 gets an anchor). | ✅ (`WP_TOC`) |
| 4.11 | **No paragraph says the same words twice** (a repeated 6+ word stretch). The humanizer rejects such rewrites and the checklist fails the draft. | ✅ |

What each level is for:
- **H1**: the main subject.
- **H2**: the main sections, using terms close to the H1.
- **H3**: sub-points inside a section.

## 5. Keywords

**Choosing keywords:**
1. Pick the focus keyword: a single word or short phrase.
2. Try synonyms.
3. List related terms (LSI keywords) that describe the topic.

| # | Rule | Auto |
|---|------|------|
| 5.1 | **Prominence:** focus keyword in the **first 100 words** and in the **last 50 words**. | ✅ |
| 5.2 | **Variations:** at least **5 synonyms / related phrases** (LSI keywords) used in the text. | ✅ |
| 5.3 | **Density:** about **0.5–2.5 %**. Above that is stuffing. | ✅ |
| 5.4 | **Proximity:** keep the words of a multi-word keyword together where natural ("AI code review", not "review … AI … code"). | prompt |
| 5.5 | Keyword in the title, the meta description and an H2 (see 2.2, 3.2, 4.3). | ✅ |

Density = keyword occurrences ÷ total words. For example, 3 uses in 100 words = 3 %.

Google treats over-optimised text (high density, forced placement) as a negative signal. Write for the reader first.

## 6. Links

### 6.1 Contextual links (all links)

| # | Rule | Auto |
|---|------|------|
| 6.1.1 | **At least 3 contextual links** per post. If the site has fewer than 2 related posts, the posts it has plus at least 1 trusted source. Unrelated links are never added just to reach the number. | ✅ |
| 6.1.2 | Links sit **inside sentences** on **descriptive anchor text** (2–6 words) that says what the reader will find. | ✅ |
| 6.1.3 | **Never** use generic anchors: *click here*, *read more*, *here*, *this link*. | ✅ |
| 6.1.4 | **Spread links evenly**: max 2 per paragraph, no clusters. | ✅ |
| 6.1.5 | **Never reuse the same anchor text for two different pages.** It tells Google both pages cover the same topic. | ✅ |
| 6.1.6 | Links sit where the topic comes up. Never add a "further reading" or "for more on" paragraph of links. | prompt |
| 6.1.7 | Every link must work. Invented internal URLs are removed automatically. The approver checks external links (every linked domain is listed on the Discord card). | Partial |

### 6.2 Internal links

| # | Rule | Auto |
|---|------|------|
| 6.2.1 | **2–5 internal links** per post, to related published posts. For example, about 5 for a 1,500-word article. A post counts as related only if its title shares a meaningful topic word with the article. | ✅ |
| 6.2.2 | Use anchors people actually search for, written as natural sentence fragments, not exact-match spam. | prompt |
| 6.2.3 | Internal links are **followed** (no `nofollow`). | ✅ |
| 6.2.4 | **No orphan posts:** when a post is published, up to 3 related older posts link to it (`INTERLINK_MAX_SOURCES`). Related means the same rule as 6.2.1: 2+ shared topic words, or a word of the focus keyword. | ✅ |
| 6.2.5 | The link wraps words **already in a body paragraph or list item**: the target's focus keyword, long-tail keyword, an LSI keyword, or a 2–6 word title phrase. Never generic text, never a heading, table, caption, code or existing link. No natural phrase means no link; no sentence is written just to hold one. | ✅ |
| 6.2.6 | **Vary anchors:** an anchor already used for the same target is avoided while another phrase fits. One link per source → target pair, at most 2 links per paragraph, no self-links, and a post already holding 10 internal links gets no more (`INTERLINK_MAX_INTERNAL_LINKS`). | ✅ |

### 6.3 External links

| # | Rule | Auto |
|---|------|------|
| 6.3.1 | **1–2 links to trusted sources**: official documentation, standards bodies, government or research sites, major publications. | ✅ |
| 6.3.2 | Link to a source that adds value (reference, data, deeper detail). Do not link just to have a link. | AI judge |
| 6.3.3 | External links carry `rel="noopener noreferrer nofollow"`. | ✅ |

Why external links matter:
- They build **credibility**.
- They give readers **more value**.
- They help search engines judge the page's quality, because good pages link to good pages.

## 7. Images

| # | Rule | Auto |
|---|------|------|
| 7.1 | **File name**: descriptive keywords first, lowercase, hyphen-separated, no underscores (`ai-code-review-guide-….jpg`). | ✅ |
| 7.2 | **Alt text** on every image. It describes the image in more detail than the file name, includes the keyword once, and never stuffs keywords. For the featured image, the writer describes a scene, the image model draws exactly that scene, and the same text is the alt text, so alt text and picture match. | ✅ |
| 7.3 | **Image title**: short and descriptive (the post title or the file name). | ✅ |
| 7.4 | *Guideline:* a **caption** where it adds to the reading experience. | ✅ (set in Media Library) |
| 7.5 | Images are compressed for the web. **Featured image: WebP, 16:9, 2K: 2048×1152, never larger (never under 1200 px, Google Discover's minimum), at most 200 KB, with the site logo in a corner the image keeps clear, inside the area that survives a 4:3 or 2:1 crop. The picture shows the focus keyword's meaning without any words on it.** If WordPress refuses WebP, a JPEG copy is uploaded. | ✅ (`IMAGE_FORMAT`, `IMAGE_MAX_WIDTH`, `IMAGE_MAX_KB`, `LOGO_*`, `IMAGE_SAFE_RATIOS`) |
| 7.6 | Every `<img>` has `width` and `height` (no layout shift). In-article graphics load lazily; the featured image is not lazy-loaded by the pipeline. | ✅ |

Why alt text matters: search engines read it instead of the image, screen readers read it to visually impaired users, and it shows when an image fails to load.

### 7.1 In-article visuals

Use visuals only where they make information easier to grasp. Never add one for decoration.

| # | Rule | Auto |
|---|------|------|
| 7.1.1 | **At least two visuals per article**, about one for every second section: tables or graphics. At most 5 graphics. | ✅ |
| 7.1.2 | **Tables** for comparisons, specifications and summaries. Written as real HTML tables (indexable text) with a header row, and introduced in the sentence before. | ✅ (header row checked) |
| 7.1.3 | **Flow diagrams** for ordered processes (3–7 steps). | ✅ |
| 7.1.4 | **Rating charts** to compare 2–8 items on a 1–5 scale. Always labelled as an editorial rating, never presented as measured data. | ✅ |
| 7.1.4a | Other graphics, chosen to fit the content: **timeline** (phases or time slots), **checklist** (things to do or check), **comparison** (two sides such as myth/fact or before/after), **cards** (2–6 key points). | ✅ |
| 7.1.4c | **Data graphics** where the topic has real figures: **bar** chart (2–8 amounts such as fees, limits or durations), **donut** chart (2–6 shares of one whole) and **stats** (2–4 key figures shown big). Every number in one must also be stated in the article text, or the graphic is dropped; its origin is printed as a source line. | ✅ (numbers checked) |
| 7.1.4d | **Readable at column width:** graphics are drawn 900 px wide for a 650–760 px content column, so their smallest text shows at about 18 px. Side-by-side steps only for up to 3 steps; key-point cards use at most 2 columns. | ✅ |
| 7.1.4b | **Every post looks different:** each article gets its own colour theme, graphic layouts (e.g. horizontal or vertical flow, bars or dots), table style (plain or striped) and suggested table format, avoiding what the last posts used. Graphic kinds used recently are avoided where the content allows. | ✅ |
| 7.1.5 | Every graphic follows rule 7: keyword-first hyphenated file name (`review-ai-generated-code-…-diagram.png`), alt text under 125 characters describing what it shows, a title and a caption. | ✅ |
| 7.1.6 | The text refers to each visual, so it adds to the argument. | prompt |

Graphics are drawn by the pipeline from the writer's spec (exact text, sharp at any size, no invented numbers), not by an image model.

## 8. Human voice

SEO must be invisible. The reader should feel a knowledgeable person wrote this for them, and should never notice the keyword placement.

| # | Rule | Auto |
|---|------|------|
| 8.1 | **No stock AI phrasing**: *in today's fast-paced world*, *delve into*, *it's important to note*, *unlock the power*, *game-changer*, *in conclusion*… (full list in [`src/style.py`](../src/style.py)). | ✅ |
| 8.2 | **Varied rhythm**: mix short and long sentences, and let paragraphs differ in length. Evenly paced text reads as machine-written. | ✅ |
| 8.3 | **Talk to the reader** ("you") and use natural contractions (it's, don't). | ✅ |
| 8.4 | **An honest point of view**: say what you recommend, including trade-offs and when *not* to do something. | AI judge |
| 8.5 | **Concrete over abstract**: name tools, commands, settings. Examples are short and illustrative, never stories with characters or scenes. | AI judge |
| 8.6 | **No invented studies, statistics or quotes.** Cite a source by linking it, or make the point without it. | AI judge |
| 8.7 | Few stiff transitions (*furthermore*, *moreover*, *additionally*). | ✅ |
| 8.9 | **No AI cadence** (max 3 per post): no *"X, not Y"* contrasts or *"It's not X. It's Y."* pairs, no label-colon reveals (*"The lesson:"*, *"Here's the thing"*, *"That's backwards."*), no runs of fragments, no one-line slogans. Also caught: one-line slogans (*"Specificity is what makes a promise believable."*), rhythmic triplets (*"on phones, in feeds, in inboxes"*), *"That gap…"* back-reference openers, *", which means…"* chains and repeated sentence templates. Also: signposting (*"The table below compares…"*), *"Picture / Imagine…"* openers, *"the most common mistake"* verdicts, *"Its job is to…"* framing and model-favourite words (*quietly*, *seamlessly*, *ultimately*). Formal *does not / you are* is contracted automatically in running text. A **humanizer** rewrites just those sentences after every draft and revision (no new numbers, keyword kept), and the checklist lists any that remain. | ✅ |
| 8.8 | Professional blog register: direct and informative, no anecdotes or dramatic build-up. End with a clear next step, not a recap. First-hand results from rule 8.10 are not anecdotes: they're stated plainly as facts. | prompt |
| 8.10 | **First-hand material ("non-commodity" content).** When the row's *Our Experience / Data* column (U) is filled, the article is built around it: its results and opinions appear in at least two sections, written in the first person, with every figure exactly as given and nothing added. Those figures count as sourced. The checklist fails the draft unless at least two of the notes' figures appear in it (or the only one, or a third of their key terms when they have no figures), and the AI judge scores originality and depth low if the material is ignored. Without notes the pipeline can only rework what's already public, so fill this column whenever you have something of your own to say. | ✅ (+ AI judge) |

## 9. Final checks before publishing

| # | Check | Target | Auto | Manual tool |
|---|-------|--------|------|-------------|
| 8.1 | **Grammar & spelling** | No errors | AI judge | [Grammarly](https://www.grammarly.com/) |
| 8.2 | **Readability** | Flesch reading ease 60+ (50+ for technical audiences); sentences under 30 words; paragraphs under 120 words | ✅ | [WordCounter](https://wordcounter.net/) |
| 8.3 | **Keyword density** | 0.5–2.5 % | ✅ | [WordCounter](https://wordcounter.net/) |
| 8.4 | **Uniqueness / plagiarism** | **Under 10 %** matching text. 25 % or more is a hard fail. | Partial (repetition check only) | [SmallSEOTools](https://smallseotools.com/plagiarism-checker/) |
| 8.5 | **Facts** | No invented statistics, studies or quotes | AI judge | Manual review |

Plagiarism against the wider web is **not** checked automatically. The approver should run the uniqueness check above before clicking Publish.

---

## How the pipeline enforces this

- **Rules in one place:** all the numbers above are defined in [`src/seo.py`](../src/seo.py). The generator prompts and the quality gate both read them, so they cannot drift apart.
- **Writing:** the blog prompt and the revision prompt include the rules from sections 2–6, plus the site's related published posts as internal-link candidates.
- **No keyword in the sheet:** the writer picks the 2–4 word phrase a reader would search for (one search intent), and the rest of the checks use it. A keyword in the sheet always wins.
- **Before saving:** invented internal URLs are turned back into plain text. The post's slug is built from the title (section 1). Titles and meta descriptions over the limit are shortened at a sentence or word boundary, never mid-phrase.
- **Quality gate scoring:** these criteria cover this standard:
  - *Title, URL & meta* (sections 1–3).
  - *Keyword placement* (section 5).
  - *Heading structure* (section 4).
  - *Contextual links* (section 6).
  - *Human voice* (section 8).
- **Hard requirements:** every automatic rule produces a PASS/FAIL line in the **SEO checklist**, which is saved with the quality report in the Audit_Log sheet. Any FAIL means the post is revised automatically, with the unmet rules listed first. Placement rules the writer sometimes misses (focus keyword in one H2, keyword at the front of the title) are also fixed mechanically before every check, with a minimal edit to one heading or the title. If a FAIL remains after the revisions, the post is flagged **NEEDS REVIEW**.
- **WordPress:** the article is saved as block-editor content (paragraph, heading, list, table and image blocks), so the theme styles it like a hand-built post: images stay inside the text column and tables get the theme's table style. The draft gets the slug, and the meta description is saved as the post excerpt. Yoast and Rank Math use the excerpt when no custom description is set. The featured image gets a keyword file name, alt text, title and caption.
- **After publishing:** [`src/interlinker.py`](../src/interlinker.py) adds links to the new post from related older posts (rules 6.2.4–6.2.6). It only edits posts written by the agent's own WordPress user, WordPress keeps the previous version as a revision, and every link is logged in `logs/interlinks.jsonl`. `python src/runner.py --interlink` links existing posts to each other (add `--dry-run` to preview).
- **Human approval:** Discord shows every linked domain. Grammar, plagiarism and a second readability check stay manual (section 9).
- **Workflow:** stages, defaults, duplicate protection and failure handling are described in [content-workflow.md](content-workflow.md).
- **Example:** [`docs/samples/review-ai-generated-code-sample.md`](samples/review-ai-generated-code-sample.md) is a real article produced by the pipeline under this standard, with its visuals and checklist.
