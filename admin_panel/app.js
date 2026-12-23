// Blog Agent Admin: the client registry.
//
// Everything here runs in the browser with the public anon key. Access is
// enforced by Supabase Row Level Security (supabase/migrations/), not by this
// file: hiding a button is convenience, the database is the gate.
//
// Data is always rendered as text (h() below); innerHTML is never used.

import { ICONS } from './icons.js?v=20261218s';   // bump with a new icon: browsers keep modules cached
import { normalizeLogoUrl, normalizeSiteUrl, splitList } from './urls.js';
import { DEFAULT_ZONE, calendarWindow, editable, groupByDay, localParts, slotLabel, zonedToUtc } from './calendar.js';
import { ALERT_KIND, COUNT_COLUMNS, frequency, sortAlerts, total, track } from './overview.js';
import { ATTEMPT_LABEL, AUDIT_LABEL, ROLES, ROLE_HELP, ROLE_LABEL, can as hasPerm, teamMoves } from './roles.js';
import { BLOG_ID_RE, SORTS, STAGES, factCheckView, firstRows, groupByClient, inStage, lastChange, matches, readingMinutes, safeUrl, seoChecks,
  sortBlogs, stageCounts } from './blogs.js?v=20261223a';   // bump with a change: browsers keep modules cached
import { META_BEST, META_MAX, TITLE_MAX, cleanArticle, plainText, textLock, wordCount } from './article.js';
import { AUDIT_STATUS, AUDIT_TYPES, AUDIT_USUAL_MIN, DEFAULT_FILTERS, OPEN_STATUS, PAGE_SIZE, SEVERITIES, TYPE_LABEL, bySeverity, listArgs, pageCount,
  pageUrlProblem, prettyJson, readFilters, reportFilename, scoreTone, severityCounts, sortFindings, writeFilters } from './audits.js?v=20261219b';

const cfg = window.ADMIN_CONFIG || {};
const PLATFORMS = [
  ['wordpress', 'WordPress'], ['webflow', 'Webflow'], ['shopify', 'Shopify'], ['custom', 'Custom'], ['other', 'Other'],
];
const PLATFORM_LABEL = Object.fromEntries(PLATFORMS);
const LOGO_BUCKET = 'client-logos';
const LOGO_TYPES = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp' };
const MAX_LOGO_BYTES = 5 * 1024 * 1024;
const MIN_PASSWORD = 12;
const WEEKDAYS = [[1, 'Mon'], [2, 'Tue'], [3, 'Wed'], [4, 'Thu'], [5, 'Fri'], [6, 'Sat'], [7, 'Sun']];
const COMMON_ZONES = ['Asia/Kolkata', 'UTC', 'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Chicago',
  'America/Los_Angeles', 'Asia/Dubai', 'Asia/Singapore', 'Australia/Sydney'];
const SLOT_LABEL = { planned: 'Planned', claimed: 'Generating', filled: 'Filled', failed: 'Failed', missed: 'Missed', skipped: 'Skipped' };
// Blog status flow (TK-1525). The database decides which moves are allowed (blog_status_transitions,
// move_blog_status); this list only names them.
const BLOG_STATUS = { created: 'Created', generating: 'Generating', draft: 'Draft', in_review: 'In Review', approved: 'Approved',
  scheduled: 'Scheduled', published: 'Published', rejected: 'Rejected', failed: 'Failed' };
// The colour of each status; `is-live` pulses the dot.
const STATUS_TONE = { active: 'is-success is-live', paused: 'is-warning', generating: 'is-info', in_review: 'is-info', approved: 'is-info', scheduled: 'is-info is-live',
  published: 'is-success', rejected: 'is-danger', failed: 'is-danger', claimed: 'is-info', filled: 'is-success', missed: 'is-warning' };
const REVIEW_FLAG = { needs_review: 'Needs review (quality gate)', expired: 'Approval expired' };
const MOVE_LABEL = { approved: 'Approve', rejected: 'Reject', scheduled: 'Schedule', published: 'Mark published', in_review: 'Back to review' };
const SAME_LABEL = { published: 'Correct the live URL', scheduled: 'Change the scheduled time' };

const validZone = (tz) => { try { new Intl.DateTimeFormat('en', { timeZone: tz }); return true; } catch { return false; } };
function describeSchedule(s) {
  if (!s || !s.enabled) return 'Not scheduled: planned topics are generated as soon as they are queued.';
  const days = (s.days || []).map((d) => WEEKDAYS[d - 1][1]).join(', ');
  return `${s.blogs_per_period} a ${s.period}${days ? ` on ${days}` : ''} at ${String(s.time_of_day || '').slice(0, 5)} ${s.timezone}`
    + (s.start_date ? `, from ${s.start_date}` : '');
}
// Mirrors the database checks in supabase/migrations/20261212000000_client_schedules.sql.
function scheduleProblem({ period, count, days, tz }) {
  const max = period === 'week' ? 7 : 31;
  if (!Number.isInteger(count) || count < 1 || count > max) return ['sched_count', `A whole number from 1 to ${max}.`];
  if (period === 'week' && days.length && days.length !== count) return ['sched_days', `Pick ${count} day${count === 1 ? '' : 's'}, or none to spread them evenly.`];
  if (period === 'month' && days.length && count > 4 * days.length) return ['sched_days', `${days.length} weekday${days.length === 1 ? '' : 's'} fit at most ${4 * days.length} blogs a month. Pick more days or none.`];
  if (!validZone(tz)) return ['sched_tz', 'Unknown time zone. Use a name like Asia/Kolkata.'];
  return null;
}

// Read before supabase-js consumes the URL: an invite or recovery link must end in "set a password".
const landing = new URLSearchParams(location.hash.replace(/^#/, ''));
const state = {
  needPassword: ['invite', 'recovery'].includes(landing.get('type')),
  linkError: landing.get('error_description') || '',
  role: undefined,     // 'admin' | 'manager' | 'contributor' | 'viewer' | null (not on the team or deactivated)
  perms: new Set(),    // the signed-in user's permission keys (my_access); the database checks them again
  deactivated: false,
  email: '',
  userId: '',         // who the page was drawn for (a re-reported sign-in of the same person changes nothing)
  filters: { q: '', status: 'all', platform: '' },
  calendarWeeks: 4,
  blogFilters: { q: '', stage: 'all', sort: 'changed' },
  blogView: null,   // 'list' or 'cards': read from localStorage on the first visit
  overviewPeriod: 'week',
  auditsBack: null,   // where an audit's page goes back to: the history with its filters, or the client
};
let sb = null;
const app = document.getElementById('app');
// Can the signed-in user do this? Only decides what to show: every write is checked again in Supabase.
const can = (key) => hasPerm(state.perms, key);

// ---------------------------------------------------------------------------
// Tiny DOM helpers
// ---------------------------------------------------------------------------
// No `style` props: the Content-Security-Policy in index.html blocks inline styles, so they belong in styles.css.
function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  return addKids(el, children);
}

// Children the way h() takes them: null, undefined and false are skipped. The DOM's own
// replaceChildren()/append() would write them out as the text "null" / "undefined".
function addKids(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// Replace an element's content, skipping empty values like h(). Use this, not fill(el, ...).
function fill(el, ...children) {
  el.replaceChildren();
  return addKids(el, children);
}
const svg = (tag, attrs, ...children) => {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  el.append(...children);
  return el;
};
// Always decorative: the control it sits in has the name.
// An unknown name (say, a browser still holding an older icons.js) draws an empty icon rather than breaking the page.
const icon = (name) => svg('svg', { class: 'icon', viewBox: '0 0 24 24', 'aria-hidden': 'true' }, ...(ICONS[name] || []).map(([tag, attrs]) => svg(tag, attrs)));

// The Synapse mark, as drawn on synapsetechsolution.com (its header's #i-logo symbol):
// a blue core ringed by an arc of dots, and a small violet planet trailed by dots.
const BRAND_ARC = [[60.5, 60.4, 3.2], [58, 46, 4.4], [60.5, 31.6, 5], [67.8, 19, 5], [79, 9.6, 4.6], [92.7, 4.6, 4.1],
  [107.3, 4.6, 3.6], [121, 9.6, 3], [132.2, 19, 2.4], [139.5, 31.6, 1.8]];
const BRAND_TRAIL = [[9, 42, 1.7], [8, 56, 2], [15, 68, 2.4], [28, 73, 2.9], [41, 67, 3.2], [12, 30, 1.3]];
function brand() {
  const dots = (list) => list.map(([cx, cy, r]) => svg('circle', { cx, cy, r }));
  const mark = svg('svg', { class: 'brand-mark', viewBox: '0 0 150 80', 'aria-hidden': 'true' },
    svg('defs', {},
      svg('linearGradient', { id: 'brand-dots', x1: '0', x2: '1', y1: '1', y2: '0' },
        svg('stop', { offset: '0', 'stop-color': '#7b4fd8' }), svg('stop', { offset: '1', 'stop-color': '#3a74f2' })),
      svg('radialGradient', { id: 'brand-core', cx: '.38', cy: '.32', r: '.8' },
        svg('stop', { offset: '0', 'stop-color': '#2f86ff' }), svg('stop', { offset: '1', 'stop-color': '#0f55e6' }))),
    svg('circle', { cx: 100, cy: 46, r: 29, fill: 'url(#brand-core)' }),
    svg('g', { fill: 'url(#brand-dots)' }, ...dots(BRAND_ARC)),
    svg('circle', { cx: 26, cy: 50, r: 12, fill: '#7b4fd8' }),
    svg('g', { fill: '#6d52dc' }, ...dots(BRAND_TRAIL)));
  return h('div', { class: 'brand' }, mark, h('span', { class: 'brand-name sidebar-text' }, h('span', {}, 'SYNAPSE'), h('small', {}, 'Blog Agent')));
}

const root = document.documentElement;
const media = (query) => Boolean(window.matchMedia && window.matchMedia(query).matches);
const store = (key, value) => { try { if (value) window.localStorage.setItem(key, value); else window.localStorage.removeItem(key); } catch { /* lasts until reload */ } };

// Theme: the system's until someone picks the other one; picking the system's own again goes back to following it.
// boot.js applies the stored choice before the first paint. Keep the rules in step with styles/tokens.css.
const systemTheme = () => (media('(prefers-color-scheme: light)') ? 'light' : 'dark');
function themeButton() {
  const btn = h('button', { type: 'button', class: 'btn btn-ghost btn-icon' }, h('span', { class: 'theme-icons' }, icon('sun'), icon('moon')));
  const now = () => root.dataset.theme || systemTheme();
  const draw = () => {
    const label = `Switch to ${now() === 'dark' ? 'light' : 'dark'} theme`;
    btn.dataset.mode = now(); btn.dataset.tip = label; btn.setAttribute('aria-label', label);
  };
  btn.addEventListener('click', () => {
    const next = now() === 'dark' ? 'light' : 'dark';
    if (next === systemTheme()) delete root.dataset.theme; else root.dataset.theme = next;
    store('blog-admin-theme', root.dataset.theme);
    draw();
  });
  draw();
  return btn;
}

// Take something away once its exit animation, if it has one, is over.
function whenStill(el, then) {
  const running = el.getAnimations ? el.getAnimations({ subtree: true }) : [];
  if (running.length) Promise.allSettled(running.map((a) => a.finished)).then(then); else then();
}
function closeDialog(dlg, value) {
  if (dlg.open && dlg.close) dlg.close(value);
  whenStill(dlg, () => dlg.remove());
}

// Every screen goes through here. `view` is a node (signed out) or a function that draws the shell.
// A new page slides in, names the tab and takes the focus: `focusOn` if given, else its heading, so
// keyboard and screen-reader users land on it. Redrawing the same page keeps the place and the focus.
const shown = { path: null, shell: false, arriving: false };
let turn = 0;
function render(view, focusOn) {
  const mine = ++turn;
  const isShell = typeof view === 'function';
  const moved = location.hash !== shown.path;
  const slide = moved && isShell && shown.shell && document.startViewTransition && !media('(prefers-reduced-motion: reduce)');
  Object.assign(shown, { path: location.hash, shell: isShell, arriving: shown.arriving || moved });
  const draw = () => {
    if (mine !== turn) return;   // something newer was drawn while the transition was starting
    app.querySelectorAll('dialog').forEach((d) => closeDialog(d));
    const held = document.activeElement && document.activeElement.id;
    const node = isShell ? view() : view;
    if (node !== app.firstElementChild) fill(app, node);
    if (moved) window.scrollTo(0, 0);
    if (app.querySelector('main[aria-busy="true"]')) return;
    if (isShell && shown.arriving && !slide) {
      const main = app.querySelector('main');
      main.classList.add('is-entering');
      setTimeout(() => main.classList.remove('is-entering'), 900);
    }
    const h1 = app.querySelector('h1');
    document.title = `${h1.textContent} · Blog Agent Admin`;
    h1.tabIndex = -1;
    if (focusOn) focusOn.focus();
    else if (shown.arriving) h1.focus({ preventScroll: true });
    else if (document.activeElement === document.body) (document.getElementById(held) || h1).focus({ preventScroll: true });
    shown.arriving = false;
  };
  if (!slide) { draw(); return Promise.resolve(); }
  const transition = document.startViewTransition(draw);
  transition.ready.catch(() => {});      // skipped by a newer one: the page is still drawn
  transition.finished.catch(() => {});
  return transition.updateCallbackDone;
}
const go = (path) => { if (location.hash !== `#${path}`) location.hash = path; else route(); };
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '');

const toasts = h('div', { class: 'toasts', role: 'status' });   // in the page from the start, so additions are announced
document.body.append(toasts);
function toast(message, kind = 'ok') {
  toasts.querySelectorAll('.toast').forEach((t) => t.remove());
  const bad = kind === 'error';
  const leave = () => { t.classList.add('is-leaving'); whenStill(t, () => t.remove()); };
  const t = h('div', { class: `toast ${bad ? 'is-danger' : 'is-success'}`, role: bad ? 'alert' : null }, icon(bad ? 'error' : 'test'), h('span', {}, message),
    h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm', 'aria-label': 'Dismiss', onclick: leave }, icon('close')));
  toasts.append(t);
  setTimeout(leave, bad ? 9000 : 4000);
}

function friendly(error) {
  if (!error) return 'Something went wrong.';
  const code = error.code || '';
  const msg = error.message || String(error);
  if (code === '23505') return 'A client with this website already exists. Search the list for it instead.';
  if (code === '23503') return 'This client still has blogs or topic plans on record. Pause it, then use Delete to remove it with all its data.';
  if (code === '23514') {
    if (/^Approval: /.test(msg)) { const m = msg.replace(/^Approval: /, ''); return `${m.charAt(0).toUpperCase()}${m.slice(1)}.`; }
    if (/^Calendar: /.test(msg)) { const m = msg.replace(/^Calendar: /, ''); return m.charAt(0).toUpperCase() + m.slice(1); }
    if (/blog status|live URL|scheduled blog|date and time/.test(msg)) return msg.charAt(0).toUpperCase() + msg.slice(1) + '.';
    if (/^WordPress login: /.test(msg)) { const m = msg.replace(/^WordPress login: /, ''); return m.charAt(0).toUpperCase() + m.slice(1) + '.'; }
    if (/client_wordpress/.test(msg)) return 'That WordPress site URL is not allowed: use the public https:// address of the site (no IP address or localhost).';
    if (/website_url/.test(msg)) return 'That website URL is not allowed: use the public https:// address of the site (no IP address or localhost).';
    return 'One of the values is not allowed (too long, or in the wrong format).';
  }
  if (code === '22023' && /time zone/i.test(msg)) return 'Unknown time zone. Use a name like Asia/Kolkata.';
  if (code === '42501' || /row-level security|permission denied/i.test(msg)) return 'You do not have permission to do that.';
  if (/Failed to fetch|NetworkError/i.test(msg)) return 'Could not reach the server. Check your connection and try again.';
  return msg;
}

async function busy(button, fn) {
  const label = [...button.childNodes];   // icon and text
  button.disabled = true;
  button.classList.add('is-loading');
  fill(button, h('span', { class: 'spinner', 'aria-hidden': 'true' }), 'Working…');
  try { return await fn(); } finally { button.disabled = false; button.classList.remove('is-loading'); fill(button, ...label); }
}

// ---------------------------------------------------------------------------
// Components. Each matches a snippet in styles/README.md.
// ---------------------------------------------------------------------------
const button = (label, { icon: name, kind = '', type = 'button', ...props } = {}) =>
  h('button', { type, class: `btn ${kind}`.trim(), ...props }, name ? icon(name) : null, label);
const linkButton = (label, href, { icon: name, kind = '', ...props } = {}) =>
  h('a', { class: `btn ${kind}`.trim(), href, ...props }, name ? icon(name) : null, label);
const ALERT_ICON = { info: 'info', success: 'test', warning: 'warning', danger: 'error' };
const alertBox = (tone, content, props) => h('div', { class: `alert is-${tone}`, ...props }, icon(ALERT_ICON[tone]), h('div', {}, content));
const pill = (label, status) => h('span', { class: `pill ${STATUS_TONE[status] || ''}`.trim() }, label);
// Where a client setting comes from: set in the panel, found by site research, or not researched yet.
const SOURCES = { set: ['registry', 'Registry', ' is-set'], found: ['auto', 'Site research', ' is-found'], auto: ['auto', 'Auto-detected', ''],
  perblog: ['auto', 'Chosen per blog', ''] };
// Whether a client's featured images carry the blog title as a headline (clients.image_text).
// In-article graphics the pipeline can draw (src/visuals.py); a client can switch kinds off (clients.hidden_graphics).
const GRAPHIC_KINDS = [['checklist', 'Checklist cards'], ['flow', 'Step-by-step flow'], ['timeline', 'Timeline'], ['comparison', 'Two-column comparison'],
  ['cards', 'Key-point cards'], ['rating', 'Rating scale'], ['bar', 'Bar chart'], ['donut', 'Donut chart'], ['stats', 'Big figures']];
const IMAGE_TEXT = [['auto', 'Auto', '— as the client\'s own blog images do'], ['on', 'Always'], ['off', 'Never']];
const source = (kind) => { const [name, label, cls] = SOURCES[kind]; return h('span', { class: `source${cls}` }, icon(name), label); };
const grid2 = (...children) => h('div', { class: 'grid-2' }, h('div', {}, children));
const initials = (name) => (String(name || '').match(/[\p{L}\p{N}]+/gu) || []).slice(0, 2).map((w) => w[0].toUpperCase()).join('');
// One choice out of two to four. Marked straight away; `pick` redraws the page with the new data.
const segmented = (label, name, options, current, pick) => {
  const seg = h('div', { class: 'seg', role: 'group', 'aria-label': label }, options.map(([value, text]) =>
    h('button', { type: 'button', id: `${name}-${value}`, 'aria-pressed': String(value === current), onclick: (e) => {
      seg.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b === e.currentTarget)));
      pick(value);
    } }, text)));
  return seg;
};
const kv = (rows) => h('dl', { class: 'kv' }, rows.filter(Boolean).map(([label, ...value]) => h('div', {}, h('dt', {}, label), h('dd', {}, value))));
const pageHeader = (title, { subtitle, meta, avatar, after, actions } = {}) => h('header', { class: 'page-header' },
  h('div', { class: 'page-heading' }, avatar, h('div', {}, h('div', { class: 'page-title' }, h('h1', {}, title), after),
    subtitle ? h('p', { class: 'page-subtitle' }, subtitle) : null, meta ? h('div', { class: 'page-meta' }, meta) : null)),
  actions ? h('div', { class: 'page-actions' }, actions) : null);
// A website as a pill: a globe, the bare domain, and an arrow that says it opens in a new tab.
const sitePill = (url) => h('a', { class: 'site-pill', href: url, target: '_blank', rel: 'noopener noreferrer', title: url,
  'aria-label': `${hostOf(url)} (opens in a new tab)` },
h('span', { class: 'site-pill-icon', 'aria-hidden': 'true' }, icon('globe')), h('span', { class: 'site-pill-text' }, hostOf(url)), icon('external'));
// One figure in a .stats row: icon, label, value and a short hint; `tone` is is-success, is-warning or is-info.
const statTile = (name, label, value, hint, tone = '') => h('div', { class: `stat ${tone}`.trim() },
  h('span', { class: 'stat-icon', 'aria-hidden': 'true' }, icon(name)),
  h('div', { class: 'stat-text' }, h('span', { class: 'stat-label' }, label), h('span', { class: 'stat-value' }, String(value)),
    h('span', { class: 'stat-hint' }, hint)));
// A card with a title; `compact` for the side column. `body: false` puts the children straight in the card.
function card(id, title, { desc, compact } = {}, ...children) {
  const heading = h('h2', { class: 'card-title', id }, title);
  return h('section', { class: `card${compact ? ' is-compact' : ''}`, 'aria-labelledby': id }, h('div', { class: 'card-body' },
    desc ? h('div', {}, heading, h('p', { class: 'card-desc' }, desc)) : heading, children));
}
const emptyState = (name, title, text, action) => h('div', { class: 'empty-state is-compact' },
  h('div', { class: 'empty-state-icon' }, icon(name)), h('h2', {}, title), text ? h('p', {}, text) : null, action);

// Label, control, hint and error, tied together for screen readers.
function field(id, label, input, hint) {
  const described = [hint && `${id}-hint`, `${id}-err`, input.getAttribute('aria-describedby')].filter(Boolean).join(' ');
  input.setAttribute('aria-describedby', described);
  input.classList.add('input');
  return h('div', { class: 'field' },
    h('label', { for: id }, label, input.required ? h('span', { class: 'req', 'aria-hidden': 'true' }, ' *') : null), input,
    hint ? h('span', { class: 'field-hint', id: `${id}-hint` }, hint) : null, h('span', { class: 'field-error', id: `${id}-err` }));
}

// Ask before something that matters. The first paragraph of `message` is the question, the rest explains it.
function ask(message, action, danger = false) {
  const dlg = h('dialog', { class: 'dialog', 'aria-labelledby': 'ask-title', 'aria-describedby': 'ask-text' });
  if (!dlg.showModal) return Promise.resolve(window.confirm(message));   // jsdom (tests) and very old browsers
  const [title, ...rest] = message.split('\n\n');
  const no = button('Cancel', { onclick: () => closeDialog(dlg) });
  const yes = button(action, { kind: danger ? 'btn-danger' : 'btn-primary', onclick: () => closeDialog(dlg, 'yes') });
  dlg.append(h('h2', { id: 'ask-title' }, title), h('div', { class: 'dialog-text', id: 'ask-text' }, rest.map((t) => h('p', {}, t))), h('div', { class: 'dialog-actions' }, no, yes));
  app.append(dlg);   // inside #app, so leaving the page closes it
  dlg.showModal();
  (danger ? no : yes).focus();
  return new Promise((done) => dlg.addEventListener('close', () => { closeDialog(dlg); done(dlg.returnValue === 'yes'); }, { once: true }));
}

// Like ask(), for what cannot be undone: the button only works once `expected` is typed exactly.
// Resolves to what was typed (the database checks it again), or null when cancelled.
function askTyped(message, action, expected) {
  const dlg = h('dialog', { class: 'dialog', 'aria-labelledby': 'ask-title', 'aria-describedby': 'ask-text' });
  if (!dlg.showModal) {   // jsdom (tests) and very old browsers
    const typed = window.prompt(`${message}\n\nType ${expected} to confirm.`);
    return Promise.resolve(typed != null && typed.trim() === expected.trim() ? typed.trim() : null);
  }
  const [title, ...rest] = message.split('\n\n');
  const input = h('input', { type: 'text', id: 'ask-typed', autocomplete: 'off', spellcheck: 'false' });
  const matches = () => input.value.trim() === expected.trim();
  const no = button('Cancel', { onclick: () => closeDialog(dlg) });
  const yes = button(action, { kind: 'btn-danger', disabled: true, onclick: () => { if (matches()) closeDialog(dlg, 'yes'); } });
  input.addEventListener('input', () => { yes.disabled = !matches(); });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && matches()) { e.preventDefault(); closeDialog(dlg, 'yes'); } });
  dlg.append(h('h2', { id: 'ask-title' }, title),
    h('div', { class: 'dialog-text', id: 'ask-text' }, rest.map((t) => h('p', {}, t))),
    field('ask-typed', `Type ${expected} to confirm`, input),
    h('div', { class: 'dialog-actions' }, no, yes));
  app.append(dlg);
  dlg.showModal();
  input.focus();
  return new Promise((done) => dlg.addEventListener('close', () => {
    closeDialog(dlg);
    done(dlg.returnValue === 'yes' ? input.value.trim() : null);
  }, { once: true }));
}

// One tooltip for everything with data-tip. It only repeats a name the control already has, so it is
// hidden from screen readers. CSS places it beside whichever element carries .is-tip-anchor.
const tip = h('div', { class: 'tooltip', popover: 'manual', 'aria-hidden': 'true' });
document.body.append(tip);
function hideTip() {
  document.querySelectorAll('.is-tip-anchor').forEach((el) => el.classList.remove('is-tip-anchor'));
  if (tip.matches(':popover-open')) tip.hidePopover();
}
function showTip(e) {
  const el = e.target.closest && e.target.closest('[data-tip]');
  if (!el || !window.CSS.supports('anchor-name: --tip') || (e.type === 'focusin' && !el.matches(':focus-visible'))) return;
  const rail = root.dataset.sidebar === 'collapsed' && media('(min-width: 900px)');
  if (el.closest('.sidebar') && !rail && el.matches('.nav-item')) return;   // its label is showing
  hideTip();
  el.classList.add('is-tip-anchor');
  tip.textContent = el.dataset.tip;
  tip.dataset.side = el.closest('.sidebar') ? 'right' : 'bottom';
  tip.showPopover();
}
if (tip.showPopover) {
  for (const type of ['pointerover', 'focusin']) document.addEventListener(type, showTip);
  for (const type of ['pointerout', 'focusout', 'pointerdown']) document.addEventListener(type, hideTip);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideTip(); });
}

// ---------------------------------------------------------------------------
// Boot and routing
// ---------------------------------------------------------------------------
async function boot() {
  if (!cfg.supabaseUrl || !cfg.supabaseAnonKey || !window.supabase) {
    render(authCard('Setup needed', [
      h('p', {}, 'Copy config.example.js to config.js and fill in your Supabase project URL and anon (publishable) key. See admin_panel/README.md.'),
    ]));
    return;
  }
  sb = window.supabase.createClient(cfg.supabaseUrl, cfg.supabaseAnonKey, {
    auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
  });
  sb.auth.onAuthStateChange((event, session) => {
    if (event === 'PASSWORD_RECOVERY') state.needPassword = true;
    if (event === 'SIGNED_OUT') { state.role = undefined; state.perms = new Set(); state.email = ''; state.userId = ''; }
    // supabase-js reports SIGNED_IN again whenever the browser tab regains focus (it re-checks
    // the saved session). Only a different person signing in redraws the page; otherwise
    // switching tabs would reload the page and lose whatever was being typed.
    if (event === 'SIGNED_IN' && session && session.user && session.user.id === state.userId) return;
    if (event === 'SIGNED_IN' || event === 'SIGNED_OUT' || event === 'PASSWORD_RECOVERY') setTimeout(safeRoute, 0);
  });
  window.addEventListener('hashchange', safeRoute);
  await safeRoute();
}

