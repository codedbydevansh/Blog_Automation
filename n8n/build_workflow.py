"""Builds the n8n workflow JSON files for the blog automation pipeline."""
import json
import sys
import uuid
from pathlib import Path

OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
CRED_OR = {"httpHeaderAuth": {"id": "REPLACE_OPENROUTER_CRED", "name": "OpenRouter API"}}
CRED_WP = {"httpBasicAuth": {"id": "REPLACE_WORDPRESS_CRED", "name": "WordPress App Password"}}
CRED_GS = {"googleApi": {"id": "REPLACE_GOOGLE_CRED", "name": "Google Service Account"}}

# --------------------------------------------------------------------------- shared JS
H = r"""
const parseJson = (text) => {
  const t = String(text ?? '').replace(/<think>[\s\S]*?<\/think>/g, '');
  const a = t.indexOf('{'), b = t.lastIndexOf('}');
  if (a === -1 || b <= a) throw new Error('Model reply has no JSON object');
  return JSON.parse(t.slice(a, b + 1));
};
const reply = (j) => j?.choices?.[0]?.message?.content ?? '';
const clone = (o) => JSON.parse(JSON.stringify(o));
const cfg = $('Config').first().json;
const wordsOf = (s) => String(s ?? '').replace(/<[^>]+>/g, ' ').split(/\s+/).filter(Boolean);
"""

SEO = r"""
const STOP = new Set('a an and are as at be but by can do does for from how i in into is it its of on or our should so than that the their them then there these this those to too vs was we what when where which who why will with you your'.split(' '));
const slugify = (text) => {
  const words = String(text).normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase().match(/[a-z0-9]+/g) || [];
  const out = [];
  for (const w of words) { if (!STOP.has(w) && !out.includes(w)) out.push(w); if (out.length >= 8) break; }
  const base = cfg.wpSiteUrl.replace(/\/$/, '') + '/';
  while (out.length > 1 && (base + out.join('-') + '/').length > 115) out.pop();
  return out.join('-') || 'post';
};
const trimTo = (text, max) => {
  text = String(text ?? '').replace(/\s+/g, ' ').trim();
  if (text.length <= max) return text;
  const cut = text.slice(0, max);
  const end = cut.lastIndexOf('. ');
  if (end > max * 0.6) return cut.slice(0, end + 1);
  return cut.slice(0, cut.lastIndexOf(' ')).replace(/[,;:\-]+$/, '');
};
const CONTRACTIONS = [['do not', "don't"], ['does not', "doesn't"], ['did not', "didn't"], ['is not', "isn't"],
  ['are not', "aren't"], ['was not', "wasn't"], ['cannot', "can't"], ['will not', "won't"], ['would not', "wouldn't"],
  ['should not', "shouldn't"], ['could not', "couldn't"], ['have not', "haven't"], ['you are', "you're"],
  ['you will', "you'll"], ['it is', "it's"], ['that is', "that's"], ['there is', "there's"], ['they are', "they're"]];
const contract = (text) => {
  for (const [l, s] of CONTRACTIONS) {
    text = text.replace(new RegExp('\\b' + l + '\\b(?=\\s+[A-Za-z0-9(])', 'gi'),
      (m) => (m[0] === m[0].toUpperCase() ? s[0].toUpperCase() + s.slice(1) : s));
  }
  return text;
};
const contractHtml = (html) => html.replace(/(<(p|li)\b[^>]*>)([\s\S]*?)(<\/\2>)/gi, (f, open, tag, inner, close) => {
  let inCode = false;
  const pieces = inner.split(/(<[^>]+>)/).map((p) => {
    if (p.startsWith('<')) { const low = p.toLowerCase(); if (low.startsWith('<code')) inCode = true; if (low.startsWith('</code')) inCode = false; return p; }
    return inCode ? p : contract(p);
  });
  return open + pieces.join('') + close;
});
const optimise = (draft, state) => {
  const host = new URL(cfg.wpSiteUrl).host.replace(/^www\./, '');
  const related = new Set(state.related.map((r) => r.url.replace(/\/$/, '')));
  let html = String(draft.blog_html || '').replace(/\s*[—–]\s*/g, ', ');
  html = html.replace(/<a\b[^>]*href="([^"]*)"[^>]*>([\s\S]*?)<\/a>/gi, (full, href, text) => {
    let u; try { u = new URL(href, cfg.wpSiteUrl); } catch (e) { return text; }
    if (!/^https?:$/.test(u.protocol)) return text;
    const own = u.host.replace(/^www\./, '') === host;
    return own && !related.has(u.href.replace(/\/$/, '')) ? text : full;   // never keep invented internal links
  });
  html = contractHtml(html);
  const noDash = (s) => String(s ?? '').replace(/\s*[—–]\s*/g, ', ');
  return {
    blog_title: noDash(draft.blog_title || state.topic).trim(),
    seo_title: trimTo(noDash(draft.seo_title || draft.blog_title || state.topic), 65),
    meta_description: trimTo(noDash(draft.meta_description), 155),
    slug: slugify(draft.slug || state.focus_keyword || draft.blog_title || state.topic),
    blog_html: html,
    lsi_keywords: Array.isArray(draft.lsi_keywords) ? draft.lsi_keywords.slice(0, 10) : [],
    image_alt: trimTo(noDash(draft.image_alt || draft.blog_title), 125),
    image_caption: trimTo(noDash(draft.image_caption), 200),
  };
};
"""

VOICE_RULES = r"""VOICE (the reader must never feel this was written by a machine):
- Write like a knowledgeable person explaining the topic to a reader they respect. Take an honest point of view, including trade-offs and when NOT to do something.
- Talk to the reader directly ("you", "your team"). Use contractions (it's, don't, you'll).
- Vary rhythm hard: in most paragraphs mix one short plain sentence (5-9 words) with a longer one (22-35 words) joined by because, so, although or unless. Never three sentences of similar length in a row.
- Pick the less obvious plain word: concrete verbs and everyday phrases ("eats into", "on paper", "a rough rule") over textbook wording ("X is the Y that Z", "It is important to", "This means that").
- An occasional first-person opinion is welcome ("I'd start with..."), at most once per section; never invent something you did, saw or measured.
- Prefer concrete over abstract: name tools, settings and numbers you can stand behind. Never invent studies, statistics, quotes or case-study results.
- No anecdotes, no "imagine/picture this" scenes, no dramatic build-up. Plain words over impressive ones.
- SEO must be invisible: the keyword appears where a person would naturally say it.
- Never use: in today's world, delve into, it's worth noting, it's important to note, game-changer, unlock the power, tapestry, a testament to, navigate the complexities, plays a crucial role, in conclusion, cutting-edge, elevate your, crucial, leverage, robust, comprehensive, seamlessly, ultimately, furthermore, moreover, additionally.
AVOID AI CADENCE:
- No "X, not Y" or "It's not X. It's Y." contrasts. No label-colon reveals ("The catch:"), no "Here's the thing".
- No runs of fragments, no one-line slogans closing a paragraph, no groups of three by habit.
- Don't open sentences with "That gap", "This shift" and similar back-references. No ", which means ..." tails.
- No signposting ("The table below compares...", "In this article..."), no "First, ... Second, ... Third, ..." in prose.
- Never use an em dash or en dash. Vary how sentences start (time, condition and reason openers)."""

STRUCTURE_RULES = r"""BLOG STRUCTURE:
- Intro: 2-3 short paragraphs (under 90 words total) that name the reader's problem and give the most useful answer straight away. Never write a sentence about the post itself.
- Right after the intro: <p><strong>Key takeaways</strong></p> then a <ul> of 3-5 takeaways, each with a concrete number, threshold or action.
- Each <h2> section starts with a 1-2 sentence direct answer, then detail. Use <h3> for sub-points.
- At least 3 lists in total (<ol> for steps, <ul> otherwise). At most two "Label: explanation" items in the whole article.
- Paragraphs: 1-3 sentences, under 70 words. Bold a key phrase at most once per paragraph.
- Use a <table> with a header row where a comparison helps.
- Finish with an <h2> "Next steps" holding a short <ol>. Never a summary paragraph, never "In conclusion".
- Optional: <h2>Frequently asked questions</h2> with 2-4 <h3> questions before the final section."""

SEO_RULES = r"""SEO RULES (hard requirements, checked automatically):
- seo_title: at most 65 characters and 10 words, focus keyword within its first 5 words.
- meta_description: 70-155 characters, contains the long-tail keyword, reads as a plain sentence.
- Focus keyword in the first 100 words and in the last 50 words; density 0.5%-2.5%; at least 5 natural variations.
- At least 2 <h2> headings; keyword in at least one heading.
- Links: 2-5 internal links ONLY to the related posts listed (exact URLs), 1-2 external links to trustworthy sources (official docs, standards bodies). At least 3 contextual links in total when possible. Descriptive anchors, never "click here". At most 2 links per paragraph.
- HTML only: <h2>, <h3>, <p>, <ul>, <ol>, <li>, <strong>, <em>, <a>, <table>, <thead>, <tbody>, <tr>, <th>, <td>, <code>, <blockquote>. No <h1>, no inline styles, no scripts."""

# --------------------------------------------------------------------------- node code
SELECT_ROWS = r"""
const cfg = $('Config').first().json;
const rows = $input.all().map((i) => i.json);
// Rows this run may pick up: new, retries, and runs that were interrupted before the WordPress draft existed.
const OPEN = new Set(['', 'NEW', 'RETRY', 'RETRY_REQUIRED', 'READY', 'PROCESSING', 'CONTENT_GENERATED']);
const fnv = (s) => { let h = 0x811c9dc5; for (const ch of s) { h ^= ch.codePointAt(0); h = Math.imul(h, 0x01000193) >>> 0; } return h.toString(16).padStart(8, '0'); };
const norm = (s) => String(s ?? '').toLowerCase().replace(/\s+/g, ' ').trim();
const newId = () => 'req_' + Array.from({ length: 12 }, () => Math.floor(Math.random() * 16).toString(16)).join('');
const firstSeen = new Map();
const out = [];
let picked = 0;
for (const r of rows) {
  const topic = String(r['Blog Title / Topic'] ?? '').trim();
  const keywords = String(r['Keywords'] ?? '').split(',').map((k) => k.trim()).filter(Boolean);
  if (!topic && !keywords.length) continue;                      // empty row
  const audience = String(r['Audience'] ?? '').trim();
  const tone = String(r['Tone'] ?? '').trim();
  const website = String(r['Website'] ?? '').trim() || cfg.wpSiteUrl;
  const fp = fnv([topic, audience, tone, keywords.join(','), website].map(norm).join('|'));
  const dupOf = firstSeen.get(fp);
  if (dupOf === undefined) firstSeen.set(fp, r.row_number);
  const status = String(r['Status'] ?? '').trim().toUpperCase();
  if (!OPEN.has(status)) continue;
  const errors = [];
  if (!/^https?:\/\/[^\s/$.?#][^\s]*$/i.test(website)) errors.push('Website must be a full http(s) URL.');
  if (topic.length > 200) errors.push('Topic is longer than 200 characters.');
  if (cfg.requireKeywords && !keywords.length) errors.push('Keywords are required.');
  if (cfg.requireFullBrief && (!audience || !tone)) errors.push('Audience and Tone are required.');
  if (dupOf !== undefined) errors.push(`Same brief as row ${dupOf}; the same article is never generated twice.`);
  const attempts = status === 'RETRY' ? 1 : (parseInt(r['Attempts'], 10) || 0) + 1;
  if (attempts > cfg.maxAttempts) errors.push(`Gave up after ${cfg.maxAttempts} attempts. Type RETRY in Status to try again.`);
  if (!errors.length) { if (picked >= cfg.maxRequestsPerRun) continue; picked++; }
  out.push({ json: {
    row: r.row_number, valid: !errors.length, error: errors.join(' '),
    request_id: String(r['Request ID'] ?? '').trim() || newId(), attempts,
    topic: topic || keywords.join(', '), audience, tone, keywords, website,
    source_url: String(r['Source Social Post URL'] ?? '').trim(),
  } });
}
return out;
"""

