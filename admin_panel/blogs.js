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