// For pages that wait for data: are we still where we were when it was asked for?
const stillHere = () => { const at = location.hash; return () => location.hash === at; };
function currentPath() {
  const raw = location.hash.replace(/^#/, '');
  return raw.startsWith('/') ? raw : '/overview';   // auth tokens and errors in the hash are not routes
}

async function route() {
  const { data } = await sb.auth.getSession();
  const session = data.session;
  if (!session) return renderLogin();
  state.email = session.user.email || '';
  state.userId = session.user.id || '';
  if (state.needPassword) return renderSetPassword();
  // Asked on every page: a role change or deactivation shows on the next click, not the next sign-in.
  const { data: access, error } = await sb.rpc('my_access');
  if (error) return renderFatal(friendly(error));
  state.role = (access && access.role) || null;
  state.perms = new Set((access && access.permissions) || []);
  state.deactivated = Boolean(access && access.deactivated);
  if (!state.role) return renderNotOnTeam();
  if (!location.hash.startsWith('#/')) history.replaceState(null, '', `${location.pathname}${location.search}#/overview`);

  const path = currentPath();
  let m;
  const [bare, query = ''] = path.split('?');
  if (bare === '/audits') return can('audits.view') ? renderAudits(new URLSearchParams(query)) : go('/clients');
  if ((m = bare.match(/^\/audit\/(\d{1,12})$/))) return can('audits.view') ? renderAudit(Number(m[1])) : go('/clients');
  if (path === '/overview') return renderOverview();
  if (path === '/clients') return renderClientList();
  if (path === '/clients/new') return can('clients.write') ? renderClientForm(null) : go('/clients');
  if ((m = path.match(/^\/clients\/(CL-\d{4,})\/edit$/))) return can('clients.write') ? renderClientForm(m[1]) : go(`/clients/${m[1]}`);
  if ((m = path.match(/^\/clients\/(CL-\d{4,})$/))) return renderClientDetail(m[1]);
  if (path === '/calendar') return renderCalendar('');
  if ((m = path.match(/^\/calendar\/(CL-\d{4,})$/))) return renderCalendar(m[1]);
  if (path === '/blogs') return can('blogs.read') ? renderBlogs('') : go('/clients');
  if ((m = path.match(/^\/blogs\/(CL-\d{4,})$/))) return can('blogs.read') ? renderBlogs(m[1]) : go('/clients');
  if ((m = path.match(/^\/blog\/([^/]+)$/)) && BLOG_ID_RE.test(m[1])) return can('blogs.read') ? renderBlog(m[1]) : go('/clients');
  if (path === '/team') return can('users.manage') ? renderTeam() : go('/clients');
  return go('/clients');
}

// ---------------------------------------------------------------------------
// Sign in
// ---------------------------------------------------------------------------
// Signed out, or not let in: the brand on one side, the task on the other. The brand side is always dark,
// like the site's hero; the task side follows the theme.
function authCard(title, body, focusOn) {
  const dot = (cx, cy, r) => svg('circle', { cx, cy, r });
  // The mark's ring of dots, drawn large behind the panel. Decoration only.
  const ring = svg('svg', { class: 'auth-ring', viewBox: '0 0 400 400', 'aria-hidden': 'true' },
    ...Array.from({ length: 22 }, (_, i) => {
      const a = (100 + i * 12) * Math.PI / 180;
      return dot((200 + 150 * Math.cos(a)).toFixed(1), (200 - 150 * Math.sin(a)).toFixed(1), (2.2 + 4.6 * Math.sin(Math.PI * i / 21)).toFixed(1));
    }));
  const hero = h('aside', { class: 'auth-hero', 'aria-label': 'About this panel' }, ring, brand(),
    h('div', { class: 'auth-pitch' },
      h('span', { class: 'eyebrow' }, 'Blog Agent Admin'),
      h('p', { class: 'auth-headline' }, 'Every client\'s blog, from plan to published.'),
      h('ul', { class: 'auth-points' }, [
        ['overview', 'Overview and alerts for every client'],
        ['calendar', 'A content calendar from each publishing schedule'],
        ['status', 'Review, approve and publish to each client\'s site'],
      ].map(([name, text]) => h('li', {}, h('span', { class: 'auth-point-icon' }, icon(name)), text)))),
    h('p', { class: 'auth-foot' }, 'Synapse Solutions · team members only'));
  return h('div', { class: 'auth' }, hero,
    h('main', { class: 'auth-main' }, h('div', { class: 'auth-theme' }, themeButton()),
      h('div', { class: 'auth-panel' }, h('h1', {}, title), body)));
}

function renderLogin() {
  const email = h('input', { type: 'email', id: 'email', autocomplete: 'username', placeholder: 'you@company.com', required: true, 'aria-describedby': 'auth-msg' });
  const password = h('input', { type: 'password', id: 'password', autocomplete: 'current-password', required: true, 'aria-describedby': 'auth-msg' });
  const msg = h('div', { role: 'status', id: 'auth-msg' });
  const show = (text, kind = 'info') => fill(msg, alertBox({ error: 'danger', ok: 'success' }[kind] || kind, text));
  if (state.linkError) show(`${state.linkError}. Ask for a new link.`, 'error');
  const redirectTo = `${location.origin}${location.pathname}`;
  const sent = 'If that email belongs to a team account, a link is on its way. It works once and expires soon.';

  const signIn = button('Sign in', { type: 'submit', kind: 'btn-primary' });
  const forgot = button('Forgot password?', { kind: 'btn-ghost btn-sm is-info' });

  // "Forgot password?" sits on the password's label line.
  const passwordField = field('password', 'Password', password);
  const label = passwordField.querySelector('label');
  const labelRow = h('div', { class: 'field-label-row' });
  label.before(labelRow);
  labelRow.append(label, forgot);
  const form = h('form', {
    class: 'form-stack is-all-required', novalidate: true,
    onsubmit: (e) => {
      e.preventDefault();
      if (!email.value || !password.value) return show('Enter your work email and password.', 'error');
      busy(signIn, async () => {
        const { error } = await sb.auth.signInWithPassword({ email: email.value.trim(), password: password.value });
        if (error) show(/invalid/i.test(error.message) ? 'Email or password is wrong.' : friendly(error), 'error');
      });
    },
  },
  field('email', 'Work email', email),
  passwordField,
  signIn);

  forgot.addEventListener('click', () => {
    if (!email.value.trim()) return show('Enter your work email first.', 'error');
    busy(forgot, async () => {
      await sb.auth.resetPasswordForEmail(email.value.trim(), { redirectTo });
      show(sent, 'ok');
    });
  });

  render(authCard('Sign in', [
    h('p', { class: 'auth-lead' }, 'Team members only. Accounts are added by an admin; there is no public sign-up.'),
    msg, form,
    h('p', { class: 'auth-note' }, icon('info'), 'Your account must also be on the team list. Nobody else can see or change any data.'),
  ]), email);
}

function renderSetPassword() {
  const pw = h('input', { type: 'password', id: 'pw', autocomplete: 'new-password', minlength: MIN_PASSWORD, required: true, 'aria-describedby': 'auth-msg' });
  const pw2 = h('input', { type: 'password', id: 'pw2', autocomplete: 'new-password', required: true, 'aria-describedby': 'auth-msg' });
  const msg = h('div', { role: 'status', id: 'auth-msg' });
  const save = button('Save password', { type: 'submit', kind: 'btn-primary' });
  const form = h('form', {
    class: 'form-stack is-all-required', novalidate: true,
    onsubmit: (e) => {
      e.preventDefault();
      if (pw.value.length < MIN_PASSWORD) return fill(msg, alertBox('danger', `Use at least ${MIN_PASSWORD} characters.`));
      if (pw.value !== pw2.value) return fill(msg, alertBox('danger', 'The two passwords do not match.'));
      busy(save, async () => {
        const { error } = await sb.auth.updateUser({ password: pw.value });
        if (error) return fill(msg, alertBox('danger', friendly(error)));
        state.needPassword = false;
        toast('Password saved.');
        history.replaceState(null, '', `${location.pathname}#/overview`);
        route();
      });
    },
  },
  field('pw', 'New password', pw, `At least ${MIN_PASSWORD} characters.`),
  field('pw2', 'Repeat it', pw2),
  save);
  render(authCard('Set your password', [h('p', { class: 'auth-lead' }, `Signed in as ${state.email}. Choose a password for next time.`), msg, form]), pw);
}

function renderNotOnTeam() {
  render(authCard('No access', [
    h('p', { class: 'auth-lead' }, state.deactivated
      ? `${state.email} is signed in, but its access to the panel was switched off by an admin, so no data is shown.`
      : `${state.email} is signed in but is not on the team list, so no data is shown.`),
    h('p', {}, state.deactivated ? 'Ask an admin to reactivate you under Team members.' : 'Ask an admin to add you under Team members.'),
    button('Sign out', { onclick: () => sb.auth.signOut() }),
  ]));
}

// A page that fails while it is drawn says so, with a reload, instead of showing its loading skeleton for ever.
async function safeRoute() {
  try {
    return await route();
  } catch (err) {
    console.error(err);
    const message = 'Something on this page failed to load. Reload the page; if it happens again, press Ctrl+F5 to load the panel\'s latest files.';
    if (!state.role) return renderFatal(message);
    return render(shell('', 'Page not shown', [pageHeader('This page could not be shown'), alertBox('danger', message, { role: 'alert' }),
      button('Reload the page', { icon: 'history', kind: 'btn-primary', onclick: () => location.reload() })]));
  }
}

function renderFatal(message) {
  render(authCard('Something went wrong', [alertBox('danger', message),
    button('Try again', { onclick: () => location.reload() })]));
}

// ---------------------------------------------------------------------------
// App shell
// ---------------------------------------------------------------------------
// The shell is built once per person and what they may do, and kept: only the page inside it changes, so the
// sidebar can animate from one state to the next.
let frame = null;
function buildFrame(key) {
  const item = (path, label, name) => h('li', {}, h('a', { class: 'nav-item', href: `#${path}`, 'data-tip': label, onclick: () => sidebar.hidePopover?.() },
    icon(name), h('span', { class: 'sidebar-text' }, label)));
  const who = () => h('span', { class: 'badge is-accent', 'data-role': state.role }, ROLE_LABEL[state.role] || state.role);
  const me = () => h('span', { class: 'avatar', 'aria-hidden': 'true' }, initials(state.email.split('@')[0]));
  const signOut = () => sb.auth.signOut();

  const toggle = h('button', { type: 'button', class: 'btn btn-ghost btn-icon sidebar-toggle', 'aria-controls': 'sidebar', onclick: toggleSidebar }, icon('sidebar'));
  const sidebar = h('nav', { class: 'sidebar', id: 'sidebar', popover: 'auto', 'aria-label': 'Main' },
    h('div', { class: 'sidebar-head' }, brand(), toggle,
      h('button', { type: 'button', class: 'btn btn-ghost btn-icon sidebar-toggle drawer-close', popovertarget: 'sidebar', popovertargetaction: 'hide', 'aria-label': 'Close menu' }, icon('close'))),
    h('ul', { class: 'nav-list' },
      item('/overview', 'Overview', 'overview'),
      item('/clients', 'Clients', 'clients'),
      item('/calendar', 'Content calendar', 'calendar'),
      can('blogs.read') ? item('/blogs', 'Blogs', 'blogs') : null,
      can('audits.view') ? item('/audits', 'SEO Audits', 'audit') : null,
      can('users.manage') ? item('/team', 'Team members', 'team') : null),
    h('div', { class: 'user-card' }, me(),
      h('div', { class: 'sidebar-text' }, h('span', { class: 'user-email', title: state.email }, state.email), who()),
      h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm sidebar-text', 'aria-label': 'Sign out', 'data-tip': 'Sign out', onclick: signOut }, icon('signout')),
      h('button', { type: 'button', class: 'user-menu-button', popovertarget: 'user-menu', 'aria-label': `Account: ${state.email}`, 'data-tip': state.email })));
  const userMenu = h('div', { class: 'menu user-menu', id: 'user-menu', popover: 'auto' }, h('div', { class: 'menu-head' }, state.email, who()),
    button('Sign out', { icon: 'signout', kind: 'btn-ghost btn-sm', onclick: signOut }));

  sidebar.append(userMenu);

  const crumbs = h('ol');
  const page = h('div');
  const bell = can('alerts.view') ? alertsBell() : null;
  const activity = activityBell();
  const body = h('div', { class: 'app-body' },
    h('header', { class: 'topbar' },
      h('button', { type: 'button', class: 'btn btn-ghost btn-icon topbar-menu', popovertarget: 'sidebar', 'aria-label': 'Menu' }, icon('menu')),
      h('nav', { class: 'breadcrumb', 'aria-label': 'Breadcrumb' }, crumbs),
      h('div', { class: 'topbar-actions' }, activity.btn, activity.panel, bell ? [bell.btn, bell.panel] : null, themeButton())),
    page);
  // While the drawer is open the page behind it is inert, which keeps the focus inside.
  sidebar.addEventListener('beforetoggle', (e) => { body.inert = e.newState === 'open'; });
  sidebar.addEventListener('toggle', (e) => { if (e.newState === 'open') (sidebar.querySelector('[aria-current]') || sidebar.querySelector('a')).focus(); });
  return { key, el: h('div', { class: 'app' }, sidebar, body), sidebar, toggle, crumbs, body, bell, activity };
}

function drawToggle() {
  const collapsed = root.dataset.sidebar === 'collapsed';
  const keys = /Mac|iP/.test(navigator.platform || '') ? '⌘B' : 'Ctrl+B';
  const label = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
  frame.toggle.setAttribute('aria-expanded', String(!collapsed));
  frame.toggle.setAttribute('aria-label', label);
  frame.toggle.dataset.tip = `${label} (${keys})`;
}
function toggleSidebar() {
  if (root.dataset.sidebar === 'collapsed') delete root.dataset.sidebar; else root.dataset.sidebar = 'collapsed';
  store('blog-admin-sidebar', root.dataset.sidebar);
  document.getElementById('user-menu').hidePopover?.();
  hideTip();
  drawToggle();
}
document.addEventListener('keydown', (e) => {
  if (e.key.toLowerCase() !== 'b' || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return;
  if (!shown.shell || !media('(min-width: 900px)') || document.querySelector('dialog[open]')) return;
  e.preventDefault();
  toggleSidebar();
});
window.addEventListener('scroll', () => root.toggleAttribute('data-scrolled', window.scrollY > 4), { passive: true });
if (window.matchMedia) window.matchMedia('(min-width: 900px)').addEventListener('change', () => frame && frame.sidebar.hidePopover());

// What render() draws. crumbs: [label, path] pairs above the current page; `title` is the page itself.
const shell = (active, title, content, { crumbs = [], loading = false } = {}) => () => {
  const key = [state.email, state.role, ...state.perms].join(' ');
  if (!frame || frame.key !== key) { frame = buildFrame(key); drawToggle(); }
  if (frame.bell) frame.bell.refresh();   // a new page may be another client's: the bell follows it
  frame.activity.refresh();
  frame.sidebar.querySelectorAll('a.nav-item').forEach((a) => {
    if (a.getAttribute('href') === `#/${active}`) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  fill(frame.crumbs, ...crumbs.map(([label, path]) => h('li', {}, h('a', { href: `#${path}` }, label), icon('chevron'))),
    h('li', { 'aria-current': 'page' }, h('span', {}, title)));
  frame.body.lastElementChild.replaceWith(h('main', { class: 'page', 'aria-busy': loading ? 'true' : null }, content));
  return frame.el;
};

// A run in progress (site research, Generate blog, the schedule, sending a draft, an image preview):
// a glowing orb, what is happening with a rotating hint and the time taken so far, a live bar and a
// stepper. label: the status line; steps: labels, at: the current one; pct: the bar (null: none);
// tips: hints cycled under the label; since: when the run started (drives the clock); warn: something
// looks stuck (a warning icon, no motion); side: an element at the right (a Cancel button);
// compact: a smaller orb, for a side card.
const elapsed = (since) => {
  const s = Math.max(0, Math.round((Date.now() - since) / 1000));
  return s < 3600 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
};
let tipTick = 0;
// expectMs: how long the run usually takes; the bar then fills with the time so far against it
// (to 95% at most: it is a guess), and moves on every second.
const expectedPct = (start, expectMs) => Math.min(95, Math.round(100 * (Date.now() - start) / expectMs));
function tracker({ label, steps = [], at = 0, pct = null, tips = [], since = null, warn = false, side = null,
  compact = false, barLabel = 'Progress', expectMs = 0 }) {
  const start = since ? new Date(since).getTime() : NaN;
  const timed = expectMs > 0 && !Number.isNaN(start);
  if (timed) pct = expectedPct(start, expectMs);
  const orb = warn ? h('span', { class: 'tracker-orb is-warn', 'aria-hidden': 'true' }, icon('warning'))
    : h('span', { class: 'tracker-orb', 'aria-hidden': 'true' }, h('span', { class: 'spinner' }));
  const tip = tips.length && !warn ? tips[tipTick % tips.length] : null;
  return h('div', { class: `tracker${compact ? ' is-compact' : ''}${warn ? ' is-warn' : ''}` },
    h('div', { class: 'tracker-head' }, orb,
      h('div', { class: 'tracker-text' },
        h('div', { class: 'generate-status', role: 'status' }, label),
        // Hidden from screen readers: in an aria-live box, a hint changing every few seconds would be read out each time.
        tip ? h('span', { class: 'tracker-tip', 'aria-hidden': tips.length > 1 ? 'true' : null, 'data-tips': JSON.stringify(tips) }, tip) : null),
      Number.isNaN(start) ? null : h('span', { class: 'tracker-clock', 'data-since': String(start), title: 'Time so far' }, elapsed(start)),
      side),
    pct === null ? null : h('div', { class: 'tracker-bar' },
      h('progress', { class: 'meter', max: 100, value: pct, 'aria-label': barLabel,
        ...(timed ? { 'data-since': String(start), 'data-expect': String(expectMs) } : {}) })),
    steps.length ? h('ol', { class: 'generate-steps tracker-steps' }, steps.map((s, i) =>
      h('li', { class: i < at ? 'is-done' : i === at ? 'is-current' : null },
        h('span', { class: 'step-dot', 'aria-hidden': 'true' }, i < at ? icon('check') : String(i + 1)),
        h('span', { class: 'sr-only' }, `${i + 1}. `), s))) : null);
}
// One clock for every tracker on the page, and the hints moving on every few seconds.
setInterval(() => {
  for (const el of document.querySelectorAll('.tracker-clock[data-since]')) el.textContent = elapsed(Number(el.dataset.since));
  for (const el of document.querySelectorAll('progress[data-expect]')) el.value = expectedPct(Number(el.dataset.since), Number(el.dataset.expect));
}, 1000);
setInterval(() => {
  tipTick += 1;
  for (const el of document.querySelectorAll('.tracker-tip[data-tips]')) {
    let tips = [];
    try { tips = JSON.parse(el.dataset.tips); } catch { /* not ours */ }
    if (tips.length < 2) continue;
    el.textContent = tips[tipTick % tips.length];
    el.classList.remove('is-in');
    void el.offsetWidth;   // restart the fade-in
    el.classList.add('is-in');
  }
}, 3500);

// A page whose data is on its way, and one whose data did not come.
const bone = (kind = '') => h('span', { class: `skeleton ${kind}`.trim() });
const renderLoading = (active, title, text, opts) => render(shell(active, title, [h('h1', { class: 'sr-only' }, title),
  h('p', { class: 'sr-only', role: 'status' }, text),
  h('div', { class: 'stack', 'aria-hidden': 'true' }, bone('is-title'), bone('is-short')),
  h('div', { class: 'card', 'aria-hidden': 'true' }, h('div', { class: 'card-body' }, ['is-medium', '', 'is-short', '', 'is-medium', '', 'is-short', 'is-medium'].map(bone)))],
{ ...opts, loading: true }));
const renderProblem = (active, title, message, opts, retry = true) => render(shell(active, title, [pageHeader(title), alertBox('danger', message, { role: 'alert' }),
  retry ? button('Try again', { onclick: safeRoute }) : linkButton('Back to clients', '#/clients')], opts));

// ---------------------------------------------------------------------------
// Overview and alerts (TK-1529). The counts and on track / behind come from client_overview()
// in Supabase, the same numbers the pipeline's alert pass (src/alerts.py) checks. Alerts are the
// notifications that pass writes; the team can only mark them read (mark_notifications_read).
// ---------------------------------------------------------------------------
const ALERT_COLUMNS = 'id,client_id,blog_id,kind,title,message,created_at,sent_at,times_sent,read_at,read_by';
const ALERT_TONE = { review_waiting: 'is-warning', low_queue: 'is-warning' };   // the rest are problems
const TRACK_TONE = { ok: 'is-success', bad: 'is-danger', wait: 'is-warning' };
// Client and blog IDs (CL-0001, CL-0001-tp_…) stay internal: drop them from messages the server wrote.
const hideIds = (text) => String(text || '').replace(/\s*\(CL-\d{4,}\)/g, '').replace(/\s*\bCL-\d{4,}(?:-[\w…]+)?\b/g, '').replace(/\s+([:,.])/g, '$1').trim();
const note = (tone, ...kids) => h('div', { class: `cell-note ${tone}`.trim() }, ...kids);

// Alert read state is shared by the whole team: once anyone marks an alert read, it is read for everyone.
// Marking one read anywhere (the bell, the Overview, a client page) tells the others through this event,
// so the alert leaves every list at once without reloading the page.
const ALERTS_READ = 'alerts-read';
const readMatches = (a, d) => (d.ids ? d.ids.includes(a.id) : d.clientId ? a.client_id === d.clientId : true);
async function markAlertsRead(btn, { ids, clientId } = {}) {
  let ok = false;
  await busy(btn, async () => {
    const { error } = await sb.rpc('mark_notifications_read', ids ? { p_ids: ids } : clientId ? { p_client_id: clientId } : {});
    if (error) return toast(friendly(error), 'error');
    ok = true;
    return undefined;
  });
  if (ok) document.dispatchEvent(new window.CustomEvent(ALERTS_READ, { detail: { ids, clientId, by: state.email } }));
  return ok;
}
// Listens while `el` is on the page; forgets itself once the page holding it is gone.
function onAlertsRead(el, fn) {
  const listener = (e) => { if (!el.isConnected) document.removeEventListener(ALERTS_READ, listener); else fn(e.detail); };
  document.addEventListener(ALERTS_READ, listener);
}

// The alerts bell in the top bar, before the theme switch: a count of unread alerts and, on a click, a
// dropdown listing them (Show read adds the ones already read). On a client's own pages it lists that
// client's alerts, elsewhere every client's. The list is drawn only while the dropdown is open.
const BELL_POLL_MS = 60 * 1000;
const BELL_FRESH_MS = 15 * 1000;
function alertsBell() {
  const badge = h('span', { class: 'bell-badge', 'aria-hidden': 'true', hidden: true });
  const btn = h('button', { type: 'button', class: 'btn btn-ghost btn-icon bell-button', id: 'alerts-bell', popovertarget: 'alerts-menu',
    'aria-haspopup': 'dialog' }, icon('bell'), badge);
  const panel = h('div', { class: 'menu alerts-menu', id: 'alerts-menu', popover: 'auto', role: 'dialog', 'aria-labelledby': 'h-bell' });
  let list = [];        // open alerts, read or not
  let names = new Map();
  let problem = '';
  let showRead = false;
  let scope = null;     // the client the list is for, '' for all of them; null before the first load
  let loadedAt = 0;
  let open = false;
  const wanted = () => { const m = currentPath().match(/^\/(?:clients|blogs|calendar)\/(CL-\d{4,})(?:\/|$)/); return m ? m[1] : ''; };

  const unread = () => list.filter((a) => !a.read_at);
  function drawButton() {
    const n = unread().length;
    badge.hidden = !n;
    badge.textContent = n > 99 ? '99+' : String(n);
    const label = n ? `Alerts, ${n} unread` : 'Alerts, none unread';
    btn.setAttribute('aria-label', label);
    btn.dataset.tip = label;
    btn.classList.toggle('has-unread', n > 0);
  }

  async function load() {
    const want = wanted();
    let q = sb.from('notifications').select(ALERT_COLUMNS).is('resolved_at', null);
    if (want) q = q.eq('client_id', want);
    const [res, who] = await Promise.all([q.order('created_at', { ascending: false }).limit(100),
      names.size ? Promise.resolve({ data: null }) : sb.from('clients').select('client_id,name')]);
    scope = want;
    loadedAt = Date.now();
    problem = res.error ? friendly(res.error) : '';
    if (!res.error) list = sortAlerts(res.data || []);
    if (who.data) names = new Map(who.data.map((c) => [c.client_id, c.name]));
    drawButton();
    if (open) draw();
  }
  const refresh = (force = false) => { if (force || wanted() !== scope || Date.now() - loadedAt > BELL_FRESH_MS) load(); };

  function close() { if (panel.hidePopover) panel.hidePopover(); else setOpen(false); }
  function setOpen(next) {
    open = next;
    if (open) { draw(); refresh(); } else fill(panel);
  }

  function item(a) {
    const label = ALERT_KIND[a.kind] || a.kind;
    const tone = ALERT_TONE[a.kind] ? 'warning' : 'danger';
    const read = !a.read_at && can('clients.write') ? h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm bell-read',
      'aria-label': `Mark read: ${label}${!scope && a.client_id ? `, ${names.get(a.client_id) || a.client_id}` : ''}`, 'data-tip': 'Mark read' }, icon('check')) : null;
    if (read) read.addEventListener('click', () => markAlertsRead(read, { ids: [a.id] }));
    return h('li', { 'data-bell-alert': a.id, 'data-tone': tone, class: a.read_at ? 'is-read' : null },
      h('span', { class: 'bell-item-icon', 'aria-hidden': 'true' }, icon(ALERT_ICON[tone])),
      h('div', { class: 'bell-item-text' },
        h('div', { class: 'bell-item-head' }, h('strong', {}, label),
          !scope && a.client_id ? h('a', { href: `#/clients/${a.client_id}`, onclick: close }, names.get(a.client_id) || 'Client') : null),
        h('p', {}, hideIds(a.message)),
        h('span', { class: 'bell-item-meta' }, [fmtDate(a.created_at),
          a.times_sent ? `Posted to Discord${a.times_sent === 1 ? '' : ` ${a.times_sent} times`}` : null,
          a.read_at ? `Read by ${(a.read_by || '').replace(/^panel:/, '')}` : null].filter(Boolean).join(' · '))),
      read);
  }

  function draw() {
    const where = scope ? names.get(scope) || scope : 'All clients';
    const fresh = unread();
    const shown = showRead ? list : fresh;
    const toggle = list.length > fresh.length || showRead
      ? h('button', { type: 'button', class: 'btn btn-ghost btn-sm', id: 'bell_show_read', 'aria-pressed': String(showRead) }, showRead ? 'Hide read' : 'Show read') : null;
    if (toggle) toggle.addEventListener('click', () => { showRead = !showRead; draw(); });
    const markAll = fresh.length && can('clients.write') ? button('Mark all read', { icon: 'check', kind: 'btn-sm', id: 'bell_read_all' }) : null;
    if (markAll) markAll.addEventListener('click', async () => { if (await markAlertsRead(markAll, scope ? { clientId: scope } : {})) toast('Alerts marked read.'); });
    fill(panel,
      h('div', { class: 'bell-head' },
        h('span', { class: 'bell-head-icon', 'aria-hidden': 'true' }, icon('bell')),
        h('div', { class: 'bell-head-text' }, h('h2', { id: 'h-bell' }, 'Alerts'),
          h('span', {}, `${where} · ${fresh.length ? `${fresh.length} unread` : 'nothing unread'}`)),
        h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm', 'aria-label': 'Close alerts', onclick: close }, icon('close'))),
      h('p', { class: 'bell-intro' }, 'Issues the pipeline found and posted to Discord. Mark read hides one for the whole team; '
        + 'it goes for good once the issue is fixed.'),
      problem ? h('div', { class: 'bell-empty' }, alertBox('danger', `Could not load the alerts: ${problem}`, { role: 'alert' }))
        : shown.length ? h('ul', { class: 'bell-list', tabindex: '0', 'aria-labelledby': 'h-bell' }, shown.map(item))
          : h('div', { class: 'bell-empty' }, h('span', { class: 'bell-empty-icon', 'aria-hidden': 'true' }, icon('test')),
            h('strong', {}, 'You\'re all caught up'), h('span', {}, list.length ? 'Nothing unread. Show read to see the alerts already read.'
              : scope ? 'No open alerts for this client.' : 'No open alerts.')),
      toggle || markAll ? h('div', { class: 'bell-foot' }, toggle || h('span'), markAll) : null);
  }

  panel.addEventListener('toggle', (e) => setOpen(e.newState === 'open'));
  btn.addEventListener('click', () => { if (!panel.showPopover) setOpen(!open); });   // jsdom (tests): no popovers
  onAlertsRead(btn, (d) => {
    const now = new Date().toISOString();
    list.forEach((a) => { if (!a.read_at && readMatches(a, d)) Object.assign(a, { read_at: now, read_by: `panel:${d.by}` }); });
    drawButton();
    if (open) draw();
  });
  const self = { btn, panel, refresh };
  // shell() loads it with each page; this keeps the count fresh while someone stays on one page.
  const poll = () => {
    if (frame && frame.bell !== self) return;   // the frame was rebuilt: this bell is gone
    if (document.visibilityState !== 'hidden') refresh(true);
    setTimeout(poll, BELL_POLL_MS);
  };
  setTimeout(poll, BELL_POLL_MS);
  drawButton();
  return self;
}

// Activity: one message for every operation (blogs written, In Review, failed, approved; Generate
// blog; scheduled blogs; WordPress drafts; schedules, clients, logins, team).
// Database triggers write them (public.activity), wherever the operation was done: the panel, the
// pipeline or the Discord buttons. Each person sees the operations their role may do (Row Level
// Security) and marks them read for themselves only (activity_reads, mark_activity_read).
const ACTIVITY_LIMIT = 100;

// The activity button in the top bar, beside the bell: a count of unread messages and, on a click, a
// dropdown listing them, with Show read for the ones already read.
function activityBell() {
  const badge = h('span', { class: 'bell-badge is-info', 'aria-hidden': 'true', hidden: true });
  const btn = h('button', { type: 'button', class: 'btn btn-ghost btn-icon bell-button activity-button', id: 'activity-bell',
    popovertarget: 'activity-menu', 'aria-haspopup': 'dialog' }, icon('activity'), badge);
  const panel = h('div', { class: 'menu alerts-menu activity-menu', id: 'activity-menu', popover: 'auto', role: 'dialog', 'aria-labelledby': 'h-activity' });
  let list = [];
  let read = new Set();
  let showRead = false;
  let problem = '';
  let loadedAt = 0;
  let open = false;
  const unread = () => list.filter((a) => !read.has(a.id));

  function drawButton() {
    const n = unread().length;
    badge.hidden = !n;
    badge.textContent = n > 99 ? '99+' : String(n);
    const label = n ? `Activity, ${n} unread` : 'Activity, nothing new';
    btn.setAttribute('aria-label', label);
    btn.dataset.tip = label;
  }

  async function load() {
    loadedAt = Date.now();
    const res = await sb.from('activity').select('id,client_id,client_name,blog_id,kind,tone,title,message,link,actor,created_at')
      .order('created_at', { ascending: false }).limit(ACTIVITY_LIMIT);
    if (res.error) problem = friendly(res.error);
    else {
      const ids = (res.data || []).map((a) => a.id);
      const mine = ids.length ? await sb.from('activity_reads').select('activity_id').in('activity_id', ids) : { data: [], error: null };
      problem = mine.error ? friendly(mine.error) : '';
      if (!mine.error) { list = res.data || []; read = new Set((mine.data || []).map((r) => r.activity_id)); }
    }
    drawButton();
    if (open) draw();
  }
  const refresh = (force = false) => { if (force || Date.now() - loadedAt > BELL_FRESH_MS) load(); };

  function close() { if (panel.hidePopover) panel.hidePopover(); else setOpen(false); }
  function setOpen(next) {
    open = next;
    if (open) { draw(); refresh(); } else fill(panel);
  }

  async function markRead(el, ids) {
    await busy(el, async () => {
      const { error } = await sb.rpc('mark_activity_read', ids ? { p_ids: ids } : {});
      if (error) return toast(friendly(error), 'error');
      (ids || list.map((a) => a.id)).forEach((id) => read.add(id));
      if (!ids) toast('Activity marked read.');
      return undefined;
    });
    drawButton();
    if (open) draw();
  }

  function item(a) {
    const isRead = read.has(a.id);
    const mark = isRead ? null : h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm bell-read',
      'aria-label': `Mark read: ${a.title}`, 'data-tip': 'Mark read' }, icon('check'));
    if (mark) mark.addEventListener('click', () => markRead(mark, [a.id]));
    const client = a.client_id
      ? (a.kind === 'client_deleted' ? h('span', {}, a.client_name || 'Deleted client')
        : h('a', { href: `#/clients/${a.client_id}`, onclick: close }, a.client_name || 'Client'))
      : null;
    return h('li', { 'data-activity': a.id, 'data-tone': a.tone, class: isRead ? 'is-read' : null },
      h('span', { class: 'bell-item-icon', 'aria-hidden': 'true' }, icon(ALERT_ICON[a.tone] || 'info')),
      h('div', { class: 'bell-item-text' },
        h('div', { class: 'bell-item-head' }, h('strong', {}, a.title), client),
        a.message ? h('p', {}, hideIds(a.message)) : null,
        h('span', { class: 'bell-item-meta' }, [fmtDate(a.created_at), a.actor ? `by ${a.actor}` : null, isRead ? 'Read' : null].filter(Boolean).join(' · ')),
        a.blog_id && !/^(client_deleted|generate_failed)$/.test(a.kind) || a.link ? h('span', { class: 'bell-item-links' },
          a.blog_id && !/^(client_deleted|generate_failed)$/.test(a.kind) ? h('a', { href: blogHref(a), onclick: close }, 'Open the blog') : null,
          a.link ? h('a', { href: a.link, target: '_blank', rel: 'noopener noreferrer' }, 'Open it') : null) : null),
      mark);
  }

  function draw() {
    const fresh = unread();
    const shown = showRead ? list : fresh;
    const toggle = list.length > fresh.length || showRead
      ? h('button', { type: 'button', class: 'btn btn-ghost btn-sm', id: 'activity_show_read', 'aria-pressed': String(showRead) }, showRead ? 'Hide read' : 'Show read') : null;
    if (toggle) toggle.addEventListener('click', () => { showRead = !showRead; draw(); });
    const markAll = fresh.length ? button('Mark all read', { icon: 'check', kind: 'btn-sm', id: 'activity_read_all' }) : null;
    if (markAll) markAll.addEventListener('click', () => markRead(markAll, null));
    fill(panel,
      h('div', { class: 'bell-head' },
        h('span', { class: 'bell-head-icon', 'aria-hidden': 'true' }, icon('activity')),
        h('div', { class: 'bell-head-text' }, h('h2', { id: 'h-activity' }, 'Activity'),
          h('span', {}, `Last 30 days · ${fresh.length ? `${fresh.length} unread` : 'nothing new'}`)),
        h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm', 'aria-label': 'Close activity', onclick: close }, icon('close'))),
      h('p', { class: 'bell-intro' }, 'Blogs written, reviewed and published, WordPress drafts, schedules and more, by the team, '
        + 'the pipeline and the Discord buttons. Mark read hides a message for you only.'),
      problem ? h('div', { class: 'bell-empty' }, alertBox('danger', `Could not load the activity: ${problem}`, { role: 'alert' }))
        : shown.length ? h('ul', { class: 'bell-list', tabindex: '0', 'aria-labelledby': 'h-activity' }, shown.map(item))
          : h('div', { class: 'bell-empty' }, h('span', { class: 'bell-empty-icon', 'aria-hidden': 'true' }, icon('test')),
            h('strong', {}, 'Nothing new'), h('span', {}, list.length ? 'Show read to see earlier activity.' : 'No activity in the last 30 days.')),
      toggle || markAll ? h('div', { class: 'bell-foot' }, toggle || h('span'), markAll) : null);
  }

  panel.addEventListener('toggle', (e) => setOpen(e.newState === 'open'));
  btn.addEventListener('click', () => { if (!panel.showPopover) setOpen(!open); });   // jsdom (tests): no popovers
  const self = { btn, panel, refresh };
  const poll = () => {
    if (frame && frame.activity !== self) return;   // the frame was rebuilt: this button is gone
    if (document.visibilityState !== 'hidden') refresh(true);
    setTimeout(poll, BELL_POLL_MS);
  };
  setTimeout(poll, BELL_POLL_MS);
  drawButton();
  return self;
}

async function renderOverview(inPlace = false) {
  const here = stillHere();
  if (!inPlace) renderLoading('overview', 'Overview', 'Loading the overview…');
  const period = state.overviewPeriod;
  const ovRes = await sb.rpc('client_overview', { p_period: period });
  if (!here() || period !== state.overviewPeriod) return undefined;
  if (ovRes.error) return renderProblem('overview', 'Overview', friendly(ovRes.error));
  const rows = ovRes.data || [];
  const reload = () => renderOverview(true);
  const behind = rows.filter((r) => r.on_track === 'behind').length;

  const row = (r) => {
    const t = track(r);
    const missing = r.slots_soon_without_topic;
    return h('tr', { 'data-client': r.client_id },
      h('th', { scope: 'row' }, h('div', { class: 'cell-title' }, h('a', { href: `#/clients/${r.client_id}` }, r.name),
        statusPill(r.client_status === 'active' ? 'active' : 'paused'))),
      h('td', { 'data-label': 'On track', 'data-track': t.cls }, h('div', {}, h('span', { class: `pill ${TRACK_TONE[t.cls] || ''}`.trim() }, t.label),
        r.behind_reason ? note('is-danger', r.behind_reason) : null,
        frequency(r) === t.label ? null : note('', frequency(r), r.schedule_enabled ? [h('br'), r.timezone] : null),
        r.unread_alerts ? note('', `${r.unread_alerts} unread alert${r.unread_alerts === 1 ? '' : 's'}`) : null)),
      COUNT_COLUMNS.map(([key, label]) => h('td', { class: `is-num${Number(r[key]) ? '' : ' is-zero'}`, 'data-count': key, 'data-label': label }, String(r[key] ?? 0))),
      h('td', { 'data-label': 'Last generated' }, r.last_generated_at ? h('div', {}, fmtDate(r.last_generated_at),
        note('', r.last_generated_title || 'Untitled blog')) : h('span', { class: 'text-muted' }, 'None yet')),
      h('td', { 'data-label': 'Next planned' }, r.next_planned_at ? h('div', {}, fmtDate(r.next_planned_at), note('', r.next_planned_title || 'No topic yet'))
        : h('span', { class: 'text-muted' }, r.schedule_enabled ? 'None planned' : '—')),
      h('td', { class: 'is-num', 'data-label': 'Queued topics' }, h('div', {}, String(r.queued_topics ?? 0),
        missing ? note('is-warning', `${missing} slot${missing === 1 ? '' : 's'} this week without a topic`) : null)));
  };
  const heads = [['Client'], ['On track'], ...COUNT_COLUMNS.map(([, label]) => [label, 'is-num']), ['Last generated'], ['Next planned'], ['Queued topics', 'is-num']];

  return render(shell('overview', 'Overview', [
    pageHeader('Overview', {
      subtitle: 'How each client is doing. Counts are blogs whose status was set in the period, from the blog records '
        + '(their status and when it last changed); Planned is calendar slots still to '
        + 'come. On track compares the client\'s schedule this week or month with its missed, failed and overdue slots.',
      actions: segmented('Counts for', 'period', [['week', 'This week'], ['month', 'This month']], period, (p) => { state.overviewPeriod = p; reload(); }),
    }),
    h('section', { class: 'card', 'aria-labelledby': 'h-ov' },
      h('div', { class: 'card-body' }, h('div', { class: 'card-header' }, h('h2', { class: 'card-title', id: 'h-ov' }, period === 'week' ? 'This week' : 'This month'),
        h('div', { class: 'cluster' }, h('span', { class: 'badge' }, `${rows.length} client${rows.length === 1 ? '' : 's'}`),
          behind ? h('span', { class: 'pill is-danger' }, `${behind} behind`) : null))),
      h('div', { class: 'table-wrap' }, h('div', { class: 'table-scroll', tabindex: '0', role: 'group', 'aria-labelledby': 'h-ov' }, h('table', { class: 'table is-top is-wide' },
        h('thead', {}, h('tr', {}, heads.map(([label, cls]) => h('th', { scope: 'col', class: cls }, label)))),
        h('tbody', {}, rows.length ? rows.map(row)
          : h('tr', { class: 'table-empty' }, h('td', { colspan: heads.length }, emptyState('clients', 'No clients yet.')))),
        rows.length > 1 ? h('tfoot', {}, h('tr', {}, h('th', { scope: 'row' }, 'All clients'), h('td'),
          COUNT_COLUMNS.map(([key, label]) => h('td', { class: `is-num${total(rows, key) ? '' : ' is-zero'}`, 'data-label': label }, String(total(rows, key)))),
          h('td'), h('td'), h('td', { class: 'is-num', 'data-label': 'Queued topics' }, String(total(rows, 'queued_topics'))))) : null)))),
  ]));
}

const statusPill = (status) => pill(status === 'active' ? 'Active' : 'Paused', status);
const platformBadge = (p) => h('span', { class: 'badge' }, PLATFORM_LABEL[p] || p);

async function setStatus(client, status) {
  const verb = status === 'paused' ? 'Pause' : 'Reactivate';
  const note = status === 'paused'
    ? 'Research, topic planning and generation skip it until it is reactivated. Its queued rows wait.'
    : 'It is researched and generated again from the next run.';
  if (!await ask(`${verb} ${client.name}?\n\n${note}`, verb)) return false;
  const { error } = await sb.from('clients').update({ status }).eq('client_id', client.client_id);
  if (error) { toast(friendly(error), 'error'); return false; }
  toast(`${client.name} is ${status === 'paused' ? 'paused' : 'active again'}.`);
  return true;
}

// ---------------------------------------------------------------------------
// Client list
// ---------------------------------------------------------------------------
async function renderClientList() {
  const here = stillHere();
  renderLoading('clients', 'Clients', 'Loading clients…');
  const { data, error } = await sb.from('clients')
    .select('client_id,name,website_url,platform,niche,status,logo_path,logo_url').order('client_id');
  const { data: researched } = await sb.from('site_profiles').select('client_id,profile,logo_url');
  if (!here()) return undefined;
  // A blank niche shows the one site research found.
  const foundNiche = Object.fromEntries((researched || []).map((r) => [r.client_id, researchText(r.profile, 'niche')]));
  if (error) return renderProblem('clients', 'Clients', friendly(error));
  const clients = data || [];
  const f = state.filters;
  const rowLogo = clientLogos(researched, 'is-row');

  const tbody = h('tbody');
  const count = h('p', { role: 'status' });
  const stats = h('div', { class: 'stats', role: 'group', 'aria-label': 'Client totals' });
  const statusButtons = [['all', 'All'], ['active', 'Active'], ['paused', 'Paused']].map(([v, label]) =>
    h('button', { type: 'button', 'aria-pressed': String(f.status === v), onclick: () => { f.status = v; refresh(); } }, label));
  const search = h('input', { class: 'input', type: 'search', 'aria-label': 'Search clients', id: 'q', value: f.q, placeholder: 'Name, URL, niche or client ID',
    oninput: (e) => { f.q = e.target.value; refresh(); } });
  const platform = h('select', { class: 'input', id: 'platform', 'aria-label': 'Platform', onchange: (e) => { f.platform = e.target.value; refresh(); } },
    h('option', { value: '' }, 'All platforms'),
    PLATFORMS.map(([v, label]) => h('option', { value: v, selected: f.platform === v }, label)));

  function clearFilters() {
    Object.assign(f, { q: '', status: 'all', platform: '' });
    search.value = ''; platform.value = '';
    refresh();
    search.focus();
  }
  function refresh() {
    statusButtons.forEach((b, i) => b.setAttribute('aria-pressed', String(['all', 'active', 'paused'][i] === f.status)));
    const q = f.q.trim().toLowerCase();
    const shown = clients.filter((c) => (f.status === 'all' || c.status === f.status)
      && (!f.platform || c.platform === f.platform)
      && (!q || [c.name, c.website_url, c.niche || foundNiche[c.client_id], c.client_id].some((v) => (v || '').toLowerCase().includes(q))));
    fill(tbody, ...shown.map((c) => {
      const verb = c.status === 'active' ? 'Pause' : 'Reactivate';
      const toggle = h('button', { type: 'button', id: `toggle-${c.client_id}`, 'aria-label': `${verb} ${c.name}`, class: `btn btn-ghost btn-sm ${c.status === 'active' ? 'is-warning' : 'is-success'}` },
        icon(c.status === 'active' ? 'pause' : 'play'), verb);
      toggle.addEventListener('click', async () => {
        const next = c.status === 'active' ? 'paused' : 'active';
        if (await setStatus(c, next)) {
          c.status = next;
          refresh();   // rebuilds the rows: put the focus back on this one, or on the filter that hid it
          (document.getElementById(toggle.id) || statusButtons.find((b) => b.getAttribute('aria-pressed') === 'true')).focus();
        }
      });
      const niche = c.niche || foundNiche[c.client_id];
      const site = httpsUrl(c.website_url) || (/^http:\/\//.test(c.website_url || '') ? c.website_url : '');
      return h('tr', { class: c.status === 'paused' ? 'is-paused' : null },
        h('th', { scope: 'row' }, h('div', { class: 'cell-client' }, rowLogo(c), h('div', { class: 'cell-title' },
          h('a', { href: `#/clients/${c.client_id}` }, c.name)))),
        h('td', { 'data-label': 'Website' }, site ? sitePill(site) : h('span', { class: 'text-muted break' }, c.website_url || '—')),
        h('td', { 'data-label': 'Platform' }, platformBadge(c.platform)),
        h('td', { 'data-label': 'Niche' }, niche ? h('span', { class: 'cell-niche', title: niche }, niche) : h('span', { class: 'text-muted' }, 'Auto-detected')),
        h('td', { 'data-label': 'Status' }, statusPill(c.status)),
        h('td', {}, h('div', { class: 'table-actions' }, !can('clients.write')
          ? linkButton('View', `#/clients/${c.client_id}`, { icon: 'view', kind: 'btn-ghost btn-sm is-info', 'aria-label': `View ${c.name}` })
          : [linkButton('Edit', `#/clients/${c.client_id}/edit`, { icon: 'edit', kind: 'btn-ghost btn-sm is-info', 'aria-label': `Edit ${c.name}` }), toggle])));
    }));
    if (!shown.length) {
      tbody.append(h('tr', { class: 'table-empty' }, h('td', { colspan: 6 }, clients.length
        ? emptyState('search', 'No client matches these filters.', null, button('Clear filters', { onclick: clearFilters }))
        : can('clients.write') ? emptyState('clients', 'No clients yet. Add the first one.', null, linkButton('Add client', '#/clients/new', { icon: 'plus' }))
          : emptyState('clients', 'No clients yet.'))));
    }
    count.textContent = `Showing ${shown.length} of ${clients.length} client${clients.length === 1 ? '' : 's'}`;
    const active = clients.filter((c) => c.status === 'active').length;
    fill(stats, ...[
      ['clients', 'Total clients', clients.length, 'In the registry', ''],
      ['play', 'Active', active, clients.length ? `${Math.round((active / clients.length) * 100)}% of clients` : 'None yet', 'is-success'],
      ['pause', 'Paused', clients.length - active, 'Skipped by every run', 'is-warning'],
      ['grid', 'Platforms', new Set(clients.map((c) => c.platform).filter(Boolean)).size,
        `${clients.filter((c) => c.platform === 'wordpress').length} on WordPress`, 'is-info'],
    ].map((args) => statTile(...args)));
  }

  refresh();
  return render(shell('clients', 'Clients', [
    pageHeader('Clients', {
      subtitle: 'Central registry. Research, topic planning and generation read their settings from here. Paused clients are skipped.',
      actions: can('clients.write') ? linkButton('Add client', '#/clients/new', { icon: 'plus', kind: 'btn-primary' }) : null,
    }),
    stats,
    h('div', { class: 'filter-bar' },
      h('div', { class: 'search' }, icon('search'), search,
        h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm', 'aria-label': 'Clear search', 'data-tip': 'Clear search', onclick: () => { f.q = ''; search.value = ''; refresh(); search.focus(); } }, icon('close'))),
      h('div', { class: 'seg', role: 'group', 'aria-label': 'Status' }, statusButtons),
      platform),
    h('div', { class: 'card table-wrap is-registry' }, h('table', { class: 'table is-clients' },
      h('thead', {}, h('tr', {}, ['Client', 'Website', 'Platform', 'Niche', 'Status', 'Actions'].map((t) => h('th', { scope: 'col' }, t)))),
      tbody), h('div', { class: 'card-footer' }, count)),
  ]));
}

// ---------------------------------------------------------------------------
// Add / edit client
// ---------------------------------------------------------------------------
// Each client's logo: its own upload, else the one site research found, else its initials.
// Returns a function that draws the box for a client; each logo is looked up once.
function clientLogos(profiles, cls) {
  const siteLogos = new Map((profiles || []).map((r) => [r.client_id, httpsUrl(r.logo_url)]));
  const logos = new Map();
  return (c) => {
    const box = h('span', { class: `avatar ${cls}`, 'aria-hidden': 'true' }, initials(c.name) || '·');
    if (!logos.has(c.client_id)) logos.set(c.client_id, logoSrc(c).then((src) => src || siteLogos.get(c.client_id) || ''));
    logos.get(c.client_id).then((src) => {
      if (!src) return;
      const img = logoImg(src, '');
      img.addEventListener('error', () => { box.classList.remove('has-logo'); fill(box, initials(c.name) || '·'); });
      box.classList.add('has-logo');
      fill(box, img);
    });
    return box;
  };
}

async function logoSrc(client) {
  if (client.logo_path) {
    const { data } = await sb.storage.from(LOGO_BUCKET).createSignedUrl(client.logo_path, 600);
    if (data && data.signedUrl) return data.signedUrl;
  }
  return client.logo_url || '';
}

function logoImg(src, alt) {
  return src ? h('img', { src, alt, referrerpolicy: 'no-referrer' }) : null;
}

// Site research saved for a client (site_profiles.profile): one text field, or a list field.
function researchText(profile, key) {
  const v = profile && typeof profile === 'object' ? profile[key] : '';
  return typeof v === 'string' ? v.trim() : '';
}
function researchList(profile, key) {
  const v = profile && typeof profile === 'object' ? profile[key] : null;
  return Array.isArray(v) ? v.filter((x) => typeof x === 'string' && x.trim()).map((x) => x.trim()) : [];
}
// A client's saved site research. Before migrations 20261225000000 (logo) and 20261227000000
// (image style) those columns are missing: the profile still shows, without them.
async function siteResearch(clientId) {
  const read = (cols) => sb.from('site_profiles').select(cols).eq('client_id', clientId).maybeSingle();
  let res = await read('profile,profile_updated_at,logo_url,logo_checked_at,image_style,image_style_checked_at');
  if (res.error) res = await read('profile,profile_updated_at,logo_url,logo_checked_at');
  return res.error ? read('profile,profile_updated_at') : res;
}
const httpsUrl = (url) => (typeof url === 'string' && /^https:\/\/[^\s"'<>]+$/.test(url) ? url : '');

async function renderClientForm(clientId) {
  const here = stillHere();
  const editing = Boolean(clientId);
  const page = { crumbs: [['Clients', '/clients']] };
  if (editing) page.crumbs.push([clientId, `/clients/${clientId}`]);
  let c = {
    name: '', website_url: '', platform: 'wordpress', status: 'active', niche: '', tone_of_voice: '',
    target_audience: '', keywords: [], content_pillars: [], logo_url: '', logo_path: '', notes: '',
    min_queue: null, max_per_day: null, image_style: '', image_text: 'auto', show_toc: true, hidden_graphics: [],
  };
  if (editing) {
    renderLoading('clients', 'Edit client', 'Loading…', page);
    const { data, error } = await sb.from('clients').select('*').eq('client_id', clientId).maybeSingle();
    if (!here()) return undefined;
    if (error) return renderProblem('clients', 'Edit client', friendly(error), page);
    if (!data) return renderProblem('clients', 'Client not found', `${clientId} was not found.`, { crumbs: page.crumbs.slice(0, 1) }, false);
    c = data;
    page.crumbs[1][0] = c.name;
  }
  let sched = null;
  if (editing) {
    const { data: row, error: sErr } = await sb.from('client_schedules').select('*').eq('client_id', clientId).maybeSingle();
    if (!here()) return undefined;
    if (sErr) return renderProblem('clients', 'Edit client', friendly(sErr), page);
    sched = row;
  }

  const name = h('input', { type: 'text', id: 'name', value: c.name, maxlength: 200, placeholder: 'e.g. POSH Workplace', required: true });
  const url = h('input', { type: 'url', id: 'website_url', value: c.website_url, maxlength: 500, placeholder: 'https://example.com', required: true });
  const urlHint = 'The public address of the site to research. It is tidied up when you save.';
  url.addEventListener('blur', () => {
    const r = normalizeSiteUrl(url.value);
    if (r.url) { url.value = r.url; setErr('website_url', ''); }
  });
  const niche = h('input', { type: 'text', id: 'niche', value: c.niche, maxlength: 200, placeholder: 'Auto-detect from site' });
  const tone = h('input', { type: 'text', id: 'tone', value: c.tone_of_voice, maxlength: 300, placeholder: 'e.g. Expert, plain-spoken, reassuring' });
  const audience = h('textarea', { id: 'audience', maxlength: 1000, placeholder: 'Who reads this blog and what they need' });
  audience.value = c.target_audience;
  const keywords = h('textarea', { id: 'keywords', placeholder: 'Comma-separated, e.g. keyword one, keyword two' });
  keywords.value = (c.keywords || []).join(', ');

  // Content pillars: tags
  let pillars = [...(c.content_pillars || [])];
  const pillarInput = h('input', { type: 'text', id: 'pillars', placeholder: 'Add a pillar and press Enter', maxlength: 150, 'aria-describedby': 'pillars-hint pillars-err' });
  const pillarChip = (p) => {
    const chip = h('span', { class: 'chip' }, p, h('button', { type: 'button', 'aria-label': `Remove pillar ${p}`, onclick: () => {
      pillars = pillars.filter((x) => x !== p);
      chip.classList.add('is-leaving');
      whenStill(chip, () => chip.remove());
      drawSummary();
      pillarInput.focus();
    } }, icon('close')));
    return chip;
  };
  const pillarChips = h('div', { class: 'chips' }, pillars.map(pillarChip));
  const addPillars = () => {
    for (const p of splitList(pillarInput.value)) {
      if (pillars.length >= 12) { setErr('pillars', 'Up to 12 pillars.'); break; }
      if (!pillars.some((x) => x.toLowerCase() === p.toLowerCase())) { pillars.push(p); pillarChips.append(pillarChip(p)); }
    }
    pillarInput.value = '';
    drawSummary();
  };
  pillarInput.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); addPillars(); } });
  pillarInput.addEventListener('blur', addPillars);

  const radios = (nameAttr, options, current) => h('div', { class: 'choices' }, options.map(([v, label, extra]) =>
    h('label', { class: 'choice' }, h('input', { type: 'radio', name: nameAttr, value: v, checked: current === v }), label,
      extra ? h('small', {}, extra) : null)));
  const platformGroup = radios('platform', PLATFORMS, c.platform);
  const statusGroup = radios('status', [['active', 'Active'], ['paused', 'Paused', '— skipped by research and generation']], c.status);

  // Logo
  let pendingFile = null;
  let removeLogo = false;
  const logoBox = h('div', { class: 'avatar is-drop' }, 'Logo');
  const tile = h('div', { class: 'avatar is-tile' });   // the same logo in the summary
  let logoShown = '';
  const showLogo = (src) => {
    logoShown = src || '';
    fill(logoBox, src ? logoImg(src, 'Client logo') : 'Logo');
    drawSummary();
  };
  const fileInput = h('input', { type: 'file', accept: Object.keys(LOGO_TYPES).join(','), class: 'sr-only', id: 'logo-file' });
  const logoUrl = h('input', { type: 'url', id: 'logo_url', value: c.logo_url, placeholder: 'https://example.com/logo.png' });
  const removeBtn = button('Remove uploaded logo', { icon: 'trash', kind: 'btn-danger-ghost' });
  removeBtn.classList.toggle('hidden', !c.logo_path);
  fileInput.addEventListener('change', () => {
    const file = fileInput.files[0];
    setErr('logo_url', '');
    if (!file) return;
    if (!LOGO_TYPES[file.type]) { setErr('logo_url', 'Use a PNG, JPEG or WebP image (SVG cannot be drawn onto featured images).'); return; }
    if (file.size > MAX_LOGO_BYTES) { setErr('logo_url', 'The logo must be under 5 MB.'); return; }
    pendingFile = file;
    removeLogo = false;
    showLogo(URL.createObjectURL(file));
    removeBtn.classList.remove('hidden');
  });
  removeBtn.addEventListener('click', () => {
    pendingFile = null; removeLogo = true; fileInput.value = '';
    showLogo(normalizeLogoUrl(logoUrl.value).url || '');
    removeBtn.classList.add('hidden');
  });
  logoUrl.addEventListener('change', () => { if (!pendingFile && (removeLogo || !c.logo_path)) showLogo(normalizeLogoUrl(logoUrl.value).url || ''); });
  logoSrc(c).then(showLogo);

  const notes = h('textarea', { id: 'notes', maxlength: 5000, placeholder: 'Anything the team should know. Never put CMS passwords or API keys here.' });
  notes.value = c.notes;
  // Featured image look (src/image_style.py). Blank: the style site research learned from the client's blog images.
  const imageStyle = h('textarea', { id: 'image_style', maxlength: 700, placeholder: 'Learned from the blog — e.g. Editorial photo, navy and gold palette, warm wood desk, gavel and law books' });
  imageStyle.value = c.image_style || '';
  const imageTextGroup = radios('image_text', IMAGE_TEXT, IMAGE_TEXT.some(([v]) => v === c.image_text) ? c.image_text : 'auto');
  // Article layout: the "In this article" contents box and the graphic kinds this client does not want.
  const showToc = h('input', { type: 'checkbox', id: 'show_toc', checked: c.show_toc !== false });
  const hiddenGraphics = new Set(c.hidden_graphics || []);
  const graphicBoxes = h('div', { class: 'choices', id: 'graphics' }, GRAPHIC_KINDS.map(([v, label]) =>
    h('label', { class: 'choice' }, h('input', { type: 'checkbox', name: 'graphic_kind', value: v, checked: !hiddenGraphics.has(v) }), label)));
  const minQueue = h('input', { type: 'number', id: 'min_queue', min: 0, max: 50, step: 1, value: c.min_queue ?? '', placeholder: 'Default' });
  const maxPerDay = h('input', { type: 'number', id: 'max_per_day', min: 0, max: 100, step: 1, value: c.max_per_day ?? '', placeholder: 'Default' });

  // Publishing schedule (TK-1523)
  const schedOn = h('input', { type: 'checkbox', id: 'sched_enabled', checked: Boolean(sched && sched.enabled) });
  const schedEd = scheduleEditor(sched || SCHEDULE_DEFAULT);
  const schedFields = schedEd.el;
  const showSched = () => schedFields.classList.toggle('hidden', !schedOn.checked);
  schedOn.addEventListener('change', showSched);
  showSched();

  const formError = h('div', { class: 'form-error', role: 'alert' });
  function setErr(id, text) {
    const el = document.getElementById(`${id}-err`);
    if (el) el.textContent = text;
    const input = document.getElementById(id);
    if (input) input.setAttribute('aria-invalid', text ? 'true' : 'false');
  }
  const optInt = (input, max) => {
    const v = input.value.trim();
    if (!v) return { value: null };
    const n = Number(v);
    return Number.isInteger(n) && n >= 0 && n <= max ? { value: n } : { error: `A whole number from 0 to ${max}.` };
  };

  const readSchedule = () => ({ enabled: schedOn.checked, ...schedEd.read() });

  const save = button(editing ? 'Save changes' : 'Save client', { type: 'submit', kind: 'btn-primary' });
  const title = editing ? 'Edit client' : 'Add client';
  const sections = h('div', { class: 'detail-main' },
    pageHeader(title, { subtitle: editing ? `${clientId} · the ID never changes.` : 'The client gets its ID when you save.' }),
    card('h-basics', 'Basics', {},
      grid2(
        field('name', 'Client name', name),
        field('website_url', 'Website URL (research site)', url, urlHint)),
      h('fieldset', { class: 'field' }, h('legend', {}, 'Platform'), platformGroup),
      h('fieldset', { class: 'field' }, h('legend', {}, 'Status'), statusGroup)),
    card('h-profile', 'Content profile', { desc: 'Used by site research, topic planning and blog generation. Leave any field blank to use what site research detects.'
      + (editing ? ' Saving a change here researches the profile again with your settings, replaces the saved topic ideas, and every blog written after it uses the new tone and audience.' : '') },
      grid2(
        field('niche', 'Niche / industry', niche),
        field('tone', 'Tone of voice', tone),
        field('audience', 'Target audience', audience),
        field('keywords', 'Keywords', keywords, 'Topic planning builds articles around these, one focus keyword per article.')),
      h('div', { class: 'field' }, h('label', { for: 'pillars' }, 'Content pillars'), h('div', { class: 'chip-input' }, pillarChips, pillarInput),
        h('span', { class: 'field-hint', id: 'pillars-hint' }, 'Each pillar becomes a topic-planning theme. Up to 12.'), h('span', { class: 'field-error', id: 'pillars-err' }))),
    card('h-brand', 'Branding & notes', {},
      h('div', { class: 'cluster gap-4' }, logoBox,
        h('div', { class: 'stack flex-1' },
          h('div', { class: 'cluster' }, fileInput, h('label', { class: 'btn', for: 'logo-file' }, icon('upload'), 'Upload logo'), removeBtn),
          field('logo_url', '…or logo URL', logoUrl, 'Used on featured images. An uploaded logo is used before the URL. PNG, JPEG or WebP.'))),
      field('image_style', 'Featured image style', imageStyle, 'Every featured image is new, drawn in this style. Leave blank to use the style site research learned from the client\'s own blog images. A title on the image is set by the pipeline in the client\'s brand colours, spelled exactly.'),
      h('fieldset', { class: 'field' }, h('legend', {}, 'Blog title on images'), imageTextGroup),
      h('fieldset', { class: 'field', 'aria-describedby': 'graphics-hint' }, h('legend', {}, 'Article layout'),
        h('label', { class: 'choice', for: 'show_toc' }, showToc, 'Show the “In this article” contents box at the top of long posts'),
        h('span', { class: 'field-label' }, 'Graphics the articles may use'),
        graphicBoxes,
        h('span', { class: 'field-hint', id: 'graphics-hint' }, 'Turn the contents box off when the website builds its own from the H2 headings. '
          + 'Untick a graphic kind to never use it for this client. Tables are always allowed.')),
      field('notes', 'Notes', notes)),
    card('h-sched', 'Publishing schedule', { desc: 'With a schedule, the next four weeks of blogs appear in the content calendar and one topic is generated at each planned time. Without one, topics are generated as soon as they are queued. Changing these rules plans the calendar again from the next scheduled run; blogs the team moved or changed there are kept.' },
      h('label', { class: 'choice', for: 'sched_enabled' }, schedOn, 'Publish on a schedule'),
      schedFields),
    card('h-plan', 'Planning queue (optional)', { desc: 'Leave blank to use the defaults. With a schedule, topics are planned ahead for the next four weeks of slots.' },
      grid2(
        field('min_queue', 'Keep this many planned topics waiting', minQueue),
        field('max_per_day', 'Plan at most this many topics a day', maxPerDay))));

  // What has been filled in so far, beside the form with Save and Cancel. Redrawn from the fields on every change.
  const summary = h('div', { class: 'summary-body', tabindex: '0', role: 'group', 'aria-label': 'What you have added' });
  const form = h('form', { class: 'detail is-form', novalidate: true, onsubmit: (e) => { e.preventDefault(); submit(); } },
    sections,
    h('aside', { class: 'summary', 'aria-labelledby': 'h-summary' },
      h('div', { class: 'summary-card' }, h('h2', { class: 'card-title', id: 'h-summary' }, editing ? 'Client summary' : 'What you have added'), summary),
      h('div', { class: 'form-actions' }, formError, linkButton('Cancel', editing ? `#/clients/${clientId}` : '#/clients'), save)));
  function drawSummary() {
    const picked = (key) => form.querySelector(`input[name=${key}]:checked`)?.value;
    const text = (input) => input.value.trim();
    const words = splitList(keywords.value);
    const schedule = readSchedule();
    const logo = pendingFile ? `New upload: ${pendingFile.name}` : c.logo_path && !removeLogo ? 'Uploaded' : text(logoUrl) ? 'From the logo URL' : '';
    const queue = [text(minQueue) && `${text(minQueue)} waiting`, text(maxPerDay) && `${text(maxPerDay)} a day at most`].filter(Boolean).join(' · ');
    // [label, value, what a blank one means]
    const details = [
      ['Niche / industry', text(niche), 'Auto-detected'], ['Tone of voice', text(tone), 'Auto-detected'], ['Target audience', text(audience), 'Auto-detected'],
      [`Keywords${words.length ? ` (${words.length})` : ''}`, words.join(', '), 'None set'],
      [`Content pillars${pillars.length ? ` (${pillars.length})` : ''}`, pillars.join(', '), 'Auto-detected'],
      ['Logo', logo, 'Found on the website'], ['Image style', text(imageStyle), 'Learned from the blog'], ['Notes', text(notes), 'None'],
      ['Publishing schedule', schedule.enabled ? describeSchedule(schedule) : '', 'Not scheduled'], ['Planning queue', queue, 'Defaults'],
    ];
    const done = details.filter(([, value]) => value).length;
    const row = ([label, value, blank]) => h('div', { class: value ? 'is-set' : null }, h('dt', {}, value ? icon('check') : null, label), h('dd', {}, value || blank));
    fill(tile, logoShown ? logoImg(logoShown, '') : initials(name.value) || '?');
    fill(summary,
      h('div', { class: 'summary-client' }, tile, h('div', { class: 'cell-title' }, h('span', {}, text(name) || 'New client'),
        h('span', { class: 'text-muted text-sm break' }, normalizeSiteUrl(url.value).url || 'No website yet'))),
      h('div', { class: 'cluster' }, statusPill(picked('status')), platformBadge(picked('platform'))),
      h('div', { class: 'stack gap-1' }, h('progress', { class: 'meter', max: String(details.length), value: String(done), 'aria-label': 'Details filled in' }),
        h('span', { class: 'text-muted text-xs' }, `${done} of ${details.length} details filled in`)),
      h('dl', { class: 'summary-list' }, details.map(row)));
  }
  form.addEventListener('input', (e) => {
    // Cleared while typing, not on leaving the field: a message that goes as you click elsewhere moves the page under the pointer.
    if (e.target.getAttribute('aria-invalid') === 'true') setErr(e.target.id, '');
    drawSummary();
  });
  form.addEventListener('change', drawSummary);
  drawSummary();

  async function submit() {
    formError.replaceChildren();
    ['name', 'website_url', 'logo_url', 'min_queue', 'max_per_day', 'pillars', 'sched_count', 'sched_days', 'sched_tz', 'sched_time'].forEach((id) => setErr(id, ''));
    addPillars();
    const site = normalizeSiteUrl(url.value);
    const logo = normalizeLogoUrl(logoUrl.value);
    const mq = optInt(minQueue, 50);
    const mpd = optInt(maxPerDay, 100);
    let bad = null;
    if (!name.value.trim()) { setErr('name', 'Enter the client name.'); bad = bad || name; }
    if (site.error) { setErr('website_url', site.error); bad = bad || url; }
    if (logo.error) { setErr('logo_url', logo.error); bad = bad || logoUrl; }
    if (mq.error) { setErr('min_queue', mq.error); bad = bad || minQueue; }
    if (mpd.error) { setErr('max_per_day', mpd.error); bad = bad || maxPerDay; }
    const schedule = readSchedule();
    if (schedule.enabled) bad = bad || schedEd.check();
    if (bad) { bad.focus(); return; }
    // Switching a schedule off empties the client's topic queue (the database does it).
    if (sched && sched.enabled && !schedule.enabled && !(await ask('Switch the publishing schedule off?\n\n'
      + 'Every queued topic of this client that has not started is removed from the queue, and its waiting rows in the sheet are cancelled, so nothing is generated straight away. '
      + 'Blogs already being written or done, and backlog ideas, are kept.', 'Switch off and empty the queue', true))) return;
    url.value = site.url;

    const payload = {
      name: name.value.trim(), website_url: site.url,
      platform: form.querySelector('input[name=platform]:checked')?.value || 'other',
      status: form.querySelector('input[name=status]:checked')?.value || 'active',
      niche: niche.value.trim(), tone_of_voice: tone.value.trim(), target_audience: audience.value.trim(),
      keywords: splitList(keywords.value), content_pillars: pillars,
      logo_url: logo.url, notes: notes.value.trim(), min_queue: mq.value, max_per_day: mpd.value,
      image_style: imageStyle.value.trim(), image_text: form.querySelector('input[name=image_text]:checked')?.value || 'auto',
      show_toc: showToc.checked,
      hidden_graphics: [...form.querySelectorAll('input[name=graphic_kind]')].filter((b) => !b.checked).map((b) => b.value),
    };
    if (removeLogo) payload.logo_path = '';

    await busy(save, async () => {
      const query = editing
        ? sb.from('clients').update(payload).eq('client_id', clientId).select('client_id,logo_path').single()
        : sb.from('clients').insert(payload).select('client_id,logo_path').single();
      const { data: saved, error } = await query;
      if (error) {
        // A duplicate website: name the client that already has it, with a link to it.
        const dup = error.code === '23505'
          ? (await sb.from('clients').select('client_id,name').eq('website_host', hostOf(site.url)).neq('client_id', clientId || '').maybeSingle()).data
          : null;
        if (dup) {
          const text = `${dup.name} already uses this website.`;
          fill(formError, alertBox('danger', [text, ' ', h('a', { href: `#/clients/${dup.client_id}` }, `Open ${dup.name}`)], { role: 'alert' }));
          setErr('website_url', text);
          return;
        }
        fill(formError, alertBox('danger', friendly(error)));
        if (error.code === '23505' || /website_url/.test(error.message || '')) setErr('website_url', friendly(error));
        return;
      }
      const id = saved.client_id;
      // Saved only when switched on, or to switch an existing schedule off (its rules are kept).
      if (schedule.enabled || sched) {
        const { error: e3 } = await sb.from('client_schedules')
          .upsert({ client_id: id, ...(schedule.enabled ? schedule : { enabled: false }) }, { onConflict: 'client_id' });
        if (e3) {
          toast(`Client saved, but the schedule was not: ${friendly(e3)}`, 'error');
          return go(`/clients/${id}/edit`);
        }
      }
      const oldPath = c.logo_path;
      if (pendingFile) {
        const path = `${id}/logo-${Date.now()}.${LOGO_TYPES[pendingFile.type]}`;
        const up = await sb.storage.from(LOGO_BUCKET).upload(path, pendingFile, { contentType: pendingFile.type, upsert: false });
        if (up.error) {
          toast(`Client saved, but the logo upload failed: ${friendly(up.error)}`, 'error');
          return go(`/clients/${id}/edit`);
        }
        const { error: e2 } = await sb.from('clients').update({ logo_path: path }).eq('client_id', id);
        if (e2) toast(`Client saved, but the logo could not be linked: ${friendly(e2)}`, 'error');
      }
      if (oldPath && (pendingFile || removeLogo)) await sb.storage.from(LOGO_BUCKET).remove([oldPath]);
      toast(editing ? 'Changes saved.' : `Client added as ${id}.`);
      go(`/clients/${id}`);
    });
  }

  return render(shell('clients', title, form, page), name);
}

// ---------------------------------------------------------------------------
// Publishing schedule fields (TK-1523): on the Edit client page and in the client page's
// "Schedule blogs" box. read() gives the rules to save; check() shows the first problem
// under its field and returns the input to focus, or null when the rules are fine.
// ---------------------------------------------------------------------------
const SCHEDULE_DEFAULT = { enabled: false, period: 'week', blogs_per_period: 2, days: [], time_of_day: '10:00', timezone: 'Asia/Kolkata', start_date: null };

function setFieldErr(id, text) {
  const el = document.getElementById(`${id}-err`);
  if (el) el.textContent = text;
  const input = document.getElementById(id);
  if (input) input.setAttribute('aria-invalid', text ? 'true' : 'false');
}

function scheduleEditor(s0 = SCHEDULE_DEFAULT) {
  const choice = (type, name, value, label, checked) =>
    h('label', { class: 'choice' }, h('input', { type, name, value, checked }), label);
  const periodGroup = h('div', { class: 'choices' }, [['week', 'Per week'], ['month', 'Per month']].map(([v, label]) =>
    choice('radio', 'sched_period', v, label, (s0.period || 'week') === v)));
  const schedCount = h('input', { type: 'number', id: 'sched_count', min: 1, max: 31, step: 1, value: s0.blogs_per_period });
  const dayBoxes = h('div', { class: 'choices', id: 'sched_days' }, WEEKDAYS.map(([v, label]) =>
    choice('checkbox', 'sched_day', v, label, (s0.days || []).includes(v))));
  const schedTime = h('input', { type: 'time', id: 'sched_time', value: String(s0.time_of_day || '10:00').slice(0, 5), required: true });
  const schedTz = h('input', { type: 'text', id: 'sched_tz', value: s0.timezone || 'Asia/Kolkata', list: 'tz-list', maxlength: 64, autocomplete: 'off' });
  const schedStart = h('input', { type: 'date', id: 'sched_start', value: s0.start_date || '' });
  const el = h('div', { class: 'form-stack' },
    grid2(
      h('fieldset', { class: 'field' }, h('legend', {}, 'Frequency'), periodGroup),
      field('sched_count', 'Blogs per period', schedCount)),
    h('fieldset', { class: 'field', 'aria-describedby': 'sched_days-hint sched_days-err' }, h('legend', {}, 'Preferred days'), dayBoxes,
      h('span', { class: 'field-hint', id: 'sched_days-hint' }, 'Weekly: pick as many days as blogs. Monthly: blogs are spread over the chosen weekdays. None = spread evenly.'),
      h('span', { class: 'field-error', id: 'sched_days-err' })),
    grid2(
      field('sched_time', 'Time of day', schedTime),
      field('sched_tz', 'Time zone', schedTz, 'Default Asia/Kolkata (IST).'),
      field('sched_start', 'Start date (optional)', schedStart, 'No blogs are scheduled before this date.')),
    h('datalist', { id: 'tz-list' }, COMMON_ZONES.map((z) => h('option', { value: z }))));
  const read = () => ({
    period: el.querySelector('input[name=sched_period]:checked')?.value || 'week',
    blogs_per_period: Number(schedCount.value),
    days: [...el.querySelectorAll('input[name=sched_day]:checked')].map((b) => Number(b.value)),
    time_of_day: schedTime.value || '10:00',
    timezone: schedTz.value.trim() || 'Asia/Kolkata',
    start_date: schedStart.value || null,
  });
  const check = () => {
    ['sched_count', 'sched_days', 'sched_tz', 'sched_time'].forEach((id) => setFieldErr(id, ''));
    const s = read();
    const problem = scheduleProblem({ period: s.period, count: s.blogs_per_period, days: s.days, tz: s.timezone });
    if (!problem) return null;
    setFieldErr(problem[0], problem[1]);
    return { sched_count: schedCount, sched_days: dayBoxes.querySelector('input'), sched_tz: schedTz }[problem[0]];
  };
  return { el, read, check };
}

// "Schedule blogs": the client's publishing schedule, set on its page (as well as in Edit settings).
// Saving leaves the rules in Supabase (client_schedules); the pipeline notices within seconds
// (runner.ScheduleWatch) and plans the content calendar: the coming slots, each given a topic.
// At each slot's time one blog is written and lands In Review. Nothing is published.
const SCHED_POLL_MS = 4000;
const SCHED_SLOW_MS = 2 * 60 * 1000;   // not planned this long: the pipeline is probably not running
const SCHED_STEPS = ['Schedule saved', 'Planning the content calendar', 'Blogs planned'];
// The rules changed after the scheduler last looked at them: their blogs are not planned yet.
const schedPending = (s) => Boolean(s && s.enabled && s.effective_from
  && (!s.last_checked_at || new Date(s.last_checked_at) < new Date(s.effective_from)));

const SLOT_SHOWN_MS = 15 * 60 * 1000;       // a scheduled blog that finished this recently is announced
const SLOT_MISSED_SHOWN_MS = 24 * 3600e3;   // a missed slot is reported this long
const SLOT_GRACE_MS = 6 * 3600e3;           // SCHEDULER_GRACE_HOURS: a due slot later than this is missed
const SLOT_STEPS = ['Time reached', 'Writing the blog', 'In Review'];

function scheduleBox(c, sch, reload) {
  const box = h('div', { class: 'generate-box', id: 'schedule-box', 'aria-live': 'polite' });
  const allowed = can('schedule.write');
  const active = c.status === 'active';
  let timer = 0;
  let mode = 'idle';      // idle | edit | follow
  let shown = null;       // the scheduled blog's progress or outcome, under the schedule
  let running = false;    // a scheduled blog was being written when last looked at
  const later = (ms) => { clearTimeout(timer); timer = setTimeout(refresh, ms); };
  const intro = (text) => h('div', { class: 'generate-text' }, h('strong', {}, 'Schedule blogs for this client'), h('span', {}, text));

  function idle(s) {
    mode = 'idle';
    const on = Boolean(s && s.enabled);
    const text = on
      ? [`${describeSchedule(s)}. `, s.next_slot_at ? `Next blog: ${fmtDate(s.next_slot_at)}. ` : '',
        'Each blog is written at its planned time and lands In Review; nothing is published.']
      : 'Set how often blogs are written. The coming blogs are planned in the content calendar, each with a topic, '
        + 'and each one is written at its time and lands In Review. Nothing is published.';
    let actions = null;
    if (allowed) {
      const open = button(on ? 'Change schedule' : 'Schedule blogs', { icon: on ? 'settings' : 'calendar', kind: on ? '' : 'btn-primary', id: 'schedule-blogs' });
      open.addEventListener('click', () => edit(s));
      const off = on ? button('Turn off', { kind: 'btn-ghost btn-sm', id: 'schedule-off' }) : null;
      if (off) off.addEventListener('click', () => turnOff(off));
      actions = h('div', { class: 'cluster' }, off, open);
    }
    fill(box, h('div', { class: 'generate-row' }, intro(text), actions),
      on && !active ? alertBox('warning', 'Paused: no blogs are planned or written until the client is reactivated.') : null,
      shown);
  }

  function edit(s) {
    mode = 'edit';
    const ed = scheduleEditor(s && s.client_id ? s : SCHEDULE_DEFAULT);
    const err = h('div', { class: 'form-error', role: 'alert' });
    const on = Boolean(s && s.enabled);
    const save = button(on ? 'Save schedule' : 'Schedule blogs', { type: 'submit', icon: 'calendar', kind: 'btn-primary', id: 'schedule-save' });
    const cancel = button('Cancel', { kind: 'btn-ghost', id: 'schedule-cancel', onclick: () => { idle(s); later(0); } });
    const form = h('form', { class: 'stack', novalidate: true, onsubmit: (e) => { e.preventDefault(); submit(); } },
      intro(on ? 'Change the rules below. Planned blogs the team has not moved are planned again under the new rules.'
        : 'Pick how often and when. The blogs are planned within seconds of saving.'),
      ed.el, err, h('div', { class: 'cluster' }, cancel, save));
    function submit() {
      return busy(save, async () => {
        err.replaceChildren();
        const bad = ed.check();
        if (bad) { bad.focus(); return; }
        const { data, error } = await sb.from('client_schedules')
          .upsert({ client_id: c.client_id, enabled: true, ...ed.read() }, { onConflict: 'client_id' }).select('*').single();
        if (error) { fill(err, alertBox('danger', friendly(error))); return; }
        toast(on ? 'Schedule saved.' : 'Schedule saved: planning the blogs.');
        follow(data);
      });
    }
    fill(box, form);
    form.querySelector('input')?.focus();
  }

  async function turnOff(btn) {
    const ok = await ask(`Turn off the publishing schedule of ${c.name}?\n\n`
      + 'Planned blogs that are not written yet are taken off the content calendar. Without a schedule, '
      + 'this client\'s planned topics are written as soon as they are queued. The rules are kept, so you can turn it on again.', 'Turn off');
    if (!ok) return;
    await busy(btn, async () => {
      const { error } = await sb.from('client_schedules').update({ enabled: false }).eq('client_id', c.client_id);
      if (error) return toast(friendly(error), 'error');
      toast('Schedule turned off.');
      reload();
    });
  }

  // After saving: wait for the scheduler to plan the calendar, then redraw the page.
  function follow(s) {
    if (!schedPending(s) || !active) { reload(); return; }
    mode = 'follow';
    const waited = Date.now() - new Date(s.effective_from).getTime();
    const label = waited > SCHED_SLOW_MS
      ? 'Still waiting: is the pipeline running (runner.py --mode scheduler)? Another run may also be busy.'
      : 'Planning the content calendar: the coming blogs and a topic for each…';
    fill(box,
      tracker({ label, warn: waited > SCHED_SLOW_MS, pct: 50, since: s.effective_from, barLabel: 'Schedule progress',
        steps: SCHED_STEPS, at: 1,
        tips: ['Laying out the coming publishing days…', 'Finding a fresh topic for each blog…', 'Checking it against what is already planned…'] }),
      h('span', { class: 'text-muted text-xs' }, `${describeSchedule(s)}. You can leave this page; it carries on.`));
    later(SCHED_POLL_MS);
  }

  // The scheduled blog of the slot that is due or being written: its progress, as Generate blog shows it.
  function progress(slot, title, writing) {
    const when = fmtDate(slot.planned_at || slot.slot_at);
    const waited = Date.now() - new Date(slot.planned_at || slot.slot_at).getTime();
    const label = writing ? `Writing the scheduled blog for ${when}: “${title || 'the blog'}”: the article and its images. This takes a few minutes.`
      : waited > SCHED_SLOW_MS ? `The blog planned for ${when} has not started yet. Is the pipeline running (runner.py --mode scheduler)? Another run may also be busy.`
        : slot.plan_id ? `The blog planned for ${when} is due: starting it now…`
          : `The blog planned for ${when} is due: planning its topic first…`;
    return h('div', { class: 'stack', id: 'schedule-progress' },
      tracker({ label, warn: !writing && waited > SCHED_SLOW_MS, pct: writing ? 70 : 20, since: slot.planned_at || slot.slot_at,
        barLabel: 'Scheduled blog progress', steps: SLOT_STEPS, at: writing ? 1 : 0,
        tips: writing ? GEN_TIPS.writing : GEN_TIPS.planning }));
  }

  // What the schedule is doing now: a blog being written or due, or one that just finished, failed or was missed.
  async function look() {
    const { data, error } = await sb.from('schedule_slots').select('slot_id,slot_at,planned_at,status,plan_id,blog_id,note,updated_at')
      .eq('client_id', c.client_id).order('planned_at', { ascending: false }).limit(20);
    if (error) return null;
    const now = Date.now();
    const time = (x) => new Date(x.planned_at || x.slot_at).getTime();
    const touched = (x) => new Date(x.updated_at || x.planned_at || x.slot_at).getTime();
    const slots = (data || []).filter((x) => !Number.isNaN(time(x)));
    const writing = slots.find((x) => x.status === 'claimed');
    const due = slots.filter((x) => x.status === 'planned' && time(x) <= now && now - time(x) < SLOT_GRACE_MS).sort((a, b) => time(a) - time(b))[0];
    const done = slots.filter((x) => ['filled', 'failed'].includes(x.status) && now - touched(x) < SLOT_SHOWN_MS).sort((a, b) => touched(b) - touched(a))[0];
    const missed = slots.filter((x) => x.status === 'missed' && now - touched(x) < SLOT_MISSED_SHOWN_MS).sort((a, b) => touched(b) - touched(a))[0];
    const upcoming = slots.filter((x) => x.status === 'planned' && time(x) > now).map(time).sort((a, b) => a - b)[0];
    const subject = writing || done;
    let blog = null;
    if (subject && subject.blog_id) {
      const res = await sb.from('blogs').select('blog_id,title,last_error').eq('blog_id', subject.blog_id).maybeSingle();
      blog = res.data || null;
    }
    return { writing, due, done, missed, upcoming, blog };
  }

  async function refresh() {
    if (!box.isConnected) return;   // the page was left or redrawn: this box is gone
    if (mode === 'follow') {        // just saved: wait until the scheduler has planned it
      const { data, error } = await sb.from('client_schedules').select('*').eq('client_id', c.client_id).maybeSingle();
      if (!box.isConnected || mode !== 'follow') return;
      if (error) { later(SCHED_POLL_MS); return; }   // a blip: try again
      if (schedPending(data) && active) { follow(data); return; }
      toast('Blogs planned: see the content calendar.');
      reload();
      return;
    }
    if (mode === 'edit') { later(SCHED_POLL_MS); return; }   // never redrawn under the person's typing
    if (!active || !(sch && sch.enabled)) return;             // nothing scheduled to follow
    const act = await look();
    if (!box.isConnected || mode !== 'idle') return;
    if (!act) { later(SCHED_POLL_MS); return; }   // a blip: try again
    const busyNow = act.writing || act.due;
    if (running && !busyNow) {   // the scheduled blog finished: the page redraws with it in the list
      toast(act.done && act.done.status === 'failed' ? 'The scheduled blog failed: see why on the page.' : 'The scheduled blog is ready In Review.',
        act.done && act.done.status === 'failed' ? 'error' : 'ok');
      reload();
      return;
    }
    running = Boolean(busyNow);
    const title = act.blog && act.blog.title;
    const when = (x) => fmtDate(x.planned_at || x.slot_at);
    shown = busyNow ? progress(act.writing || act.due, title, Boolean(act.writing))
      : act.done && act.done.status === 'filled'
        ? alertBox('success', [h('strong', {}, title || 'The scheduled blog'), ` (planned for ${when(act.done)}) is ready In Review below.`])
        : act.done ? alertBox('danger', [`The scheduled blog for ${when(act.done)} failed: `,
          (act.blog && act.blog.last_error) || act.done.note || 'see the blog below'], { role: 'alert' })
          : act.missed ? alertBox('warning', [`The blog planned for ${when(act.missed)} was missed: `, act.missed.note || 'it was not started in time.'])
            : null;
    idle(sch);
    // Look again while a blog is on its way, and when the next one is due (checked at least hourly).
    if (busyNow) later(SCHED_POLL_MS);
    else if (act.upcoming) later(Math.min(Math.max(act.upcoming - Date.now() + 2000, SCHED_POLL_MS), 3600e3));
  }

  if (schedPending(sch) && active) follow(sch);
  else { idle(sch); setTimeout(refresh, 0); }   // once the page holding the box is drawn
  return box;
}

// ---------------------------------------------------------------------------
// Client detail
// ---------------------------------------------------------------------------
// "Generate blog": one new blog for the client, now. The click leaves a request in Supabase
// (generate_requests); the pipeline picks it up within seconds, plans one topic and writes it,
// whatever the planning limits and the publishing schedule say. The box follows its progress
// until the blog is In Review. Nothing is published.
const GEN_STEPS = [['queued', 'Waiting for the pipeline'], ['planning', 'Planning a topic'], ['writing', 'Writing the blog'], ['done', 'In Review']];
const GEN_OPEN = new Set(['queued', 'planning', 'writing']);
const GEN_TIPS = {
  queued: ['The pipeline picks this up within seconds…'],
  planning: ['Checking what the blog already covers…', 'Finding a topic people search for…', 'Choosing the focus keyword…',
    'Picking internal links from the site…'],
  writing: ['Drafting the article…', 'Adding sources and internal links…', 'Running the quality checks…',
    'Designing the featured image…', 'Polishing the wording…'],
};
const GEN_POLL_MS = 4000;
const GEN_SLOW_QUEUE_MS = 2 * 60 * 1000;   // queued this long: the pipeline is probably not running
const GEN_STUCK_MS = 10 * 60 * 1000;       // taken but unchanged this long: it may be stopped (the database agrees at 10 min)

function generateBox(c, reload) {
  const box = h('div', { class: 'generate-box', id: 'generate-box', 'aria-live': 'polite' });
  const allowed = can('clients.write');
  const active = c.status === 'active';
  let timer = 0;
  let seen = null;   // the request shown, so a finish is noticed once

  const intro = (extra) => h('div', { class: 'generate-text' },
    h('strong', {}, 'Generate a blog for this client'),
    h('span', {}, extra || 'Plans one new topic and writes it now: the planning queue limits and the publishing schedule do not apply. '
      + 'The blog lands In Review here; nothing is published.'));

  const startBtn = () => {
    const btn = button('Generate blog', { icon: 'auto', kind: 'btn-primary', id: 'generate-blog',
      disabled: !active, title: active ? null : 'Reactivate the client to generate a blog' });
    btn.addEventListener('click', () => busy(btn, async () => {
      const { data, error } = await sb.rpc('request_blog_generation', { p_client_id: c.client_id });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');   // refused (403)
      show(data);
      schedule();
    }));
    return btn;
  };

  function show(r) {
    seen = r;
    if (!r || !GEN_OPEN.has(r.status)) {
      const recent = r && r.finished_at && Date.now() - new Date(r.finished_at).getTime() < 15 * 60 * 1000;
      const note = !recent ? null
        : r.status === 'done' ? alertBox('success', [h('strong', {}, r.title || 'The blog'), ' is ready In Review below.'])
          : r.status === 'failed' ? alertBox('danger', ['Generate blog failed: ', r.message || 'unknown error'], { role: 'alert' })
            : null;
      fill(box, h('div', { class: 'generate-row' },
        intro(active ? null : 'Paused: reactivate the client to generate a blog.'), allowed ? startBtn() : null), note);
      return;
    }
    const waited = Date.now() - new Date(r.created_at).getTime();
    const stuck = r.status !== 'queued' && Date.now() - new Date(r.updated_at || r.started_at || r.created_at).getTime() > GEN_STUCK_MS;
    const slowQueue = r.status === 'queued' && waited > GEN_SLOW_QUEUE_MS;
    const label = stuck ? 'No progress for over 10 minutes: the pipeline may have been stopped. Stop this request to try again.'
      : r.status === 'queued'
      ? (slowQueue ? 'Still waiting: is the pipeline running (runner.py --mode scheduler)? Another run may also be busy.'
        : 'Waiting for the pipeline to start…')
      : r.status === 'planning' ? 'Researching the site and planning a new topic…'
        : `Writing “${r.title || 'the blog'}”: the article and its images. This takes a few minutes.`;
    const pct = { queued: 10, planning: 35, writing: 70 }[r.status];
    let cancel = null;
    if ((r.status === 'queued' || stuck) && allowed) {
      cancel = button(stuck ? 'Stop' : 'Cancel', { kind: 'btn-sm btn-ghost', id: 'generate-cancel' });
      cancel.addEventListener('click', () => busy(cancel, async () => {
        const { data, error } = await sb.rpc('cancel_blog_generation', { p_id: r.id });
        if (error) return toast(friendly(error), 'error');
        if (data && data.code) return toast(friendly(data), 'error');
        toast(stuck ? 'Stopped. You can generate a blog again.' : 'Generate blog cancelled.');
        show(data);
      }));
    }
    fill(box,
      tracker({ label, warn: stuck || slowQueue, side: cancel, pct, since: r.created_at, barLabel: 'Generate blog progress',
        tips: GEN_TIPS[r.status] || [], steps: GEN_STEPS.map(([, s]) => s), at: GEN_STEPS.findIndex(([s]) => s === r.status) }),
      r.requested_by_email ? h('span', { class: 'text-muted text-xs' }, `Asked by ${r.requested_by_email} · ${fmtDate(r.created_at)}`) : null);
  }

  async function poll() {
    if (!box.isConnected) return;   // the page was left or redrawn: this box is gone
    const { data, error } = await sb.from('generate_requests').select('*').eq('client_id', c.client_id)
      .order('created_at', { ascending: false }).limit(1).maybeSingle();
    if (!box.isConnected) return;
    if (error) { schedule(); return; }   // a blip: try again
    const wasOpen = seen && GEN_OPEN.has(seen.status);
    show(data);
    if (data && GEN_OPEN.has(data.status)) schedule();
    else if (wasOpen && data && data.status === 'done') reload();   // the new blog appears in the list
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(poll, GEN_POLL_MS);
  }

  fill(box, h('div', { class: 'generate-row' }, intro(), h('span', { class: 'spinner', 'aria-hidden': 'true' })));
  setTimeout(poll, 0);   // once the page holding the box is drawn (poll stops for a box not on the page)
  return box;
}

// Site research of a newly added client (run-on-save, runner.NewClientWatch): the Content profile
// card shows a loader until the profile, logo and image style are saved, then the page is redrawn.
const RESEARCH_POLL_MS = 4000;
const RESEARCH_WINDOW_MS = 30 * 60 * 1000;      // a client older than this with no research is not "in progress"
const RESEARCH_SLOW_MS = 2 * 60 * 1000;         // nothing saved this long: the pipeline is probably not running
const RESEARCH_STEP_WAIT_MS = 10 * 60 * 1000;   // logo / image style not saved this long after the profile: show what there is
const RESEARCH_STEPS = ['Reading the website and building the profile', 'Finding the logo', 'Learning the featured image style'];
const RESEARCH_TIPS = [
  ['Reading the home page and the main pages…', 'Working out what the business sells…', 'Spotting the niche and who it is for…',
    'Listening for the brand’s tone of voice…', 'Choosing the content pillars the blog should own…'],
  ['Looking for the logo in the site header…', 'Checking the site icon and brand marks…'],
  ['Finding the featured images on the blog…', 'Reading their colours, light and layout…', 'Noting the headline type and brand colours…'],
];

// Which research step is still running for this client, or -1 when there is nothing to wait for.
// A content profile setting changed after the saved profile was built: the pipeline researches it
// again with the change (clients.profile_changed_at, set by the database). Shown for RESEARCH_WINDOW_MS.
function profileUpdating(c, site) {
  if (!c.profile_changed_at || !(site.profile && typeof site.profile === 'object')) return false;
  const changed = new Date(c.profile_changed_at).getTime();
  return changed > new Date(site.profile_updated_at || 0).getTime() && Date.now() - changed < RESEARCH_WINDOW_MS;
}

function researchStep(c, site) {
  if (c.status !== 'active') return -1;
  const found = site.profile && typeof site.profile === 'object';
  if (!found) return Date.now() - new Date(c.created_at).getTime() < RESEARCH_WINDOW_MS ? 0 : -1;
  if (profileUpdating(c, site)) return 0;
  if (Date.now() - new Date(site.profile_updated_at).getTime() > RESEARCH_STEP_WAIT_MS) return -1;
  // A column missing (older database) or a step that does not run counts as done.
  const logoDone = !('logo_checked_at' in site) || site.logo_checked_at || site.logo_url || c.logo_path || c.logo_url;
  if (!logoDone) return 1;
  const styleDone = !('image_style_checked_at' in site) || site.image_style_checked_at || c.image_style;
  return styleDone ? -1 : 2;
}

function researchLoader(c, site, reload) {
  const box = h('div', { class: 'generate-box', id: 'research-progress', 'aria-live': 'polite' });
  const updating = profileUpdating(c, site);
  const since = updating ? c.profile_changed_at : c.created_at;
  const draw = (step) => {
    const waited = Date.now() - new Date(since).getTime();
    const slow = step === 0 && waited > RESEARCH_SLOW_MS;
    fill(box,
      tracker({
        label: updating ? `Updating the content profile with your changes, from ${hostOf(c.website_url) || 'the website'}`
          : `Auto-detecting the content profile from ${hostOf(c.website_url) || 'the website'}`,
        tips: slow ? ['Still researching… If this takes long, check that the pipeline is running (runner.py --mode scheduler).']
          : RESEARCH_TIPS[step],
        steps: RESEARCH_STEPS, at: step, pct: [20, 65, 85][step], since, barLabel: 'Site research progress',
      }),
      h('span', { class: 'text-muted text-xs' }, updating
        ? 'Your settings are kept as they are; the rest of the profile is researched again to match them. Saved topic ideas made for the old profile were removed. You can leave this page; it carries on.'
        : 'The profile appears here when research finishes. You can leave this page; it carries on.'));
  };
  async function poll() {
    if (!box.isConnected) return;   // the page was left or redrawn
    const res = await siteResearch(c.client_id);
    if (!box.isConnected) return;
    if (!res.error && researchStep(c, res.data || {}) < 0) return reload();
    if (!res.error) draw(researchStep(c, res.data || {}));
    setTimeout(poll, RESEARCH_POLL_MS);
  }
  draw(researchStep(c, site));
  setTimeout(poll, RESEARCH_POLL_MS);
  return box;
}

async function renderClientDetail(clientId, inPlace = false) {
  const here = stillHere();
  const page = { crumbs: [['Clients', '/clients']] };
  if (!inPlace) renderLoading('clients', clientId, 'Loading…', page);
  const [{ data: c, error }, blogs, schedRes, slots, flow, poolRes, wpRes, deliveryRes, alertRes, siteRes] = await Promise.all([
    sb.from('clients').select('*').eq('client_id', clientId).maybeSingle(),
    sb.from('blogs').select('blog_id,title,status,legacy_sheet_row,published_url,created_at,status_changed_at,'
      + 'status_changed_by,scheduled_for,published_at,review_flag,last_error,draft_url,text_version,approval_needs_reason')
      .eq('client_id', clientId).order('created_at', { ascending: false }).limit(200),
    sb.from('client_schedules').select('*').eq('client_id', clientId).maybeSingle(),
    sb.from('schedule_slots').select('slot_at,status,blog_id,note').eq('client_id', clientId)
      .order('slot_at', { ascending: false }).limit(20),
    sb.from('blog_status_transitions').select('from_status,to_status,by_team,permission'),
    sb.from('client_link_pools').select('website_host,targets,sources,notes,refreshed_at,attempted_at,last_error')
      .eq('client_id', clientId).maybeSingle(),
    can('credentials.manage')
      ? sb.from('client_wordpress').select('site_url,username,set_at,set_by,tested_at,test_ok,test_message')
        .eq('client_id', clientId).maybeSingle()
      : sb.rpc('client_has_wordpress_login', { p_client_id: clientId }),
    sb.from('wordpress_deliveries').select('blog_id,state,wp_status,wp_link,wp_date,last_error,attempts')
      .eq('client_id', clientId),
    can('alerts.view')
      ? sb.from('notifications').select(ALERT_COLUMNS).eq('client_id', clientId).is('resolved_at', null)
        .order('created_at', { ascending: false }).limit(50)
      : Promise.resolve({ data: [], error: null }),
    siteResearch(clientId),
  ]);
  if (!here()) return undefined;
  // Admins read the login itself; everyone else only whether one is saved.
  const wpLogin = can('credentials.manage') ? wpRes.data : (wpRes.data === true ? { site_url: '' } : null);
  const deliveries = Object.fromEntries((deliveryRes.data || []).map((d) => [d.blog_id, d]));
  const pool = poolRes.data;
  const poolTargets = (pool && pool.targets) || [];
  const poolPages = poolTargets.filter((t) => t.kind === 'page').length;
  const sch = schedRes.data;
  if (error) return renderProblem('clients', clientId, friendly(error), page);
  if (!c) return renderProblem('clients', 'Client not found', `${clientId} was not found.`, page, false);

  // Site research, saved once per client: what a blank setting falls back to.
  const site = siteRes.data || {};
  const found = site.profile && typeof site.profile === 'object' ? site.profile : null;
  const siteLogo = httpsUrl(site.logo_url);
  const researching = researchStep(c, site);
  const researched = researching >= 0 ? 'Site research is running now'
    : found ? `Site research ran on ${fmtDate(site.profile_updated_at)}` : 'Site research has not run for this client yet';
  const notYet = 'Not researched yet — filled in on the next run';
  // Research that ran and came back empty is not "not researched yet": the next run reuses it.
  const pending = found ? 'Site research found none — set it in Edit settings' : notYet;
  const chipList = (items) => h('div', { class: 'chips' }, items.map((t) => h('span', { class: 'chip' }, t)));
  const has = (v) => (Array.isArray(v) ? v.length > 0 : Boolean(v));
  // One setting: the panel's value, else what research found, else why it is blank.
  const view = (label, mine, detected, show, blank = pending, blankKind = 'auto') => {
    const kind = has(mine) ? 'set' : has(detected) ? 'found' : blankKind;
    const v = kind === 'set' ? mine : kind === 'found' ? detected : '';
    // A tile that would stand much taller than its neighbours (a long chip list or text) takes the whole row.
    const size = Array.isArray(v) ? v.join(' ').length + 12 * v.length : String(v || '').length;
    return h('div', { class: size > 320 ? 'is-span' : null }, h('dt', {}, label, source(kind)),
      h('dd', { class: kind === 'auto' || kind === 'perblog' ? 'text-muted' : null }, kind === 'set' ? show(mine) : kind === 'found' ? show(detected) : blank));
  };
  const plain = (v) => v;
  const block = (v) => h('div', { class: 'prewrap' }, v);
  // The profile in groups: short facts as tiles side by side (as many columns as there are facts, so no gaps),
  // longer text and chip lists full width under them.
  const group = (name, title, facts, wide) => {
    const f = facts.filter(Boolean);
    // A tile left alone beside full-row ones takes the whole row too, so no half row stays empty.
    const short = f.filter((el) => !el.classList.contains('is-span'));
    if (short.length === 1 && f.length > 1) short[0].classList.add('is-span');
    const cols = Math.min(3, Math.max(1, f.filter((el) => !el.classList.contains('is-span')).length));
    const w = wide.filter(Boolean);
    return f.length || w.length ? h('section', { class: 'profile-group' },
      h('h3', { class: 'profile-group-title' }, h('span', { class: 'profile-group-icon', 'aria-hidden': 'true' }, icon(name)), title),
      f.length ? h('dl', { class: `kv profile-facts cols-${cols}` }, f) : null,
      w.length ? h('dl', { class: 'kv profile-wide' }, w) : null) : null;
  };
  // The featured image look, typed in the panel or else learned from the client's own blog images.
  const learned = site.image_style && typeof site.image_style === 'object' ? site.image_style : {};
  const learnedStyle = typeof learned.style === 'string' ? learned.style.trim() : '';
  const samples = (Array.isArray(learned.samples) ? learned.samples : []).map(httpsUrl).filter(Boolean).slice(0, 5);
  const styleBlank = site.image_style_checked_at ? 'No featured images found on the blog — the default photo style is used' : notYet;
  const styleView = (v) => h('div', { class: 'stack gap-1' }, h('div', { class: 'prewrap' }, v),
    !c.image_style && samples.length ? h('div', { class: 'style-samples', 'aria-label': 'Blog images the style was learned from' },
      samples.map((u, i) => h('a', { href: u, target: '_blank', rel: 'noopener noreferrer', title: `Blog image ${i + 1}` },
        logoImg(u, `Blog image ${i + 1}`)))) : null,
    !c.image_style && samples.length ? h('span', { class: 'text-muted text-xs' }, `Learned from ${samples.length} images on the blog. New images are drawn fresh in this style, never copied.`) : null);
  const textChoice = IMAGE_TEXT.some(([v]) => v === c.image_text) ? c.image_text : 'auto';
  const textNote = textChoice === 'on' ? 'Always — the blog title is drawn on every featured image'
    : textChoice === 'off' ? 'Never — featured images carry no text'
      : site.image_style_checked_at ? `Auto — ${learned.text_on_image ? 'the title is set on the image, as on the client\'s blog' : 'no text, as on the client\'s blog'}`
        : 'Auto — decided by site research';
  // The headline is set by the pipeline (never drawn by the image model) in the brand colours research found.
  const brandColors = (Array.isArray(learned.colors) ? learned.colors : []).filter((x) => /^#[0-9a-f]{6}$/i.test(x)).slice(0, 4);
  const typeNote = brandColors.length ? `Headline in ${learned.font === 'serif' ? 'serif' : 'sans-serif'} type, brand colours ${brandColors.join(' · ')}` : '';

  // The logo in the header: the client's own, else the website's, else the initials.
  const logoBox = h('div', { class: 'avatar is-tile', id: 'client-logo' }, initials(c.name));
  const showLogo = (src) => {
    if (!src) return;
    const img = logoImg(src, `${c.name} logo`);
    img.addEventListener('error', () => { logoBox.classList.remove('has-logo'); fill(logoBox, initials(c.name)); });
    logoBox.classList.add('has-logo');
    fill(logoBox, img);
  };
  logoSrc(c).then((src) => { if (here()) showLogo(src || siteLogo); });

  const toggle = !can('clients.write') ? null : button(c.status === 'active' ? 'Pause client' : 'Reactivate client', { icon: c.status === 'active' ? 'pause' : 'play', kind: c.status === 'active' ? 'is-warning' : 'is-success', id: 'toggle-client' });
  if (toggle) {
    toggle.addEventListener('click', async () => {
      if (await setStatus(c, c.status === 'active' ? 'paused' : 'active')) renderClientDetail(clientId, true);
    });
  }
  const del = state.role === 'admin' ? button('Delete', { icon: 'trash', kind: 'btn-danger-ghost' }) : null;
  if (del) {
    del.addEventListener('click', async () => {
      if (c.status !== 'paused') {
        await ask(`Pause ${c.name} before deleting it\n\nA client is deleted only while paused, so no run or schedule is working on it. Pause it, then delete it.`, 'OK');
        return;
      }
      const count = (table) => sb.from(table).select('client_id', { count: 'exact', head: true }).eq('client_id', c.client_id);
      const [b, p] = await Promise.all([count('blogs'), count('topic_plans')]);
      const n = (res, one) => (res.error || res.count == null ? `all its ${one}s` : `${res.count} ${one}${res.count === 1 ? '' : 's'}`);
      const typed = await askTyped(`Delete ${c.name} and all its data?\n\n`
        + `This removes ${n(b, 'blog')}, ${n(p, 'topic plan')}, its site research, schedule and calendar slots, link pool, `
        + 'WordPress login and alerts. It cannot be undone.\n\n'
        + 'Posts already on the client\'s WordPress site and rows in the Google Sheet are not touched.', 'Delete for good', c.name);
      if (typed == null) return;
      const { data: res, error: e } = await sb.rpc('delete_client_fully', { p_client_id: c.client_id, p_confirm_name: typed });
      if (e) return toast(friendly(e), 'error');
      if (res && res.code) return toast(friendly(res), 'error');   // refused (403): shaped like an error
      if (c.logo_path) await sb.storage.from(LOGO_BUCKET).remove([c.logo_path]);
      toast(`${c.name} deleted, with ${res.blogs} blog(s) and ${res.topic_plans} topic plan(s).`);
      go('/clients');
    });
  }

  const transitions = flow.data || [];
  const COLS = 4;
  const blogRows = (blogs.data || []).map((b) => {
    const moves = teamMoves(b.status, transitions, state.perms);
    const subject = b.title || b.blog_id;
    const historyBtn = h('button', { type: 'button', class: 'btn btn-ghost btn-sm', id: `history-${b.blog_id}`, 'aria-haspopup': 'dialog',
      'aria-label': `History: ${subject}`, onclick: () => historyDialog(b) }, icon('history'), 'History');
    const changeBtn = moves.length ? h('button', { type: 'button', class: 'btn btn-ghost btn-sm is-info', id: `change-${b.blog_id}`, 'aria-haspopup': 'dialog',
      'aria-label': `Change status: ${subject}` }, icon('status'), 'Change status') : null;
    // After a change the page is redrawn where it was, with the focus back on this blog.
    const changed = async () => {
      const y = window.scrollY;
      await renderClientDetail(clientId, true);
      window.scrollTo(0, y);
      (document.getElementById(`change-${b.blog_id}`) || document.getElementById(`history-${b.blog_id}`))?.focus({ preventScroll: true });
    };
    if (changeBtn) changeBtn.addEventListener('click', () => statusDialog(b, moves, changed));
    const title = b.title || '(untitled)';
    return h('tr', {},
      h('th', { scope: 'row' }, h('div', { class: 'cell-title' },
        h('a', { href: blogHref(b) }, title))),
      h('td', { 'data-label': 'Status' }, blogStatus(b, deliveries[b.blog_id])),
      h('td', { class: 'text-muted text-sm', 'data-label': 'Last change' }, h('div', {}, fmtDate(b.status_changed_at || b.created_at),
        b.status_changed_by ? h('div', { class: 'cell-note' }, b.status_changed_by) : null)),
      h('td', {}, h('div', { class: 'table-actions' }, changeBtn, historyBtn,
        deleteBlogButton(b, deliveries[b.blog_id], () => renderClientDetail(clientId, true), { small: true }))));
  });
  const failed = (what, res) => (res.error ? alertBox('danger', `${what}: ${friendly(res.error)}`, { role: 'alert' }) : null);
  const slotRow = (sl) => h('li', {}, h('div', { class: 'cluster' }, fmtDate(sl.slot_at), pill(SLOT_LABEL[sl.status] || sl.status, sl.status)),
    sl.note ? h('div', { class: 'cell-note' }, sl.note) : null);
  const postCount = poolTargets.length - poolPages;
  const side = { compact: true };

  // Unread alerts open the bell's dropdown, which lists this client's alerts on this page.
  let unreadAlerts = (alertRes.data || []).filter((a) => !a.read_at);
  const alertChip = h('button', { type: 'button', class: 'alert-chip', popovertarget: 'alerts-menu', hidden: !unreadAlerts.length,
    onclick: () => { if (!document.getElementById('alerts-menu')?.showPopover) document.getElementById('alerts-bell')?.click(); } });
  const drawChip = () => {
    alertChip.hidden = !unreadAlerts.length;
    fill(alertChip, icon('bell'), `${unreadAlerts.length} unread alert${unreadAlerts.length === 1 ? '' : 's'}`);
  };
  drawChip();
  onAlertsRead(alertChip, (d) => { unreadAlerts = unreadAlerts.filter((a) => !readMatches(a, d)); drawChip(); });

  const audits = can('audits.view') ? clientAudits(c) : null;
  const heroActions = [toggle, can('clients.write') ? linkButton('Edit settings', `#/clients/${c.client_id}/edit`, { icon: 'edit', kind: 'btn-primary' }) : null, del];

  return render(shell('clients', c.name, [
    h('section', { class: 'client-hero', 'aria-label': `${c.name} at a glance` },
      pageHeader(c.name, {
        avatar: logoBox, after: statusPill(c.status),
        meta: [sitePill(c.website_url),
          h('span', {}, PLATFORM_LABEL[c.platform] || c.platform), alertChip],
        actions: audits ? h('div', { class: 'hero-actions' }, h('div', { class: 'page-actions' }, heroActions), audits.toggle) : heroActions,
      }),
      audits ? audits.panel : null),
    c.status === 'paused' ? alertBox('warning',
      'Paused: research, topic planning and generation skip this client. Its queued rows wait until it is reactivated.') : null,
    failed('Could not load the alerts', alertRes),
    h('div', { class: 'detail' },
      h('div', { class: 'detail-main' },
        card('h-used', 'Content profile', { desc: `Used to plan and write blogs. A setting made here wins; a blank one uses what site research `
          + `found. ${researched}. It runs once and is saved, so it is not repeated for every blog.` },
          researching >= 0 ? researchLoader(c, site, async () => {
            const y = window.scrollY;
            await renderClientDetail(clientId, true);
            window.scrollTo(0, y);
          }) : h('div', { class: 'profile', id: 'content-profile' },
            group('clients', 'The business', [
              view('Niche / industry', c.niche, researchText(found, 'niche'), plain),
              found && researchText(found, 'geography') ? view('Main market', '', researchText(found, 'geography'), plain) : null,
              view('Tone of voice', c.tone_of_voice, researchText(found, 'brand_tone'), plain),
            ], [
              found && researchText(found, 'business_purpose') ? view('What the business does', '', researchText(found, 'business_purpose'), block) : null,
              view('Target audience', c.target_audience, researchText(found, 'target_audience'), block),
              found && researchList(found, 'offerings').length ? view('Products & services', [], researchList(found, 'offerings'), chipList) : null,
            ]),
            group('topic', 'Topics & keywords', [
              view('Content pillars', c.content_pillars || [], researchList(found, 'content_pillars'), chipList),
              view('Keywords', c.keywords || [], [], chipList, 'None set — the model chooses keywords for each blog', 'perblog'),
            ], []),
            group('image', 'Featured images', [
              h('div', {}, h('dt', {}, 'Blog title on images', source(textChoice === 'auto' ? (site.image_style_checked_at ? 'found' : 'auto') : 'set')),
                h('dd', {}, textNote, textChoice !== 'off' && typeNote ? h('div', { class: 'text-muted text-xs' }, typeNote) : null)),
            ], [
              view('Featured image style', c.image_style || '', learnedStyle, styleView, styleBlank),
            ]))),
        h('section', { class: 'card', 'aria-labelledby': 'h-create' },
          h('div', { class: 'card-body' },
            h('div', {}, h('h2', { class: 'card-title', id: 'h-create' }, 'Create blogs'),
              h('p', { class: 'card-desc' }, 'Write one blog now, or let the schedule write them on set days. Every blog lands In Review here; '
                + 'nothing is published without a person.')),
            h('div', { class: 'create-grid' },
              generateBox(c, () => renderClientDetail(clientId, true)),
              schedRes.error ? alertBox('danger', friendly(schedRes.error)) : scheduleBox(c, sch, async () => {
                const y = window.scrollY;
                await renderClientDetail(clientId, true);
                window.scrollTo(0, y);
              })))),
        h('section', { class: 'card', 'aria-labelledby': 'h-blogs' },
          h('div', { class: 'card-body' },
            h('div', { class: 'card-header' },
              h('div', {}, h('h2', { class: 'card-title', id: 'h-blogs' }, 'Blogs for this client'),
                h('p', { class: 'card-desc' }, 'Open a blog to read, edit and copy it.')),
              h('div', { class: 'cluster' },
                linkButton('Open in Blogs', `#/blogs/${c.client_id}`, { icon: 'blogs', kind: 'btn-sm', id: 'open-blogs' }))),
            failed('Could not load the status rules, so statuses cannot be changed right now', flow),
            failed('Could not load what was sent to WordPress', deliveryRes),
            blogs.error ? alertBox('danger', friendly(blogs.error)) : null),
          blogs.error ? null : h('div', { class: 'table-wrap' }, h('table', { class: 'table is-top' },
            h('thead', {}, h('tr', {}, ['Topic', 'Status', 'Last change', 'Actions'].map((t) => h('th', { scope: 'col' }, t)))),
            h('tbody', {}, blogRows.length ? blogRows
              : h('tr', { class: 'table-empty' }, h('td', { colspan: COLS }, emptyState('blogs', 'No blogs yet.', 'They appear here after the first planning run.')))))))),
      h('aside', { class: 'detail-side', 'aria-label': 'Client settings' },
        card('h-site', 'Website & platform', side, kv([
          ['Research site', sitePill(c.website_url)],
          ['Platform', PLATFORM_LABEL[c.platform] || c.platform],
          ['Approved blogs go to', c.platform === 'wordpress' && wpLogin ? (safeUrl(wpLogin.site_url)
            ? h('div', { class: 'stack-xs' }, 'The client\'s WordPress site', sitePill(wpLogin.site_url)) : 'The client\'s WordPress site')
            : c.platform === 'wordpress' ? 'Nowhere yet: preview them here, and set up WordPress below (or on a blog\'s page) to send them'
              : 'Copy-paste from the blog\'s page here'],
          ['Planning queue', `${c.min_queue ?? 'default'} waiting · ${c.max_per_day ?? 'default'} a day at most`],
        ])),
        can('credentials.manage') ? wordpressCard(c, wpRes, () => renderClientDetail(clientId, true)) : null,
        card('h-sch', 'Publishing schedule', side, schedRes.error ? alertBox('danger', friendly(schedRes.error)) : [
          h('p', { class: sch && sch.enabled ? null : 'text-muted' }, describeSchedule(sch)),
          sch && sch.enabled && c.status === 'paused' ? h('p', { class: 'text-muted' }, 'Paused: no slots are filled until it is reactivated.') : null,
          failed('Could not load recent slots', slots),
          sch && sch.enabled ? h('div', {}, linkButton('Open in the content calendar', `#/calendar/${c.client_id}`, { icon: 'calendar', kind: 'btn-sm' })) : null,
          (sch && sch.enabled) || (slots.data || []).length ? kv([
            sch && sch.enabled ? ['Next slot', sch.next_slot_at ? fmtDate(sch.next_slot_at) : 'Shown after the next scheduled run'] : null,
            (slots.data || []).length ? ['Recent slots', h('ul', { class: 'timeline' }, slots.data.map(slotRow))] : null,
          ]) : null,
        ]),
        discordCard(c, () => renderClientDetail(clientId, true)),
        card('h-pool', 'Internal-link pool', side, poolRes.error ? alertBox('danger', friendly(poolRes.error))
          : pool && pool.refreshed_at ? h('div', {},
            `${poolPages} page${poolPages === 1 ? '' : 's'} and ${postCount} post${postCount === 1 ? '' : 's'} on ${pool.website_host}`,
            h('div', { class: 'cell-note' }, `From ${(pool.sources || []).join(', ') || 'a crawl'} · refreshed ${fmtDate(pool.refreshed_at)}`),
            pool.last_error ? h('div', { class: 'cell-note is-danger' }, `Last refresh failed: ${pool.last_error}`) : null)
            : h('p', { class: 'text-muted' }, pool && pool.last_error ? `Not built: ${pool.last_error}`
              : 'Built from the client\'s own website before its next article.')),
        card('h-last', 'Last planning run', side, c.last_planned_at
          ? planningSummary(c, blogs.data || [])
          : h('p', { class: 'text-muted' }, 'Not planned yet.')),
        card('h-notes', 'Notes', side, h('p', { class: `prewrap${c.notes ? '' : ' text-muted'}` }, c.notes || 'No notes.')))),
  ], page));
}

// Discord notifications for this client: its approval cards and failure alerts (clients.discord_notifications).
function discordCard(c, reload) {
  const on = c.discord_notifications === true;   // off for a new client
  const allowed = can('clients.write');
  const box = h('input', { type: 'checkbox', id: 'discord-on', checked: on, disabled: !allowed, 'aria-describedby': 'discord-help' });
  box.addEventListener('change', async () => {
    const next = box.checked;
    box.disabled = true;
    const { error } = await sb.from('clients').update({ discord_notifications: next }).eq('client_id', c.client_id);
    if (error) { box.checked = !next; box.disabled = false; return toast(friendly(error), 'error'); }
    toast(next ? `Discord notifications are on for ${c.name}.` : `Discord notifications are off for ${c.name}.`);
    await reload();
    document.getElementById('discord-on')?.focus({ preventScroll: true });
  });
  const who = c.discord_changed_at ? `Turned ${on ? 'on' : 'off'} ${c.discord_changed_by ? `by ${c.discord_changed_by} ` : ''}on ${fmtDate(c.discord_changed_at)}` : '';
  return card('h-discord', 'Discord notifications', { compact: true },
    h('label', { class: 'choice', for: 'discord-on' }, box, on ? 'On' : 'Off'),
    h('p', { class: 'cell-note', id: 'discord-help' }, on
      ? 'New blogs post an approval card, and failures post an alert, in Discord.'
      : 'Nothing about this client is posted in Discord. Its blogs are reviewed and approved here in the panel'
        + (can('alerts.view') ? '; failures show under Alerts. ' : '. ') + 'Turning it back on applies from the next blog.'),
    who ? h('p', { class: 'text-muted text-xs', id: 'discord-changed' }, who) : null,
    allowed ? null : h('p', { class: 'text-muted text-xs' }, 'Only admins and managers can change this.'));
}

// The pipeline records one line per planning run (src/runner.py _site_note):
//   "queued 10 topic(s): CL-0002-tp_…, …" · "queued 3 topic(s) by hand" · "failed: …" · "skipped: …"
// Shown as a sentence, with the queued topics by title instead of their IDs.
const PLAN_SHOWN = 5;
function planningSummary(c, blogs) {
  const result = String(c.last_result || '').trim();
  const when = h('div', { class: 'cell-note' }, fmtDate(c.last_planned_at));
  const queued = /^queued (\d+) topic\(s\)( by hand)?(?::\s*(.*))?$/s.exec(result);
  if (queued) {
    const n = Number(queued[1]);
    const byHand = Boolean(queued[2]);
    const titles = new Map(blogs.map((b) => [b.blog_id, b.title]));
    // The stored line is cut at 500 characters, so the last ID may be partial: keep whole ones only.
    const ids = (queued[3] || '').split(',').map((s) => s.trim()).filter((s) => s && s !== '-');
    const names = ids.map((id) => titles.get(id)).filter(Boolean);
    const head = n === 0 ? 'No new topics were needed.'
      : `${n} new topic${n === 1 ? '' : 's'} added to the queue${byHand ? ' (started by hand)' : ''}.`;
    return h('div', { class: 'plan-run' },
      h('p', {}, head), when,
      names.length ? h('ul', { class: 'plan-run-topics' }, names.slice(0, PLAN_SHOWN).map((t) => h('li', {}, t))) : null,
      names.length > PLAN_SHOWN ? h('div', { class: 'cell-note' }, `and ${names.length - PLAN_SHOWN} more in the blog list.`)
        : n && !names.length ? h('div', { class: 'cell-note' }, 'They are in the blog list with status Created.') : null);
  }
  const failed = /^failed:\s*(.*)$/s.exec(result);
  if (failed) {
    return h('div', { class: 'plan-run' }, h('p', { class: 'is-danger' }, 'Planning failed. No topics were added.'), when,
      h('div', { class: 'cell-note prewrap' }, `Reason: ${failed[1]}`));
  }
  const skipped = /^skipped:\s*(.*)$/s.exec(result);
  if (skipped) {
    return h('div', { class: 'plan-run' }, h('p', {}, 'Planning was skipped. No topics were added.'), when,
      h('div', { class: 'cell-note prewrap' }, `Reason: ${skipped[1]}`));
  }
  return h('div', { class: 'plan-run' }, when, result ? h('p', { class: 'prewrap' }, result) : null);
}

function blogLinks(b) {
  const live = /^https?:\/\/\S+$/.test(b.published_url || '') ? b.published_url : '';
  return h('div', { class: 'link-list' }, live ? h('a', { href: live, target: '_blank', rel: 'noopener noreferrer' }, 'Live page')
    : h('a', { href: blogHref(b) }, 'Open the blog'),
    b.legacy_sheet_row ? note('', `Old Sheet1 row ${b.legacy_sheet_row}`) : null);
}

// ---------------------------------------------------------------------------
// WordPress publishing (TK-1527). The application password goes to the database once,
// through set_client_wordpress(), which keeps it in Supabase Vault. The panel can never
// read it back: it shows only that one is set, when, and by whom.
// ---------------------------------------------------------------------------
const WP_STATE = { draft: 'draft', pending: 'pending review', private: 'private', future: 'scheduled', publish: 'published', trash: 'in the trash', deleted: 'deleted' };
// As normalize_wordpress_url() in the database: trimmed, https:// added when no scheme,
// scheme and host lower-case, WordPress's own paths cut off (a pasted login or dashboard
// address: /wp-login.php, /wp-admin/…, /wp-json/…, /xmlrpc.php), no trailing slash.
function normalizeWpUrl(raw) {
  let v = String(raw || '').trim();
  if (!v) return '';
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) v = 'https://' + v;
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/?#]*)([^?#]*)/.exec(v);
  if (m) v = m[1].toLowerCase() + '://' + m[2].toLowerCase() + m[3];
  v = v.replace(/\/(wp-login\.php|wp-admin|wp-json|xmlrpc\.php)(\/.*)?$/i, '');
  return v.replace(/\/+$/, '');
}
const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; } };

