// The Blogs page: every blog of every client, grouped by client. This file holds its rules
// (stages, search, sort, grouping) so they can be tested without a browser; app.js draws it.
// Statuses come from the blog status flow in the database (blogs.status).

// Each stage is a step of the flow the team thinks in, with the statuses it covers.
// "Needs attention" cuts across them: what is waiting for a person.
export const STAGES = [
  { key: 'all', label: 'All', help: 'Every blog, newest change first within each client.' },
  { key: 'attention', label: 'Needs attention',
    help: 'Waiting for a person: drafts to review (including ones the quality gate flagged), approvals that expired, and blogs that failed.' },
  { key: 'queued', label: 'Queued', statuses: ['created'],
    help: 'Topics planned from the client\'s website and waiting to be written. Scheduled clients get them at their calendar slot; the rest as soon as the agent runs.' },
  { key: 'writing', label: 'Writing', statuses: ['generating'],
    help: 'Being written right now: outline, draft, quality check and featured image.' },
  { key: 'review', label: 'Draft & review', statuses: ['draft', 'in_review'],
    help: 'Written and saved as a draft. In review means it waits for Approve or Reject, in Discord or here.' },
  { key: 'approved', label: 'Approved & scheduled', statuses: ['approved', 'scheduled'],
    help: 'Approved, and for WordPress clients sent to their site as a draft or a scheduled post.' },
  { key: 'published', label: 'Published', statuses: ['published'], help: 'Live on the client\'s website.' },
  { key: 'stopped', label: 'Rejected & failed', statuses: ['rejected', 'failed'],
    help: 'Rejected in review, or failed while being written. A failed blog shows its error; it is retried from Discord or the command line.' },
];
const STAGE = Object.fromEntries(STAGES.map((s) => [s.key, s]));
const DONE = new Set(['published', 'rejected']);

export const needsAttention = (b) => b.status === 'failed' || b.status === 'in_review' || (Boolean(b.review_flag) && !DONE.has(b.status));

export function inStage(b, key) {
  if (key === 'all') return true;
  if (key === 'attention') return needsAttention(b);
  const s = STAGE[key];
  return Boolean(s && s.statuses && s.statuses.includes(b.status));
}

export function stageCounts(blogs) {
  return Object.fromEntries(STAGES.map((s) => [s.key, blogs.filter((b) => inStage(b, s.key)).length]));
}

// Search: title, focus keyword, other keywords, blog ID, and the client's name or ID.
export function matches(b, query, clientName = '') {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return true;
  return [b.title, b.focus_keyword, b.blog_id, b.client_id, clientName, ...(b.secondary_keywords || [])]
    .some((v) => String(v || '').toLowerCase().includes(q));
}

export const SORTS = [['changed', 'Last change, newest'], ['created', 'Created, newest'], ['title', 'Title, A to Z']];
export const lastChange = (b) => b.status_changed_at || b.created_at || '';
const KEY = { changed: lastChange, created: (b) => b.created_at || '' };

export function sortBlogs(list, by = 'changed') {
  const out = [...list];
  if (by === 'title') return out.sort((a, b) => (a.title || '').localeCompare(b.title || '', undefined, { sensitivity: 'base' }) || a.blog_id.localeCompare(b.blog_id));
  const key = KEY[by] || lastChange;
  return out.sort((a, b) => key(b).localeCompare(key(a)) || a.blog_id.localeCompare(b.blog_id));
}

// [[client, blogs], …] in client ID order. A blog whose client is not in `clients` still gets a group.
export function groupByClient(list, clients) {
  const byId = new Map(clients.map((c) => [c.client_id, c]));
  const groups = new Map();
  for (const b of list) {
    if (!groups.has(b.client_id)) groups.set(b.client_id, []);
    groups.get(b.client_id).push(b);
  }
  return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([id, blogs]) => [byId.get(id) || { client_id: id, name: id }, blogs]);
}

// The first `limit` rows across the groups, keeping each group's heading with its rows.
export function firstRows(groups, limit) {
  const out = [];
  let left = limit;
  for (const [client, blogs] of groups) {
    if (left <= 0) break;
    out.push([client, blogs.slice(0, left), blogs.length]);
    left -= blogs.length;
  }
  return out;
}