INVALID_FIELDS = r"""
return $input.all().map((i) => ({ json: {
  row_number: i.json.row, 'Status': 'FAILED', 'Error / Note': i.json.error,
  'Request ID': i.json.request_id, 'Last Updated (UTC)': new Date().toISOString(),
} }));
"""

PROCESSING_FIELDS = r"""
const r = $input.first().json;
return [{ json: {
  row_number: r.row, 'Status': 'PROCESSING', 'Request ID': r.request_id, 'Attempts': String(r.attempts),
  'Last Execution ID': $execution.id, 'Error / Note': '', 'Last Updated (UTC)': new Date().toISOString(),
} }];
"""

BUILD_OUTLINE = H + r"""
const row = $('Loop Over Rows').first().json;
const topicWords = new Set((row.topic + ' ' + row.keywords.join(' ')).toLowerCase().match(/[a-z0-9]{4,}/g) || []);
const related = $input.all().map((i) => i.json).filter((p) => p && p.link && p.title)
  .map((p) => ({ title: String(p.title.rendered ?? p.title).replace(/<[^>]+>/g, '').trim(), url: p.link }))
  .filter((p) => (p.title.toLowerCase().match(/[a-z0-9]{4,}/g) || []).some((w) => topicWords.has(w)))
  .slice(0, 8);
const state = { ...row, related, revisions: 0, history: [] };
const system = `You plan SEO blog posts. Fix ONE search intent (how-to, comparison, informational, commercial or opinion), the focus keyword (the 2-4 word phrase a reader would type into Google), a longer long-tail keyword with the same intent, the most likely audience and a fitting tone when they are missing, an honest angle, 4-7 H2 sections with H3s, and whether an FAQ helps.
Return ONLY a JSON object: {"search_intent": "", "focus_keyword": "", "long_tail_keyword": "", "audience": "", "tone": "", "angle": "", "sections": [{"h2": "", "h3": [""]}], "faq": true}`;
const user = `Topic: ${row.topic}
Audience: ${row.audience || '(choose)'}
Tone: ${row.tone || '(choose)'}
Keywords: ${row.keywords.join(', ') || '(choose)'}
Website: ${row.website}
${row.source_url ? 'Source social post: ' + row.source_url : ''}`;
return [{ json: { state, body: {
  model: cfg.model, temperature: 0.45, max_tokens: 2000, response_format: { type: 'json_object' },
  reasoning: { enabled: false },
  messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
} } }];
"""

BUILD_DRAFT = H + r"""
const state = clone($('Build Outline Request').first().json.state);
let plan = null;
try { plan = parseJson(reply($json)); } catch (e) { plan = null; }   // a failed outline never fails the article
state.plan = plan;
state.focus_keyword = state.keywords[0] || plan?.focus_keyword || state.topic;
state.long_tail_keyword = plan?.long_tail_keyword || state.keywords[1] || state.focus_keyword;
state.audience = state.audience || plan?.audience || 'readers new to the topic';
state.tone = state.tone || plan?.tone || 'friendly and practical';
state.search_intent = plan?.search_intent || 'informational';
const outline = (plan?.sections || []).map((s) => `- ${s.h2}` + (s.h3?.length ? `\n  - ${s.h3.join('\n  - ')}` : '')).join('\n');
const links = state.related.map((r) => `- ${r.title}: ${r.url}`).join('\n') || '(no related posts: use 1-2 trustworthy external sources)';
const system = `You are an experienced practitioner writing a blog post for a professional blog.

VOICE_RULES

STRUCTURE_RULES

SEO_RULES

Return ONLY a JSON object with these keys: "blog_title", "seo_title", "meta_description", "slug", "blog_html", "lsi_keywords" (array of 5-8 related phrases), "image_alt" (a plain description of a featured image scene, under 125 characters), "image_caption".`;
const user = `Topic: ${state.topic}
Audience: ${state.audience}
Tone: ${state.tone}
Search intent: ${state.search_intent} (hold to it)
Focus keyword: ${state.focus_keyword}
Long-tail keyword: ${state.long_tail_keyword}
Angle: ${plan?.angle || '(your honest recommendation)'}
Outline:
${outline || '(plan your own 4-7 H2 sections)'}
Related posts you may link to (internal links must use exactly these URLs):
${links}
Minimum length: ${cfg.minWords} words of body text.`;
const body = {
  model: cfg.model, temperature: cfg.blogTemperature, max_tokens: 8192, response_format: { type: 'json_object' },
  reasoning: { enabled: false },
  messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
};
if (cfg.blogFrequencyPenalty > 0) body.frequency_penalty = cfg.blogFrequencyPenalty;
return [{ json: { state, body } }];
""".replace("VOICE_RULES", VOICE_RULES).replace("STRUCTURE_RULES", STRUCTURE_RULES).replace("SEO_RULES", SEO_RULES)

SEO_OPTIMISE = H + SEO + r"""
const state = clone($('Build Draft Request').first().json.state);
const draft = parseJson(reply($json));     // invalid JSON fails the run; the row is resumed next run
if (!draft.blog_html) throw new Error('Draft has no blog_html');
state.pkg = optimise(draft, state);
return [{ json: { state } }];
"""

VOICE_PROMPT = r"""Rewrite each item of a blog post so it reads like an experienced practitioner wrote it.
You receive numbered paragraphs and list items (headings, tables and images are kept out). Rewrite each one in place.
1. Mix sentence lengths sharply: one short sentence (4-9 words) stating a fact or instruction and one longer sentence (22-35 words) carrying a reason or condition when the paragraph has enough content. Never three sentences of similar length in a row.
2. Choose the less predictable but still plain wording: concrete verbs, everyday phrases ("eats into", "on paper", "a rough rule"), specific nouns. Rephrase textbook lines such as "X is the Y that Z", "This means that", "It is important to", "can help you".
3. Reorder ideas: open with the reader's situation, a condition, a consequence or a number rather than a definition.
4. Sound like one experienced person talking to the reader ("you"). At most one first-person opinion per paragraph, only in some paragraphs; never invent something you did, saw or measured.
5. In some paragraphs (not all) add a short aside in parentheses or a direct question to the reader.
6. Items of kind "list item" stay short (one or two sentences) and sibling items start and run differently from each other.
7. You see the whole article at once: start and pace each paragraph differently from its neighbours.
Hard rules:
- Keep the meaning, every fact and every number exactly (no new figures, names, studies or claims).
- Keep each link token such as [L1] exactly once, unchanged.
- Keep the focus keyword phrase word for word as often as the original uses it.
- Keep roughly the same length (within about 20%). Use contractions. Never use an em dash or en dash.
- Never use: crucial, essential, significant, leverage, robust, comprehensive, navigate, landscape, journey, empower, streamline, ensure, foster, delve, various, numerous, additionally, furthermore, moreover, overall, ultimately, quietly, seamlessly, "plays a role", "it's worth noting", "when it comes to", "in today's", "in conclusion".
- No "X, not Y" contrasts, no slogans, no groups of three, no "Here's the thing", no label-colon reveals, no "Picture/Imagine", no summary of the post.
Return ONLY a JSON object: {"rewrites": [{"id": 0, "rewrite": "..."}]} with one rewrite per id."""

BUILD_HUMANIZE = H + r"""
const state = clone($input.first().json.state);
const P_RE = /(<(p|li)\b[^>]*>)([\s\S]*?)(<\/\2>)/gi;
const INLINE_RE = /<(a|strong|em|b|i|code)\b[^>]*>[\s\S]*?<\/\1>/gi;
const decode = (s) => s.replace(/&nbsp;/g, ' ').replace(/&#8217;|&rsquo;/g, '’').replace(/&quot;/g, '"').replace(/&#0?39;/g, "'")
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
const candidates = [];
for (const m of state.pkg.blog_html.matchAll(P_RE)) {
  const isItem = m[2].toLowerCase() === 'li';
  const kept = [];
  const tok = m[3].replace(INLINE_RE, (x) => { kept.push(x); return `[L${kept.length}]`; });
  if (tok.includes('<')) continue;                  // other markup inside: leave it alone
  const text = decode(tok).trim();
  if (wordsOf(text).length < (isItem ? 9 : 18)) continue;
  candidates.push({ id: m.index, kind: isItem ? 'list item' : 'paragraph', text, kept });
  if (candidates.length >= cfg.humanizerBatch) break;
}
const items = candidates.map((c) => ({ id: c.id, kind: c.kind, paragraph: c.text }));
const user = `Focus keyword (keep the phrase word for word): ${state.focus_keyword}

Rewrite each item below following the rules.

${JSON.stringify(items)}`;
return [{ json: { state, candidates, body: {
  model: cfg.humanizerModel || cfg.model, temperature: cfg.humanizerTemperature, top_p: 0.95, max_tokens: 16000,
  response_format: { type: 'json_object' }, reasoning: { enabled: false },
  messages: [{ role: 'system', content: VOICE_PROMPT_JSON }, { role: 'user', content: user }],
} } }];
""".replace("VOICE_PROMPT_JSON", json.dumps(VOICE_PROMPT))