function deliveryLine(d) {
  if (!d) return null;
  const small = (cls, ...kids) => h('div', { class: `cell-note ${cls}`.trim() }, ...kids);
  if (d.state === 'pending') return small('', 'Waiting to be sent to the client\'s WordPress site');
  if (d.state === 'sending') return small('', 'Being sent to the client\'s WordPress site now');
  if (d.state === 'failed') return small('is-danger', `Sending to WordPress failed (attempt ${d.attempts}): ${d.last_error || 'no error recorded'}`);
  if (d.state === 'cancelled') return small('', `Not sent to WordPress: ${d.last_error || 'cancelled'}`);
  const what = WP_STATE[d.wp_status] || d.wp_status || 'sent';
  const label = `On the client's site: ${what}${d.wp_status === 'future' && d.wp_date ? ` for ${fmtDate(d.wp_date)}` : ''}`;
  return small('', d.wp_link && /^https:\/\//.test(d.wp_link)
    ? h('a', { href: d.wp_link, target: '_blank', rel: 'noopener noreferrer' }, label) : label,
  d.last_error ? h('div', { class: 'cell-note is-danger' }, d.last_error) : null);
}

function wordpressForm(c, login, done) {
  const url = h('input', { id: 'wp_url', 'aria-describedby': 'wp-msg', type: 'url', required: true, value: login ? login.site_url : c.website_url, autocomplete: 'off' });
  const user = h('input', { id: 'wp_user', 'aria-describedby': 'wp-msg', type: 'text', required: true, maxlength: 200, value: login ? login.username : '', autocomplete: 'off' });
  const pw = h('input', { id: 'wp_pw', 'aria-describedby': 'wp-msg', type: 'password', autocomplete: 'new-password', spellcheck: 'false' });
  // The saved password stays with its site and user (#29): changing either needs it again.
  const sameLogin = () => !!login && normalizeWpUrl(url.value) === login.site_url && user.value.trim() === login.username;
  const pwHint = () => {
    const keep = sameLogin();
    pw.required = !keep;
    pw.placeholder = keep ? 'Leave blank to keep the saved password'
      : login ? 'Enter the password again: the site or user changed' : 'xxxx xxxx xxxx xxxx xxxx xxxx';
  };
  url.addEventListener('input', pwHint);
  // A pasted login or dashboard address (…/wp-login.php, …/wp-admin/) becomes the site address.
  url.addEventListener('blur', () => { if (/^https:\/\//i.test(url.value.trim())) { url.value = normalizeWpUrl(url.value); pwHint(); } });
  user.addEventListener('input', pwHint);
  pwHint();
  const msg = h('div', { role: 'status', id: 'wp-msg' });
  const save = button('Save login', { type: 'submit', kind: 'btn-primary' });
  const cancel = button('Cancel');
  cancel.addEventListener('click', done);
  const form = h('form', { class: 'form-stack is-all-required wp-form', 'aria-label': 'WordPress login' },
    field('wp_url', 'WordPress site URL (https://)', url, 'The site\'s home address, e.g. https://example.com — not the /wp-login.php or /wp-admin page (those are removed when you save).'),
    field('wp_user', 'WordPress user name', user, 'The user\'s login name (or e-mail) in WordPress, as on its profile page — not its role.'),
    field('wp_pw', 'Application password', pw,
      'In WordPress: Users → Profile → Application Passwords. Use an Author or Editor account. '
      + 'The password is stored encrypted and cannot be read back here.'),
    h('div', { class: 'cluster' }, save, cancel), msg);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fail = (text) => fill(msg, alertBox('danger', text));
    const site = url.value.trim();
    const secret = pw.value.replace(/\s/g, '');
    if (!/^https:\/\//i.test(site)) return fail('The site URL must start with https:// (the password is never sent over plain http).');
    if (!user.value.trim()) return fail('Enter the WordPress user name.');
    if (!login && !secret) return fail('Enter the application password.');
    if (!secret && !sameLogin()) return fail('Enter the application password again: the saved one is only kept for the same site and user.');
    if (secret && !/^[A-Za-z0-9]{16,128}$/.test(secret)) return fail('That is not an application password: it is 24 letters and digits, shown once when you create it in WordPress.');
    await busy(save, async () => {
      const { error } = await sb.rpc('set_client_wordpress', {
        p_client_id: c.client_id, p_site_url: site, p_username: user.value.trim(), p_app_password: secret || null });
      pw.value = '';
      if (error) return fail(friendly(error));
      toast('WordPress login saved. Test the connection next.');
      done();
    });
  });
  return form;
}

function wordpressCard(c, wpRes, refresh) {
  return card('h-wp', 'WordPress publishing', { compact: true }, wordpressSetup(c, wpRes, refresh));
}

// The login, its test and the buttons to set it up: on the client's page, and under WordPress
// on a blog's page while the client is not set up yet (then the blog can be sent).
function wordpressSetup(c, wpRes, refresh) {
  const login = wpRes.data;
  const body = h('div', { class: 'stack gap-4', id: 'wp-setup' });
  const section = body;
  const show = (node) => fill(body, node);
  const edit = (current) => { show(wordpressForm(c, current, refresh)); document.getElementById('wp_url').focus(); };
  if (wpRes.error) { show(alertBox('danger', friendly(wpRes.error))); return section; }

  const removeBtn = button('Remove login', { icon: 'trash', kind: 'btn-danger-ghost btn-sm' });
  removeBtn.addEventListener('click', async () => {
    if (!await ask(`Remove the WordPress login of ${c.name}?\n\nApproved blogs not sent yet will not be sent. Posts already on the site stay there.`, 'Remove login', true)) return;
    await busy(removeBtn, async () => {
      const { error } = await sb.rpc('remove_client_wordpress', { p_client_id: c.client_id });
      if (error) return toast(friendly(error), 'error');
      toast('WordPress login removed.');
      refresh();
    });
  });

  if (c.platform !== 'wordpress') {
    show(h('div', { class: 'stack' },
      h('p', { class: 'text-muted' }, `Copy-paste from the blog's page here: automatic publishing is for WordPress clients only (this one is ${PLATFORM_LABEL[c.platform] || c.platform}).`),
      login ? [alertBox('warning', `A WordPress login for ${hostOf(login.site_url)} is saved but not used.`), removeBtn] : null));
    return section;
  }
  if (!login) {
    const setup = button('Set up WordPress publishing', { icon: 'key' });
    setup.addEventListener('click', () => edit(null));
    show(h('div', { class: 'stack' }, h('p', { class: 'text-muted' },
      'Not set up: blogs stay in this panel, where you preview them. With a tested login they go to the client\'s own site as drafts (or scheduled posts), never published without approval.'), setup));
    return section;
  }
  const result = login.tested_at
    ? alertBox(login.test_ok ? 'success' : 'danger', `${login.test_ok ? 'Connection works' : 'Connection failed'}: ${login.test_message} (${fmtDate(login.tested_at)})`)
    : h('p', { class: 'text-muted' }, 'Not tested yet.');
  const testBtn = button('Test connection', { icon: 'test', kind: 'btn-sm', id: 'wp-test' });
  testBtn.addEventListener('click', () => busy(testBtn, async () => {
    const { data, error } = await sb.functions.invoke('wp-connection-test', { body: { client_id: c.client_id } });
    if (error || !data) {
      toast(`Could not run the test (${(error && error.message) || 'no answer'}). Is the wp-connection-test function deployed? `
        + `Or run: python src/runner.py --test-wordpress --client ${c.client_id}`, 'error');
      return;
    }
    toast(data.message, data.ok ? 'ok' : 'error');
    refresh();
  }));
  const change = button('Change login', { icon: 'key', kind: 'btn-sm' });
  change.addEventListener('click', () => edit(login));
  show(h('div', { class: 'stack gap-4' },
    kv([['Site', login.site_url], ['User', login.username],
      ['Application password', `Set ${fmtDate(login.set_at)}${login.set_by ? ` by ${login.set_by.replace(/^panel:/, '')}` : ''}`]]),
    result,
    h('div', { class: 'cluster' }, testBtn, change, removeBtn)));
  return section;
}

// A dialog about one thing: `subject` says which ([name, detail, badge]), then `content`. Returns how to close it.
function subjectDialog([name, detail, badge], id, title, content, kind = '') {
  const dlg = h('dialog', { class: `dialog ${kind}`.trim(), 'aria-labelledby': id });
  const close = () => closeDialog(dlg);
  dlg.append(
    h('div', { class: 'dialog-header' }, h('h2', { id }, title),
      h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm', 'aria-label': 'Close', onclick: close }, icon('close'))),
    h('div', { class: 'dialog-subject' }, h('div', { class: 'cell-title' }, h('span', {}, name), detail), badge),
    content);
  dlg.addEventListener('close', close);   // Esc
  app.append(dlg);   // inside #app, so leaving the page closes it
  if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');   // jsdom (tests) has no showModal
  return close;
}
const blogSubject = (b) => [b.title || '(untitled)', pill(BLOG_STATUS[b.status] || b.status, b.status)];

// Change a blog's status (TK-1525). The database checks the move and records who made it.
function statusDialog(b, moves, done) {
  const select = h('select', { id: 'mv_status' }, moves.map((m) =>
    h('option', { value: m }, m === b.status ? SAME_LABEL[m]
      : `${m === 'in_review' && b.status === 'draft' ? 'Send for review' : MOVE_LABEL[m] || BLOG_STATUS[m]} → ${BLOG_STATUS[m]}`)));
  const url = h('input', { id: 'mv_url', 'aria-describedby': 'mv-msg', type: 'url', placeholder: 'https://client-site.com/blog/post', value: b.published_url || '' });
  const when = h('input', { id: 'mv_when', 'aria-describedby': 'mv-msg', type: 'datetime-local' });
  const note = h('input', { id: 'mv_note', type: 'text', maxlength: 1000, placeholder: 'Optional, e.g. posted on Webflow' });
  const urlField = field('mv_url', 'Live URL', url);
  const whenField = field('mv_when', 'Goes live (your local time)', when);
  const msg = h('div', { role: 'status', id: 'mv-msg' });
  // An approval covers the version loaded here: the database refuses it when the article changed since.
  // One that failed its checks, or was never fact-checked, needs a written reason.
  const reason = h('textarea', { id: 'mv_reason', rows: 3, maxlength: 500, 'aria-describedby': 'mv-msg' });
  const reasonField = field('mv_reason', 'Why may it be approved anyway?', reason,
    'This article failed its checks or was never fact-checked. Your reason is kept in its history.');
  const readFirst = h('p', { class: 'field-hint', id: 'mv-read' }, 'You approve the article as it was when this page loaded. ',
    h('a', { href: blogHref(b) }, 'Read it first'), '.');
  const approving = () => b.status === 'in_review' && ['approved', 'published'].includes(select.value);
  const sync = () => {
    reasonField.classList.toggle('hidden', !(approving() && b.approval_needs_reason));
    readFirst.classList.toggle('hidden', !approving() || location.hash === blogHref(b));
    urlField.classList.toggle('hidden', select.value !== 'published');
    whenField.classList.toggle('hidden', select.value !== 'scheduled');
  };
  select.addEventListener('change', sync);
  sync();
  const save = button('Save', { type: 'submit', kind: 'btn-primary' });
  const form = h('form', { class: 'form-stack status-form', 'aria-label': `Change the status of ${b.blog_id}` },
    field('mv_status', 'New status', select), readFirst, reasonField, urlField, whenField, field('mv_note', 'Note', note),
    msg, h('div', { class: 'dialog-actions' }, button('Cancel', { onclick: () => close() }), save));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const to = select.value;
    const args = { p_blog_id: b.blog_id, p_status: to, p_note: note.value.trim() };
    if (to === 'published') {
      const live = url.value.trim();
      if (!/^https?:\/\/\S+$/i.test(live)) { fill(msg, alertBox('danger', 'Enter the live URL of the published blog (https://…).')); return; }
      args.p_live_url = live;
    }
    if (to === 'scheduled') {
      const at = when.value ? new Date(when.value) : null;
      if (!at || Number.isNaN(at.getTime())) { fill(msg, alertBox('danger', 'Pick the date and time it goes live.')); return; }
      args.p_scheduled_for = at.toISOString();
    }
    if (approving()) {
      args.p_version = b.text_version;
      if (b.approval_needs_reason) {
        args.p_reason = reason.value.trim();
        if (args.p_reason.length < 10) { fill(msg, alertBox('danger', 'Write why it may be approved anyway (at least 10 characters).')); reason.focus(); return; }
      }
    }
    await busy(save, async () => {
      const { error } = await sb.rpc('move_blog_status', args);
      if (error) { fill(msg, alertBox('danger', friendly(error))); return; }
      await done();   // redraws the page, which takes this dialog with it
      toast(`${b.blog_id}: ${BLOG_STATUS[to]}.`);
    });
  });
  const close = subjectDialog(blogSubject(b), 'mv-title', 'Change status', form);
  select.focus();
}

// The chips under a blog's title: its client (logo and name, to the client's blogs), the
// platform, how long it is and when it was written.
function blogMeta(b, c, siteLogo = '') {
  const avatar = h('span', { class: 'meta-chip-avatar', 'aria-hidden': 'true' }, initials(c.name) || '·');
  const showLogo = (src) => {
    if (!src) return;
    const img = logoImg(src, '');
    img.addEventListener('error', () => { avatar.classList.remove('has-logo'); fill(avatar, initials(c.name) || '·'); });
    avatar.classList.add('has-logo');
    fill(avatar, img);
  };
  logoSrc(c).then((src) => showLogo(src || httpsUrl(siteLogo))).catch(() => showLogo(httpsUrl(siteLogo)));
  const minutes = readingMinutes(b.word_count);
  const written = b.generated_at || b.created_at;
  const chip = (name, text, label) => h('span', { class: 'meta-chip', title: label || null }, icon(name), text);
  return h('div', { class: 'meta-chips', id: 'blog-meta' },
    h('a', { class: 'meta-chip is-client', href: `#/blogs/${c.client_id}`, title: `All blogs of ${c.name}` },
      avatar, h('span', { class: 'meta-chip-text' }, c.name)),
    c.platform ? chip('layout', PLATFORM_LABEL[c.platform] || c.platform, 'Where the client\'s site runs') : null,
    b.word_count ? chip('blogs', `${b.word_count.toLocaleString()} words${minutes ? ` · ${minutes} min read` : ''}`) : null,
    written ? chip('clock', `Written ${new Date(written).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}`,
      fmtDate(written)) : null);
}

// Delete one blog from the panel's database (admins only). A draft or post already on a
// WordPress site stays there, and so does its featured image: only our copy goes.
// `delivery` is the blog's wordpress_deliveries row, if any; `after` runs once it is deleted.
function deleteBlogButton(b, delivery, after, { small = false, id = `delete-${b.blog_id}` } = {}) {
  if (state.role !== 'admin') return null;
  const subject = b.title || b.blog_id;
  const onWp = Boolean(b.wp_post_id || (delivery && (delivery.state === 'sent' || /^https:\/\//.test(delivery.wp_link || '')))
    || safeUrl(b.draft_url));
  const btn = button('Delete', { icon: 'trash', kind: `btn-danger-ghost${small ? ' btn-sm' : ''}`, id, 'aria-haspopup': 'dialog',
    'aria-label': `Delete: ${subject}` });
  btn.addEventListener('click', async () => {
    const ok = await ask(`Delete “${subject}”?\n\n`
      + 'This removes the blog from the panel: its text, featured image settings, status history and edits. It cannot be undone.\n\n'
      + (onWp ? 'Its WordPress draft or post is not touched and stays on the site. Delete it there too if you want it gone.\n\n' : '')
      + 'Its topic stays marked as used, so the same blog is not written again.', 'Delete blog', true);
    if (!ok) return;
    btn.disabled = true;
    const { data: res, error: e } = await sb.rpc('delete_blog', { p_blog_id: b.blog_id });
    btn.disabled = false;
    if (e) return toast(friendly(e), 'error');
    if (res && res.code) return toast(friendly(res), 'error');   // refused (403): shaped like an error
    toast(res && res.wordpress_kept ? `“${subject}” deleted. Its WordPress post was kept.` : `“${subject}” deleted.`);
    after();
  });
  return btn;
}

// Every status a blog has had, newest first, in a dialog.
async function historyDialog(b) {
  const list = h('div', { class: 'dialog-scroll', tabindex: '0', role: 'group', 'aria-label': 'Status changes', 'aria-busy': 'true' },
    h('p', { class: 'sr-only', role: 'status' }, 'Loading…'), h('div', { class: 'stack', 'aria-hidden': 'true' }, bone('is-medium'), bone('is-short'), bone('is-medium')));
  subjectDialog(blogSubject(b), 'hist-title', 'History', list, 'is-wide');
  const res = await sb.from('blog_status_history').select('from_status,to_status,changed_at,changed_by,note,override_reason')
    .eq('blog_id', b.blog_id).order('changed_at', { ascending: false }).limit(50);
  list.removeAttribute('aria-busy');
  fill(list, historyTimeline(res));
}

// ---------------------------------------------------------------------------
// Blogs: every blog of every client, grouped by client, or one client's at /blogs/CL-….
// Each blog has its own page at /blog/<blog ID>. The rules (stages, search, sort, grouping,
// SEO checks) are in blogs.js. Status changes go through move_blog_status, exactly as on a
// client's page.
// ---------------------------------------------------------------------------
const BLOG_LIMIT = 1000;   // newest first; the page says so when there may be more
const BLOG_PAGE = 100;     // blogs drawn at first, then this many more at a time
const BLOG_COLUMNS = 'blog_id,client_id,title,focus_keyword,secondary_keywords,status,review_flag,last_error,request_id,'
  + 'legacy_sheet_row,published_url,draft_url,featured_image_url,slug,seo_title,meta_description,word_count,'
  + 'generated_at,created_at,status_changed_at,status_changed_by,scheduled_for,published_at,text_version,approval_needs_reason';
// A blog's own page also reads its article, image alt text, internal links and WordPress post.
const BLOG_PAGE_COLUMNS = `${BLOG_COLUMNS},content_html,featured_image_alt,internal_links,backlink_suggestions,wp_post_id,edited_at,edited_by,`
  + 'image_base_url,image_settings,image_edited_at,image_edited_by,wp_categories,wp_category_options,wp_categories_set_by,fact_check';
const changedBy = (who) => String(who || '').replace(/^panel:/, '').replace(/^wordpress:/, 'WordPress: ');
const newTab = { target: '_blank', rel: 'noopener noreferrer' };
const blogHref = (b) => `#/blog/${b.blog_id}`;
const VIEW_KEY = 'blog-admin-blog-view';
const savedView = () => { try { return window.localStorage.getItem(VIEW_KEY) === 'cards' ? 'cards' : 'list'; } catch { return 'list'; } };

// Status pill, then what the team needs to know about it: the error, the review flag, when it goes or went live,
// and where its WordPress post is.
function blogStatus(b, delivery) {
  const flag = b.status === 'failed' ? note('is-danger', b.last_error || 'No error recorded')
    : REVIEW_FLAG[b.review_flag] ? note('is-warning', REVIEW_FLAG[b.review_flag]) : null;
  const when = b.status === 'scheduled' && b.scheduled_for ? `Goes live ${fmtDate(b.scheduled_for)}`
    : b.status === 'published' && b.published_at ? `Published ${fmtDate(b.published_at)}` : '';
  return h('div', {}, pill(BLOG_STATUS[b.status] || b.status, b.status), flag, when ? note('', when) : null, deliveryLine(delivery));
}

// The featured image, or a tile with the client's initials when there is none. `big` on the blog's page.
function blogCover(b, clientName, big = false) {
  const src = /^https:\/\//i.test(b.featured_image_url || '') ? safeUrl(b.featured_image_url) : '';
  const cls = `blog-cover${big ? ' is-big' : ''}`;
  if (src) {
    return h('img', { class: cls, src, alt: big ? (b.featured_image_alt || `Featured image of ${b.title || b.blog_id}`) : '',
      loading: big ? null : 'lazy', referrerpolicy: 'no-referrer' });
  }
  const why = ['created', 'generating'].includes(b.status) ? 'The featured image is made when the blog is written.' : 'Written without a featured image.';
  return h('div', { class: `${cls} is-empty`, role: big ? 'img' : null, 'aria-label': big ? `No featured image. ${why}` : null, 'aria-hidden': big ? null : 'true' },
    h('span', { class: 'blog-cover-mark' }, initials(clientName) || '·'),
    big ? h('span', { class: 'blog-cover-text', 'aria-hidden': 'true' }, icon('image'), why) : null);
}

// The article, rebuilt from its HTML as plain elements: only the tags the pipeline writes (src/wp_publisher.py)
// and a few harmless ones, links to http(s) only, images over https only. Nothing is run and no attribute is kept
// unless listed here. DOMParser makes an inert document: its scripts never run and its images never load.
const ARTICLE_TAGS = new Set(['h2', 'h3', 'h4', 'p', 'ul', 'ol', 'li', 'strong', 'em', 'b', 'i', 'a', 'code', 'blockquote', 'br',
  'table', 'caption', 'thead', 'tbody', 'tr', 'th', 'td', 'figure', 'figcaption', 'img']);
const DROP_TAGS = new Set(['script', 'style', 'iframe', 'object', 'embed', 'template', 'noscript', 'svg', 'math', 'form', 'input',
  'button', 'select', 'textarea', 'link', 'meta', 'title', 'head', 'video', 'audio', 'canvas']);
function parseArticle(html) {
  const doc = new window.DOMParser().parseFromString(String(html || ''), 'text/html');
  const walk = (node) => {
    if (node.nodeType === 3) return node.textContent;
    if (node.nodeType !== 1) return null;
    const tag = node.tagName.toLowerCase();
    if (DROP_TAGS.has(tag)) return null;
    const kids = [...node.childNodes].map(walk);
    if (!ARTICLE_TAGS.has(tag)) return kids;   // unknown wrapper: keep what is inside
    if (tag === 'a') {
      const href = safeUrl((node.getAttribute('href') || '').trim());
      return href ? h('a', { href, ...newTab }, kids) : h('span', {}, kids);
    }
    if (tag === 'img') {
      const src = (node.getAttribute('src') || '').trim();
      return /^https:\/\/\S+$/i.test(src) ? h('img', { src, alt: node.getAttribute('alt') || '', loading: 'lazy', referrerpolicy: 'no-referrer' }) : null;
    }
    if (tag === 'th') return h('th', { scope: ['col', 'row'].includes(node.getAttribute('scope')) ? node.getAttribute('scope') : null }, kids);
    if (tag === 'table') return h('div', { class: 'article-table' }, h('table', {}, kids));
    return h({ b: 'strong', i: 'em' }[tag] || tag, {}, kids);
  };
  const first = doc.body.querySelector('p');
  return {
    nodes: [...doc.body.childNodes].map(walk),
    opening: first ? first.textContent.trim() : '',
    sections: [...doc.body.querySelectorAll('h2')].map((x) => x.textContent.trim()).filter(Boolean),
  };
}

// Every status a blog has had, newest first: in the History dialog and on the blog's page.
function historyTimeline(res) {
  const status = (key) => pill(BLOG_STATUS[key] || key, key);
  if (res.error) return alertBox('danger', friendly(res.error));
  if (!res.data || !res.data.length) return emptyState('history', 'No status changes recorded yet.');
  return h('ol', { class: 'timeline history', reversed: true }, res.data.map((r) => h('li', {},
    h('div', { class: 'cluster' }, r.from_status && r.from_status !== r.to_status ? [status(r.from_status), ' → '] : null, status(r.to_status)),
    h('div', { class: 'cell-note' }, `${fmtDate(r.changed_at)} · ${changedBy(r.changed_by) || 'unknown'}`),
    r.override_reason ? h('p', { class: 'timeline-note' }, h('strong', {}, 'Approved although its checks did not pass: '), r.override_reason) : null,
    r.note ? h('p', { class: 'timeline-note' }, r.note) : null)));
}


async function renderBlogs(clientId, inPlace = false) {
  const here = stillHere();
  const page = clientId ? { crumbs: [['Blogs', '/blogs']] } : {};
  if (!inPlace) renderLoading('blogs', clientId || 'Blogs', 'Loading blogs…', page);
  const one = (q) => (clientId ? q.eq('client_id', clientId) : q);
  const [clientsRes, blogsRes, flowRes, deliveryRes, logoRes] = await Promise.all([
    sb.from('clients').select('*').order('client_id'),
    one(sb.from('blogs').select(BLOG_COLUMNS)).order('created_at', { ascending: false }).limit(BLOG_LIMIT),
    sb.from('blog_status_transitions').select('from_status,to_status,by_team,permission'),
    one(sb.from('wordpress_deliveries').select('blog_id,state,wp_status,wp_link,wp_date,last_error,attempts')),
    clientId ? Promise.resolve({ data: [] }) : sb.from('site_profiles').select('client_id,logo_url'),   // logos for the group headers
  ]);
  if (!here()) return undefined;
  const fatal = [clientsRes, blogsRes].find((r) => r.error);
  if (fatal) return renderProblem('blogs', clientId || 'Blogs', friendly(fatal.error), page);
  const clients = clientsRes.data || [];
  const client = clientId ? clients.find((c) => c.client_id === clientId) : null;
  if (clientId && !client) return renderProblem('blogs', 'Client not found', `${clientId} was not found.`, page, false);
  const names = new Map(clients.map((c) => [c.client_id, c.name]));
  const all = blogsRes.data || [];
  const transitions = flowRes.error ? [] : flowRes.data || [];
  const deliveries = Object.fromEntries((deliveryRes.data || []).map((d) => [d.blog_id, d]));
  const f = state.blogFilters;
  if (!state.blogView) state.blogView = savedView();
  const COLS = 5;
  let limit = BLOG_PAGE;

  // After a status change: redraw where we were, with the focus back on that blog.
  const reload = async (focusId) => {
    const y = window.scrollY;
    await renderBlogs(clientId, true);
    window.scrollTo(0, y);
    document.getElementById(focusId)?.focus({ preventScroll: true });
  };

  const row = (b) => {
    const id = b.blog_id;
    const subject = b.title || id;
    const moves = teamMoves(b.status, transitions, state.perms);
    const change = moves.length ? h('button', { type: 'button', class: 'btn btn-ghost btn-sm is-info', id: `change-${id}`, 'aria-haspopup': 'dialog',
      'aria-label': `Change status: ${subject}` }, icon('status'), 'Change status') : null;
    if (change) change.addEventListener('click', () => statusDialog(b, moves, () => reload(`change-${id}`)));
    return h('tr', { 'data-blog': id },
      h('th', { scope: 'row' }, h('div', { class: 'blog-row' }, blogCover(b, names.get(b.client_id)),
        h('div', { class: 'cell-title' }, h('a', { href: blogHref(b) }, b.title || '(untitled)'),
          b.focus_keyword ? note('', `Keyword: ${b.focus_keyword}`) : null))),
      h('td', { 'data-label': 'Status' }, blogStatus(b, deliveries[id])),
      h('td', { class: 'text-muted text-sm', 'data-label': 'Last change' }, h('div', {}, fmtDate(lastChange(b)),
        b.status_changed_by ? note('', changedBy(b.status_changed_by)) : null)),
      h('td', { class: 'text-sm', 'data-label': 'Links' }, blogLinks(b)),
      h('td', {}, h('div', { class: 'table-actions' }, change,
        linkButton('Open', blogHref(b), { icon: 'view', kind: 'btn-ghost btn-sm', id: `open-${id}`, 'aria-label': `Open: ${subject}` }),
        h('button', { type: 'button', class: 'btn btn-ghost btn-sm', id: `history-${id}`, 'aria-haspopup': 'dialog', 'aria-label': `History: ${subject}`,
          onclick: () => historyDialog(b) }, icon('history'), 'History'),
        deleteBlogButton(b, deliveries[id], () => reload('blog_q'), { small: true }))));
  };
  const blogCard = (b) => h('li', {}, h('a', { class: 'blog-card', href: blogHref(b), 'data-card': b.blog_id },
    blogCover(b, names.get(b.client_id)),
    h('div', { class: 'blog-card-body' },
      h('div', { class: 'cluster' }, pill(BLOG_STATUS[b.status] || b.status, b.status),
        REVIEW_FLAG[b.review_flag] ? h('span', { class: 'badge' }, REVIEW_FLAG[b.review_flag]) : null),
      h('span', { class: 'blog-card-title' }, b.title || '(untitled)'),
      b.focus_keyword ? h('span', { class: 'blog-card-meta' }, b.focus_keyword) : null,
      h('span', { class: 'blog-card-meta' }, [b.word_count ? `${b.word_count.toLocaleString()} words` : null, `Changed ${fmtDate(lastChange(b))}`]
        .filter(Boolean).join(' · ')))));
  const groupLogo = clientLogos(logoRes.data, 'is-group');
  const groupHead = (c, drawn, count, Tag) => h('div', { class: 'blog-group-head' },
    groupLogo(c),
    h('div', { class: 'blog-group-text' },
      h(Tag, { class: 'blog-group-title' }, h('a', { href: `#/blogs/${c.client_id}` }, c.name)),
      h('div', { class: 'blog-group-meta' },
        c.platform ? h('span', {}, PLATFORM_LABEL[c.platform] || c.platform) : null,
        h('span', {}, `${count} blog${count === 1 ? '' : 's'}${drawn < count ? `, ${drawn} shown` : ''}`),
        c.status === 'paused' ? statusPill('paused') : null)));

  const results = h('div');
  const count = h('p', { role: 'status' });
  const help = h('p', { class: 'stage-help', id: 'stage-help' });
  const more = button('Show more', { kind: 'btn-sm', id: 'blogs-more', onclick: () => { limit += BLOG_PAGE; refresh(); } });
  const stages = STAGES.map((s) => {
    const n = h('span', { class: 'stage-count' });
    const btn = h('button', { type: 'button', id: `stage-${s.key}`, class: s.key === 'attention' ? 'is-attention' : null, 'aria-describedby': 'stage-help',
      onclick: () => { f.stage = s.key; limit = BLOG_PAGE; refresh(); } }, h('span', {}, s.label), n);
    return [s, btn, n];
  });
  const search = h('input', { class: 'input', type: 'search', id: 'blog_q', 'aria-label': 'Search blogs', value: f.q,
    placeholder: clientId ? 'Title, keyword or blog ID' : 'Title, keyword, blog ID or client',
    oninput: (e) => { f.q = e.target.value; limit = BLOG_PAGE; refresh(); } });
  const sort = h('select', { class: 'input', id: 'blog_sort', 'aria-label': 'Sort', onchange: (e) => { f.sort = e.target.value; refresh(); } },
    SORTS.map(([v, label]) => h('option', { value: v, selected: f.sort === v }, label)));
  const pick = h('select', { class: 'input', id: 'blog_client', 'aria-label': 'Client', onchange: (e) => go(e.target.value ? `/blogs/${e.target.value}` : '/blogs') },
    h('option', { value: '' }, 'All clients'), clients.map((c) => h('option', { value: c.client_id, selected: c.client_id === clientId }, c.name)));
  const view = segmented('View', 'blogview', [['list', 'List'], ['cards', 'Cards']], state.blogView, (v) => {
    state.blogView = v;
    try { window.localStorage.setItem(VIEW_KEY, v); } catch { /* lasts until reload */ }
    refresh();
  });

  function clearFilters() {
    Object.assign(f, { q: '', stage: 'all' });
    search.value = '';
    refresh();
    search.focus();
  }
  function refresh() {
    const found = all.filter((b) => matches(b, f.q, names.get(b.client_id)));
    const counts = stageCounts(found);
    for (const [s, btn, n] of stages) {
      btn.setAttribute('aria-pressed', String(s.key === f.stage));
      btn.classList.toggle('is-empty', !counts[s.key]);
      n.textContent = String(counts[s.key]);
    }
    help.textContent = (STAGES.find((s) => s.key === f.stage) || STAGES[0]).help;
    const shown = sortBlogs(found.filter((b) => inStage(b, f.stage)), f.sort);
    const groups = firstRows(groupByClient(shown, clients), limit);
    const empty = !shown.length ? (all.length
      ? emptyState('search', 'No blog matches these filters.', null, button('Clear filters', { onclick: clearFilters }))
      : emptyState('blogs', 'No blogs yet.', clientId ? 'They appear here after this client\'s first planning run.'
        : 'They appear here after the first planning run. Add a client and the agent plans its topics.')) : null;
    if (state.blogView === 'cards') {
      fill(results, empty ? h('div', { class: 'card' }, empty) : h('div', { class: 'stack gap-6' }, groups.map(([c, list, total]) =>
        h('section', { class: 'blog-group', 'aria-label': c.name, 'data-group': c.client_id },
          clientId ? null : groupHead(c, list.length, total, 'h2'),
          h('ul', { class: 'blog-cards' }, list.map(blogCard))))));
    } else {
      const rows = [];
      for (const [c, list, total] of groups) {
        if (!clientId) rows.push(h('tr', { class: 'table-group', 'data-group': c.client_id }, h('th', { colspan: COLS, scope: 'colgroup' },
          groupHead(c, list.length, total, 'span'))));
        rows.push(...list.map(row));
      }
      if (empty) rows.push(h('tr', { class: 'table-empty' }, h('td', { colspan: COLS }, empty)));
      fill(results, h('div', { class: 'card table-wrap' }, h('table', { class: 'table is-top', 'aria-label': client ? client.name : 'Blogs' },
        h('thead', {}, h('tr', {}, ['Topic', 'Status', 'Last change', 'Links', 'Actions'].map((t) => h('th', { scope: 'col' }, t)))),
        h('tbody', {}, rows))));
    }
    const drawn = Math.min(limit, shown.length);
    count.textContent = `Showing ${drawn} of ${shown.length} blog${shown.length === 1 ? '' : 's'}`
      + (shown.length === all.length ? '' : ` · ${all.length} in all`);
    more.classList.toggle('hidden', drawn >= shown.length);
    more.lastChild.textContent = `Show ${Math.min(BLOG_PAGE, shown.length - drawn)} more`;
  }
  refresh();

  const title = client ? client.name : 'Blogs';
  return render(shell('blogs', title, [
    pageHeader(client ? `Blogs: ${client.name}` : 'Blogs', {
      subtitle: client
        ? 'Every blog planned or written for this client. Pick a stage to see what needs you, or open a blog for its picture, SEO and article.'
        : 'Every blog the agent has planned or written, grouped by client. Pick a stage to see what needs you, or open a blog for its picture, SEO and article.',
      after: client && client.status === 'paused' ? statusPill('paused') : null,
      actions: [
        client ? linkButton('Client page', `#/clients/${client.client_id}`, { icon: 'clients', kind: 'btn-sm' }) : null,
        button('Refresh', { kind: 'btn-sm', id: 'blogs-refresh', onclick: () => reload('blogs-refresh') }),
      ],
    }),
    all.length >= BLOG_LIMIT ? alertBox('info', `Showing the newest ${BLOG_LIMIT} blogs. ${clientId
      ? 'Older ones are not listed here.' : 'Pick a client to see more of theirs.'}`) : null,
    flowRes.error ? alertBox('danger', `Could not load the status rules, so statuses cannot be changed right now: ${friendly(flowRes.error)}`, { role: 'alert' }) : null,
    deliveryRes.error ? alertBox('danger', `Could not load what was sent to WordPress: ${friendly(deliveryRes.error)}`, { role: 'alert' }) : null,
    h('div', { class: 'stack gap-2' },
      h('div', { class: 'stage-bar', role: 'group', 'aria-label': 'Stage' }, stages.map(([, btn]) => btn)),
      help),
    h('div', { class: 'filter-bar' },
      h('div', { class: 'search' }, icon('search'), search,
        h('button', { type: 'button', class: 'btn btn-ghost btn-icon btn-sm', 'aria-label': 'Clear search', 'data-tip': 'Clear search',
          onclick: () => { f.q = ''; search.value = ''; refresh(); search.focus(); } }, icon('close'))),
      pick, sort, view),
    results,
    h('div', { class: 'cluster blogs-footer' }, count, more),
  ], page));
}

// ---------------------------------------------------------------------------
// The blog page's tools (TK-1572): copy with formatting, edit in place, and the buttons that
// send the blog to WordPress as a draft (blog_actions: the pipeline answers within seconds). The rules are in article.js.
// ---------------------------------------------------------------------------
// Copy text, and formatted HTML when given (pastes into WordPress and Google Docs as headings,
// lists and links). Falls back to the copy event where the Clipboard API is missing or refused.
async function copyToClipboard(text, html = '') {
  try {
    if (html && window.ClipboardItem && navigator.clipboard && navigator.clipboard.write) {
      await navigator.clipboard.write([new window.ClipboardItem({
        'text/html': new Blob([html], { type: 'text/html' }), 'text/plain': new Blob([text], { type: 'text/plain' }) })]);
      return true;
    }
    if (!html && navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* refused (no focus, no permission): try the copy event */ }
  let done = false;
  const onCopy = (e) => {
    e.clipboardData.setData('text/plain', text);
    if (html) e.clipboardData.setData('text/html', html);
    e.preventDefault();
    done = true;
  };
  document.addEventListener('copy', onCopy);
  try { document.execCommand('copy'); } catch { /* not supported */ }
  document.removeEventListener('copy', onCopy);
  return done;
}

// A Copy button that says "Copied" for a moment. `get` gives { text, html }.
function copyButton(label, id, what, get) {
  const btn = button(label, { icon: 'copy', kind: 'btn-sm', id, 'aria-label': `${label} to the clipboard` });
  const said = h('span', { class: 'sr-only', role: 'status' });
  let timer = 0;
  btn.addEventListener('click', async () => {
    const { text, html } = get();
    const ok = await copyToClipboard(text, html);
    if (!ok) return toast(`Could not copy the ${what}. Select it and press Ctrl+C instead.`, 'error');
    clearTimeout(timer);
    btn.classList.add('is-copied');
    fill(btn, icon('check'), 'Copied');
    said.textContent = `Copied the ${what}`;
    timer = setTimeout(() => { btn.classList.remove('is-copied'); fill(btn, icon('copy'), label); said.textContent = ''; }, 2000);
  });
  return h('span', { class: 'copy-wrap' }, btn, said);
}

// The article as the editor shows it: plain elements from parseArticle, editable.
function articleEditor(b, c, { onSaved, onCancel }) {
  const ownHost = hostOf(c.website_url || '');
  const title = h('input', { id: 'edit-title', type: 'text', maxlength: TITLE_MAX, required: true, autocomplete: 'off', spellcheck: 'true' });
  title.value = b.title || '';
  const meta = h('textarea', { id: 'edit-meta', rows: 3, maxlength: META_MAX, spellcheck: 'true' });
  meta.value = b.meta_description || '';
  const metaCount = h('span', { class: 'field-count', id: 'edit-meta-count', 'aria-live': 'polite' });
  const countMeta = () => {
    const n = meta.value.trim().length;
    const [lo, hi] = META_BEST;
    metaCount.textContent = `${n} characters${n && (n < lo || n > hi) ? ` · Google usually shows ${lo}–${hi}` : ''}`;
    metaCount.classList.toggle('is-warn', Boolean(n) && (n < lo || n > hi));
  };
  meta.addEventListener('input', countMeta);
  countMeta();

  const editor = h('div', { class: 'article article-editor', id: 'edit-article', contenteditable: 'true', role: 'textbox',
    'aria-multiline': 'true', 'aria-labelledby': 'edit-article-label', 'aria-describedby': 'edit-article-hint', spellcheck: 'true' },
  parseArticle(b.content_html).nodes);
  const words = h('span', { class: 'field-count', id: 'edit-words' });
  const countWords = () => { words.textContent = `${wordCount(plainText(editor)).toLocaleString()} words`; };
  editor.addEventListener('input', countWords);
  countWords();

  // Toolbar: the formats the pipeline writes. mousedown keeps the selection in the article.
  let saved = null;   // the selection while the link field has focus
  const keep = () => { const sel = window.getSelection(); if (sel && sel.rangeCount && editor.contains(sel.anchorNode)) saved = sel.getRangeAt(0).cloneRange(); };
  const restore = () => { if (!saved) return; const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(saved); };
  const exec = (cmd, value) => { editor.focus(); restore(); try { document.execCommand(cmd, false, value); } catch { /* unsupported */ } editor.dispatchEvent(new Event('input')); };
  const tool = (label, title, onPick, cls = '') => {
    const t = h('button', { type: 'button', class: `btn btn-ghost btn-sm tool${cls}`, title, 'aria-label': title }, label);
    t.addEventListener('mousedown', (e) => { e.preventDefault(); keep(); });
    t.addEventListener('click', onPick);
    return t;
  };
  const linkUrl = h('input', { type: 'url', id: 'edit-link-url', class: 'input', placeholder: 'https://…', 'aria-label': 'Link address' });
  const linkBar = h('div', { class: 'link-bar', hidden: true },
    linkUrl,
    button('Add link', { kind: 'btn-sm btn-primary', id: 'edit-link-add', onclick: () => {
      const url = linkUrl.value.trim();
      if (!/^https?:\/\/[^\s"'<>]+$/i.test(url)) { toast('Use a full address starting with https://', 'error'); linkUrl.focus(); return; }
      linkBar.hidden = true;
      exec('createLink', url);
    } }),
    button('Cancel', { kind: 'btn-sm btn-ghost', onclick: () => { linkBar.hidden = true; editor.focus(); restore(); } }));
  linkUrl.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); linkBar.querySelector('#edit-link-add').click(); } });
  const toolbar = h('div', { class: 'toolbar', role: 'toolbar', 'aria-label': 'Article formatting', 'aria-controls': 'edit-article' },
    tool('H2', 'Heading', () => exec('formatBlock', '<h2>')),
    tool('H3', 'Subheading', () => exec('formatBlock', '<h3>')),
    tool('¶', 'Paragraph', () => exec('formatBlock', '<p>')),
    h('span', { class: 'toolbar-sep', 'aria-hidden': 'true' }),
    tool('B', 'Bold', () => exec('bold'), ' is-bold'),
    tool('I', 'Italic', () => exec('italic'), ' is-italic'),
    h('span', { class: 'toolbar-sep', 'aria-hidden': 'true' }),
    tool('• List', 'Bulleted list', () => exec('insertUnorderedList')),
    tool('1. List', 'Numbered list', () => exec('insertOrderedList')),
    h('span', { class: 'toolbar-sep', 'aria-hidden': 'true' }),
    tool(icon('link'), 'Add a link to the selected text', () => { linkBar.hidden = false; linkUrl.value = ''; linkUrl.focus(); }),
    tool('Unlink', 'Remove the link', () => exec('unlink')));
  editor.addEventListener('focus', () => { try { document.execCommand('defaultParagraphSeparator', false, 'p'); } catch { /* old browser */ } });
  // Pasted text keeps its structure but not its styling: cleaned like a save.
  editor.addEventListener('paste', (e) => {
    const html = e.clipboardData && e.clipboardData.getData('text/html');
    if (!html) return;
    e.preventDefault();
    const doc = new window.DOMParser().parseFromString(html, 'text/html');
    exec('insertHTML', cleanArticle(doc.body, ownHost));
  });

  const start = { title: title.value, meta: meta.value, html: cleanArticle(editor, ownHost) };
  const dirty = () => title.value !== start.title || meta.value !== start.meta || cleanArticle(editor, ownHost) !== start.html;
  const warn = (e) => { if (form.isConnected && dirty()) { e.preventDefault(); e.returnValue = ''; } };
  window.addEventListener('beforeunload', warn);
  const leave = () => window.removeEventListener('beforeunload', warn);

  const save = button('Save changes', { icon: 'check', kind: 'btn-primary', type: 'submit', id: 'edit-save' });
  const cancel = button('Cancel', { kind: 'btn-ghost', id: 'edit-cancel' });
  cancel.addEventListener('click', async () => {
    if (dirty() && !(await ask('Discard your changes?\nThe article stays as it was saved.', 'Discard', true))) return;
    leave();
    onCancel();
  });
  const form = h('form', { class: 'stack edit-form', id: 'edit-form', novalidate: true },
    field('edit-title', 'Title', title, `The blog's headline (H1 in WordPress). At most ${TITLE_MAX} characters.`),
    h('div', { class: 'field' }, h('label', { for: 'edit-meta' }, 'Description'), meta,
      h('span', { class: 'field-hint', id: 'edit-meta-hint' }, 'The meta description: shown under the title in Google, and the WordPress excerpt. ', metaCount)),
    h('div', { class: 'field' }, h('span', { class: 'field-label', id: 'edit-article-label' }, 'Article'), toolbar, linkBar, editor,
      h('span', { class: 'field-hint', id: 'edit-article-hint' }, 'Headings, lists, bold, italic and links are kept. Images and tables stay where they are. ', words)),
    h('div', { class: 'form-actions' }, save, cancel));
  meta.classList.add('input');
  title.classList.add('input');
  meta.setAttribute('aria-describedby', 'edit-meta-hint');
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    busy(save, async () => {
      if (!title.value.trim()) { toast('The title cannot be empty.', 'error'); title.focus(); return; }
      const html = cleanArticle(editor, ownHost);
      if (!plainText(editor).trim()) { toast('The article cannot be empty.', 'error'); editor.focus(); return; }
      const { data, error } = await sb.rpc('save_blog_text', { p_blog_id: b.blog_id, p_title: title.value, p_meta_description: meta.value, p_content_html: html });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');
      leave();
      toast(!(data && data.changed) ? 'Nothing had changed.'
        : b.status === 'approved' ? 'Saved. It is back in review: approve it again.' : 'Saved. Send it to WordPress when you are ready.');
      onSaved();
    });
  });
  return form;
}

