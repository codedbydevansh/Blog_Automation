// SEO audits in the panel: the audit types, the history list's filters in the address bar,
// the page-URL check and the report's file name. No DOM here, so tests/audits.test.mjs can
// check it. The database checks the URL again (seo_audit_url_problem in
// supabase/migrations/20270110000000_seo_audits.sql); keep the two in step.

export const AUDIT_TYPES = [
  { key: 'full', label: 'Full site audit', short: 'Full site', help: 'The whole website, with a prioritised action plan.' },
  { key: 'page', label: 'Single page', short: 'Page', help: 'One page in depth. Give the address of a page on the client\'s website.' },
  { key: 'geo', label: 'GEO', short: 'GEO', help: 'How ready the site is for AI search: ChatGPT, Perplexity and Google AI Overviews.' },
  { key: 'schema', label: 'Schema', short: 'Schema', help: 'Checks the structured data and writes the JSON-LD to add.' },
  { key: 'local', label: 'Local SEO', short: 'Local SEO', help: 'Local search, the Google Business Profile, name/address/phone and reviews.' },
];
// About how long each audit type usually runs, in minutes, for the progress bar (GitHub #46).
// From the live runs (docs/seo-audit.md, "Sample runs, time and cost"), rounded up.
export const AUDIT_USUAL_MIN = { full: 5, page: 2, geo: 3, schema: 3, local: 2 };
export const TYPE_LABEL = Object.fromEntries(AUDIT_TYPES.map((t) => [t.key, t.label]));
export const TYPE_SHORT = Object.fromEntries(AUDIT_TYPES.map((t) => [t.key, t.short]));
export const AUDIT_STATUS = { queued: 'Queued', running: 'Running', completed: 'Completed', failed: 'Failed', cancelled: 'Cancelled' };
export const OPEN_STATUS = new Set(['queued', 'running']);
export const SEVERITIES = ['Critical', 'High', 'Medium', 'Low'];
// The AuditType part of the PDF's file name (src/seo_report.py TYPE_FILE agrees).
export const TYPE_FILE = { full: 'FullSite', page: 'Page', geo: 'GEO', schema: 'Schema', local: 'LocalSEO' };
export const PAGE_SIZE = 25;
export const SORT_KEYS = ['created_at', 'health_score', 'client', 'type', 'status', 'target_url', 'run_by'];