// Only links a browser should open: http(s), nothing else.
export const safeUrl = (url) => (/^https?:\/\/[^\s]+$/i.test(String(url || '')) ? url : '');

// A blog's own page: #/blog/<blog ID>. A blog ID is the client ID and the plan (tp_…) or request (req_…) ID.
export const BLOG_ID_RE = /^CL-\d{4,}-(?:tp|req)_[0-9a-f]{6,20}$/;

export const readingMinutes = (words) => (Number(words) > 0 ? Math.max(1, Math.round(Number(words) / 220)) : 0);

const norm = (s) => String(s || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
const slugOf = (s) => norm(s).replace(/ /g, '-');

// What Google shows: the checks a reviewer looks at before approving. `opening` is the article's first paragraph.
// Each check is { key, label, ok, detail }; none before the blog is written.
export function seoChecks(b, opening = '') {
  if (!b || !b.seo_title) return [];
  const kw = norm(b.focus_keyword);
  const title = String(b.seo_title);
  const meta = String(b.meta_description || '');
  const range = (n, lo, hi, what) => ({
    ok: n >= lo && n <= hi,
    detail: n < lo ? `${n} characters: short; aim for ${lo} to ${hi}` : n > hi ? `${n} characters: Google cuts ${what} past about ${hi}` : `${n} characters`,
  });
  const has = (text) => Boolean(kw) && norm(text).includes(kw);
  const out = [
    { key: 'title_length', label: 'SEO title length', ...range(title.length, 30, 60, 'titles') },
    { key: 'meta_length', label: 'Meta description length', ...range(meta.length, 120, 160, 'descriptions') },
  ];
  if (kw) {
    out.push(
      { key: 'kw_title', label: 'Focus keyword in the SEO title', ok: has(title), detail: has(title) ? 'Yes' : 'No' },
      { key: 'kw_meta', label: 'Focus keyword in the meta description', ok: has(meta), detail: has(meta) ? 'Yes' : 'No' },
      { key: 'kw_slug', label: 'Focus keyword in the URL', ok: Boolean(b.slug) && slugOf(b.slug).includes(slugOf(b.focus_keyword)),
        detail: b.slug ? `/${b.slug}/` : 'No slug' },
    );
    if (opening) out.push({ key: 'kw_opening', label: 'Focus keyword in the opening paragraph', ok: has(opening), detail: has(opening) ? 'Yes' : 'No' });
  }
  return out;
}

// Grounded research (step 8): blogs.fact_check, as the blog's page shows it. null when the blog was
// not written from research. `editedAt`: the team's last text edit, which the check did not see.
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
export const longDate = (iso) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
  return m && Number(m[2]) >= 1 && Number(m[2]) <= 12 ? `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}` : '';
};
const KIND_LABEL = { official: 'Official', trusted: 'Trusted', web: 'Web' };
const VERDICT_LABEL = {
  contradicted: 'Contradicts the source',
  outdated: 'A newer rule applies',
  misattributed: 'Credited to the wrong authority',
  superseded: 'A higher court says otherwise',
  unsupported: 'No source backs it',
};
const WRONG = ['contradicted', 'outdated', 'misattributed', 'superseded'];
const count = (n) => (Number.isInteger(n) && n >= 0 ? n : 0);