APPLY_REWRITES = H + r"""
const prep = $('Build Humanize Request').first().json;
const state = clone(prep.state);
let byId = {};
try {
  for (const r of parseJson(reply($json)).rewrites || []) byId[r.id] = String(r.rewrite ?? '').replace(/\s+/g, ' ').trim();
} catch (e) { byId = {}; }                 // failed call or bad JSON: keep the drafted text
const BANNED = /\b(?:crucial|essential|significant(?:ly)?|leverag\w*|robust|comprehensive|navigat\w*|landscape|journey|empower\w*|streamlin\w*|unlock\w*|ensur\w*|foster\w*|delve\w*|various|numerous|additionally|furthermore|moreover|overall|ultimately|quietly|seamlessly|plays? a (?:key |vital |crucial )?role|it'?s worth noting|when it comes to|in today'?s)\b/gi;
const nums = (t) => [...new Set(t.match(/\d+(?:[.,]\d+)*/g) || [])].sort().join('|');
const count = (t, re) => (t.match(re) || []).length;
const cv = (t) => {
  const lens = t.split(/(?<=[.!?])["')\]]*\s+/).map((s) => wordsOf(s).length).filter((n) => n >= 2);
  if (lens.length < 3) return 1;
  const mean = lens.reduce((a, b) => a + b, 0) / lens.length;
  return mean ? Math.sqrt(lens.reduce((a, b) => a + (b - mean) ** 2, 0) / lens.length) / mean : 1;
};
const kw = state.focus_keyword.toLowerCase();
const ok = (orig, neu, nTokens) => {
  if (!neu || /[<>]/.test(neu)) return false;
  const toks = (neu.match(/\[L(\d+)\]/g) || []).map((x) => x.slice(2, -1)).sort().join(',');
  if (toks !== Array.from({ length: nTokens }, (_, i) => String(i + 1)).sort().join(',')) return false;
  const a = wordsOf(orig).length, b = wordsOf(neu).length;
  if (b < 0.7 * a || b > 1.45 * a + 4) return false;
  if (nums(orig) !== nums(neu)) return false;                                  // every figure kept, none invented
  if (kw && neu.toLowerCase().split(kw).length < orig.toLowerCase().split(kw).length) return false;
  if (count(neu, BANNED) > count(orig, BANNED)) return false;
  if (/[—–]/.test(neu)) return false;
  const c = cv(neu);
  return !(c < Math.min(cv(orig), cfg.minSentenceCv));                          // never flatter rhythm
};
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const accepted = {};
for (const c of prep.candidates) {
  const neu = byId[c.id];
  if (neu && ok(c.text, neu, c.kept.length)) accepted[c.id] = esc(neu).replace(/\[L(\d+)\]/g, (_, n) => c.kept[Number(n) - 1]);
}
state.pkg.blog_html = state.pkg.blog_html.replace(/(<(p|li)\b[^>]*>)([\s\S]*?)(<\/\2>)/gi,
  (full, open, tag, inner, close, offset) => (accepted[offset] !== undefined ? open + accepted[offset] + close : full));
state.humanized = Object.keys(accepted).length;
return [{ json: { state } }];
"""

BUILD_JUDGE = H + r"""
const state = clone($input.first().json.state);
const p = state.pkg;
const text = p.blog_html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const words = wordsOf(text);
const low = text.toLowerCase();
const kw = state.focus_keyword.toLowerCase();
const kwCount = kw ? low.split(kw).length - 1 : 0;
const density = words.length ? (kwCount * wordsOf(kw).length) / words.length : 0;
const links = [...p.blog_html.matchAll(/<a\b[^>]*href="([^"]*)"/gi)].map((m) => m[1]);
const host = new URL(cfg.wpSiteUrl).host.replace(/^www\./, '');
const internal = links.filter((h) => { try { return new URL(h, cfg.wpSiteUrl).host.replace(/^www\./, '') === host; } catch (e) { return false; } }).length;
const required = Math.min(3, state.related.length + 1);
const STOCK = ["in today's", 'delve into', "it's worth noting", 'it is important to note', "it's important to note", 'game-changer', 'unlock the', 'tapestry', 'a testament to', 'navigate the complexities', 'plays a crucial role', 'in conclusion', 'cutting-edge', 'look no further', 'at the end of the day', 'embark on'];
const stock = STOCK.filter((s) => low.includes(s));
const sentLens = text.split(/(?<=[.!?])["')\]]*\s+/).map((s) => wordsOf(s).length).filter((n) => n >= 2);
const mean = sentLens.reduce((a, b) => a + b, 0) / (sentLens.length || 1);
const sentenceCv = sentLens.length < 3 ? 1 : Math.sqrt(sentLens.reduce((a, b) => a + (b - mean) ** 2, 0) / sentLens.length) / mean;
const checks = [
  ['SEO title within 65 characters', p.seo_title.length <= 65],
  ['Focus keyword in SEO title', p.seo_title.toLowerCase().includes(kw)],
  ['Meta description 70-155 characters', p.meta_description.length >= 70 && p.meta_description.length <= 155],
  ['Focus keyword in first 100 words', words.slice(0, 100).join(' ').toLowerCase().includes(kw)],
  ['Keyword density 0.5%-2.5%', density >= 0.005 && density <= 0.025],
  ['At least 2 H2 headings', (p.blog_html.match(/<h2\b/gi) || []).length >= 2],
  [`At least ${required} contextual links`, links.length >= required],
  ['Key takeaways near the top', /key takeaways/i.test(p.blog_html.slice(0, Math.max(1500, p.blog_html.length / 4)))],
  ['At least 3 lists', (p.blog_html.match(/<(ul|ol)\b/gi) || []).length >= 3],
  [`At least ${cfg.minWords} words`, words.length >= cfg.minWords],
  ['No em or en dashes', !/[—–]/.test(text)],
];
state.auto = {
  words: words.length, density: Math.round(density * 10000) / 100, internal_links: internal, links: links.length,
  stock_phrases: stock, sentence_cv: Math.round(sentenceCv * 100) / 100,
  checklist: checks.map(([name, pass]) => `${pass ? 'PASS' : 'FAIL'} · ${name}`),
  seo_fails: checks.filter(([, pass]) => !pass).map(([name]) => name),
};
const system = `You are a strict senior editor scoring a blog post before publication. Score each criterion 0-100:
relevance (answers the topic and search intent), accuracy (no invented facts, studies or numbers; honest claims), tone (fits the audience and requested tone), readability (plain words, short paragraphs, scannable), structure (intro, key takeaways, answer-first sections, lists, next steps), human_voice (reads like a real practitioner; no AI cadence, slogans, filler or stock phrases), originality (useful specifics, not generic advice), seo_naturalness (keywords read naturally).
List the concrete issues a reviser should fix (quote the sentence when you can).
Return ONLY a JSON object: {"scores": {"relevance": 0, "accuracy": 0, "tone": 0, "readability": 0, "structure": 0, "human_voice": 0, "originality": 0, "seo_naturalness": 0}, "issues": [""]}`;
const user = `Topic: ${state.topic}
Audience: ${state.audience}
Tone: ${state.tone}
Search intent: ${state.search_intent}
Focus keyword: ${state.focus_keyword}
SEO title: ${p.seo_title}
Meta description: ${p.meta_description}

Article HTML:
${p.blog_html}`;
return [{ json: { state, body: {
  model: cfg.judgeModel || cfg.model, temperature: 0.1, max_tokens: 3000, response_format: { type: 'json_object' },
  reasoning: { enabled: false },
  messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
} } }];
"""

SCORE = H + r"""
const state = clone($('Build Judge Request').first().json.state);
let judge = null;
try { judge = parseJson(reply($json)); } catch (e) { judge = null; }
const scores = judge?.scores || {};
const vals = Object.values(scores).map(Number).filter((n) => !Number.isNaN(n));
const judgeOk = vals.length >= 5;
const auto = state.auto;
const seoScore = Math.max(0, 100 - 12 * auto.seo_fails.length);
const voiceAuto = Math.max(0, (auto.sentence_cv >= 0.45 ? 100 : auto.sentence_cv >= 0.35 ? 75 : 50) - 10 * auto.stock_phrases.length);
const judgeAvg = vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : 0;
const overall = Math.round(judgeOk ? 0.8 * judgeAvg + 0.1 * seoScore + 0.1 * voiceAuto : 0.5 * seoScore + 0.5 * voiceAuto);
const reasons = [];
if (!judgeOk) reasons.push('AI judge unavailable; relevance, tone and accuracy were not assessed.');
if (overall < cfg.qualityThreshold) reasons.push(`Overall score ${overall} is below the ${cfg.qualityThreshold} threshold.`);
for (const [k, v] of Object.entries(scores)) if (Number(v) < cfg.criterionFloor) reasons.push(`Blog · ${k} scored ${v} (minimum ${cfg.criterionFloor}).`);
if (auto.sentence_cv < 0.35) reasons.push(`Sentences are evenly paced (length variation ${auto.sentence_cv}; human prose is ~0.45+).`);
if (auto.seo_fails.length) reasons.push('SEO standard not met: ' + auto.seo_fails.join(', ') + '.');
const attempt = { attempt: state.revisions, overall, reasons, scores, humanized: state.humanized || 0 };
const better = !state.best || overall > state.best.overall || (overall === state.best.overall && reasons.length < state.best.reasons.length);
if (better) state.best = { pkg: clone(state.pkg), overall, reasons, scores, issues: judge?.issues || [], checklist: auto.checklist, judgeOk };
else attempt.note = 'scored lower; discarded';
state.history.push(attempt);
state.pkg = clone(state.best.pkg);                 // always continue from the best version
state.passed = state.best.reasons.length === 0;
state.canRevise = !state.passed && state.best.judgeOk && state.revisions < cfg.maxRevisions;
return [{ json: { state, canRevise: state.canRevise } }];
"""

BUILD_REVISION = H + r"""
const state = clone($input.first().json.state);
const b = state.best;
const system = `You revise a blog post so it passes an editorial quality gate. Fix every listed problem and keep everything that already works: same topic, same focus keyword, same search intent, same facts, same links. Do not invent studies, numbers or quotes.

VOICE_RULES

STRUCTURE_RULES

SEO_RULES

Return ONLY a JSON object with keys "blog_title", "seo_title", "meta_description", "slug", "blog_html", "lsi_keywords", "image_alt", "image_caption".`;
const user = `Focus keyword: ${state.focus_keyword}
Long-tail keyword: ${state.long_tail_keyword}
Search intent: ${state.search_intent}
Related posts (internal links must use exactly these URLs):
${state.related.map((r) => '- ' + r.title + ': ' + r.url).join('\n') || '(none)'}

Why it failed:
${b.reasons.map((r) => '- ' + r).join('\n')}

Editor's issues:
${(b.issues || []).slice(0, 15).map((r) => '- ' + r).join('\n') || '(none)'}

Checklist:
${b.checklist.join('\n')}

Current version:
SEO title: ${b.pkg.seo_title}
Meta description: ${b.pkg.meta_description}
Blog title: ${b.pkg.blog_title}
HTML:
${b.pkg.blog_html}`;
return [{ json: { state, body: {
  model: cfg.model, temperature: Math.max(cfg.blogTemperature - 0.1, 0.2), max_tokens: 8192,
  response_format: { type: 'json_object' }, reasoning: { enabled: false },
  messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
} } }];
""".replace("VOICE_RULES", VOICE_RULES).replace("STRUCTURE_RULES", STRUCTURE_RULES).replace("SEO_RULES", SEO_RULES)