// The button that hands the blog to the pipeline: a WordPress draft.
const ACTION_POLL_MS = 2500;
const ACTION_SLOW_MS = 60 * 1000;
const ACTION_OPEN = new Set(['queued', 'working']);
// No test site: a blog goes only to its client's own WordPress, once its login passed Test
// connection. Until then the WordPress box offers the setup right here (admins), and Send
// works as soon as the test passes.
function wordpressReady(c, wpRes) {
  if (!c || c.platform !== 'wordpress' || !wpRes || wpRes.error) return false;
  if (wpRes.data === true) return true;   // not an admin: the login exists (its test is checked when sent)
  return Boolean(wpRes.data && typeof wpRes.data === 'object' && wpRes.data.test_ok === true);
}
// The categories the post goes in on the client's WordPress site (src/wp_categories.py): chosen by the
// pipeline from the client's own categories, the way it files similar posts; admins and managers can
// change them here (set_blog_wp_categories). Never "Uncategorized", never a new category.
const catList = (v) => (Array.isArray(v) ? v : []).filter((x) => x && Number.isInteger(x.id) && typeof x.name === 'string');
function categoriesSection(b, lock, reload) {
  const chosen = catList(b.wp_categories);
  const options = catList(b.wp_category_options);
  const box = h('div', { class: 'stack gap-1', id: 'wp-categories' });
  const editable = can('blogs.review') && !lock && options.length > 0;
  const show = () => fill(box,
    h('span', { class: 'field-label' }, 'WordPress categories'),
    chosen.length ? h('div', { class: 'chips' }, chosen.map((x) => h('span', { class: 'chip' }, x.name)))
      : h('span', { class: 'text-muted text-sm' }, 'Chosen from the client\'s own WordPress categories when the blog is sent.'),
    chosen.length ? h('span', { class: 'text-muted text-xs' }, b.wp_categories_set_by === 'team' ? 'Set by the team.'
      : 'Chosen the way the client files similar posts. Never "Uncategorized".') : null,
    editable ? button(chosen.length ? 'Change categories' : 'Choose categories', { icon: 'edit', kind: 'btn-sm', id: 'edit-categories', onclick: edit }) : null);
  function edit() {
    const picked = new Set(chosen.map((x) => x.id));
    const boxes = options.map((o) => {
      const input = h('input', { type: 'checkbox', name: 'wp_category', value: String(o.id), checked: picked.has(o.id) });
      return h('label', { class: 'choice' }, input, o.name);
    });
    const save = button('Save categories', { icon: 'check', kind: 'btn-primary btn-sm', id: 'save-categories' });
    const cancel = button('Cancel', { kind: 'btn-sm', onclick: show });
    save.addEventListener('click', () => busy(save, async () => {
      const ids = [...box.querySelectorAll('input[name=wp_category]')].filter((i) => i.checked).map((i) => Number(i.value));
      if (!ids.length) return toast('Choose at least one category.', 'error');
      const { data, error } = await sb.rpc('set_blog_wp_categories', { p_blog_id: b.blog_id, p_ids: ids });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');
      toast(b.draft_url ? 'Categories saved. Send again to put them on the draft.' : 'Categories saved.');
      await reload();
    }));
    fill(box, h('span', { class: 'field-label' }, 'WordPress categories'), h('div', { class: 'stack gap-1' }, boxes),
      h('div', { class: 'cluster' }, save, cancel));
  }
  show();
  return box;
}