const host = (url) => {
  const m = /^[A-Za-z][A-Za-z0-9+.-]*:\/\/([^/?#]*)/.exec(String(url || ''));
  return m ? m[1].toLowerCase() : '';
};

// '' when `url` may be audited for a client whose website is `site`, else why not.
export function pageUrlProblem(url, site) {
  const v = String(url || '').trim();
  if (!v) return 'Give the address of the page to audit.';
  if (v.length > 500) return 'That address is too long.';
  if (/[\s\u0000-\u001f\u007f]/.test(v)) return 'The address must not contain spaces.';
  if (!/^https?:\/\//i.test(v)) return 'The address must start with https:// (or http://).';
  const auth = host(v);
  if (!auth) return 'The address must name a website.';
  if (auth.includes('@')) return 'The address must not contain a user name or password.';
  if (auth.includes(':') || auth.includes('[')) return 'The address must not name a port or an IP address.';
  const h = auth.replace(/\.+$/, '').replace(/^www\./, '');
  if (/^[0-9.]+$/.test(h) || h === 'localhost' || /\.(localhost|local|internal|lan|home|corp)$/.test(h) || !h.includes('.')) {
    return 'The address must be a public website, not an IP address or a local name.';
  }
  const s = host(site).replace(/^www\./, '');
  if (!s) return 'This client has no website address.';
  if (h !== s && !h.endsWith(`.${s}`)) return `That page is not on the client's website (${s}).`;
  return '';
}

export const scoreTone = (score) => (typeof score !== 'number' ? 'none' : score >= 80 ? 'good' : score >= 60 ? 'ok' : score >= 40 ? 'poor' : 'bad');

export function severityCounts(findings) {
  const out = Object.fromEntries(SEVERITIES.map((s) => [s, 0]));
  for (const f of findings || []) if (f && out[f.severity] !== undefined) out[f.severity] += 1;
  return out;
}

// [[severity, items]] for the severities that have items, most severe first.
export function bySeverity(items) {
  return SEVERITIES.map((s) => [s, (items || []).filter((x) => x && x.severity === s)]).filter(([, list]) => list.length);
}

export function sortFindings(findings) {
  const rank = (f) => { const i = SEVERITIES.indexOf(f && f.severity); return i < 0 ? 9 : i; };
  return [...(findings || [])].filter((f) => f && typeof f === 'object').sort((a, b) => rank(a) - rank(b));
}

const filePart = (text) => String(text || '').replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 60) || 'Client';

// Client_AuditType_YYYY-MM-DD.pdf, from the day the audit finished (else started), in UTC as the PDF says.
export function reportFilename(clientName, type, audit) {
  const when = new Date((audit && (audit.finished_at || audit.created_at)) || Date.now());
  const day = Number.isNaN(when.getTime()) ? new Date().toISOString().slice(0, 10) : when.toISOString().slice(0, 10);
  return `${filePart(clientName)}_${TYPE_FILE[type] || 'Audit'}_${day}.pdf`;
}

// JSON-LD as the model wrote it, laid out; left as it was when it does not parse.
export function prettyJson(text) {
  try { return JSON.stringify(JSON.parse(String(text)), null, 2); } catch { return String(text || ''); }
}

const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
export const DEFAULT_FILTERS = { client: '', type: '', status: '', from: '', to: '', q: '', sort: 'created_at', desc: true, page: 1 };

// The history list's filters, read from the part of the address after "?".
export function readFilters(params) {
  const p = params instanceof URLSearchParams ? params : new URLSearchParams(String(params || ''));
  const pick = (k, ok) => { const v = (p.get(k) || '').trim(); return ok(v) ? v : DEFAULT_FILTERS[k]; };
  const page = Number.parseInt(p.get('page') || '1', 10);
  return {
    client: pick('client', (v) => /^CL-\d{4,}$/.test(v)),
    type: pick('type', (v) => v in TYPE_LABEL),
    status: pick('status', (v) => v in AUDIT_STATUS),
    from: pick('from', (v) => DAY_RE.test(v)),
    to: pick('to', (v) => DAY_RE.test(v)),
    q: (p.get('q') || '').slice(0, 100),
    sort: pick('sort', (v) => SORT_KEYS.includes(v)),
    desc: p.get('dir') !== 'asc',
    page: Number.isInteger(page) && page > 0 && page < 100000 ? page : 1,
  };
}

// ...and written back, leaving out what is at its default.
export function writeFilters(f) {
  const p = new URLSearchParams();
  for (const k of ['client', 'type', 'status', 'from', 'to', 'q']) if (f[k]) p.set(k, f[k]);
  if (f.sort && f.sort !== 'created_at') p.set('sort', f.sort);
  if (f.desc === false) p.set('dir', 'asc');
  if (f.page > 1) p.set('page', String(f.page));
  return p.toString();
}

// The arguments of list_seo_audits(). Dates are whole days in the viewer's time zone; "to" includes its day.
export function listArgs(f, pageSize = PAGE_SIZE) {
  const day = (v, plus = 0) => {
    if (!DAY_RE.test(v || '')) return null;
    const [y, m, d] = v.split('-').map(Number);
    return new Date(y, m - 1, d + plus).toISOString();
  };
  return {
    p_client_id: f.client || '', p_type: f.type || '', p_status: f.status || '',
    p_from: day(f.from), p_to: day(f.to, 1), p_q: (f.q || '').trim(),
    p_sort: SORT_KEYS.includes(f.sort) ? f.sort : 'created_at', p_desc: f.desc !== false,
    p_limit: pageSize, p_offset: (Math.max(1, f.page || 1) - 1) * pageSize,
  };
}

export const pageCount = (total, pageSize = PAGE_SIZE) => Math.max(1, Math.ceil((Number(total) || 0) / pageSize));