PARSE_REVISION = H + SEO + r"""
const state = clone($('Build Revision Request').first().json.state);
state.revisions += 1;
try {
  const draft = parseJson(reply($json));
  if (!draft.blog_html) throw new Error('no blog_html');
  state.pkg = optimise(draft, state);
} catch (e) {
  state.history.push({ attempt: state.revisions, note: 'revision failed: ' + e.message });
  state.pkg = clone(state.best.pkg);              // keep the best version so far
}
return [{ json: { state } }];
"""

BUILD_SOCIAL = H + r"""
const state = clone($input.first().json.state);
const p = state.best.pkg;
const text = p.blog_html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 6000);
const system = `You write social posts that promote a finished blog article, in the same human voice: plain words, contractions, no hype, no em dashes, no "game-changer", "unlock", "dive in" or similar filler, no invented numbers.
- linkedin_post: 120-220 words. Open with a concrete hook from the article (a problem or a number in it), 3-5 short paragraphs or a short list, end with a question or a clear next step, then 3 relevant hashtags.
- x_post: under 250 characters (a link is added later), one concrete point, at most 2 hashtags.
- instagram_caption: 80-150 words, a strong first line, line breaks, a call to action ("link in bio"), 5-8 hashtags at the end.
Return ONLY a JSON object: {"linkedin_post": "", "x_post": "", "instagram_caption": ""}`;
const user = `Title: ${p.blog_title}
Focus keyword: ${state.focus_keyword}
Audience: ${state.audience}
Tone: ${state.tone}

Article:
${text}`;
return [{ json: { state, body: {
  model: cfg.model, temperature: 0.7, max_tokens: 2048, response_format: { type: 'json_object' },
  reasoning: { enabled: false },
  messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
} } }];
"""

PARSE_SOCIAL = H + r"""
const state = clone($('Build Social Request').first().json.state);
let s = {};
try { s = parseJson(reply($json)); } catch (e) { s = {}; }
const noDash = (t) => String(t ?? '').replace(/\s*[—–]\s*/g, ', ').trim();
state.social = {
  linkedin: noDash(s.linkedin_post),
  x: noDash(s.x_post).slice(0, 280),
  instagram: noDash(s.instagram_caption),
};
const quality = `${state.best.overall}/100 ${state.passed ? 'PASSED' : 'NEEDS REVIEW'}, ${state.revisions} revision${state.revisions === 1 ? '' : 's'}`;
state.quality = quality;
return [{ json: {
  state,
  row_number: state.row, 'Status': 'CONTENT_GENERATED', 'Generated Blog Title': state.best.pkg.blog_title,
  'LinkedIn Post': state.social.linkedin, 'X Post': state.social.x, 'Instagram Caption': state.social.instagram,
  'Quality Score': quality, 'Last Updated (UTC)': new Date().toISOString(),
} }];
"""

BUILD_IMAGE = H + r"""
const state = $('Parse Social').first().json.state;
const p = state.best.pkg;
const prompt = [
  `A featured header image for a blog article titled "${p.blog_title.slice(0, 200)}".`,
  `The scene: ${p.image_alt}`,
  'Show the idea visually with a clear central subject. Do not include any text, letters, words, numbers, captions, logos or watermarks.',
  cfg.imageStyle,
].filter(Boolean).join(' ');
return [{ json: { featuredImage: cfg.featuredImage, body: {
  model: cfg.imageModel, modalities: ['image'], image_config: { aspect_ratio: cfg.imageAspectRatio },
  messages: [{ role: 'user', content: prompt }],
} } }];
"""

DECODE_IMAGE = r"""
const state = $('Parse Social').first().json.state;
const url = $json.choices?.[0]?.message?.images?.[0]?.image_url?.url || '';
const m = url.match(/^data:(image\/(png|jpeg|webp));base64,(.+)$/);
if (!m) return [{ json: { hasImage: false, reason: $json.error ? 'image call failed' : 'no inline image returned' } }];
const ext = m[2] === 'jpeg' ? 'jpg' : m[2];
const fileName = `${state.best.pkg.slug}-${state.request_id}.${ext}`;
const binary = { data: await this.helpers.prepareBinaryData(Buffer.from(m[3], 'base64'), fileName, m[1]) };
return [{ json: { hasImage: true, fileName, mime: m[1] }, binary }];
"""

MEDIA_DETAILS = r"""
const p = $('Parse Social').first().json.state.best.pkg;
return [{ json: { id: $json.id, body: { alt_text: p.image_alt, caption: p.image_caption, title: p.blog_title } } }];
"""

ATTACH_MEDIA = H + r"""
const state = clone($('Parse Social').first().json.state);
state.media_id = $json.id && $json.media_type ? $json.id : null;
state.media_url = state.media_id ? $json.source_url : '';
return [{ json: { state } }];
"""

BUILD_WP_POST = H + r"""
const state = clone($input.first().json.state);
const p = state.best.pkg;
// Model output is untrusted (it is steered by sheet cells), and WordPress skips
// its kses filter for users with unfiltered_html. Sanitise with a real HTML
// parser, not regexes. Needs NODE_FUNCTION_ALLOW_EXTERNAL=sanitize-html on the
// n8n host and the sanitize-html package installed there (see README).
const sanitizeHtml = require('sanitize-html');
const host = new URL(cfg.wpSiteUrl).host.replace(/^www\./, '').toLowerCase();
const hostOf = (url) => { try { return new URL(url, cfg.wpSiteUrl).host.replace(/^www\./, '').toLowerCase(); } catch (e) { return ''; } };
const plain = (s) => sanitizeHtml(String(s ?? ''), { allowedTags: [], allowedAttributes: {} }).trim();
// 1. Sanitise to an allow-list (mirrors src/wp_publisher.py).
let html = sanitizeHtml(String(p.blog_html ?? ''), {
  allowedTags: ['h2', 'h3', 'h4', 'h5', 'h6', 'p', 'br', 'ul', 'ol', 'li', 'strong', 'em', 'a', 'code', 'blockquote',
    'table', 'caption', 'thead', 'tbody', 'tr', 'th', 'td', 'figure', 'figcaption', 'img'],
  allowedAttributes: { a: ['href', 'rel', 'target'], img: ['src', 'alt', 'width', 'height', 'loading'], th: ['scope'] },
  allowedSchemes: ['http', 'https'],
  allowedSchemesByTag: { img: ['https'] },
  allowProtocolRelative: false,
  disallowedTagsMode: 'discard',
  nonTextTags: ['script', 'style', 'textarea', 'option', 'noscript', 'iframe', 'object', 'embed', 'template', 'title'],
  transformTags: {
    h1: 'h2',
    a: (tagName, attribs) => {
      // Resolve with the WHATWG parser (what browsers use) and emit the normalised URL.
      let u; try { u = new URL(attribs.href || '', cfg.wpSiteUrl); } catch (e) { return { tagName, attribs: {} }; }
      if (!attribs.href || !/^https?:$/.test(u.protocol)) return { tagName, attribs: {} };
      const own = u.host.replace(/^www\./, '').toLowerCase() === host;
      return { tagName, attribs: own ? { href: u.href } : { href: u.href, rel: 'nofollow noopener noreferrer', target: '_blank' } };
    },
  },
  // Only images hosted on this site's own Media Library.
  exclusiveFilter: (frame) => frame.tag === 'img' && hostOf(frame.attribs.src || '') !== host,
});
// 2. Convert top-level elements to WordPress blocks.
const VOID = new Set(['br', 'img', 'hr', 'input', 'source', 'col', 'wbr']);
const parts = []; const re = /<(\/?)([a-zA-Z0-9]+)\b[^>]*?(\/?)>/g;
let depth = 0, start = 0, tag = '', last = 0, m;
while ((m = re.exec(html))) {
  const name = m[2].toLowerCase();
  if (depth === 0 && !m[1]) { const gap = html.slice(last, m.index).trim(); if (gap) parts.push({ tag: 'p', html: `<p>${gap}</p>` }); }
  if (VOID.has(name) || m[3]) { if (depth === 0) { parts.push({ tag: name, html: m[0] }); last = re.lastIndex; } continue; }
  if (!m[1]) { if (depth === 0) { start = m.index; tag = name; } depth++; }
  else if (depth > 0) { depth--; if (depth === 0) { parts.push({ tag, html: html.slice(start, re.lastIndex) }); last = re.lastIndex; } }
}
const tail = html.slice(last).replace(/<[^>]+>/g, '').trim();
if (tail) parts.push({ tag: 'p', html: `<p>${tail}</p>` });
const addClass = (h, t, cls) => h.replace(new RegExp('^<' + t + '\\b'), `<${t} class="${cls}"`);
const block = ({ tag, html: h }) => {
  if (/^h[2-6]$/.test(tag)) { const lvl = Number(tag[1]); return `<!-- wp:heading${lvl === 2 ? '' : ` {"level":${lvl}}`} -->\n${addClass(h, tag, 'wp-block-heading')}\n<!-- /wp:heading -->`; }
  if (tag === 'p') return `<!-- wp:paragraph -->\n${h}\n<!-- /wp:paragraph -->`;
  if ((tag === 'ul' || tag === 'ol') && !/<(ul|ol)\b/i.test(h.slice(3))) {
    const items = [...h.matchAll(/<li\b[^>]*>[\s\S]*?<\/li>/gi)].map((x) => `<!-- wp:list-item -->\n${x[0]}\n<!-- /wp:list-item -->`).join('\n');
    const open = h.match(/^<(ul|ol)\b[^>]*>/i)[0].replace(/^<(ul|ol)/i, `<$1 class="wp-block-list"`);
    return `<!-- wp:list${tag === 'ol' ? ' {"ordered":true}' : ''} -->\n${open}${items}</${tag}>\n<!-- /wp:list -->`;
  }
  if (tag === 'table') return `<!-- wp:table -->\n<figure class="wp-block-table">${h}</figure>\n<!-- /wp:table -->`;
  if (tag === 'blockquote') return `<!-- wp:quote -->\n${addClass(h, 'blockquote', 'wp-block-quote')}\n<!-- /wp:quote -->`;
  return `<!-- wp:html -->\n${h}\n<!-- /wp:html -->`;
};
const content = (cfg.wpBlockMarkup ? parts.map(block).join('\n\n') : html) + `\n<!-- request:${state.request_id} -->`;
const post = { title: plain(p.blog_title), content, status: 'draft', slug: p.slug, excerpt: plain(p.meta_description) };
if (state.media_id) post.featured_media = state.media_id;
return [{ json: { state, post } }];
"""