function sendCard(b, delivery, actions, reload, c = null, wpRes = null) {
  const box = h('div', { class: 'stack', id: 'send-box' });
  const latest = { wordpress_draft: actions.find((a) => a.kind === 'wordpress_draft') };
  const onWordpress = !c || !c.platform || c.platform === 'wordpress';
  const ready = !c || wordpressReady(c, wpRes);
  const setupWhy = ready ? '' : 'Set up WordPress for this client first';
  const lock = textLock(b, delivery, true) || setupWhy;
  let timer = 0;

  const line = (a, what) => {
    if (!a) return null;
    if (ACTION_OPEN.has(a.status)) {
      const slow = Date.now() - new Date(a.created_at).getTime() > ACTION_SLOW_MS && a.status === 'queued';
      return tracker({ compact: true, warn: slow, since: a.created_at,
        label: slow ? 'Still waiting: is the pipeline running (runner.py --mode scheduler)?'
          : a.status === 'queued' ? 'Waiting for the pipeline…' : 'Sending to WordPress…',
        tips: a.status === 'queued' ? [] : ['Uploading the featured image…', 'Setting the title, slug and meta…', 'Saving it as a draft…'] });
    }
    const when = a.finished_at ? ` · ${fmtDate(a.finished_at)}${a.requested_by_email ? ` · ${a.requested_by_email}` : ''}` : '';
    if (a.status === 'failed') return alertBox('danger', [a.message || 'It failed.', h('span', { class: 'text-muted text-xs' }, when)]);
    const link = /^https:\/\//.test(a.result_url || '') ? h('a', { href: a.result_url, ...newTab },
      'Open the draft in WordPress') : null;
    return h('div', { class: 'cell-note' }, icon('check'), ' ', a.message, link ? [' ', link] : null, h('span', { class: 'text-muted' }, when));
  };

  const actionButton = (kind, label, iconName, primary, disabledWhy) => {
    const open = latest[kind] && ACTION_OPEN.has(latest[kind].status);
    const btn = button(label, { icon: iconName, kind: `${primary ? 'btn-primary' : ''} btn-block`, id: `send-${kind.replace('_', '-')}`,
      disabled: Boolean(disabledWhy) || open, title: disabledWhy || null });
    btn.addEventListener('click', () => busy(btn, async () => {
      const { data, error } = await sb.rpc('request_blog_action', { p_blog_id: b.blog_id, p_kind: kind });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');
      latest[kind] = data;
      draw();
    }));
    return btn;
  };

  function draw() {
    if (!onWordpress) {
      fill(box, h('p', { class: 'text-muted text-sm', id: 'send-not-wp' }, `This client's site is on ${PLATFORM_LABEL[c.platform] || c.platform}, `
        + 'not WordPress: preview the blog here and copy the article from this page.'));
      return;
    }
    const wpLabel = b.draft_url ? 'Send again with the latest text' : 'Send to WordPress as draft';
    const login = wpRes && wpRes.data && typeof wpRes.data === 'object' ? wpRes.data : null;
    const setup = ready ? null
      : wpRes && wpRes.error ? alertBox('danger', friendly(wpRes.error))
        : can('credentials.manage')
          ? h('div', { class: 'stack', id: 'send-setup' },
            alertBox('warning', login
              ? (login.tested_at ? 'The WordPress login did not pass its test. Fix it below and run Test connection, then send.'
                : 'The WordPress login is saved. Run Test connection below, then send.')
              : 'WordPress is not set up for this client yet. Set it up below, run Test connection, then send.'),
            wordpressSetup(c, wpRes, reload))
          : alertBox('warning', 'WordPress is not set up for this client yet. Ask an admin to add its login and run Test connection.');
    fill(box,
      h('p', { class: 'text-muted text-sm' }, 'Preview the blog on this page. Nothing goes to WordPress until you send it: always as a draft, '
        + 'never published, to the client\'s own site.'),
      actionButton('wordpress_draft', wpLabel, 'upload', true, lock),
      lock && lock !== setupWhy ? h('div', { class: 'cell-note' }, lock) : null,
      categoriesSection(b, textLock(b, delivery, true), reload),
      line(latest.wordpress_draft, 'wordpress_draft'),
      setup);
    if (Object.values(latest).some((a) => a && ACTION_OPEN.has(a.status))) schedule();
  }
  async function poll() {
    if (!box.isConnected) return;
    const { data, error } = await sb.from('blog_actions').select('*').eq('blog_id', b.blog_id).eq('kind', 'wordpress_draft')
      .order('created_at', { ascending: false }).limit(10);
    if (!box.isConnected) return;
    if (error) { schedule(); return; }
    const before = { ...latest };
    latest.wordpress_draft = data.find((a) => a.kind === 'wordpress_draft');
    const finished = Object.keys(latest).some((k) => before[k] && ACTION_OPEN.has(before[k].status) && latest[k] && latest[k].status === 'done');
    if (finished) {
      const which = Object.keys(latest).find((k) => before[k] && ACTION_OPEN.has(before[k].status) && latest[k] && latest[k].status === 'done');
      toast(latest[which].message || 'Done.');
      await reload();   // the draft link appears on the page
      return;
    }
    draw();
  }
  function schedule() { clearTimeout(timer); timer = setTimeout(poll, ACTION_POLL_MS); }
  draw();
  return box;
}

