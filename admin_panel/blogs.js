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

// A client's own view of the Blog_Library tab, as the database's check allows it.
export const sheetViewUrl = (url) =>
  (/^https:\/\/docs\.google\.com\/spreadsheets\/d\/[A-Za-z0-9_-]+(?:\/[^\s#]*)?#gid=\d+&fvid=\d+$/.test(String(url || '')) ? url : '');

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