APPROVAL_DATA = H + r"""
const state = clone($('Build WP Post').first().json.state);
state.post_id = $json.id;
state.preview_url = `${cfg.wpSiteUrl.replace(/\/$/, '')}/?p=${$json.id}&preview=true`;
// 128 random bits from the Crypto node (crypto.randomBytes), not Math.random().
const rnd = String($('Approval Nonce').first().json.nonce ?? '');
if (!/^[0-9a-f]{32}$/.test(rnd)) throw new Error('Approval Nonce did not return 32 hex characters');
state.approval_id = 'apv_' + rnd;
state.approval_status = state.passed ? 'PENDING_APPROVAL' : 'NEEDS_REVIEW';
// The expiry is part of the signed payload, so it cannot be extended by editing the link.
// Sign Approval / Sign Rejection append ':approve' / ':reject', so each link does one thing.
const ttlHours = Math.min(Math.max(Number(cfg.approvalTtlHours) || 72, 1), 720);
state.approval_exp = Math.floor(Date.now() / 1000) + Math.round(ttlHours * 3600);
return [{ json: {
  state, signPayload: `${state.approval_id}:${state.post_id}:${state.row}:${state.approval_exp}`,
  row_number: state.row, 'Status': 'WP_DRAFT_CREATED', 'WordPress URL': state.preview_url,
  'Last Updated (UTC)': new Date().toISOString(),
} }];
"""

AUDIT_FIELDS = H + r"""
const signed = $('Sign Approval').first().json;
const s = signed.state;
const report = { overall: s.best.overall, passed: s.passed, reasons: s.best.reasons, scores: s.best.scores,
  checklist: s.best.checklist, attempts: s.history };
return [{ json: {
  approval_id: s.approval_id, sheet_row: s.row, wp_post_id: s.post_id, blog_title: s.best.pkg.blog_title,
  source_url: s.source_url, preview_url: s.preview_url, seo_title: s.best.pkg.seo_title,
  meta_description: s.best.pkg.meta_description, ai_cost: '', status: s.approval_status, decided_by: '', decided_at: '',
  created_at: new Date().toISOString(), quality_score: s.best.overall, quality_status: s.passed ? 'PASSED' : 'NEEDS_REVIEW',
  revision_count: s.revisions, quality_report: JSON.stringify(report).slice(0, 45000), request_id: s.request_id,
  execution_id: $execution.id,
} }];
"""

DISCORD_CARD = H + r"""
const signed = $('Sign Rejection').first().json;
const s = signed.state;
// One link per action: the action is part of the signed payload.
const linkFor = (action, sig) => `${cfg.approvalWebhookUrl}?${new URLSearchParams({ approval_id: s.approval_id,
  post_id: String(s.post_id), row: String(s.row), exp: String(s.approval_exp), action, sig })}`;
const approveUrl = linkFor('approve', signed.sigApprove);
const rejectUrl = linkFor('reject', signed.sigReject);
const reasons = s.best.reasons.length ? s.best.reasons.map((r) => '• ' + r).join('\n').slice(0, 1000) : 'None';
const embed = {
  title: `Review: ${s.best.pkg.blog_title}`.slice(0, 256),
  url: s.preview_url,
  color: s.passed ? 0x2ecc71 : 0xf39c12,
  description: `**${s.quality}**\n\n[Open the draft](${s.preview_url}) · [Approve](${approveUrl}) · [Reject](${rejectUrl})`,
  fields: [
    { name: 'Focus keyword', value: s.focus_keyword.slice(0, 1000), inline: true },
    { name: 'Approval', value: s.approval_status, inline: true },
    { name: 'Link expires', value: `<t:${s.approval_exp}:R>`, inline: true },
    { name: 'Words', value: String(s.auto?.words ?? ''), inline: true },
    { name: 'Needs attention', value: reasons },
    { name: 'Manual checks', value: 'Grammarly, WordCounter, SmallSEOTools before approving.' },
  ],
  footer: { text: `${s.request_id} · ${s.approval_id}` },
};
if (s.media_url) embed.image = { url: s.media_url };
return [{ json: { discord: { username: 'Blog Automation', embeds: [embed], allowed_mentions: { parse: [] } } } }];
"""

COMPLETED_FIELDS = r"""
const s = $('Sign Approval').first().json.state;
return [{ json: {
  row_number: s.row, 'Status': 'COMPLETED', 'Approval Status': s.approval_status,
  'Last Updated (UTC)': new Date().toISOString(),
} }];
"""

CONFIRM_PAGE = r"""
const q = $json.query || {};
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const page = (title, msg) => `<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title></head><body style="font-family:system-ui,sans-serif;max-width:520px;margin:60px auto"><h2>${esc(title)}</h2><p>${esc(msg)}</p></body></html>`;
const hidden = ['approval_id', 'post_id', 'row', 'exp', 'action', 'sig'].map((k) => `<input type="hidden" name="${k}" value="${esc(q[k])}">`).join('');
// Early, friendly notices only: the POST handler re-checks the signature, action and expiry.
const approve = q.action === 'approve';
const expired = !/^\d+$/.test(String(q.exp ?? '')) || Date.now() / 1000 > Number(q.exp);
const html = !['approve', 'reject'].includes(q.action) ? page('This approval link is not valid', 'Use the Approve or Reject link from the Discord card.')
  : expired ? page('This approval link has expired', 'Review the draft in WordPress directly, or re-run the row to get a new link.')
  : `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Blog approval</title>
<style>body{font-family:system-ui,sans-serif;max-width:520px;margin:60px auto;padding:0 20px;color:#222}button{font-size:16px;padding:10px 22px;margin-right:10px;border:0;border-radius:6px;cursor:pointer}.ok{background:#2e7d32;color:#fff}.no{background:#c62828;color:#fff}input[type=password]{width:100%;padding:8px;margin:8px 0 18px}</style></head>
<body><h2>${approve ? 'Approve and publish this blog draft?' : 'Reject this blog draft?'}</h2><p>Approval <code>${esc(q.approval_id)}</code>, WordPress post ${esc(q.post_id)}.</p>
<form method="post">${hidden}<label>Your approver passcode<input type="password" name="passcode" required maxlength="200" autocomplete="off"></label>
<button class="${approve ? 'ok' : 'no'}" type="submit">${approve ? 'Approve and publish' : 'Reject'}</button></form></body></html>`;
return [{ json: { html } }];
"""

# Shared by the approval POST's Code nodes. Needs NODE_FUNCTION_ALLOW_BUILTIN=crypto.
APPROVAL_H = r"""
const crypto = require('crypto');
const esc = (x) => String(x ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const page = (title, msg) => `<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title></head><body style="font-family:system-ui,sans-serif;max-width:520px;margin:60px auto"><h2>${esc(title)}</h2><p>${esc(msg)}</p></body></html>`;
// crypto.timingSafeEqual needs equal lengths, so compare SHA-256 digests of both sides:
// always 32 bytes, and the time taken says nothing about either value.
const safeEqual = (x, y) => {
  x = String(x ?? ''); y = String(y ?? '');
  const d = (s) => crypto.createHash('sha256').update(s, 'utf8').digest();
  return crypto.timingSafeEqual(d(x), d(y)) && x.length > 0;
};
"""

# Runs before anything is written: only a request with a valid, unexpired link for a
# known action reaches the attempt log, so strangers cannot fill the sheet or lock a link.
CHECK_LINK = APPROVAL_H + r"""
const cfg = $('Approval Config').first().json;
const v = $('Verify Signature').first().json;
const b = v.body || {};
let error = '';
if (!cfg.approvalSecret || cfg.approvalSecret.startsWith('CHANGE_ME')) error = 'Approval secret is not configured.';
else if (!['approve', 'reject'].includes(b.action)) error = 'This approval link is not valid.';
else if (!safeEqual(b.sig, v.expected)) error = 'This approval link is not valid.';
else if (!/^\d+$/.test(String(b.exp ?? '')) || Date.now() / 1000 > Number(b.exp)) error = 'This approval link has expired.';
return [{ json: { valid: !error, html: error ? page('Not done', error) : '' } }];
"""

ATTEMPT_FIELDS = r"""
const b = $('Verify Signature').first().json.body || {};
const rnd = String($('Attempt Nonce').first().json.nonce ?? '');
if (!/^[0-9a-f]{32}$/.test(rnd)) throw new Error('Attempt Nonce did not return 32 hex characters');
return [{ json: { approval_id: String(b.approval_id), attempt_id: 'att_' + rnd, attempted_at: new Date().toISOString() } }];
"""

CHECK_APPROVAL = APPROVAL_H + r"""
const cfg = $('Approval Config').first().json;
const b = $('Verify Signature').first().json.body || {};
const audit = $input.first().json || {};
const mine = $('Attempt Fields').first().json;
// Attempt limit. Every submission on a valid link is appended to Approval_Attempts BEFORE
// its passcode is checked. values:append gives concurrent requests distinct rows, so a
// submission's position among this approval's rows is race-free: only the first
// maxPasscodeAttempts are checked at all, and a correct passcode after that is refused too.
const maxAttempts = Math.min(Math.max(Math.floor(Number(cfg.maxPasscodeAttempts)) || 5, 1), 20);
const attempts = $('Read Attempts').all().map((i) => i.json)
  .filter((r) => r.attempt_id && String(r.approval_id ?? '') === mine.approval_id)
  .sort((x, y) => Number(x.row_number) - Number(y.row_number));
const position = attempts.findIndex((r) => String(r.attempt_id) === mine.attempt_id) + 1;
// Approvers: "Name=scrypt$<salt hex>$<key hex>" entries separated by commas or newlines
// (tools/approver_hash.py makes them). The decision is recorded under the configured
// name, never under text the visitor typed. Any other entry stops all approvals.
const SCRYPT = { N: 16384, r: 8, p: 1, maxmem: 64 * 1024 * 1024 };
const entries = String(cfg.approvers ?? '').split(/[,\n]/).map((e) => e.trim()).filter(Boolean);
const approvers = entries.map((e) => {
  const i = e.lastIndexOf('=');
  const m = /^scrypt\$([0-9a-f]{32})\$([0-9a-f]{64})$/.exec(e.slice(i + 1).trim().toLowerCase());
  const name = e.slice(0, Math.max(i, 0)).trim().slice(0, 60);
  return i > 0 && m && name ? { name, salt: Buffer.from(m[1], 'hex'), key: Buffer.from(m[2], 'hex') } : null;
});
const passcode = String(b.passcode ?? '');
let error = '';
let approver = null;
if (!entries.length) error = 'No approvers are configured.';                          // fail closed
else if (approvers.includes(null)) error = 'An approver entry is not in the Name=scrypt$<salt>$<key> format. Make entries with tools/approver_hash.py.';
else if (!position) error = 'Could not record this attempt. Nothing was changed; please try again.';
else if (position > maxAttempts) error = `This link is locked after ${maxAttempts} passcode attempts. Review the draft in WordPress directly, or re-run the row to get a new link.`;
else {
  // scrypt for every approver, no early exit, so timing does not say which one matched.
  const ok = passcode.length > 0 && passcode.length <= 200;
  for (const a of approvers) {
    const key = crypto.scryptSync(ok ? passcode : '-', a.salt, 32, SCRYPT);
    if (crypto.timingSafeEqual(key, a.key) && ok) approver = approver || a;
  }
  if (!approver) error = `Approver passcode not recognised (attempt ${position} of ${maxAttempts}).`;
  else if (String(audit.approval_id ?? '') !== String(b.approval_id)) error = 'Approval record not found.';
  // PUBLISHING means an approval was claimed but not finished: let it through so it gets completed.
  else if (!['PENDING_APPROVAL', 'NEEDS_REVIEW', 'PUBLISHING'].includes(String(audit.status ?? ''))) error = `Already decided: ${audit.status}.`;
}
return [{ json: {
  valid: !error, approve: b.action === 'approve', post_id: Number(b.post_id), row: Number(b.row),
  approval_id: b.approval_id, by: error ? '' : approver.name,
  html: error ? page('Not done', error) : '',
} }];
"""