// ---------------------------------------------------------------------------
// The featured image, edited on the blog's page (admins and managers). No AI is called:
// the pipeline draws the logo and headline again on the image's clean copy (or the team's
// upload) and stores the result as a preview; "Use this image" makes it the featured image.
// Migration 20270102000000_featured_image_edits, src/blog_actions.py make_preview.
// ---------------------------------------------------------------------------
const IMAGE_BUCKET = 'blog-images';
const IMAGE_TYPES = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp' };
const IMAGE_MAX_BYTES = 10 * 1024 * 1024;
const LOGO_CORNERS = [['top-left', 'Top left'], ['top-right', 'Top right'], ['bottom-left', 'Bottom left'], ['bottom-right', 'Bottom right']];
const LOGO_SIZES = [['small', 'Small'], ['medium', 'Medium'], ['large', 'Large']];

function imageSettings(b, c) {
  const s = b.image_settings && typeof b.image_settings === 'object' ? b.image_settings : {};
  return {
    logo: typeof s.logo === 'boolean' ? s.logo : true,
    position: LOGO_CORNERS.some(([v]) => v === s.position) ? s.position : 'bottom-right',
    size: LOGO_SIZES.some(([v]) => v === s.size) ? s.size : 'medium',
    headline: typeof s.headline === 'boolean' ? s.headline : c.image_text === 'on',
  };
}