export function factCheckView(fc, editedAt = '') {
  if (!fc || typeof fc !== 'object' || (!fc.checked && !fc.error && !(Array.isArray(fc.sources) && fc.sources.length))) return null;
  const sources = (Array.isArray(fc.sources) ? fc.sources : []).filter((s) => s && typeof s.id === 'string').map((s) => ({
    id: s.id,
    name: String(s.title || s.domain || s.url || s.id),
    domain: String(s.domain || ''),
    url: safeUrl(s.url),
    when: s.updated ? `Updated ${longDate(s.updated)}` : s.published ? longDate(s.published) : 'No date shown',
    read: longDate(s.fetched),
    kind: KIND_LABEL[s.kind] || 'Web',
    official: s.kind === 'official',
    cited: s.cited === true,
  }));
  const flagged = (Array.isArray(fc.flagged) ? fc.flagged : []).filter((c) => c && typeof c.claim === 'string').map((c) => ({
    claim: c.claim,
    verdict: WRONG.includes(c.verdict) ? c.verdict : 'unsupported',
    label: `${VERDICT_LABEL[c.verdict] || VERDICT_LABEL.unsupported}${c.legal ? ' · legal' : ''}`,
    source: typeof c.source_id === 'string' ? c.source_id : '',
    says: String(c.note || c.evidence || ''),
  }));
  const n = {
    supported: count(fc.supported), unsupported: count(fc.unsupported), contradicted: count(fc.contradicted),
    outdated: count(fc.outdated), misattributed: count(fc.misattributed), superseded: count(fc.superseded),
  };
  const legalGaps = flagged.filter((c) => c.verdict === 'unsupported' && c.label.endsWith('legal')).length;
  let tone = 'is-success';
  let headline = `All ${n.supported} checked claims match the sources`;
  if (!fc.checked) {
    tone = 'is-danger';
    headline = 'The fact check did not run';
  } else if (n.contradicted) {
    tone = 'is-danger';
    headline = `${n.contradicted} claim${n.contradicted === 1 ? '' : 's'} contradict${n.contradicted === 1 ? 's' : ''} the sources`;
  } else if (n.outdated) {
    tone = 'is-danger';
    headline = `${n.outdated} claim${n.outdated === 1 ? ' states a rule' : 's state rules'} the sources say ${n.outdated === 1 ? 'was' : 'were'} replaced`;
  } else if (n.superseded) {
    tone = 'is-danger';
    headline = `${n.superseded} claim${n.superseded === 1 ? ' follows' : 's follow'} a source a higher court overrides`;
  } else if (n.misattributed) {
    tone = 'is-danger';
    headline = `${n.misattributed} claim${n.misattributed === 1 ? ' credits a rule' : 's credit rules'} to the wrong authority`;
  } else if (n.unsupported) {
    tone = 'is-warning';
    headline = `${n.unsupported} claim${n.unsupported === 1 ? ' has' : 's have'} no source behind ${n.unsupported === 1 ? 'it' : 'them'}`;
  }
  const notes = [];
  if (!fc.checked && fc.error) notes.push(`Reason: ${fc.error}`);
  if (fc.sensitive && legalGaps) notes.push('A legal or government topic: every legal claim needs a source before this is approved.');
  if (typeof fc.stale === 'string' && fc.stale) notes.push(fc.stale);
  const unchecked = (Array.isArray(fc.unchecked) ? fc.unchecked : []).filter((s) => typeof s === 'string' && s);
  if (unchecked.length) {
    notes.push(`Not checked, please check by hand: ${unchecked.slice(0, 5).map((s) => `“${s}”`).join(' ')}`
      + (unchecked.length > 5 ? ` and ${unchecked.length - 5} more.` : ''));
  }
  if (fc.flagged_cut) notes.push('Some flagged claims are left out here; the full list is in the Discord report.');
  if (Array.isArray(fc.rewrite_changes) && fc.rewrite_changes.length) {
    notes.push('A humanizer pass changed facts or links, so it was undone.');
  }
  const checkedAt = typeof fc.checked_at === 'string' ? fc.checked_at : '';
  if (editedAt && checkedAt && Date.parse(editedAt) > Date.parse(checkedAt)) {
    notes.push('The article was edited after this check; the edits were not checked.');
  }
  return {
    tone, headline, notes, sources, flagged,
    counts: n,
    summary: fc.checked
      ? `${n.supported} supported · ${n.unsupported} unsupported · ${n.contradicted} contradicted`
        + ['outdated', 'misattributed', 'superseded'].filter((v) => n[v]).map((v) => ` · ${n[v]} ${v}`).join('')
      : '',
    categories: Array.isArray(fc.categories) ? fc.categories.filter((x) => typeof x === 'string') : [],
    sensitive: fc.sensitive === true,
    checkedAt,
  };
}