# Decisions are serialised through an append-only Approval_Ledger tab. Sheets has no
# compare-and-set, but values:append (useAppend) puts concurrent requests in distinct
# rows, so "the lowest row wins" gives every execution the same answer. Each execution
# then applies the WINNER's decision (idempotent), so a losing or retried request
# completes the original decision instead of contradicting it. An approval writes
# PUBLISHING to the audit before WordPress publishes: a live post's audit row is
# always PUBLISHING or PUBLISHED, never PENDING or REJECTED.
CLAIM_FIELDS = r"""
const c = $('Check Approval').first().json;
const rnd = String($('Claim Nonce').first().json.nonce ?? '');
if (!/^[0-9a-f]{32}$/.test(rnd)) throw new Error('Claim Nonce did not return 32 hex characters');
const claim_id = 'clm_' + rnd;
return [{ json: { approval_id: c.approval_id, claim_id, action: c.approve ? 'approve' : 'reject',
  decided_by: c.by, claimed_at: new Date().toISOString() } }];
"""

RESOLVE_DECISION = r"""
const c = $('Check Approval').first().json;
const mine = $('Claim Fields').first().json;
const esc = (x) => String(x ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const page = (title, msg) => `<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title></head><body style="font-family:system-ui,sans-serif;max-width:520px;margin:60px auto"><h2>${esc(title)}</h2><p>${esc(msg)}</p></body></html>`;
const claims = $input.all().map((i) => i.json)
  .filter((r) => r.claim_id && String(r.approval_id ?? '') === String(mine.approval_id))
  .sort((a, b) => Number(a.row_number) - Number(b.row_number));
const first = claims[0];
let error = '';
// Our own claim must be visible, or we cannot know whether an earlier one exists.
if (!claims.some((r) => String(r.claim_id) === mine.claim_id)) error = 'Could not confirm this decision in the approval ledger. Nothing was changed; please try again.';
else if (!['approve', 'reject'].includes(String(first.action)) || !String(first.decided_by ?? '').trim())
  error = 'The first Approval_Ledger entry for this approval is not valid. Nothing was changed; check the Approval_Ledger tab.';
const approve = !error && first.action === 'approve';
const by = error ? '' : String(first.decided_by).slice(0, 60);
const won = !error && String(first.claim_id) === mine.claim_id;
const outcome = approve ? 'The post is now live.' : 'The post stays a draft.';
const html = error ? page('Not done', error)
  : won ? page(approve ? 'Published' : 'Rejected', outcome)
  : page('Already decided', `This draft was already ${approve ? 'approved' : 'rejected'} by ${by}. ${outcome}`);
return [{ json: { ok: !error, won, approve, by, status: approve ? 'PUBLISHED' : 'REJECTED',
  approval_id: c.approval_id, post_id: c.post_id, row: c.row, html } }];
"""

INTENT_FIELDS = r"""
const d = $('Resolve Decision').first().json;
return [{ json: { approval_id: d.approval_id, status: 'PUBLISHING', decided_by: d.by, decided_at: new Date().toISOString() } }];
"""

DECISION_FIELDS = r"""
const c = $('Resolve Decision').first().json;
return [{ json: { row_number: c.row, 'Approval Status': c.status, 'Last Updated (UTC)': new Date().toISOString() } }];
"""

AUDIT_DECISION_FIELDS = r"""
const c = $('Resolve Decision').first().json;
return [{ json: { approval_id: c.approval_id, status: c.status, decided_by: c.by, decided_at: new Date().toISOString() } }];
"""

# --------------------------------------------------------------------------- node factories
def keep_ids(wf, path):
    """Reuse node, webhook, assignment and condition ids from an existing export at
    `path`, so a rebuild keeps webhook URLs stable and the diff small."""
    if not path.exists():
        return wf
    old = {n["name"]: n for n in json.loads(path.read_text(encoding="utf-8"))["nodes"]}
    for n in wf["nodes"]:
        o = old.get(n["name"])
        if not o or o["type"] != n["type"]:
            continue
        n["id"] = o["id"]
        if "webhookId" in o and "webhookId" in n:
            n["webhookId"] = o["webhookId"]
        old_a = {a["name"]: a["id"] for a in o["parameters"].get("assignments", {}).get("assignments", [])}
        for a in n["parameters"].get("assignments", {}).get("assignments", []):
            a["id"] = old_a.get(a["name"], a["id"])
        old_c = o["parameters"].get("conditions", {}).get("conditions", [])
        for i, c in enumerate(n["parameters"].get("conditions", {}).get("conditions", [])):
            if i < len(old_c):
                c["id"] = old_c[i]["id"]
    return wf


nodes, conns = [], {}
_pos = {}


def node(name, ntype, version, params, x, y, **extra):
    n = {"parameters": params, "id": str(uuid.uuid4()), "name": name, "type": ntype,
         "typeVersion": version, "position": [x, y]}
    n.update(extra)
    nodes.append(n)
    return name


def code(name, js, x, y, **extra):
    return node(name, "n8n-nodes-base.code", 2, {"jsCode": js.strip() + "\n"}, x, y, **extra)


def llm(name, x, y, timeout=300000, fail_ok=False, retries=3):
    extra = {"retryOnFail": True, "maxTries": retries, "waitBetweenTries": 5000}
    if fail_ok:
        extra["onError"] = "continueRegularOutput"
    return node(name, "n8n-nodes-base.httpRequest", 4.2, {
        "method": "POST", "url": OPENROUTER_URL,
        "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
        "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.body) }}",
        "options": {"timeout": timeout},
    }, x, y, credentials=CRED_OR, **extra)


def wp(name, method, path_expr, x, y, body_expr=None, fail_ok=False, **params_extra):
    params = {"method": method, "url": "={{ $('Config').first().json.wpSiteUrl.replace(/\\/$/, '') }}" + path_expr,
              "authentication": "genericCredentialType", "genericAuthType": "httpBasicAuth", "options": {"timeout": 60000}}
    if body_expr:
        params.update({"sendBody": True, "specifyBody": "json", "jsonBody": body_expr})
    params.update(params_extra)
    extra = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 3000}
    if fail_ok:
        extra["onError"] = "continueRegularOutput"
    return node(name, "n8n-nodes-base.httpRequest", 4.2, params, x, y, credentials=CRED_WP, **extra)


def sheet(name, operation, tab_expr, x, y, match=None, cfg_node="Config", **extra):
    params = {
        "authentication": "serviceAccount",
        "operation": operation,
        "documentId": {"__rl": True, "mode": "id", "value": f"={{{{ $('{cfg_node}').first().json.sheetId }}}}"},
        "sheetName": {"__rl": True, "mode": "name", "value": f"={{{{ $('{cfg_node}').first().json.{tab_expr} }}}}"},
    }
    if operation in ("update", "append"):
        params["columns"] = {"mappingMode": "autoMapInputData", "value": {},
                             "matchingColumns": [match] if match else [], "schema": []}
        params["options"] = {"handlingExtraData": "ignoreIt"}
    else:
        params["options"] = {}
    params.update(extra.pop("params", {}))
    return node(name, "n8n-nodes-base.googleSheets", 4.5, params, x, y, credentials=CRED_GS,
                retryOnFail=True, maxTries=3, waitBetweenTries=2000, **extra)


def link(a, b, out=0, inp=0):
    conns.setdefault(a, {"main": []})
    while len(conns[a]["main"]) <= out:
        conns[a]["main"].append([])
    conns[a]["main"][out].append({"node": b, "type": "main", "index": inp})


def chain(*names):
    for a, b in zip(names, names[1:], strict=False):
        link(a, b)


def sticky(name, text, x, y, w, h, color=None):
    p = {"content": text, "height": h, "width": w}
    if color:
        p["color"] = color
    node(name, "n8n-nodes-base.stickyNote", 1, p, x, y)


# --------------------------------------------------------------------------- main workflow
def cfg_assign(pairs):
    return {"assignments": {"assignments": [
        {"id": str(uuid.uuid4()), "name": k, "value": v,
         "type": "number" if isinstance(v, (int, float)) and not isinstance(v, bool) else "boolean" if isinstance(v, bool) else "string"}
        for k, v in pairs]}, "options": {}}


CONFIG = [
    ("sheetId", "YOUR_GOOGLE_SHEET_ID"), ("sheetName", "Sheet1"), ("auditSheet", "Audit_Log"),
    ("wpSiteUrl", "https://your-site.com"),
    ("model", "deepseek/deepseek-v4.1-flash-1017"), ("judgeModel", "deepseek/deepseek-v4.1-flash-1017"),
    ("humanizerModel", "deepseek/deepseek-v4.1-flash-1017"),
    ("imageModel", "bytedance-seed/seedream-5-0-flash"), ("imageAspectRatio", "16:9"),
    ("imageStyle", "Clean, modern editorial illustration, soft natural light, uncluttered background."),
    ("featuredImage", True), ("wpBlockMarkup", True),
    ("blogTemperature", 0.85), ("blogFrequencyPenalty", 0), ("humanizerTemperature", 0.9),
    ("humanizerBatch", 30), ("minSentenceCv", 0.45), ("minWords", 400),
    ("qualityThreshold", 75), ("criterionFloor", 50), ("maxRevisions", 2),
    ("maxAttempts", 3), ("maxRequestsPerRun", 5), ("requireKeywords", False), ("requireFullBrief", False),
    ("discordWebhookUrl", "https://discord.com/api/webhooks/REPLACE/ME"),
    ("approvalWebhookUrl", "https://YOUR-N8N-HOST/webhook/blog-approval"),
    ("approvalTtlHours", 72),   # approval links stop working after this many hours (max 720)
]