function imageEditor(b, c, actions, reload) {
  const box = h('div', { class: 'stack image-editor', id: 'image-box' });
  const settings = imageSettings(b, c);
  const hasBase = /^https:\/\//.test(b.image_base_url || '');
  const showHeadline = c.image_text !== 'off' || settings.headline;
  let latest = actions.find((a) => a.kind === 'image_preview') || null;
  let file = null;
  let fileUrl = '';
  let timer = 0;
  let dismissed = false;

  const fileInput = h('input', { type: 'file', id: 'image-file', accept: Object.keys(IMAGE_TYPES).join(','), class: 'sr-only', 'aria-describedby': 'image-file-hint' });
  const drop = h('label', { class: 'dropzone', for: 'image-file' },
    h('span', { class: 'dropzone-icon', 'aria-hidden': 'true' }, icon('upload')),
    h('span', { class: 'dropzone-text' },
      h('span', { class: 'dropzone-title' }, 'Drop an image here or ', h('span', { class: 'dropzone-browse' }, 'browse')),
      h('span', { class: 'dropzone-hint', id: 'image-file-hint' }, 'PNG, JPG or WebP, up to 10 MB. It is resized for the web.')));
  // Dragging a file onto the box picks it like the file dialog does.
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('is-over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('is-over'));
  drop.addEventListener('drop', (e) => {
    e.preventDefault();
    drop.classList.remove('is-over');
    if (!e.dataTransfer || !e.dataTransfer.files.length) return;
    try { fileInput.files = e.dataTransfer.files; } catch { return; }
    fileInput.dispatchEvent(new Event('change'));
  });
  const logo = h('input', { type: 'checkbox', id: 'image-logo', checked: settings.logo });
  const position = h('select', { id: 'image-position' }, LOGO_CORNERS.map(([v, t]) => h('option', { value: v, selected: v === settings.position }, t)));
  const size = h('select', { id: 'image-size' }, LOGO_SIZES.map(([v, t]) => h('option', { value: v, selected: v === settings.size }, t)));
  const headline = h('input', { type: 'checkbox', id: 'image-headline', checked: settings.headline });
  const alt = h('input', { type: 'text', id: 'image-alt', maxlength: '500', value: b.featured_image_alt || '' });
  const previewBtn = button('Preview', { icon: 'image', kind: 'btn-primary', id: 'image-preview' });
  const altBtn = button('Save alt text', { kind: 'btn-sm', id: 'image-alt-save' });
  const removeBtn = b.featured_image_url ? button('Remove image', { icon: 'trash', kind: 'btn-sm btn-danger-ghost', id: 'image-remove' }) : null;
  const chosen = h('div', { class: 'image-chosen', id: 'image-chosen', 'aria-live': 'polite' });
  const status = h('div', { id: 'image-status' });

  // Without a clean copy (an image made before editing) only a replacement can change the logo.
  const canDraw = () => hasBase || Boolean(file);
  const sync = () => {
    const off = !canDraw();
    for (const el of [logo, headline]) el.disabled = off;
    position.disabled = off || !logo.checked;
    size.disabled = off || !logo.checked;
    previewBtn.disabled = off || Boolean(latest && ACTION_OPEN.has(latest.status));
  };
  fileInput.addEventListener('change', () => {
    const f = fileInput.files && fileInput.files[0];
    if (fileUrl) { URL.revokeObjectURL(fileUrl); fileUrl = ''; }
    file = null;
    chosen.replaceChildren();
    if (f) {
      if (!IMAGE_TYPES[f.type]) { fileInput.value = ''; toast('Choose a PNG, JPG or WebP image.', 'error'); }
      else if (f.size > IMAGE_MAX_BYTES) { fileInput.value = ''; toast('The image is larger than 10 MB.', 'error'); }
      else {
        file = f;
        if (window.URL && URL.createObjectURL) fileUrl = URL.createObjectURL(f);
        fill(chosen, fileUrl ? h('img', { class: 'image-thumb', src: fileUrl, alt: '' }) : null,
          h('div', { class: 'image-chosen-text' }, h('strong', { class: 'break' }, f.name),
            h('span', { class: 'cell-note' }, `${Math.max(1, Math.round(f.size / 1024))} KB · click Preview to see it with the logo.`)));
      }
    }
    sync();
  });
  logo.addEventListener('change', sync);

  // busy() turns the button back on when it ends: sync() then turns it off while the preview is made.
  previewBtn.addEventListener('click', () => busy(previewBtn, requestPreview).then(sync));
  async function requestPreview() {
    let upload = '';
    if (file) {
      const id = window.crypto && crypto.randomUUID ? crypto.randomUUID() : '';
      if (!id) return toast('This browser cannot upload here. Use a current browser.', 'error');
      upload = `uploads/${id}.${IMAGE_TYPES[file.type]}`;
      const up = await sb.storage.from(IMAGE_BUCKET).upload(upload, file, { contentType: file.type, upsert: false });
      if (up.error) return toast(friendly(up.error), 'error');
    }
    const want = { logo: logo.checked, position: position.value, size: size.value, headline: showHeadline && headline.checked };
    const { data, error } = await sb.rpc('request_image_preview', { p_blog_id: b.blog_id, p_settings: want, p_upload: upload });
    if (error) return toast(friendly(error), 'error');
    if (data && data.code) return toast(friendly(data), 'error');
    latest = data;
    dismissed = false;
    draw();
  }

  altBtn.addEventListener('click', () => busy(altBtn, async () => {
    const { data, error } = await sb.rpc('save_image_alt', { p_blog_id: b.blog_id, p_alt: alt.value });
    if (error) return toast(friendly(error), 'error');
    if (data && data.code) return toast(friendly(data), 'error');
    toast(data && data.changed ? 'Alt text saved.' : 'The alt text has not changed.');
    if (data && data.changed) await reload('image-alt');
  }));

  if (removeBtn) {
    removeBtn.addEventListener('click', async () => {
      const yes = await ask('Remove the featured image?\n\nThe blog will have no featured image, and the next WordPress draft is sent without one. '
        + (hasBase ? 'You can bring it back here with Preview.' : 'To add one again, upload an image.'), 'Remove image', true);
      if (!yes) return;
      await busy(removeBtn, async () => {
        const { data, error } = await sb.rpc('remove_featured_image', { p_blog_id: b.blog_id });
        if (error) return toast(friendly(error), 'error');
        if (data && data.code) return toast(friendly(data), 'error');
        toast('Featured image removed.');
        await reload('image-edit');
      });
    });
  }

  const result = () => {
    if (!latest || dismissed) return null;
    if (ACTION_OPEN.has(latest.status)) {
      const slow = Date.now() - new Date(latest.created_at).getTime() > ACTION_SLOW_MS && latest.status === 'queued';
      return tracker({ compact: true, warn: slow, since: latest.created_at,
        label: slow ? 'Still waiting: is the pipeline running (runner.py --mode scheduler)?'
          : latest.status === 'queued' ? 'Waiting for the pipeline…' : 'Making the preview…',
        tips: latest.status === 'queued' ? [] : ['Placing the headline…', 'Stamping the logo…', 'Optimising for the web…'] });
    }
    if (latest.status === 'failed') return alertBox('danger', latest.message || 'The preview could not be made.');
    // A finished preview counts only while the blog still has the image it was made from.
    const current = ((latest.payload || {}).from || '') === (b.featured_image_url || '');
    if (!current || !/^https:\/\//.test(latest.result_url || '')) return null;
    const use = button('Use this image', { icon: 'check', kind: 'btn-primary', id: 'image-use' });
    const discard = button('Discard', { kind: 'btn-ghost', id: 'image-discard', onclick: () => { dismissed = true; draw(); } });
    use.addEventListener('click', () => busy(use, async () => {
      const { data, error } = await sb.rpc('apply_image_preview', { p_action_id: latest.id });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');
      toast('Featured image updated. Send the WordPress draft again to use it there.');
      await reload('image-edit');
    }));
    return h('div', { class: 'stack', id: 'image-result' },
      h('figure', { class: 'image-preview' }, h('img', { src: safeUrl(latest.result_url), alt: 'Preview of the new featured image', referrerpolicy: 'no-referrer' }),
        h('figcaption', { class: 'cell-note' }, latest.message || 'Preview ready.')),
      h('div', { class: 'cluster' }, use, discard));
  };

  function draw() {
    fill(status, result() || '');
    sync();
    if (latest && ACTION_OPEN.has(latest.status)) schedule();
  }
  async function poll() {
    if (!box.isConnected || !latest) return;
    const { data, error } = await sb.from('blog_actions').select('*').eq('id', latest.id).maybeSingle();
    if (!box.isConnected) return;
    if (error || !data) { schedule(); return; }
    latest = data;
    draw();
  }
  function schedule() { clearTimeout(timer); timer = setTimeout(poll, ACTION_POLL_MS); }

  const edited = b.image_edited_at ? `Changed ${fmtDate(b.image_edited_at)}${b.image_edited_by ? ` by ${b.image_edited_by}` : ''}` : '';
  fill(box,
    hasBase ? null : alertBox('info', 'This image was made before image editing, so its logo is part of the picture. '
      + 'Upload a replacement to change the logo or headline. Alt text and Remove work as usual.'),
    h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Replace with your own image'), fileInput, drop, chosen),
    h('fieldset', { class: 'image-options' },
      h('legend', {}, 'Logo and headline'),
      h('label', { class: 'choice', for: 'image-logo' }, logo, 'Show the logo'),
      h('div', { class: 'form-row' }, field('image-position', 'Logo position', position), field('image-size', 'Logo size', size)),
      showHeadline ? h('label', { class: 'choice', for: 'image-headline' }, headline, 'Show the blog title on the image') : null),
    h('div', { class: 'cluster' }, previewBtn,
      h('span', { class: 'cell-note' }, 'Nothing changes until you click Use this image. No AI is used.')),
    status,
    h('hr', { class: 'divider' }),
    field('image-alt', 'Alt text', alt, 'Describes the image for screen readers and search engines.'),
    h('div', { class: 'cluster' }, altBtn, removeBtn),
    edited ? h('p', { class: 'text-muted text-xs', id: 'image-changed' }, edited) : null);
  draw();
  return box;
}

// Grounded research: the sources the article was written from, with their dates, and the
// fact check of its claims against them (blogs.fact_check, written by the pipeline). All text.
function factCheckCard(v) {
  if (!v) return null;
  const flagged = v.flagged.length ? [
    h('h3', { class: 'profile-group-title' }, 'Flagged claims'),
    h('ul', { class: 'check-list', id: 'fact-flagged', 'aria-label': 'Flagged claims' }, v.flagged.map((c) => h('li', { class: 'is-warn', 'data-verdict': c.verdict },
      icon('warning'),
      h('div', {}, h('span', {}, `“${c.claim}”`),
        c.says ? h('p', { class: 'cell-note' }, c.source ? `${c.source} says: ${c.says}` : c.says) : null),
      h('span', { class: 'check-detail' }, c.label)))),
  ] : null;
  const sources = v.sources.length ? [
    h('h3', { class: 'profile-group-title' }, `Sources (${v.sources.length})`),
    h('ol', { class: 'link-table', id: 'fact-sources' }, v.sources.map((s) => h('li', { 'data-source': s.id },
      s.url ? h('a', { href: s.url, ...newTab }, s.name) : h('strong', {}, s.name),
      s.domain ? h('span', { class: 'mono text-muted text-xs break' }, `${s.id} · ${s.domain}`) : null,
      h('div', { class: 'chips' }, h('span', { class: `chip${s.official ? ' is-accent' : ''}` }, s.kind), h('span', { class: 'chip' }, s.when),
        s.cited ? h('span', { class: 'chip' }, 'Cited in the article') : null, s.read ? h('span', { class: 'chip' }, `Read ${s.read}`) : null)))),
  ] : null;
  const desc = v.sensitive ? `A sensitive topic (${v.categories.join(', ')}): every legal claim must come from a source.`
    : 'Every factual claim in the article, checked against the sources it was written from.';
  return card('h-facts', 'Sources & fact check', { desc },
    h('p', {}, h('span', { class: `pill ${v.tone}`, id: 'fact-headline' }, v.headline),
      v.summary ? h('span', { class: 'text-muted text-xs' }, ` ${v.summary}${v.checkedAt ? ` · checked ${fmtDate(v.checkedAt)}` : ''}`) : null),
    v.notes.map((n) => h('p', { class: 'cell-note' }, n)),
    flagged, sources);
}

// One blog: its picture, Google search preview with SEO checks, the article, links and history.
async function renderBlog(blogId, inPlace = false, editing = false) {
  const here = stillHere();
  const clientId = blogId.replace(/^(CL-\d{4,})-.*$/, '$1');
  const page = { crumbs: [['Blogs', '/blogs'], [clientId, `/blogs/${clientId}`]] };
  if (!inPlace) renderLoading('blogs', 'Blog', 'Loading the blog…', page);
  const [blogRes, clientRes, flowRes, deliveryRes, historyRes, actionRes, wpRes, siteRes] = await Promise.all([
    sb.from('blogs').select(BLOG_PAGE_COLUMNS).eq('blog_id', blogId).maybeSingle(),
    sb.from('clients').select('*').eq('client_id', clientId).maybeSingle(),
    sb.from('blog_status_transitions').select('from_status,to_status,by_team,permission'),
    sb.from('wordpress_deliveries').select('blog_id,state,wp_status,wp_link,wp_date,last_error,attempts').eq('blog_id', blogId).maybeSingle(),
    sb.from('blog_status_history').select('from_status,to_status,changed_at,changed_by,note,override_reason').eq('blog_id', blogId)
      .order('changed_at', { ascending: false }).limit(50),
    can('blogs.review')
      ? sb.from('blog_actions').select('*').eq('blog_id', blogId).order('created_at', { ascending: false }).limit(30)
      : Promise.resolve({ data: [], error: null }),
    // Is the client's WordPress ready for "Send to WordPress as draft"? Admins see the login.
    !can('blogs.review') ? Promise.resolve({ data: null, error: null })
      : can('credentials.manage')
        ? sb.from('client_wordpress').select('site_url,username,set_at,set_by,tested_at,test_ok,test_message')
          .eq('client_id', clientId).maybeSingle()
        : sb.rpc('client_has_wordpress_login', { p_client_id: clientId }),
    sb.from('site_profiles').select('logo_url').eq('client_id', clientId).maybeSingle(),   // the logo research found
  ]);
  if (!here()) return undefined;
  if (blogRes.error) return renderProblem('blogs', 'Blog', friendly(blogRes.error), page);
  const b = blogRes.data;
  if (!b) return renderProblem('blogs', 'Blog not found', `${blogId} was not found. It may have been removed.`, page, false);
  const c = clientRes.data || { client_id: clientId, name: clientId };
  page.crumbs[1] = [c.name, `/blogs/${clientId}`];
  const title = b.title || '(untitled)';
  const delivery = deliveryRes.data;
  const article = parseArticle(b.content_html);
  const written = Boolean(b.content_html);
  const moves = flowRes.error ? [] : teamMoves(b.status, flowRes.data || [], state.perms);
  const side = { compact: true };
  const missing = (text) => h('span', { class: 'text-muted' }, text);

  const change = moves.length ? button('Change status', { icon: 'status', kind: 'is-info', id: 'blog-change', 'aria-haspopup': 'dialog' }) : null;
  if (change) {
    change.addEventListener('click', () => statusDialog(b, moves, async () => {
      await renderBlog(blogId, true);
      document.getElementById('blog-change')?.focus({ preventScroll: true });
    }));
  }

  const links = [
    safeUrl(b.published_url) ? linkButton('Live page', b.published_url, { icon: 'external', kind: 'btn-sm', ...newTab }) : null,
    safeUrl(b.draft_url) ? linkButton('WordPress draft', b.draft_url, { icon: 'external', kind: 'btn-sm', ...newTab }) : null,
    delivery && /^https:\/\//.test(delivery.wp_link || '') ? linkButton('On the client\'s site', delivery.wp_link, { icon: 'external', kind: 'btn-sm', ...newTab }) : null,
  ].filter(Boolean);

  // Google search preview and the checks a reviewer looks at.
  const checks = seoChecks(b, article.opening);
  const passed = checks.filter((x) => x.ok).length;
  let origin = '';
  try { origin = new URL(safeUrl(c.website_url) || safeUrl(b.published_url)).host; } catch { origin = ''; }
  const seoCard = h('section', { class: 'card', 'aria-labelledby': 'h-seo' }, h('div', { class: 'card-body' },
    h('div', { class: 'card-header' },
      h('div', {}, h('h2', { class: 'card-title', id: 'h-seo' }, 'Google search preview'),
        h('p', { class: 'card-desc' }, 'How the result can look in Google, from its SEO title, meta description and URL.')),
      checks.length ? h('span', { class: `pill ${passed === checks.length ? 'is-success' : 'is-warning'}`, id: 'seo-score' }, `${passed} of ${checks.length} checks pass`) : null),
    b.seo_title ? [
      h('div', { class: 'serp' },
        h('div', { class: 'serp-site' }, h('span', { class: 'serp-icon', 'aria-hidden': 'true' }, initials(c.name) || '·'),
          h('div', {}, h('div', { class: 'serp-name' }, c.name), h('div', { class: 'serp-url' }, `${origin || 'your-site'}${b.slug ? ` › ${b.slug}` : ''}`))),
        h('div', { class: 'serp-title' }, b.seo_title),
        h('p', { class: 'serp-desc' }, b.meta_description || missing('No meta description'))),
      h('ul', { class: 'check-list', 'aria-label': 'SEO checks' }, checks.map((x) => h('li', { class: x.ok ? 'is-pass' : 'is-warn', 'data-check': x.key },
        icon(x.ok ? 'check' : 'warning'), h('span', {}, x.label, h('span', { class: 'sr-only' }, x.ok ? ': passes' : ': check this')),
        h('span', { class: 'check-detail' }, x.detail)))),
    ] : h('p', { class: 'text-muted' }, 'Shown once the blog is written: the SEO title, meta description and URL come with the article.')));

  // The article, folded when long.
  const body = h('div', { class: 'article is-folded', id: 'article-body' }, article.nodes);
  const unfold = button('Show the whole article', { kind: 'btn-sm', id: 'article-toggle', 'aria-controls': 'article-body', 'aria-expanded': 'false' });
  unfold.addEventListener('click', () => {
    const open = body.classList.toggle('is-folded') === false;
    unfold.setAttribute('aria-expanded', String(open));
    unfold.lastChild.textContent = open ? 'Fold the article' : 'Show the whole article';
    if (!open && body.scrollIntoView) body.scrollIntoView({ block: 'start' });
  });
  const minutes = readingMinutes(b.word_count);
  const facts = [b.word_count ? `${b.word_count.toLocaleString()} words` : null, minutes ? `${minutes} min read` : null,
    article.sections.length ? `${article.sections.length} sections` : null].filter(Boolean).join(' · ');
  const stageHelp = (STAGES.find((s) => s.statuses && s.statuses.includes(b.status)) || {}).help || null;
  const editLock = textLock(b, delivery);
  const editingText = editing === true;   // 'image' opens the featured image box instead
  const canEdit = can('blogs.review') && !editLock;
  const redraw = async (edit = false, focusId = '') => {
    const y = window.scrollY;
    await renderBlog(blogId, true, edit);
    window.scrollTo(0, y);
    if (focusId) document.getElementById(focusId)?.focus({ preventScroll: true });
  };
  const editBtn = canEdit ? button('Edit', { icon: 'edit', kind: 'btn-sm is-info', id: 'article-edit', onclick: () => redraw(true, 'edit-title') }) : null;
  const copies = written ? h('div', { class: 'cluster copy-bar', role: 'group', 'aria-label': 'Copy' },
    copyButton('Copy title', 'copy-title', 'title', () => ({ text: b.title || '' })),
    copyButton('Copy description', 'copy-meta', 'description', () => ({ text: b.meta_description || '' })),
    copyButton('Copy article', 'copy-article', 'article', () => {
      const doc = new window.DOMParser().parseFromString(String(b.content_html || ''), 'text/html');
      return { text: plainText(doc.body), html: cleanArticle(doc.body, hostOf(c.website_url || '')) };
    })) : null;
  const edited = b.edited_at ? `Edited ${fmtDate(b.edited_at)}${b.edited_by ? ` by ${b.edited_by}` : ''}` : '';
  const articleCard = h('section', { class: 'card', 'aria-labelledby': 'h-article' }, h('div', { class: 'card-body' },
    h('div', { class: 'card-header' },
      h('div', {}, h('h2', { class: 'card-title', id: 'h-article' }, editingText ? 'Edit the blog' : 'Article'),
        h('p', { class: 'card-desc' }, editingText ? 'Saved text is what Copy and the WordPress draft use.'
          : written ? [facts || 'As saved.', edited ? ` · ${edited}` : ''] : 'Not written yet.')),
      editingText ? null : editBtn),
    editingText ? articleEditor(b, c, { onSaved: () => redraw(false, 'article-edit'), onCancel: () => redraw(false, 'article-edit') })
      : written ? [copies, can('blogs.review') && editLock && written ? h('p', { class: 'cell-note' }, `Not editable here: ${editLock}`) : null,
        body, h('div', {}, unfold)] : emptyState('blogs', 'Not written yet.', stageHelp)));

  // The featured image box, folded until "Edit image" is clicked (open again after a change).
  let imageCard = null;
  if (can('blogs.review') && written) {
    const imageOpen = editing === 'image';
    const imageToggle = editLock ? null : button(imageOpen ? 'Close' : 'Edit image', { icon: imageOpen ? null : 'image', kind: 'btn-sm is-info', id: 'image-edit',
      'aria-expanded': String(imageOpen), 'aria-controls': 'image-box', onclick: () => redraw(imageOpen ? false : 'image', imageOpen ? 'image-edit' : 'image-file') });
    imageCard = h('section', { class: 'card', 'aria-labelledby': 'h-image' }, h('div', { class: 'card-body' },
      h('div', { class: 'card-header' },
        h('div', {}, h('h2', { class: 'card-title', id: 'h-image' }, 'Featured image'),
          h('p', { class: 'card-desc' }, editLock ? `Not editable here: ${editLock}`
            : 'Replace or remove the image, move or hide the logo, and set the headline and alt text.')),
        imageToggle),
      imageOpen && !editLock ? imageEditor(b, c, actionRes.data || [], (focusId) => redraw('image', focusId)) : null));
  }

  const factCard = factCheckCard(factCheckView(b.fact_check, b.edited_at));
  const internal = Array.isArray(b.internal_links) ? b.internal_links.filter((l) => l && safeUrl(l.url)) : [];
  // TK-1526: older posts on the client's site that should link here (added by hand). Only https links, as text.
  const backlinks = (Array.isArray(b.backlink_suggestions) ? b.backlink_suggestions : [])
    .filter((l) => l && safeUrl(l.source_url)).map((l) => ({ ...l, anchors: (Array.isArray(l.anchors) ? l.anchors : []).filter((t) => typeof t === 'string').slice(0, 5) }));
  const keywords = b.secondary_keywords || [];

  return render(shell('blogs', title, [
    pageHeader(title, {
      after: pill(BLOG_STATUS[b.status] || b.status, b.status),
      meta: blogMeta(b, c, siteRes && siteRes.data ? siteRes.data.logo_url : ''),
      actions: [change, button('History', { icon: 'history', kind: 'btn-ghost', id: 'blog-history', 'aria-haspopup': 'dialog', onclick: () => historyDialog(b) }),
        deleteBlogButton(b, delivery, () => go(`/blogs/${clientId}`), { id: 'blog-delete' })],
    }),
    b.status === 'failed' ? alertBox('danger', ['Writing this blog failed: ', b.last_error || 'no error recorded',
      '. Retry it from its Discord alert or with python src/runner.py --retry ', b.request_id || 'its request ID', '.'], { role: 'alert' }) : null,
    REVIEW_FLAG[b.review_flag] && b.status !== 'failed' ? alertBox('warning', `${REVIEW_FLAG[b.review_flag]}. Read the article and the checks below before approving.`) : null,
    b.status === 'approved' && editing && !editLock ? alertBox('info', 'This blog is approved. A change to its text or image sends it back to review.') : null,
    flowRes.error ? alertBox('danger', `Could not load the status rules, so the status cannot be changed right now: ${friendly(flowRes.error)}`, { role: 'alert' }) : null,
    h('div', { class: 'detail' },
      h('div', { class: 'detail-main' }, written ? [
        h('figure', { class: 'card blog-figure' }, blogCover(b, c.name, true),
          b.featured_image_alt && safeUrl(b.featured_image_url) ? h('figcaption', {}, h('strong', {}, 'Alt text: '), b.featured_image_alt) : null),
        imageCard,
        seoCard,
        articleCard,
        factCard,
        card('h-links', 'Internal links in the article', { desc: 'Links to the client\'s own pages and posts, as found in the article.' },
          internal.length ? h('ol', { class: 'link-table' }, internal.map((l) => h('li', {},
            h('a', { href: l.url, ...newTab }, l.text || l.url), h('span', { class: 'mono text-muted text-xs break' }, l.url))))
            : h('p', { class: 'text-muted' }, 'None found in the article.')),
        backlinks.length ? card('h-backlinks', 'Suggested back-links', { desc: 'Older posts on the client\'s site that could link to this blog. '
          + 'Add the link by hand, with one of the suggested anchor texts.' },
        h('ol', { class: 'link-table', id: 'backlinks' }, backlinks.map((l) => h('li', {},
          h('a', { href: l.source_url, ...newTab }, l.source_title || l.source_url),
          h('span', { class: 'mono text-muted text-xs break' }, l.source_url),
          l.anchors.length ? h('div', { class: 'chips' }, l.anchors.map((t) => h('span', { class: 'chip' }, t))) : null)))) : null,
      ] : h('section', { class: 'card', 'aria-labelledby': 'h-waiting', 'data-waiting': '' },
        h('div', { class: 'empty-state' }, h('div', { class: 'empty-state-icon' }, icon('blogs')),
          h('h2', { id: 'h-waiting' }, b.status === 'generating' ? 'Being written now' : 'Not written yet'),
          stageHelp ? h('p', {}, stageHelp) : null))),
      h('aside', { class: 'detail-side', 'aria-label': 'Blog details' },
        can('blogs.review') && written ? card('h-send', 'WordPress', side,
          actionRes.error ? alertBox('danger', friendly(actionRes.error)) : null,
          sendCard(b, delivery, actionRes.data || [], () => redraw(false, 'send-wordpress-draft'), c, wpRes)) : null,
        card('h-status', 'Status', side, blogStatus(b, delivery), links.length ? h('div', { class: 'cluster' }, links) : null),
        card('h-glance', 'At a glance', side, kv([
          b.focus_keyword ? ['Focus keyword', h('span', { class: 'chip is-accent' }, b.focus_keyword)] : null,
          keywords.length ? ['Other keywords', h('div', { class: 'chips' }, keywords.map((k) => h('span', { class: 'chip' }, k)))] : null,
          safeUrl(c.website_url) ? ['Client website', sitePill(c.website_url)] : null,
          b.word_count ? ['Length', `${b.word_count.toLocaleString()} words · ${minutes} min read`] : null,
          ['Planned', fmtDate(b.created_at)],
          b.generated_at ? ['Written', fmtDate(b.generated_at)] : null,
          ['Last change', fmtDate(lastChange(b)), b.status_changed_by ? ` · ${changedBy(b.status_changed_by)}` : ''],
          b.wp_post_id ? ['WordPress post', `#${b.wp_post_id}`] : null,
        ])),
        card('h-hist', 'History', side, historyTimeline(historyRes)))),
  ], page));
}

// ---------------------------------------------------------------------------
// Content calendar (TK-1528). The scheduler writes each scheduled client's coming slots
// (schedule_slots, status planned) and gives them topics from the queue. The team moves a
// slot, swaps two slots' topics or picks another queued topic or backlog idea through the
// calendar_* functions, which check every change; the scheduler follows them on its next
// run. Times are shown and entered in the client's own time zone.
// ---------------------------------------------------------------------------
const SLOT_STATE = { planned: 'Planned', claimed: 'Generating', filled: 'Generated', failed: 'Failed', missed: 'Missed' };

async function renderCalendar(clientId, inPlace = false) {
  const here = stillHere();
  const page = clientId ? { crumbs: [['Content calendar', '/calendar']] } : {};
  if (!inPlace) renderLoading('calendar', clientId || 'Content calendar', 'Loading the calendar…', page);
  const now = Date.now();
  const weeks = state.calendarWeeks;
  const win = calendarWindow(now, weeks);
  const one = (q) => (clientId ? q.eq('client_id', clientId) : q);
  const results = await Promise.all([
    sb.from('clients').select('client_id,name,status,logo_path,logo_url').order('client_id'),
    sb.from('client_schedules').select('client_id,enabled,period,blogs_per_period,days,time_of_day,timezone,start_date,next_slot_at'),
    one(sb.from('schedule_slots').select('slot_id,client_id,slot_at,planned_at,status,plan_id,blog_id,pinned,changed_by,changed_at,note'))
      .gte('planned_at', win.from).lt('planned_at', win.to).order('planned_at'),
    one(sb.from('topic_plans').select('plan_id,client_id,title,focus_keyword,status')).in('status', ['queued', 'backlog']).order('created_at'),
    // Topics already in a slot anywhere (also beyond the window): not offered again.
    sb.from('schedule_slots').select('plan_id').in('status', ['planned', 'claimed']),
    sb.from('site_profiles').select('client_id,logo_url'),   // logos for the client chips
  ]);
  const current = () => here() && weeks === state.calendarWeeks;
  if (!current()) return undefined;
  const failed = results.slice(0, 5).find((r) => r.error);   // a missing logo never blocks the calendar
  if (failed) return renderProblem('calendar', 'Content calendar', friendly(failed.error), page);
  const [clientsRes, schedRes, slotsRes, topicsRes, takenRes, logoRes] = results;
  const chipLogo = clientLogos(logoRes.data, 'is-chip');
  const clients = clientsRes.data || [];
  if (clientId && !clients.some((c) => c.client_id === clientId)) return renderProblem('calendar', 'Client not found', `${clientId} was not found.`, page, false);
  const slots = (slotsRes.data || []).filter((s) => s.status !== 'skipped');
  const topics = new Map((topicsRes.data || []).map((t) => [t.plan_id, t]));
  const blogIdOf = (s) => s.blog_id || (s.plan_id ? `${s.client_id}-${s.plan_id}` : '');
  const missing = [...new Set(slots.map((s) => s.plan_id).filter((p) => p && !topics.has(p)))];
  const blogIds = [...new Set(slots.map(blogIdOf).filter(Boolean))];
  const [moreRes, blogsRes] = await Promise.all([
    missing.length ? sb.from('topic_plans').select('plan_id,client_id,title,focus_keyword,status').in('plan_id', missing) : { data: [] },
    blogIds.length ? sb.from('blogs').select('blog_id,status,review_flag').in('blog_id', blogIds) : { data: [] },
  ]);
  if (!current()) return undefined;
  (moreRes.data || []).forEach((t) => topics.set(t.plan_id, t));
  const blogs = new Map((blogsRes.data || []).map((b) => [b.blog_id, b]));
  const schedules = new Map((schedRes.data || []).map((x) => [x.client_id, x]));
  const taken = new Set((takenRes.data || []).map((r) => r.plan_id).filter(Boolean));
  const byId = new Map(clients.map((c) => [c.client_id, c]));
  const zoneOf = (cid) => { const z = (schedules.get(cid) || {}).timezone; return z && validZone(z) ? z : DEFAULT_ZONE; };
  const reload = () => renderCalendar(clientId, true);
  const shownClients = clientId ? clients.filter((c) => c.client_id === clientId) : clients;

  function clientCard(c) {
    const sch = schedules.get(c.client_id);
    const on = Boolean(sch && sch.enabled);
    const active = c.status === 'active';
    const toggle = !can('clients.write') ? null : button(active ? 'Pause client' : 'Resume client', { icon: active ? 'pause' : 'play', kind: `btn-sm ${active ? 'is-warning' : 'is-success'}`, id: `cal-toggle-${c.client_id}` });
    if (toggle) toggle.addEventListener('click', async () => { if (await setStatus(c, active ? 'paused' : 'active')) reload(); });
    const planned = slots.filter((s) => s.client_id === c.client_id && s.status === 'planned').length;
    return h('section', { class: 'card is-compact', 'aria-label': c.name, 'data-cal-client': c.client_id }, h('div', { class: 'card-body' },
      h('div', { class: 'card-header' }, h('div', { class: 'cell-title' }, h('a', { href: `#/clients/${c.client_id}` }, c.name)), statusPill(c.status)),
      h('div', { class: on ? null : 'text-muted' }, on ? describeSchedule(sch) : 'No schedule: its topics are generated as soon as they are queued.',
        !active ? note('is-warning', 'Paused: nothing new is planned or generated. Slots that pass while it is paused are missed.')
          : on ? note('', planned ? `${planned} planned in the next ${weeks} weeks` : 'Its slots appear after the next scheduled run.') : null),
      toggle ? h('div', { class: 'cluster' }, toggle, can('schedule.write')
        ? linkButton(on ? 'Schedule settings' : 'Set a schedule', `#/clients/${c.client_id}/edit`, { icon: 'settings', kind: 'btn-sm' }) : null) : null));
  }

  const COLS = clientId ? 4 : 5;
  function slotRow(s) {
    const tz = zoneOf(s.client_id);
    const c = byId.get(s.client_id);
    const t = s.plan_id ? topics.get(s.plan_id) : null;
    const blog = blogs.get(blogIdOf(s));
    const moved = new Date(s.planned_at).getTime() !== new Date(s.slot_at).getTime();
    const others = slots.filter((o) => o.client_id === s.client_id && o.slot_id !== s.slot_id && editable(o, now));
    const choices = [...topics.values()].filter((x) => x.client_id === s.client_id && ['queued', 'backlog'].includes(x.status)
      && !taken.has(x.plan_id));
    const badge = blog ? pill(BLOG_STATUS[blog.status] || blog.status, blog.status) : pill(SLOT_STATE[s.status] || s.status, s.status);
    const name = t ? t.title || s.plan_id : s.plan_id || 'No topic yet';
    const action = (key, label, iconName, title, form) => button(label, { icon: iconName, kind: 'btn-ghost btn-sm is-info', id: `slot-${key}-${s.slot_id}`,
      'aria-haspopup': 'dialog', 'aria-label': `${label}: ${name}, ${slotLabel(s.planned_at, tz)}`,
      onclick: () => {
        const content = form();
        subjectDialog([name, h('span', { class: 'text-muted text-sm' }, `${c ? c.name : s.client_id} · ${slotLabel(s.planned_at, tz)} (${tz})`), badge.cloneNode(true)], 'cal-title', title, content);
        content.querySelector('input, select')?.focus();
      } });
    const actions = editable(s, now) && can('schedule.write') ? [
      action('move', 'Move', 'move', 'Move this blog', () => moveForm(s, tz, reload)),
      action('topic', 'Change topic', 'topic', 'Pick another topic', () => topicForm(s, choices, reload)),
      others.length ? action('swap', 'Swap', 'swap', 'Swap topics with another slot', () => swapForm(s, others, tz, (o) => (topics.get(o.plan_id) || {}).title, reload)) : null,
    ] : [];

    let status;
    if (s.status === 'missed') status = [pill('Missed', 'missed'), s.note ? note('', s.note) : null];
    else if (s.status === 'claimed') status = pill('Generating', 'generating');
    else status = [badge, blog && REVIEW_FLAG[blog.review_flag] ? note('is-warning', REVIEW_FLAG[blog.review_flag]) : null];

    const topic = t ? [h('strong', { class: 'break' }, name),
      t.focus_keyword ? note('', `Focus keyword: ${t.focus_keyword}`) : null,
      t.status === 'backlog' ? note('is-warning', 'Backlog idea: topic planning queues it before its slot') : null]
      : s.plan_id ? h('span', { class: 'text-muted' }, 'Topic no longer in the queue')
        : h('span', { class: 'text-muted' }, s.status === 'planned' ? 'No topic yet: the next scheduled run gives it the oldest waiting topic' : '—');

    return h('tr', { 'data-slot': s.slot_id },
      h('th', { scope: 'row' }, h('strong', {}, localParts(s.planned_at, tz).time), note('', tz),
        moved ? note('', `Moved from ${slotLabel(s.slot_at, tz)}`) : null,
        s.pinned && s.changed_by ? note('', `Changed by ${s.changed_by.replace(/^panel:/, '')}`) : null),
      clientId ? null : h('td', { 'data-label': 'Client' }, c
        ? h('a', { class: 'client-chip', href: `#/calendar/${c.client_id}`, title: `Show only ${c.name}` }, chipLogo(c), h('span', { class: 'client-chip-name' }, c.name))
        : h('span', { class: 'text-muted' }, 'Removed client')),
      h('td', { 'data-label': 'Topic' }, h('div', {}, topic)),
      h('td', { 'data-label': 'Blog status' }, h('div', {}, status)),
      h('td', {}, h('div', { class: 'table-actions' }, actions)));
  }

  const rows = groupByDay(slots, zoneOf).flatMap(([label, daySlots]) =>
    [h('tr', { class: 'table-group' }, h('th', { scope: 'colgroup', colspan: COLS }, label)), ...daySlots.map(slotRow)]);
  const anyScheduled = shownClients.some((c) => (schedules.get(c.client_id) || {}).enabled);
  const title = clientId ? byId.get(clientId).name : 'Content calendar';

  return render(shell('calendar', title, [
    pageHeader('Content calendar', { subtitle: 'The coming blogs of each scheduled client, made from its publishing schedule. Move a blog, swap topics or '
      + 'pick another topic: the scheduler follows your changes on its next run. Times are in each client\'s time zone.' }),
    h('div', { class: 'filter-bar' },
      h('select', { class: 'input', id: 'cal_client', 'aria-label': 'Client', onchange: (e) => go(e.target.value ? `/calendar/${e.target.value}` : '/calendar') },
        h('option', { value: '' }, 'All clients'),
        clients.map((c) => h('option', { value: c.client_id, selected: c.client_id === clientId }, c.name))),
      segmented('Weeks shown', 'weeks', [2, 3, 4].map((w) => [w, `${w} weeks`]), weeks, (w) => { state.calendarWeeks = w; reload(); })),
    h('div', { class: 'detail' },
      h('section', { class: 'card detail-main', 'aria-labelledby': 'h-cal' },
        h('div', { class: 'table-wrap' },
          h('h2', { class: 'sr-only', id: 'h-cal' }, `Next ${weeks} weeks`),
          h('table', { class: 'table is-top' },
            h('thead', {}, h('tr', {}, ['Time', clientId ? null : 'Client', 'Topic', 'Blog status', 'Change'].filter(Boolean).map((t) => h('th', { scope: 'col' }, t)))),
            h('tbody', {}, rows.length ? rows : h('tr', { class: 'table-empty' }, h('td', { colspan: COLS },
              emptyState('calendar', anyScheduled ? `Nothing planned in the next ${weeks} weeks yet.` : 'No client shown here has a publishing schedule.',
                anyScheduled ? 'The scheduler adds the slots on its next run.' : 'Set one in a client\'s settings to plan its blogs.'))))))),
      h('aside', { class: 'detail-side', 'aria-label': 'Schedules' }, shownClients.map(clientCard))),
  ], page));
}

function calForm(label, fields, submitLabel, onSubmit) {
  const msg = h('div', { role: 'status' });
  const save = button(submitLabel, { type: 'submit', kind: 'btn-primary' });
  const form = h('form', { class: 'form-stack is-all-required', 'aria-label': label }, fields, msg,
    h('div', { class: 'dialog-actions' }, button('Cancel', { onclick: () => closeDialog(form.closest('dialog')) }), save));
  const fail = (text) => fill(msg, alertBox('danger', text));
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    busy(save, () => onSubmit(fail));
  });
  return form;
}

async function calendarCall(fn, args, fail, done, message) {
  const { error } = await sb.rpc(fn, args);
  if (error) return fail(friendly(error));
  await done();   // redraws the page, which closes the dialog
  return toast(message);
}

function moveForm(s, tz, done) {
  const cur = localParts(s.planned_at, tz);
  const date = h('input', { id: `cal_date_${s.slot_id}`, type: 'date', value: cur.date, required: true });
  const time = h('input', { id: `cal_time_${s.slot_id}`, type: 'time', value: cur.time, required: true });
  return calForm('Move this blog', grid2(field(date.id, `Date (${tz})`, date), field(time.id, `Time (${tz})`, time)), 'Move', async (fail) => {
    const at = zonedToUtc(date.value, time.value, tz);
    if (!at) return fail(`Pick a date and a time that exists in ${tz}.`);
    if (new Date(at).getTime() <= Date.now() + 5 * 60e3) return fail('Pick a date and time in the future.');
    await calendarCall('calendar_move_slot', { p_slot_id: s.slot_id, p_planned_at: at }, fail, done, `Moved to ${slotLabel(at, tz)} (${tz}).`);
  });
}

function topicForm(s, choices, done) {
  if (!choices.length) return h('p', { class: 'text-muted' }, 'No other topic of this client is free: topic planning adds more on its next run.');
  const group = (label, list) => (list.length ? h('optgroup', { label }, list.map((t) =>
    h('option', { value: t.plan_id }, t.focus_keyword ? `${t.title} — ${t.focus_keyword}` : t.title))) : null);
  const select = h('select', { id: `cal_topic_${s.slot_id}` },
    group('Queued topics', choices.filter((t) => t.status === 'queued')),
    group('Backlog ideas (queued before the slot)', choices.filter((t) => t.status === 'backlog')));
  return calForm('Pick another topic', field(select.id, 'Topic', select), 'Use this topic', (fail) =>
    calendarCall('calendar_set_topic', { p_slot_id: s.slot_id, p_plan_id: select.value }, fail, done, 'Topic changed.'));
}

function swapForm(s, others, tz, titleOf, done) {
  const select = h('select', { id: `cal_swap_${s.slot_id}` }, others.map((o) =>
    h('option', { value: String(o.slot_id) }, `${slotLabel(o.planned_at, tz)} · ${titleOf(o) || (o.plan_id ? o.plan_id : 'no topic yet')}`)));
  return calForm('Swap topics with another slot', field(select.id, 'Swap topics with', select), 'Swap', (fail) =>
    calendarCall('calendar_swap_topics', { p_slot_a: s.slot_id, p_slot_b: Number(select.value) }, fail, done, 'Topics swapped.'));
}

// ---------------------------------------------------------------------------
// Team members and the access log (users.manage: admins). Every change goes through an
// admin-only function in Supabase, which also writes rbac_audit_log.
// ---------------------------------------------------------------------------
const AUDIT_TONE = { access_denied: 'is-danger', client_deleted: 'is-danger', removed: 'is-danger', deactivated: 'is-danger', role_changed: 'is-warning', member_added: 'is-success', reactivated: 'is-success' };
const roleOptions = (selected) => ROLES.map((r) => h('option', { value: r, selected: r === selected }, ROLE_LABEL[r]));

async function renderTeam(inPlace = false) {
  const here = stillHere();
  if (!inPlace) renderLoading('team', 'Team members', 'Loading…');
  const [listRes, logRes, meRes] = await Promise.all([
    sb.rpc('team_member_list'),
    sb.from('rbac_audit_log').select('id,at,actor_email,action,target_email,old_role,new_role,permission,attempted,target_ref')
      .order('at', { ascending: false }).order('id', { ascending: false }).limit(50),
    sb.auth.getUser(),
  ]);
  if (!here()) return undefined;
  if (listRes.error) return renderProblem('team', 'Team members', friendly(listRes.error));
  const myId = meRes.data && meRes.data.user ? meRes.data.user.id : '';
  const members = listRes.data || [];
  const activeAdmins = members.filter((m) => m.role === 'admin' && m.active).length;
  const afterChange = (m) => (m.user_id === myId ? route() : renderTeam(true));   // your own access may have changed: ask again

  const email = h('input', { class: 'input', type: 'email', id: 'new-email', placeholder: 'teammate@company.com', required: true, 'aria-describedby': 'team-msg' });
  const role = h('select', { class: 'input', id: 'new-role', 'aria-describedby': 'new-role-help' }, roleOptions('viewer'));
  const roleHelp = h('p', { class: 'field-hint', id: 'new-role-help' }, ROLE_HELP.viewer);
  role.addEventListener('change', () => { roleHelp.textContent = ROLE_HELP[role.value]; });
  const add = button('Add to team', { type: 'submit', icon: 'plus', kind: 'btn-primary' });
  const invite = button('Invite by email and add', { icon: 'mail', id: 'invite' });
  const msg = h('div', { role: 'status', id: 'team-msg' });
  const fail = (text) => fill(msg, alertBox('danger', text));
  const target = () => {
    const v = email.value.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v)) { fail('Enter their email.'); return ''; }
    return v;
  };
  const form = h('form', { novalidate: true, class: 'form-row', onsubmit: (e) => {
    e.preventDefault();
    const who = target();
    if (!who) return;
    busy(add, async () => {
      const { error: e2 } = await sb.rpc('add_team_member', { p_email: who, p_role: role.value });
      if (e2) return fail(friendly(e2));
      toast(`${who} added as ${ROLE_LABEL[role.value]}.`);
      return renderTeam(true);
    });
  } },
  h('div', { class: 'field is-wide' }, h('label', { for: 'new-email' }, 'Email'), email),
  h('div', { class: 'field' }, h('label', { for: 'new-role' }, 'Role'), role), add, invite);
  invite.addEventListener('click', () => {
    const who = target();
    if (!who) return;
    busy(invite, async () => {
      const redirectTo = `${location.origin}${location.pathname}`;
      const { data, error: e2 } = await sb.functions.invoke('team-invite', { body: { email: who, role: role.value, redirect_to: redirectTo } });
      if (e2 || !data || !data.ok) {
        return fail((data && data.message) || `Could not send the invite (${(e2 && e2.message) || 'no answer'}). Is the team-invite function `
          + 'deployed? Or invite them in Supabase (Authentication → Users → Invite user), then use "Add to team".');
      }
      toast(data.message);
      return renderTeam(true);
    });
  });

  const rows = members.map((m) => {
    const self = m.user_id === myId;
    const lastAdmin = m.role === 'admin' && m.active && activeAdmins <= 1;
    const sel = h('select', { class: 'input', 'aria-label': `Role of ${m.email}`, 'data-member': m.email, id: `role-${m.user_id}`, disabled: lastAdmin }, roleOptions(m.role));
    sel.addEventListener('change', async () => {
      const next = sel.value;
      const sure = await ask(self && next !== 'admin' ? `Change your own role to ${ROLE_LABEL[next]}?\n\nYou lose admin access straight away.`
        : `Make ${m.email} ${next === 'admin' ? 'an' : 'a'} ${ROLE_LABEL[next]}?\n\n${ROLE_HELP[next]}`, `Make ${ROLE_LABEL[next]}`, true);
      if (!sure) { sel.value = m.role; return; }
      const { error: e } = await sb.rpc('set_team_member_role', { p_user_id: m.user_id, p_role: next });
      if (e) { toast(friendly(e), 'error'); sel.value = m.role; return; }
      toast(`${m.email} is now ${ROLE_LABEL[next]}.`);
      afterChange(m);
    });
    const toggle = button(m.active ? 'Deactivate' : 'Reactivate', { icon: m.active ? 'pause' : 'play', kind: `btn-ghost btn-sm ${m.active ? 'is-warning' : 'is-success'}`,
      disabled: lastAdmin, 'data-toggle': m.email, id: `active-${m.user_id}`, 'aria-label': `${m.active ? 'Deactivate' : 'Reactivate'} ${m.email}` });
    toggle.addEventListener('click', async () => {
      if (m.active && !await ask(`Deactivate ${m.email}?${self ? '\n\nThis is you: you lose access straight away.' : ''}\n\n`
        + 'They lose access at once, on every device. Their account and history stay; reactivate them any time.', 'Deactivate', true)) return undefined;
      const { error: e } = await sb.rpc('set_team_member_active', { p_user_id: m.user_id, p_active: !m.active });
      if (e) return toast(friendly(e), 'error');
      toast(`${m.email} ${m.active ? 'deactivated' : 'reactivated'}.`);
      return afterChange(m);
    });
    const remove = button('Remove', { icon: 'trash', kind: 'btn-danger-ghost btn-sm', disabled: lastAdmin, 'aria-label': `Remove ${m.email}` });
    remove.addEventListener('click', async () => {
      if (!await ask(`Remove ${m.email} from the team?${self ? '\n\nThis is you: you lose access straight away.' : ''}\n\nTheir Supabase account stays; delete it in the Supabase dashboard if they are leaving.`, 'Remove', true)) return undefined;
      const { error: e } = await sb.rpc('remove_team_member', { p_user_id: m.user_id });
      if (e) return toast(friendly(e), 'error');
      toast(`${m.email} removed.`);
      return afterChange(m);
    });
    return h('tr', { 'data-row': m.email },
      h('th', { scope: 'row' }, h('div', { class: 'cluster' }, h('span', { class: 'avatar', 'aria-hidden': 'true' }, initials(m.email.split('@')[0])),
        h('div', { class: 'cell-title' }, h('span', {}, m.email), m.added_by_email ? h('span', { class: 'text-xs text-muted' }, `Added by ${m.added_by_email}`) : null),
        self ? h('span', { class: 'badge is-accent' }, 'You') : null)),
      h('td', { 'data-label': 'Role' }, h('div', {}, sel, lastAdmin ? note('', 'The only active admin: make someone else an admin first.') : null)),
      h('td', { 'data-label': 'Status' }, h('div', {}, h('span', { class: `pill ${m.active ? 'is-success' : 'is-warning'}` }, m.active ? 'Active' : 'Deactivated'),
        !m.active && m.deactivated_at ? note('', fmtDate(m.deactivated_at)) : null)),
      h('td', { class: 'text-muted text-sm', 'data-label': 'Last sign-in' }, m.last_sign_in_at ? fmtDate(m.last_sign_in_at) : 'Never'),
      h('td', { class: 'text-muted text-sm', 'data-label': 'Added' }, fmtDate(m.created_at)),
      h('td', {}, h('div', { class: 'table-actions' }, toggle, remove)));
  });

  const describe = (r) => {
    const who = r.target_email || '';
    if (r.action === 'access_denied') {
      return `Tried to ${ATTEMPT_LABEL[r.attempted] || r.attempted || 'do something'}${r.target_ref ? ` (${r.target_ref})` : ''} without ${r.permission}`;
    }
    if (r.action === 'role_changed') return `${who}: ${ROLE_LABEL[r.old_role] || r.old_role} → ${ROLE_LABEL[r.new_role] || r.new_role}`;
    if (r.action === 'member_added') return `${who} as ${ROLE_LABEL[r.new_role] || r.new_role}`;
    if (r.action === 'client_deleted') return `${r.target_ref}${r.attempted ? `, with ${r.attempted}` : ''}`;
    return who;
  };
  const logRows = (logRes.data || []).map((r) => h('tr', { 'data-audit': r.action },
    h('td', { class: 'text-muted text-sm', 'data-label': 'When' }, fmtDate(r.at)),
    h('td', { 'data-label': 'What' }, h('span', { class: `pill ${AUDIT_TONE[r.action] || ''}`.trim() }, AUDIT_LABEL[r.action] || r.action)),
    h('td', { class: 'break', 'data-label': 'Details' }, describe(r)),
    h('td', { class: 'text-muted text-sm break', 'data-label': 'By' }, r.actor_email || 'Supabase dashboard or pipeline')));
  const head = (labels) => h('thead', {}, h('tr', {}, labels.map((t) => h('th', { scope: 'col' }, t))));

  return render(shell('team', 'Team members', [
    pageHeader('Team members', { subtitle: 'Only active people on this list can see or change anything, and only what their role allows. '
      + 'Supabase checks every request, so a change here applies at once.' }),
    h('div', { class: 'detail' },
      h('div', { class: 'detail-main' },
        card('h-add', 'Add a teammate', { desc: 'Invite by email sends them a link to set a password and adds them with the role you pick. '
          + 'Someone who already has an account (or was invited in Supabase: Authentication → Users → Invite user) can be added straight away. '
          + 'There is no public sign-up.' }, form, roleHelp, msg)),
      h('aside', { class: 'detail-side', 'aria-label': 'Roles' },
        card('h-roles', 'Roles', { compact: true }, kv(ROLES.map((r) => [ROLE_LABEL[r], h('span', { class: 'text-sm' }, ROLE_HELP[r])]))))),
    h('div', { class: 'card table-wrap' }, h('table', { class: 'table is-top' },
      head(['Email', 'Role', 'Status', 'Last sign-in', 'Added', 'Actions']), h('tbody', {}, rows))),
    h('section', { class: 'card', 'aria-labelledby': 'h-audit' },
      h('div', { class: 'card-body' }, h('div', {}, h('h2', { class: 'card-title', id: 'h-audit' }, 'Access log'),
        h('p', { class: 'card-desc' }, 'Changes to the team and refused attempts, newest first (last 50).')),
      logRes.error ? alertBox('danger', friendly(logRes.error)) : null),
      logRes.error ? null : h('div', { class: 'table-wrap' }, h('table', { class: 'table is-top' }, head(['When', 'What', 'Details', 'By']),
        h('tbody', {}, logRows.length ? logRows : h('tr', { class: 'table-empty' }, h('td', { colspan: 4 }, emptyState('history', 'Nothing logged yet.'))))))),
  ]));
}

// ---------------------------------------------------------------------------
// SEO audits: "Run SEO audit" on a client's page, the history (sidebar page and a client's own
// list), the audit page and its PDF report. The pipeline runs each audit with the SEO worker;
// the rules are in supabase/migrations/20270110000000_seo_audits.sql and audits.js.
// ---------------------------------------------------------------------------
const AUDIT_POLL_MS = 4000;
const AUDIT_SLOW_QUEUE_MS = 2 * 60 * 1000;   // queued this long with nothing running: the SEO worker is probably not running
const PDF_POLL_MS = 2500;
const PDF_WAIT_MS = 3 * 60 * 1000;
const AUDIT_STATUS_TONE = { queued: 'is-info', running: 'is-info is-live', completed: 'is-success', failed: 'is-danger', cancelled: '' };
const SEV_TONE = { Critical: 'is-danger', High: 'is-warning', Medium: 'is-info', Low: '' };
const AUDIT_STEPS = ['Queued', 'Auditing the site', 'Report ready'];
const AUDIT_TIPS = {
  queued: ['The pipeline hands it to the SEO worker within seconds…'],
  running: ['Crawling the pages…', 'Checking titles, headings and meta tags…', 'Reading robots.txt and the sitemap…',
    'Looking at the structured data…', 'Weighing up content quality…', 'Writing the prioritised action plan…'],
};
const auditHref = (a) => `#/audit/${a.audit_id}`;
const auditPill = (s) => h('span', { class: `pill ${AUDIT_STATUS_TONE[s] || ''}`.trim() }, AUDIT_STATUS[s] || s);
const sevPill = (s) => h('span', { class: `pill sev ${SEV_TONE[s] || ''}`.trim() }, s);
const scoreBadge = (score) => h('span', { class: `score-badge is-${scoreTone(score)}`, title: typeof score === 'number' ? `${score} out of 100` : 'No score' },
  typeof score === 'number' ? String(score) : '–');
const urlLink = (url) => (safeUrl(url) ? h('a', { href: url, ...newTab, class: 'audit-url' }, url) : h('span', { class: 'text-muted' }, 'Site-wide'));
const backToHistory = () => state.auditsBack || { href: '#/audits', label: 'Back to history' };

// A score as a ring: decoration plus the number, which is also said in words.
function scoreRing(score, label) {
  const r = 42;
  const circ = 2 * Math.PI * r;
  const has = typeof score === 'number';
  return h('div', { class: `score-ring is-${scoreTone(score)}`, role: 'img', 'aria-label': has ? `${label}: ${score} out of 100` : `${label}: no score` },
    svg('svg', { viewBox: '0 0 100 100', 'aria-hidden': 'true' },
      svg('circle', { class: 'score-track', cx: 50, cy: 50, r }),
      svg('circle', { class: 'score-value', cx: 50, cy: 50, r, 'stroke-dasharray': `${(circ * (has ? Math.max(0, Math.min(100, score)) : 0) / 100).toFixed(1)} ${circ.toFixed(1)}`,
        transform: 'rotate(-90 50 50)' })),
    h('span', { class: 'score-num', 'aria-hidden': 'true' }, has ? String(score) : '–'));
}