Y0, Y1 = 300, 700
sticky("Note: Setup", "## Blog automation (from the Python pipeline)\n1. Fill **Config** and **Approval Config** (same sheet ID, site URL and secret; add **approvers** or nobody can approve). Create an **Approval_Ledger** tab with headers `approval_id, claim_id, action, decided_by, claimed_at` and an **Approval_Attempts** tab with headers `approval_id, attempt_id, attempted_at`. Set `NODE_FUNCTION_ALLOW_BUILTIN=crypto` on the n8n server.\n2. Credentials: Google service account, OpenRouter (Header Auth: `Authorization` = `Bearer sk-or-...`), WordPress (Basic Auth: user + application password).\n3. Set this workflow's error workflow to *Blog Automation - Error Alerts*.\n4. Activate. Runs daily at 09:00; the approval link in Discord opens the approval form.",
       -400, -60, 520, 300, 4)
node("Daily 09:00", "n8n-nodes-base.scheduleTrigger", 1.2, {"rule": {"interval": [{"triggerAtHour": 9}]}}, -400, Y0)
node("Run manually", "n8n-nodes-base.manualTrigger", 1, {}, -400, Y0 + 180)
node("Config", "n8n-nodes-base.set", 3.4, cfg_assign(CONFIG), -180, Y0)
sheet("Read Sheet Rows", "read", "sheetName", 40, Y0)
code("Select & Validate Rows", SELECT_ROWS, 260, Y0)
node("Valid?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.valid }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 480, Y0)
code("Invalid Row Fields", INVALID_FIELDS, 700, Y0 + 200)
sheet("Mark Row Failed", "update", "sheetName", 920, Y0 + 200, match="row_number")
node("Loop Over Rows", "n8n-nodes-base.splitInBatches", 3, {"batchSize": 1, "options": {}}, 700, Y0)
code("Processing Fields", PROCESSING_FIELDS, 920, Y0)
sheet("Mark Processing", "update", "sheetName", 1140, Y0, match="row_number")
node("WP Related Posts", "n8n-nodes-base.httpRequest", 4.2, {
    "method": "GET",
    "url": "={{ $('Config').first().json.wpSiteUrl.replace(/\\/$/, '') }}/wp-json/wp/v2/posts",
    "sendQuery": True, "queryParameters": {"parameters": [
        {"name": "search", "value": "={{ ($('Loop Over Rows').first().json.keywords[0] || $('Loop Over Rows').first().json.topic).slice(0, 80) }}"},
        {"name": "per_page", "value": "8"}, {"name": "_fields", "value": "id,title,link"}]},
    "options": {"timeout": 30000}}, 1360, Y0, alwaysOutputData=True, onError="continueRegularOutput",
    retryOnFail=True, maxTries=2, waitBetweenTries=2000)
code("Build Outline Request", BUILD_OUTLINE, 1580, Y0)
llm("LLM: Outline", 1800, Y0, timeout=180000, fail_ok=True)
code("Build Draft Request", BUILD_DRAFT, 2020, Y0)
llm("LLM: Draft", 2240, Y0)
code("SEO Optimise", SEO_OPTIMISE, 2460, Y0)
code("Build Humanize Request", BUILD_HUMANIZE, 2680, Y0)
llm("LLM: Humanize", 2900, Y0, fail_ok=True, retries=2)
code("Apply Rewrites", APPLY_REWRITES, 3120, Y0)
code("Build Judge Request", BUILD_JUDGE, 3340, Y0)
llm("LLM: Quality Judge", 3560, Y0, timeout=180000, fail_ok=True)
code("Score Quality", SCORE, 3780, Y0)
node("Revise?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.canRevise }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 4000, Y0)
code("Build Revision Request", BUILD_REVISION, 4220, Y0 - 260)
llm("LLM: Revise", 4440, Y0 - 260, fail_ok=True)
code("Parse Revision", PARSE_REVISION, 4660, Y0 - 260)
code("Build Social Request", BUILD_SOCIAL, 4220, Y0 + 40)
llm("LLM: Social Posts", 4440, Y0 + 40, timeout=180000)
code("Parse Social", PARSE_SOCIAL, 4660, Y0 + 40)
sheet("Mark Content Generated", "update", "sheetName", 4880, Y0 + 40, match="row_number")
code("Build Image Request", BUILD_IMAGE, 700, Y1)
node("Featured Image?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.featuredImage }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 920, Y1)
llm("LLM: Featured Image", 1140, Y1 - 120, timeout=180000, fail_ok=True, retries=2)
code("Decode Image", DECODE_IMAGE, 1360, Y1 - 120)
node("Has Image?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.hasImage }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 1580, Y1 - 120)
wp("WP Upload Media", "POST", "/wp-json/wp/v2/media", 1800, Y1 - 240, fail_ok=True,
   sendHeaders=True, headerParameters={"parameters": [
       {"name": "Content-Disposition", "value": "=attachment; filename=\"{{ $json.fileName }}\""},
       {"name": "Content-Type", "value": "={{ $json.mime }}"}]},
   sendBody=True, contentType="binaryData", inputDataFieldName="data")
code("Media Details", MEDIA_DETAILS, 2020, Y1 - 240)
wp("WP Media Alt Text", "POST", "/wp-json/wp/v2/media/{{ $json.id }}", 2240, Y1 - 240,
   body_expr="={{ JSON.stringify($json.body) }}", fail_ok=True)
code("Attach Media", ATTACH_MEDIA, 2460, Y1)
code("Build WP Post", BUILD_WP_POST, 2680, Y1)
wp("WP Create Draft", "POST", "/wp-json/wp/v2/posts", 2900, Y1, body_expr="={{ JSON.stringify($json.post) }}")
# CSPRNG ids: the Crypto node's generate action uses crypto.randomBytes, which a Code
# node cannot reach without NODE_FUNCTION_ALLOW_BUILTIN.
NONCE = {"action": "generate", "dataPropertyName": "nonce", "encodingType": "hex", "stringLength": 32}
node("Approval Nonce", "n8n-nodes-base.crypto", 1, NONCE, 3010, Y1 + 160)
code("Approval Data", APPROVAL_DATA, 3120, Y1)
# One signature per action, so an Approve link cannot be used to reject and vice versa.
for _name, _action, _x, _y in (("Sign Approval", "approve", 3340, Y1), ("Sign Rejection", "reject", 3450, Y1 + 160)):
    node(_name, "n8n-nodes-base.crypto", 1, {
        "action": "hmac", "type": "SHA256", "value": "={{ $json.signPayload }}:" + _action,
        "dataPropertyName": "sig" + _action.capitalize(),
        "secret": "={{ $('Config').first().json.approvalSecret }}", "encoding": "hex"}, _x, _y)
sheet("Mark Draft Created", "update", "sheetName", 3560, Y1, match="row_number")
code("Audit Fields", AUDIT_FIELDS, 3780, Y1)
sheet("Append Audit Log", "append", "auditSheet", 4000, Y1)
code("Discord Card", DISCORD_CARD, 4220, Y1)
node("Send Approval Card", "n8n-nodes-base.httpRequest", 4.2, {
    "method": "POST", "url": "={{ $('Config').first().json.discordWebhookUrl }}",
    "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.discord) }}",
    "options": {"timeout": 30000}}, 4440, Y1, retryOnFail=True, maxTries=3, waitBetweenTries=3000)
code("Completed Fields", COMPLETED_FIELDS, 4660, Y1)
sheet("Mark Completed", "update", "sheetName", 4880, Y1, match="row_number")

# the approval secret lives in Config as well (needed for signing)
for n in nodes:
    if n["name"] == "Config":
        n["parameters"]["assignments"]["assignments"].append(
            {"id": str(uuid.uuid4()), "name": "approvalSecret", "value": "CHANGE_ME_to_a_long_random_string", "type": "string"})

chain("Daily 09:00", "Config")
chain("Run manually", "Config")
chain("Config", "Read Sheet Rows", "Select & Validate Rows", "Valid?")
link("Valid?", "Loop Over Rows", 0)
link("Valid?", "Invalid Row Fields", 1)
chain("Invalid Row Fields", "Mark Row Failed")
link("Loop Over Rows", "Processing Fields", 1)            # output 1 = loop, output 0 = done
chain("Processing Fields", "Mark Processing", "WP Related Posts", "Build Outline Request", "LLM: Outline",
      "Build Draft Request", "LLM: Draft", "SEO Optimise", "Build Humanize Request", "LLM: Humanize",
      "Apply Rewrites", "Build Judge Request", "LLM: Quality Judge", "Score Quality", "Revise?")
link("Revise?", "Build Revision Request", 0)
link("Revise?", "Build Social Request", 1)
chain("Build Revision Request", "LLM: Revise", "Parse Revision", "Build Humanize Request")   # revision loop
chain("Build Social Request", "LLM: Social Posts", "Parse Social", "Mark Content Generated", "Build Image Request",
      "Featured Image?")
link("Featured Image?", "LLM: Featured Image", 0)
link("Featured Image?", "Attach Media", 1)
chain("LLM: Featured Image", "Decode Image", "Has Image?")
link("Has Image?", "WP Upload Media", 0)
link("Has Image?", "Attach Media", 1)
chain("WP Upload Media", "Media Details", "WP Media Alt Text", "Attach Media")
chain("Attach Media", "Build WP Post", "WP Create Draft", "Approval Nonce", "Approval Data", "Sign Approval", "Sign Rejection", "Mark Draft Created",
      "Audit Fields", "Append Audit Log", "Discord Card", "Send Approval Card", "Completed Fields", "Mark Completed",
      "Loop Over Rows")

# --------------------------------------------------------------------------- approval branch (same workflow)
YA = 1150
sticky("Note: Approval", "## Approval links\nThe Discord card links to **GET /webhook/blog-approval**, which shows a form. The card has separate Approve and Reject links; the action is signed, so each link does only one thing. Only the form's POST acts, so link previews can never approve a post. The POST needs a valid signature (crypto.timingSafeEqual), an unexpired link (**approvalTtlHours** in Config) and a passcode from **approvers** in Approval Config: `Name=scrypt$<salt>$<key>` entries from tools/approver_hash.py, comma separated. Only the first **maxPasscodeAttempts** submissions per link (logged in Approval_Attempts) are checked. The decision is recorded under the approver's name.",
       -400, YA - 340, 520, 280, 6)
node("Approval Link (GET)", "n8n-nodes-base.webhook", 2, {"httpMethod": "GET", "path": "blog-approval",
     "responseMode": "responseNode", "options": {}}, -400, YA, webhookId=str(uuid.uuid4()))
code("Confirm Page", CONFIRM_PAGE, -180, YA)
RESPOND_HTML = {"respondWith": "text", "responseBody": "={{ $json.html }}", "options": {
    "responseHeaders": {"entries": [{"name": "Content-Type", "value": "text/html; charset=utf-8"}]}}}
node("Show Form", "n8n-nodes-base.respondToWebhook", 1.1, RESPOND_HTML, 40, YA)
node("Approval Decision (POST)", "n8n-nodes-base.webhook", 2, {"httpMethod": "POST", "path": "blog-approval",
     "responseMode": "responseNode", "options": {}}, -400, YA + 220, webhookId=str(uuid.uuid4()))
APPROVAL_CFG = [("sheetId", "YOUR_GOOGLE_SHEET_ID"), ("sheetName", "Sheet1"), ("auditSheet", "Audit_Log"),
                ("wpSiteUrl", "https://your-site.com"), ("approvalSecret", "CHANGE_ME_to_a_long_random_string"),
                # "Name=scrypt$<salt hex>$<key hex>" (tools/approver_hash.py), comma separated.
                # Empty = nobody can approve.
                ("approvers", ""),
                # Passcode submissions checked per approval link; later ones are refused.
                ("maxPasscodeAttempts", 5),
                # Append-only log of passcode submissions (approval_id, attempt_id, attempted_at).
                ("attemptsSheet", "Approval_Attempts"),
                # Append-only decision ledger (approval_id, claim_id, action, decided_by, claimed_at).
                ("ledgerSheet", "Approval_Ledger")]
ac = cfg_assign(APPROVAL_CFG)
ac["includeOtherFields"] = True
node("Approval Config", "n8n-nodes-base.set", 3.4, ac, -180, YA + 220)
node("Verify Signature", "n8n-nodes-base.crypto", 1, {
    "action": "hmac", "type": "SHA256",
    "value": "={{ $json.body.approval_id }}:{{ $json.body.post_id }}:{{ $json.body.row }}:{{ $json.body.exp }}:{{ $json.body.action }}",
    "dataPropertyName": "expected", "secret": "={{ $json.approvalSecret }}", "encoding": "hex"}, 40, YA + 220)
code("Check Link", CHECK_LINK, 150, YA + 400)
node("Link OK?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.valid }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 260, YA + 560)
node("Attempt Nonce", "n8n-nodes-base.crypto", 1, NONCE, -180, YA + 700)
code("Attempt Fields", ATTEMPT_FIELDS, 40, YA + 700)
sheet("Append Attempt", "append", "attemptsSheet", 260, YA + 700, cfg_node="Approval Config",
      params={"options": {"useAppend": True, "cellFormat": "RAW", "handlingExtraData": "insertInNewColumn"}})
sheet("Read Attempts", "read", "attemptsSheet", 480, YA + 700, cfg_node="Approval Config", alwaysOutputData=True,
      params={"filtersUI": {"values": [{"lookupColumn": "approval_id",
                                        "lookupValue": "={{ $('Attempt Fields').first().json.approval_id }}"}]},
              "options": {"returnFirstMatch": False}})
# Read Attempts outputs one item per row: read the audit row once, not once per attempt.
sheet("Find Audit Row", "read", "auditSheet", 260, YA + 220, cfg_node="Approval Config", alwaysOutputData=True,
      executeOnce=True,
      params={"filtersUI": {"values": [{"lookupColumn": "approval_id",
                                        "lookupValue": "={{ $('Verify Signature').first().json.body.approval_id }}"}]}})
code("Check Approval", CHECK_APPROVAL, 480, YA + 220)
node("Valid Request?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.valid }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 700, YA + 220)
node("Claim Nonce", "n8n-nodes-base.crypto", 1, NONCE, 810, YA + 40)
code("Claim Fields", CLAIM_FIELDS, 920, YA + 140)
sheet("Append Claim", "append", "ledgerSheet", 1140, YA + 140, cfg_node="Approval Config",
      params={"options": {"useAppend": True, "cellFormat": "RAW", "handlingExtraData": "insertInNewColumn"}})
sheet("Read Claims", "read", "ledgerSheet", 1360, YA + 140, cfg_node="Approval Config", alwaysOutputData=True,
      params={"filtersUI": {"values": [{"lookupColumn": "approval_id",
                                        "lookupValue": "={{ $('Claim Fields').first().json.approval_id }}"}]},
              "options": {"returnFirstMatch": False}})
code("Resolve Decision", RESOLVE_DECISION, 1580, YA + 140)
node("Decision Confirmed?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.ok }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 1800, YA + 140)
node("Approve?", "n8n-nodes-base.if", 2.2, {"conditions": {
    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
    "conditions": [{"id": str(uuid.uuid4()), "leftValue": "={{ $json.approve }}", "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
    "combinator": "and"}, "options": {}}, 2020, YA + 60)
code("Intent Fields", INTENT_FIELDS, 2240, YA - 40)
sheet("Mark Publishing", "update", "auditSheet", 2460, YA - 40, match="approval_id", cfg_node="Approval Config")
WP_POST_URL = ("={{ $('Approval Config').first().json.wpSiteUrl.replace(/\\/$/, '') }}"
               "/wp-json/wp/v2/posts/{{ $('Resolve Decision').first().json.post_id }}")
node("WP Publish Post", "n8n-nodes-base.httpRequest", 4.2, {
    "method": "POST", "url": WP_POST_URL,
    "authentication": "genericCredentialType", "genericAuthType": "httpBasicAuth",
    "sendBody": True, "specifyBody": "json", "jsonBody": "={\"status\": \"publish\"}", "options": {"timeout": 60000}},
    2680, YA - 40, credentials=CRED_WP, retryOnFail=True, maxTries=3, waitBetweenTries=3000)
node("WP Keep Draft", "n8n-nodes-base.httpRequest", 4.2, {
    "method": "POST", "url": WP_POST_URL,
    "authentication": "genericCredentialType", "genericAuthType": "httpBasicAuth",
    "sendBody": True, "specifyBody": "json", "jsonBody": "={\"status\": \"draft\"}", "options": {"timeout": 60000}},
    2680, YA + 160, credentials=CRED_WP, retryOnFail=True, maxTries=3, waitBetweenTries=3000)
code("Decision Fields", DECISION_FIELDS, 2900, YA + 60)
sheet("Record Decision", "update", "sheetName", 3120, YA + 60, match="row_number", cfg_node="Approval Config")
code("Audit Decision Fields", AUDIT_DECISION_FIELDS, 3340, YA + 60)
sheet("Update Audit Log", "update", "auditSheet", 3560, YA + 60, match="approval_id", cfg_node="Approval Config")
node("Show Result", "n8n-nodes-base.respondToWebhook", 1.1,
     {**RESPOND_HTML, "responseBody": "={{ $('Resolve Decision').first().json.html }}"}, 3780, YA + 60)
node("Show Error", "n8n-nodes-base.respondToWebhook", 1.1,
     {**RESPOND_HTML, "options": {**RESPOND_HTML["options"], "responseCode": 403}}, 920, YA + 340)
node("Show Conflict", "n8n-nodes-base.respondToWebhook", 1.1,
     {**RESPOND_HTML, "options": {**RESPOND_HTML["options"], "responseCode": 409}}, 2020, YA + 340)

chain("Approval Link (GET)", "Confirm Page", "Show Form")
chain("Approval Decision (POST)", "Approval Config", "Verify Signature", "Check Link", "Link OK?")
link("Link OK?", "Attempt Nonce", 0)
link("Link OK?", "Show Error", 1)
chain("Attempt Nonce", "Attempt Fields", "Append Attempt", "Read Attempts", "Find Audit Row", "Check Approval", "Valid Request?")
link("Valid Request?", "Claim Nonce", 0)
link("Claim Nonce", "Claim Fields")
link("Valid Request?", "Show Error", 1)
chain("Claim Fields", "Append Claim", "Read Claims", "Resolve Decision", "Decision Confirmed?")
link("Decision Confirmed?", "Approve?", 0)
link("Decision Confirmed?", "Show Conflict", 1)
link("Approve?", "Intent Fields", 0)
link("Approve?", "WP Keep Draft", 1)
chain("Intent Fields", "Mark Publishing", "WP Publish Post", "Decision Fields")
chain("WP Keep Draft", "Decision Fields")
chain("Decision Fields", "Record Decision", "Audit Decision Fields", "Update Audit Log", "Show Result")

main = {"name": "Blog Automation - Sheet to WordPress", "nodes": nodes, "connections": conns,
        "settings": {"executionOrder": "v1", "saveManualExecutions": True, "timezone": "UTC"},
        "pinData": {}, "active": False, "tags": []}
main = keep_ids(main, OUT / "blog_automation.workflow.json")
(OUT / "blog_automation.workflow.json").write_text(json.dumps(main, indent=2, ensure_ascii=False), encoding="utf-8")

# --------------------------------------------------------------------------- error workflow
nodes, conns = [], {}
ERROR_CODE = r"""
const e = $json;
const msg = String(e.execution?.error?.message || e.trigger?.error?.message || 'unknown error').slice(0, 900);
const content = `**Blog automation failed** in node \`${e.execution?.lastNodeExecuted || '?'}\`\n${msg}\n` +
  (e.execution?.url ? `Execution: ${e.execution.url}\n` : '') +
  'The row stays in its in-progress status and is resumed on the next run (up to the attempt limit).';
return [{ json: { discord: { username: 'Blog Automation', content: content.slice(0, 1900), allowed_mentions: { parse: [] } } } }];
"""
node("Error Trigger", "n8n-nodes-base.errorTrigger", 1, {}, 0, 300)
code("Format Alert", ERROR_CODE, 220, 300)
node("Send Discord Alert", "n8n-nodes-base.httpRequest", 4.2, {
    "method": "POST", "url": "https://discord.com/api/webhooks/REPLACE/ME",
    "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.discord) }}",
    "options": {"timeout": 30000}}, 440, 300, retryOnFail=True, maxTries=3, waitBetweenTries=3000)
chain("Error Trigger", "Format Alert", "Send Discord Alert")
err = {"name": "Blog Automation - Error Alerts", "nodes": nodes, "connections": conns,
       "settings": {"executionOrder": "v1"}, "pinData": {}, "active": False, "tags": []}
err = keep_ids(err, OUT / "blog_automation_error.workflow.json")
(OUT / "blog_automation_error.workflow.json").write_text(json.dumps(err, indent=2, ensure_ascii=False), encoding="utf-8")
print("ok")