// A queued audit's place in line and what the one SEO worker is running now (GitHub #43):
// {position, ahead, running: {client_name, type, started_at} | null}, or null if unknown.
async function auditQueue(a) {
  if (!a || a.status !== 'queued') return null;
  const { data, error } = await sb.rpc('seo_audit_queue', { p_audit_id: a.audit_id });
  return error || !data || data.code ? null : data;
}
const inLine = (n) => (n === 1 ? 'Next in line' : `${n}${n % 10 === 2 && n % 100 !== 12 ? 'nd' : n % 10 === 3 && n % 100 !== 13 ? 'rd' : n % 10 === 1 && n % 100 !== 11 ? 'st' : 'th'} in line`);

function queuedLabel(a, queue) {
  const what = TYPE_LABEL[a.type] || 'SEO audit';
  const message = a.message || '';
  if (/^Waiting: today's SEO audit budget/.test(message)) return { label: message, warn: true };
  if (queue && queue.running) {
    const r = queue.running;
    const now = `${TYPE_LABEL[r.type] || 'An SEO audit'} of ${r.client_name || 'another client'} is running now`;
    return { label: `${inLine(queue.position || 1)}. ${now}; this one starts after it.`, warn: false };
  }
  if (/^Waiting: the SEO worker is finishing/.test(message)) return { label: `${message}.`, warn: false };
  // The SEO worker runs one audit at a time: a wait is only odd when nothing is running.
  if (Date.now() - new Date(a.created_at).getTime() > AUDIT_SLOW_QUEUE_MS) {
    return { label: 'Still waiting: is the SEO worker running? The audit starts as soon as it is.', warn: true };
  }
  return { label: `${what} waiting to start…${queue && queue.position > 1 ? ` ${inLine(queue.position)}.` : ''}`, warn: false };
}

// The progress of a queued or running audit, with Cancel while it waits. A running audit's bar
// is its time so far against the usual time for its type (GitHub #46).
function auditTracker(a, { onCancel, compact = false, queue = null } = {}) {
  const what = TYPE_LABEL[a.type] || 'SEO audit';
  const q = a.status === 'queued' ? queuedLabel(a, queue) : null;
  const slow = Boolean(q && q.warn);
  const usual = AUDIT_USUAL_MIN[a.type] || 5;
  const startedMs = a.started_at ? new Date(a.started_at).getTime() : NaN;
  const late = !Number.isNaN(startedMs) && Date.now() - startedMs > usual * 60 * 1000;
  const label = q ? q.label
    : `${what} of ${hostOf(a.target_url)} running. ${late
      ? `Taking longer than the usual ${usual} minutes; it carries on until it finishes or reaches its time limit.`
      : `Usually done in about ${usual} minutes.`}`;
  let cancel = null;
  if (a.status === 'queued' && can('audits.run') && onCancel) {
    cancel = button('Cancel', { kind: 'btn-sm btn-ghost', id: `audit-cancel-${a.audit_id}` });
    cancel.addEventListener('click', () => busy(cancel, async () => {
      const { data, error } = await sb.rpc('cancel_seo_audit', { p_audit_id: a.audit_id });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');
      toast('SEO audit cancelled.');
      onCancel(data);
      return undefined;
    }));
  }
  return tracker({ label, warn: slow, side: cancel, pct: a.status === 'queued' ? 5 : null, since: a.started_at || a.created_at, compact,
    expectMs: a.status === 'running' ? usual * 60 * 1000 : 0,
    barLabel: 'SEO audit progress', tips: AUDIT_TIPS[a.status] || [], steps: AUDIT_STEPS, at: a.status === 'queued' ? 0 : 1 });
}

// "Run SEO audit" on a client's page: the five types, a page address for the single-page audit,
// and the progress of the client's open audit. When it finishes, its page opens.
// onBusy() is called once when an audit is first seen queued or running (the client page opens its dropdown).
const AUDIT_ROW_COLUMNS = 'audit_id,client_id,type,target_url,status,message,error,health_score,created_at,started_at,finished_at,run_by_email';
function runAuditBox(c, { onBusy } = {}) {
  const box = h('div', { class: 'generate-box audit-run', id: 'audit-run', 'aria-live': 'polite' });
  const active = c.status === 'active';
  let timer = 0;
  let seen = null;

  function form() {
    let type = 'full';
    const urlIn = h('input', { type: 'url', id: 'audit_url', value: `${c.website_url}/`, autocomplete: 'off', spellcheck: 'false', inputmode: 'url' });
    const urlField = field('audit_url', 'Page address', urlIn, `A page on ${hostOf(c.website_url)}.`);
    urlField.hidden = true;
    const run = button('Run SEO audit', { icon: 'audit', kind: 'btn-primary', id: 'run-audit', type: 'submit', disabled: !active,
      title: active ? null : 'Reactivate the client to run an SEO audit' });
    const types = h('fieldset', { class: 'audit-types', disabled: !active },
      h('legend', { class: 'sr-only' }, 'Audit type'),
      AUDIT_TYPES.map((t) => h('label', { class: 'audit-type', for: `audit-type-${t.key}` },
        h('input', { type: 'radio', name: 'audit_type', id: `audit-type-${t.key}`, value: t.key, checked: t.key === type,
          onchange: () => { type = t.key; urlField.hidden = type !== 'page'; setFieldErr('audit_url', ''); } }),
        h('span', { class: 'audit-type-text' }, h('strong', {}, t.label), h('span', {}, t.help)))));
    return h('form', { class: 'stack gap-3', novalidate: true, onsubmit: (e) => {
      e.preventDefault();
      const url = type === 'page' ? urlIn.value.trim() : '';
      if (type === 'page') {
        const problem = pageUrlProblem(url, c.website_url);
        setFieldErr('audit_url', problem);
        if (problem) { urlIn.focus(); return; }
      }
      busy(run, async () => {
        const { data, error } = await sb.rpc('request_seo_audit', { p_client_id: c.client_id, p_type: type, p_target_url: url });
        if (error) {
          if (type === 'page' && error.code === '22023') { setFieldErr('audit_url', error.message); urlIn.focus(); return; }
          toast(friendly(error), 'error');
          return;
        }
        if (data && data.code) { toast(friendly(data), 'error'); return; }
        toast(`${TYPE_LABEL[type]} started.`);
        show(data);
        schedule();
      });
    } }, types, urlField, h('div', { class: 'cluster' }, run,
      h('span', { class: 'text-muted text-xs' }, 'Each audit costs money in AI usage. A full audit costs the most.')));
  }

  function show(a, queue = null) {
    const wasOpen = seen && OPEN_STATUS.has(seen.status);
    const sameAudit = wasOpen && a && seen.audit_id === a.audit_id;
    seen = a;
    if (a && OPEN_STATUS.has(a.status)) {
      // Once per audit: later polls must not reopen a dropdown the user closed by hand.
      if (onBusy && !sameAudit) onBusy();
      fill(box, auditTracker(a, { onCancel: (row) => show(row), queue }),
        h('div', { class: 'cluster' }, linkButton('Open the audit', auditHref(a), { kind: 'btn-sm btn-ghost', icon: 'view' }),
          a.run_by_email ? h('span', { class: 'text-muted text-xs' }, `Started by ${a.run_by_email} · ${fmtDate(a.created_at)}`) : null));
      return;
    }
    if (wasOpen && a && a.status === 'completed') {   // it finished while this page was open: show it
      toast(`${TYPE_LABEL[a.type] || 'SEO audit'} finished.`);
      go(`/audit/${a.audit_id}`);
      return;
    }
    const recent = a && a.finished_at && Date.now() - new Date(a.finished_at).getTime() < 15 * 60 * 1000;
    fill(box,
      !active ? alertBox('warning', 'Paused: reactivate the client to run an SEO audit. Its past audits stay listed below.') : null,
      recent && a.status === 'failed' ? alertBox('danger', [`The last ${TYPE_LABEL[a.type] || 'audit'} failed: `, a.error || a.message || 'unknown error', ' ',
        h('a', { href: auditHref(a) }, 'Open it')], { role: 'alert' }) : null,
      form());
  }

  async function poll() {
    if (!box.isConnected) return;
    const { data, error } = await sb.from('seo_audits').select(AUDIT_ROW_COLUMNS).eq('client_id', c.client_id)
      .order('created_at', { ascending: false }).limit(1).maybeSingle();
    if (!box.isConnected) return;
    if (error) { schedule(); return; }
    const queue = await auditQueue(data);
    if (!box.isConnected) return;
    show(data, queue);
    if (data && OPEN_STATUS.has(data.status)) schedule();
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(poll, AUDIT_POLL_MS);
  }

  fill(box, h('span', { class: 'spinner', 'aria-hidden': 'true' }));
  setTimeout(poll, 0);
  return box;
}

// The history table: every audit, or one client's. Filters, sort by any column, search and
// pages; the sidebar page keeps its filters in the address, so "Back to history" returns to them.
function auditHistory({ clientId = '', clientName = '', clients = [], filters = DEFAULT_FILTERS, sync = false, pageSize = PAGE_SIZE }) {
  const f = { ...DEFAULT_FILTERS, ...filters, client: clientId || filters.client || '' };
  const wrap = h('div', { class: 'stack gap-3 audit-history', id: clientId ? 'client-audits' : 'audit-history' });
  const results = h('div', { class: 'table-wrap' });
  const count = h('p', { role: 'status', class: 'text-muted text-sm', id: clientId ? 'client-audits-count' : 'audits-count' });
  const pager = h('div', { class: 'cluster pager' });
  let timer = 0;
  let asked = 0;
  const back = () => (sync
    ? { href: location.hash.startsWith('#/audits') ? location.hash : '#/audits', label: 'Back to history' }
    : { href: `#/clients/${clientId}`, label: `Back to ${clientName || 'the client'}` });

  const save = () => {
    if (!sync) return;
    const qs = writeFilters(f);
    const hash = `#/audits${qs ? `?${qs}` : ''}`;
    if (location.hash !== hash) {
      history.replaceState(null, '', `${location.pathname}${location.search}${hash}`);
      shown.path = location.hash;   // the same page, only its filters changed
    }
  };
  const set = (patch) => { Object.assign(f, patch, 'page' in patch ? {} : { page: 1 }); save(); load(); };

  const select = (id, label, value, options, key) => h('select', { class: 'input', id, 'aria-label': label,
    onchange: (e) => set({ [key]: e.target.value }) }, options.map(([v, text]) => h('option', { value: v, selected: v === value }, text)));
  let typing = 0;
  const search = h('input', { class: 'input', type: 'search', id: clientId ? 'client_audit_q' : 'audit_q', value: f.q,
    'aria-label': 'Search audits', placeholder: clientId ? 'Page address or who ran it' : 'Client, page address or who ran it',
    oninput: (e) => { clearTimeout(typing); typing = setTimeout(() => set({ q: e.target.value }), 250); } });
  const day = (id, label, key) => h('input', { class: 'input', type: 'date', id, 'aria-label': label, value: f[key], onchange: (e) => set({ [key]: e.target.value }) });
  const bar = h('div', { class: 'filter-bar audit-filters' },
    h('div', { class: 'search' }, icon('search'), search),
    clientId ? null : select('audit_client', 'Client', f.client, [['', 'All clients'], ...clients.map((c) => [c.client_id, c.name])], 'client'),
    select(clientId ? 'client_audit_type' : 'audit_type', 'Audit type', f.type, [['', 'All types'], ...AUDIT_TYPES.map((t) => [t.key, t.label])], 'type'),
    select(clientId ? 'client_audit_status' : 'audit_status', 'Status', f.status, [['', 'Any status'], ...Object.entries(AUDIT_STATUS)], 'status'),
    clientId ? null : h('div', { class: 'date-range' }, day('audit_from', 'From date', 'from'), h('span', { class: 'text-muted' }, 'to'), day('audit_to', 'To date', 'to')));

  const COLUMNS = [
    clientId ? null : ['client', 'Client'], ['type', 'Audit'], ['target_url', 'Target URL'], ['health_score', 'Score'], ['status', 'Status'],
    ['created_at', 'Date'], ['run_by', 'Run by'],
  ].filter(Boolean);
  const head = () => h('tr', {}, COLUMNS.map(([key, label]) => {
    const on = f.sort === key;
    return h('th', { scope: 'col', 'aria-sort': on ? (f.desc ? 'descending' : 'ascending') : null },
      h('button', { type: 'button', class: `th-sort${on ? ' is-on' : ''}`, id: `${clientId ? 'client-' : ''}sort-${key}`,
        onclick: () => set(on ? { desc: !f.desc } : { sort: key, desc: key === 'created_at' || key === 'health_score' }) },
      label, h('span', { class: 'th-sort-arrow', 'aria-hidden': 'true' }, on ? (f.desc ? '↓' : '↑') : '↕')));
  }));

  const row = (a) => {
    const open = () => { state.auditsBack = back(); };
    return h('tr', { 'data-audit': String(a.audit_id), class: 'is-clickable', onclick: (e) => {
      if (e.target.closest('a, button')) return;
      open();
      go(`/audit/${a.audit_id}`);
    } },
    clientId ? null : h('td', { 'data-label': 'Client' }, h('a', { href: `#/clients/${a.client_id}` }, a.client_name || a.client_id)),
    h('th', { scope: 'row', 'data-label': 'Audit' }, h('div', { class: 'cell-title' },
      h('a', { href: auditHref(a), onclick: open }, TYPE_LABEL[a.type] || a.type))),
    h('td', { class: 'text-sm cell-url', 'data-label': 'Target URL' }, urlLink(a.target_url)),
    h('td', { 'data-label': 'Score' }, a.status === 'completed' ? scoreBadge(a.health_score) : h('span', { class: 'text-muted' }, '–'),
      a.status === 'completed' && a.critical_count ? note('is-danger', `${a.critical_count} critical`) : null),
    h('td', { 'data-label': 'Status' }, auditPill(a.status),
      a.status === 'failed' && (a.error || a.message) ? note('is-danger', a.error || a.message) : null),
    h('td', { class: 'text-muted text-sm', 'data-label': 'Date' }, fmtDate(a.created_at)),
    h('td', { class: 'text-sm', 'data-label': 'Run by' }, a.run_by_email || '–'));
  };

  async function load() {
    clearTimeout(timer);
    const mine = ++asked;
    const { data, error } = await sb.rpc('list_seo_audits', listArgs(f, pageSize));
    if (mine !== asked || !wrap.isConnected) return;
    if (error || (data && data.code)) {
      fill(results, alertBox('danger', friendly(error || data), { role: 'alert' }));
      count.textContent = '';
      fill(pager);
      return;
    }
    const rows = (data && data.rows) || [];
    const total = (data && data.total) || 0;
    const pages = pageCount(total, pageSize);
    if (f.page > pages && total) { set({ page: pages }); return; }
    const filtered = Boolean(f.q || f.type || f.status || f.from || f.to || (!clientId && f.client));
    fill(results, h('table', { class: 'table is-top audit-table', 'aria-label': clientId ? `SEO audits of ${clientName}` : 'SEO audits' },
      h('thead', {}, head()),
      h('tbody', {}, rows.length ? rows.map(row) : h('tr', { class: 'table-empty' }, h('td', { colspan: COLUMNS.length },
        filtered ? emptyState('search', 'No audit matches these filters.', null, button('Clear filters', { onclick: () => {
          search.value = '';
          bar.querySelectorAll('select, input[type=date]').forEach((el) => { el.value = ''; });
          set({ q: '', type: '', status: '', from: '', to: '', client: clientId || '' });
        } }))
          : emptyState('audit', 'No SEO audits yet.', clientId ? 'Run one above.' : 'Open a client and run one from its page.'))))));
    count.textContent = total ? `${total} audit${total === 1 ? '' : 's'}${pages > 1 ? ` · page ${f.page} of ${pages}` : ''}` : '';
    fill(pager, pages > 1 ? [
      button('Previous', { kind: 'btn-sm', id: `${clientId ? 'client-' : ''}audits-prev`, disabled: f.page <= 1, onclick: () => set({ page: f.page - 1 }) }),
      h('span', { class: 'text-muted text-sm' }, `Page ${f.page} of ${pages}`),
      button('Next', { kind: 'btn-sm', id: `${clientId ? 'client-' : ''}audits-next`, disabled: f.page >= pages, onclick: () => set({ page: f.page + 1 }) }),
    ] : null);
    if (rows.some((r) => OPEN_STATUS.has(r.status))) timer = setTimeout(() => { if (wrap.isConnected) load(); }, AUDIT_POLL_MS + 1000);
  }

  fill(wrap, bar, results, h('div', { class: 'cluster blogs-footer' }, count, pager));
  fill(results, h('div', { class: 'card-body' }, h('span', { class: 'spinner', 'aria-hidden': 'true' })));
  setTimeout(load, 0);
  return wrap;
}

// The "SEO Audits" page in the sidebar: every audit of every client.
async function renderAudits(params) {
  const here = stillHere();
  const filters = readFilters(params);
  const clientsRes = await sb.from('clients').select('client_id,name,status').order('name');
  if (!here()) return undefined;
  state.auditsBack = { href: location.hash, label: 'Back to history' };
  return render(shell('audits', 'SEO Audits', [
    pageHeader('SEO Audits', {
      subtitle: 'Every SEO audit run for any client, newest first. Filter, sort by any column, or open an audit for its report.',
      actions: button('Refresh', { kind: 'btn-sm', id: 'audits-refresh', onclick: () => route() }),
    }),
    clientsRes.error ? alertBox('danger', `Could not load the clients: ${friendly(clientsRes.error)}`, { role: 'alert' }) : null,
    h('section', { class: 'card', 'aria-label': 'SEO audits' }, h('div', { class: 'card-body' },
      auditHistory({ clients: clientsRes.data || [], filters, sync: true }))),
  ]));
}

// One client's audits on its page: the "SEO Audits" button under the header actions opens them
// in place, like "Schedule blogs". Built at once (hidden), so a running audit is still followed;
// it opens by itself while an audit is queued or running.
function clientAudits(c) {
  const toggle = h('button', { type: 'button', class: 'btn seo-toggle', id: 'seo-audits-toggle', 'aria-expanded': 'false', 'aria-controls': 'seo-audits' },
    icon('audit'), 'SEO Audits', icon('chevron'));
  const panel = clientAuditsCard(c, () => setOpen(true));
  panel.hidden = true;
  function setOpen(open) {
    if (open === !panel.hidden) return;
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
  }
  toggle.addEventListener('click', () => {
    setOpen(panel.hidden);
    if (!panel.hidden) panel.querySelector('#run-audit:not([disabled]), input, select')?.focus({ preventScroll: true });
  });
  return { toggle, panel };
}

function clientAuditsCard(c, onBusy) {
  return h('section', { class: 'seo-dropdown', 'aria-labelledby': 'h-audits', id: 'seo-audits' },
    h('div', { class: 'stack gap-3' },
      h('div', { class: 'card-header' },
        h('div', {}, h('h2', { class: 'card-title', id: 'h-audits' }, 'SEO Audits'),
          h('p', { class: 'card-desc' }, can('audits.run')
            ? 'Audit the website for search and AI search. The report opens here when it finishes, with a PDF to share with the client.'
            : 'SEO audits of this client\'s website. Open one for its report and PDF.')),
        h('div', { class: 'cluster' }, linkButton('Open in SEO Audits', `#/audits?client=${c.client_id}`, { icon: 'audit', kind: 'btn-sm', id: 'open-audits' }))),
      can('audits.run') ? runAuditBox(c, { onBusy }) : null,
      h('h3', { class: 'profile-group-title' }, 'History'),
      auditHistory({ clientId: c.client_id, clientName: c.name, pageSize: 10 })));
}

// The PDF report: made by the pipeline when the audit completed, else asked for now and waited on.
function pdfButton(a, clientName) {
  const btn = button('Export PDF', { icon: 'download', kind: 'btn-primary', id: 'export-pdf', disabled: a.status !== 'completed',
    title: a.status === 'completed' ? null : 'The PDF can be made once the audit has completed' });
  const said = h('span', { class: 'text-muted text-xs', id: 'pdf-note', role: 'status' });
  btn.addEventListener('click', () => busy(btn, async () => {
    let row = a;
    if (row.pdf_status !== 'ready' || !row.pdf_path) {
      const { data, error } = await sb.rpc('request_seo_audit_pdf', { p_audit_id: a.audit_id });
      if (error) return toast(friendly(error), 'error');
      if (data && data.code) return toast(friendly(data), 'error');
      said.textContent = 'Preparing the PDF…';
      const until = Date.now() + PDF_WAIT_MS;
      while (Date.now() < until && row.pdf_status !== 'ready') {
        await new Promise((r) => { setTimeout(r, PDF_POLL_MS); });
        if (!btn.isConnected) return undefined;
        const res = await sb.from('seo_audits').select('pdf_status,pdf_path,pdf_error').eq('audit_id', a.audit_id).maybeSingle();
        if (res.data && res.data.pdf_status === 'failed') {
          said.textContent = '';
          return toast(`The PDF could not be made: ${res.data.pdf_error || 'unknown error'}. Try again.`, 'error');
        }
        if (res.data && res.data.pdf_status === 'ready' && res.data.pdf_path) row = { ...a, ...res.data };
      }
      if (row.pdf_status !== 'ready') { said.textContent = 'Still preparing: is the pipeline running? Try again in a minute.'; return undefined; }
      Object.assign(a, { pdf_status: row.pdf_status, pdf_path: row.pdf_path });
    }
    const { data: blob, error } = await sb.storage.from('seo-reports').download(row.pdf_path);
    if (error || !blob) return toast(error ? friendly(error) : 'The PDF could not be downloaded.', 'error');
    const href = URL.createObjectURL(blob);
    const link = h('a', { href, download: reportFilename(clientName, a.type, a), class: 'sr-only' }, 'Download');
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(href), 10000);
    said.textContent = 'PDF downloaded.';
    return undefined;
  }));
  return h('span', { class: 'stack-xs' }, btn, said);
}

// The type-specific part of a report.
function auditDetails(a, report) {
  const d = report.details && typeof report.details === 'object' ? report.details : {};
  const shown = (v) => (v === null || v === undefined || v === '' ? h('span', { class: 'text-muted' }, 'Not found') : String(v));
  const yesNo = (v) => (v === null || v === undefined ? null : v ? 'Yes' : 'No');
  const list = (v) => (Array.isArray(v) ? v : []);
  if (a.type === 'schema') {
    const blocks = list(d.generated_jsonld).filter((g) => g && typeof g === 'object');
    return card('h-schema', 'Structured data', { desc: 'The JSON-LD to add, with only facts that could be checked. Confirm the listed facts before publishing.' },
      kv([['Schema types found', list(d.detected_types).length ? h('div', { class: 'chips' }, list(d.detected_types).map((t) => h('span', { class: 'chip' }, String(t)))) : shown('')]]),
      blocks.length ? blocks.map((g, i) => h('div', { class: 'jsonld-block' },
        h('div', { class: 'card-header' }, h('div', {}, h('h3', { class: 'profile-group-title' }, g.schema_type || 'JSON-LD'),
          g.purpose ? h('p', { class: 'text-muted text-sm' }, g.purpose) : null),
        copyButton('Copy JSON-LD', `copy-jsonld-${i}`, 'JSON-LD', () => {
          const code = prettyJson(g.jsonld);
          return { text: `<script type="application/ld+json">\n${code}\n</script>` };
        })),
        h('pre', { class: 'code-block' }, h('code', {}, prettyJson(g.jsonld))),
        list(g.to_confirm).length ? h('div', { class: 'cell-note is-warning' }, 'Confirm before publishing: ', list(g.to_confirm).join('; ')) : null))
        : h('p', { class: 'text-muted' }, 'No JSON-LD was generated.'));
  }
  if (a.type === 'geo') {
    const crawlers = list(d.crawlers).filter((x) => x && typeof x === 'object');
    const platforms = list(d.platforms).filter((x) => x && typeof x === 'object');
    return card('h-geo', 'AI-readiness', { desc: 'How easily AI search engines can find, read and quote the site.' },
      kv([['AI-readiness score', d.ai_readiness_score != null ? scoreBadge(d.ai_readiness_score) : shown('')],
        ['Citability score', d.citability_score != null ? scoreBadge(d.citability_score) : shown('')], ['llms.txt', shown(d.llms_txt)]]),
      crawlers.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'table', 'aria-label': 'AI crawler access' },
        h('thead', {}, h('tr', {}, ['AI crawler', 'Access', 'Note'].map((t) => h('th', { scope: 'col' }, t)))),
        h('tbody', {}, crawlers.map((x) => h('tr', {}, h('th', { scope: 'row' }, String(x.name || '')),
          h('td', {}, pill(String(x.status || 'unknown'), x.status === 'allowed' ? 'completed' : x.status === 'blocked' ? 'failed' : '')),
          h('td', { class: 'text-sm' }, x.note || '')))))) : null,
      platforms.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'table', 'aria-label': 'Readiness by platform' },
        h('thead', {}, h('tr', {}, ['Platform', 'Readiness', 'Basis'].map((t) => h('th', { scope: 'col' }, t)))),
        h('tbody', {}, platforms.map((p) => h('tr', {}, h('th', { scope: 'row' }, String(p.platform || '')), h('td', {}, String(p.readiness || '')),
          h('td', { class: 'text-muted text-sm' }, p.measured ? 'Measured' : 'Estimated')))))) : null);
  }
  if (a.type === 'local') {
    const o = (k) => (d[k] && typeof d[k] === 'object' ? d[k] : {});
    const [gbp, nap, rev] = [o('gbp'), o('nap'), o('reviews')];
    return card('h-local', 'Google Business Profile, NAP and reviews', {},
      h('h3', { class: 'profile-group-title' }, 'Google Business Profile'),
      kv([['Found', shown(yesNo(gbp.found))], ['Profile', safeUrl(gbp.url) ? h('a', { href: gbp.url, ...newTab }, gbp.url) : shown(gbp.url)],
        ['Primary category', shown(gbp.primary_category)], gbp.notes ? ['Notes', gbp.notes] : null]),
      h('h3', { class: 'profile-group-title' }, 'Name, address, phone (NAP)'),
      kv([['Name', shown(nap.name)], ['Address', shown(nap.address)], ['Phone', shown(nap.phone)], ['Consistent everywhere', shown(yesNo(nap.consistent))]]),
      list(nap.issues).length ? h('ul', { class: 'audit-list' }, list(nap.issues).map((x) => h('li', {}, String(x)))) : null,
      h('h3', { class: 'profile-group-title' }, 'Reviews'),
      kv([['Reviews', shown(rev.count)], ['Rating', shown(rev.rating)], ['Source', shown(rev.source)], rev.notes ? ['Notes', rev.notes] : null]));
  }
  if (a.type === 'page') {
    return card('h-page', 'The page', {}, kv([['Title', shown(d.title)], ['Meta description', shown(d.meta_description)],
      ['Words', shown(d.word_count)], ['H1 headings', shown(d.h1_count)]]));
  }
  return card('h-crawl', 'About the crawl', {}, kv([['Business type', shown(d.business_type)], ['Pages crawled', shown(d.pages_crawled)],
    ['Crawl complete', shown(yesNo(d.crawl_complete))]]));
}

// The columns the audit page uses: not raw_output (up to 200 KB of the CLI's answer) or worker.
const AUDIT_PAGE_COLUMNS = 'audit_id,client_id,type,target_url,status,message,error,health_score,score_label,category_scores,'
  + 'findings,findings_count,critical_count,report,cost,run_by_email,created_at,started_at,finished_at,'
  + 'pdf_status,pdf_path,pdf_error,pdf_requested_at,pdf_made_at';

// One audit's page: header, scores, action plan, findings, the type's own section, and the PDF.
async function renderAudit(auditId, inPlace = false) {
  const here = stillHere();
  const back = backToHistory();
  const page = { crumbs: [[back.href.startsWith('#/clients/') ? back.label.replace(/^Back to /, '') : 'SEO Audits', back.href.replace(/^#/, '')]] };
  if (!inPlace) renderLoading('audits', 'SEO audit', 'Loading the audit…', page);
  const { data: a, error } = await sb.from('seo_audits').select(AUDIT_PAGE_COLUMNS).eq('audit_id', auditId).maybeSingle();
  if (!here()) return undefined;
  if (error) return renderProblem('audits', 'SEO audit', friendly(error), page);
  if (!a) return renderProblem('audits', 'Audit not found', 'This audit does not exist, or you cannot see it.', page, false);
  const { data: c } = await sb.from('clients').select('client_id,name,website_url,status').eq('client_id', a.client_id).maybeSingle();
  if (!here()) return undefined;
  const clientName = (c && c.name) || a.client_id;
  const report = a.report && typeof a.report === 'object' ? a.report : {};
  const findings = sortFindings(Array.isArray(report.findings) ? report.findings : a.findings);
  const plan = Array.isArray(report.action_plan) ? report.action_plan.filter((p) => p && typeof p === 'object') : [];
  const cats = (Array.isArray(report.category_scores) ? report.category_scores : a.category_scores || []).filter((x) => x && typeof x === 'object');
  const counts = severityCounts(findings);
  const run = report.run && typeof report.run === 'object' ? report.run : {};
  const title = `${TYPE_LABEL[a.type] || 'SEO audit'}: ${clientName}`;
  const redraw = () => renderAudit(auditId, true);

  const header = pageHeader(title, {
    after: auditPill(a.status),
    meta: [c ? h('a', { class: 'meta-chip is-client', href: `#/clients/${a.client_id}` }, icon('clients'), clientName) : null,
      safeUrl(a.target_url) ? sitePill(a.target_url) : null,
      h('span', {}, fmtDate(a.finished_at || a.created_at)),
      a.run_by_email ? h('span', {}, `Run by ${a.run_by_email}`) : null],
    actions: [linkButton(back.label, back.href, { icon: 'history', kind: 'btn-sm', id: 'audit-back' }), pdfButton(a, clientName)],
  });

  if (OPEN_STATUS.has(a.status)) {
    const queue = await auditQueue(a);
    if (!here()) return undefined;
    const box = h('div', { class: 'generate-box', 'aria-live': 'polite' }, auditTracker(a, { onCancel: redraw, queue }));
    const poll = async () => {
      if (!box.isConnected) return;
      const { data } = await sb.from('seo_audits').select('status,message,started_at,updated_at').eq('audit_id', auditId).maybeSingle();
      if (!box.isConnected) return;
      if (data && data.status !== a.status) { redraw(); return; }
      if (data) {   // a queued audit's place in line moves on; a running one's label says when it runs late
        Object.assign(a, data);
        const q = await auditQueue(a);
        if (!box.isConnected) return;
        fill(box, auditTracker(a, { onCancel: redraw, queue: q }));
      }
      setTimeout(poll, AUDIT_POLL_MS);
    };
    setTimeout(poll, AUDIT_POLL_MS);
    return render(shell('audits', title, [header,
      card('h-progress', 'In progress', { desc: 'The report appears here when the audit finishes. You can leave this page; it carries on.' }, box)], page));
  }
  if (a.status !== 'completed') {
    const again = can('audits.run') && c && c.status === 'active' ? button('Run it again', { icon: 'history', kind: 'btn-primary', id: 'audit-again' }) : null;
    if (again) {
      again.addEventListener('click', () => busy(again, async () => {
        const { data, error: e } = await sb.rpc('request_seo_audit', { p_client_id: a.client_id, p_type: a.type, p_target_url: a.type === 'page' ? a.target_url : '' });
        if (e) return toast(friendly(e), 'error');
        if (data && data.code) return toast(friendly(data), 'error');
        toast('SEO audit started again.');
        go(`/audit/${data.audit_id}`);
        return undefined;
      }));
    }
    return render(shell('audits', title, [header,
      alertBox(a.status === 'failed' ? 'danger' : 'info', [a.status === 'failed' ? 'This audit failed: ' : 'This audit was cancelled. ',
        a.status === 'failed' ? (a.error || a.message || 'unknown error') : null], { role: a.status === 'failed' ? 'alert' : null }),
      a.cost != null ? h('p', { class: 'text-muted text-sm' }, `It used $${Number(a.cost).toFixed(2)} of AI usage before it stopped.`) : null,
      again], page));
  }

  // Completed: the report.
  const label = report.score_label || a.score_label || 'Score';
  const score = typeof report.overall_score === 'number' ? report.overall_score : a.health_score;
  let sevFilter = 'all';
  const findingsBody = h('tbody');
  const drawFindings = () => {
    const list = sevFilter === 'all' ? findings : findings.filter((f) => f.severity === sevFilter);
    fill(findingsBody, list.length ? list.map((f) => h('tr', { 'data-severity': f.severity },
      h('td', { 'data-label': 'Severity' }, sevPill(f.severity)),
      h('th', { scope: 'row', 'data-label': 'Issue' }, h('div', { class: 'cell-title' }, h('span', {}, f.title || '(untitled)'), f.category ? note('', f.category) : null)),
      h('td', { class: 'text-sm', 'data-label': 'Evidence' }, h('div', { class: 'prewrap' }, f.evidence || '')),
      h('td', { class: 'text-sm', 'data-label': 'Affected URL' }, urlLink(f.affected_url)),
      h('td', { class: 'text-sm', 'data-label': 'Fix' }, h('div', { class: 'prewrap' }, f.recommended_fix || ''),
        f.effort ? note('', `Effort: ${f.effort}`) : null)))
      : h('tr', { class: 'table-empty' }, h('td', { colspan: 5 }, emptyState('test', findings.length ? 'No findings of this severity.' : 'No issues were found.'))));
  };
  drawFindings();
  const sevSeg = segmented('Show findings', 'sev', [['all', `All (${findings.length})`], ...SEVERITIES.filter((s) => counts[s]).map((s) => [s, `${s} (${counts[s]})`])],
    sevFilter, (v) => { sevFilter = v; drawFindings(); });

  return render(shell('audits', title, [header,
    h('section', { class: 'card audit-hero', 'aria-labelledby': 'h-summary' }, h('div', { class: 'card-body audit-hero-body' },
      scoreRing(score, label),
      h('div', { class: 'stack gap-2' },
        h('h2', { class: 'card-title', id: 'h-summary' }, label),
        report.summary ? h('p', {}, report.summary) : null,
        h('div', { class: 'stats audit-counts' }, SEVERITIES.map((s) => statTile(s === 'Critical' ? 'error' : s === 'High' ? 'warning' : 'info',
          s, counts[s], `finding${counts[s] === 1 ? '' : 's'}`, counts[s] ? (s === 'Critical' ? 'is-danger' : s === 'High' ? 'is-warning' : '') : '')))))),
    cats.length ? card('h-cats', 'Scores by category', {}, h('div', { class: 'table-wrap' }, h('table', { class: 'table audit-cats' },
      h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'Category'), h('th', { scope: 'col' }, 'Score'), h('th', { scope: 'col', class: 'num' }, 'Weight'))),
      h('tbody', {}, cats.map((x) => h('tr', {},
        h('th', { scope: 'row' }, String(x.name || '')),
        h('td', {}, h('div', { class: 'score-bar' },
          h('meter', { class: `score-meter is-${scoreTone(x.score)}`, min: 0, max: 100, low: 40, high: 80, optimum: 100,
            value: typeof x.score === 'number' ? x.score : 0, 'aria-label': `${x.name}: ${typeof x.score === 'number' ? x.score : 'no score'}` }),
          scoreBadge(x.score))),
        h('td', { class: 'num text-muted' }, typeof x.weight === 'number' ? `${x.weight}%` : ''))))))) : null,
    card('h-plan', 'Prioritised action plan', { desc: 'What to do, most important first.' },
      plan.length ? bySeverity(plan).map(([sev, items]) => h('section', { class: 'plan-group', 'aria-label': `${sev} actions` },
        h('h3', { class: 'profile-group-title' }, sevPill(sev), ` ${items.length} action${items.length === 1 ? '' : 's'}`),
        h('ol', { class: 'plan-list' }, items.map((p) => h('li', {},
          h('span', { class: 'plan-prio', 'aria-hidden': 'true' }, String(p.priority || '')),
          h('div', { class: 'stack-xs' }, h('strong', {}, p.title || ''), p.why ? h('span', { class: 'text-sm' }, p.why) : null,
            p.effort || p.timeframe ? note('', [p.effort ? `Effort: ${p.effort}` : '', p.timeframe || ''].filter(Boolean).join(' · ')) : null))))))
        : h('p', { class: 'text-muted' }, 'No actions were suggested.')),
    h('section', { class: 'card', 'aria-labelledby': 'h-findings' }, h('div', { class: 'card-body' },
      h('div', { class: 'card-header' }, h('div', {}, h('h2', { class: 'card-title', id: 'h-findings' }, `Findings (${findings.length})`),
        h('p', { class: 'card-desc' }, 'Every issue, with what was seen and how to fix it.')), findings.length ? sevSeg : null)),
    h('div', { class: 'table-wrap' }, h('table', { class: 'table is-top audit-findings' },
      h('thead', {}, h('tr', {}, ['Severity', 'Issue', 'Evidence', 'Affected URL', 'Recommended fix'].map((t) => h('th', { scope: 'col' }, t)))),
      findingsBody))),
    auditDetails(a, report),
    Array.isArray(report.limitations) && report.limitations.length ? card('h-limits', 'What could not be checked', {},
      h('ul', { class: 'audit-list' }, report.limitations.map((x) => h('li', {}, String(x))))) : null,
    h('p', { class: 'text-muted text-xs', id: 'audit-run-facts' }, [
      a.cost != null ? `AI usage $${Number(a.cost).toFixed(2)}` : null,
      typeof run.duration_s === 'number' ? `${Math.max(1, Math.round(run.duration_s / 60))} min` : null,
      run.model ? `model ${run.model}` : null,
      run.skill_version ? `Claude SEO ${run.skill_version}` : null,
      Array.isArray(run.providers) && run.providers.length ? `data: ${run.providers.join(', ')}` : 'no paid data providers',
    ].filter(Boolean).join(' · ')),
  ], page));
}

boot().catch((e) => renderFatal(friendly(e)));
