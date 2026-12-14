// Blog Agent Admin: the client registry.
//
// Everything here runs in the browser with the public anon key. Access is
// enforced by Supabase Row Level Security (supabase/migrations/), not by this
// file: hiding a button is convenience, the database is the gate.
//
// Data is always rendered as text (h() below); innerHTML is never used.

import { normalizeLogoUrl, normalizeSiteUrl, splitList } from './urls.js';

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
const SLOT_LABEL = { claimed: 'Generating', filled: 'Filled', failed: 'Failed', missed: 'Missed', skipped: 'Skipped' };
// Blog status flow (TK-1525). The database decides which moves are allowed (blog_status_transitions,
// move_blog_status); this list only names them.
const BLOG_STATUS = { created: 'Created', generating: 'Generating', draft: 'Draft', in_review: 'In Review', approved: 'Approved',
  scheduled: 'Scheduled', published: 'Published', rejected: 'Rejected', failed: 'Failed' };
const REVIEW_FLAG = { needs_review: 'Needs review (quality gate)', expired: 'Approval expired' };
const MOVE_LABEL = { approved: 'Approve', rejected: 'Reject', scheduled: 'Schedule', published: 'Mark published', in_review: 'Back to review' };
const SAME_LABEL = { published: 'Correct the live URL', scheduled: 'Change the scheduled time' };

// The moves the team can make from `status`: one step of the flow, plus "mark published" straight
// from review (a blog posted by hand; recorded as approved, then published) and corrections.
function teamMoves(status, transitions) {
  const team = transitions.filter((t) => t.by_team);
  const next = team.filter((t) => t.from_status === status).map((t) => t.to_status);
  if (next.includes('approved') && team.some((t) => t.from_status === 'approved' && t.to_status === 'published')) next.push('published');
  if (status in SAME_LABEL) next.unshift(status);
  return [...new Set(next)];
}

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
  role: undefined,     // 'admin' | 'member' | null (not on the team)
  email: '',
  filters: { q: '', status: 'all', platform: '' },
};
let sb = null;
const app = document.getElementById('app');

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
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
// Stroke icons on a 16px grid, drawn here so nothing is fetched. Always decorative: the control has the name.
const ICONS = {
  clients: 'M2.5 14V3.5a1 1 0 0 1 1-1h5a1 1 0 0 1 1 1V14M9.5 6.5h3a1 1 0 0 1 1 1V14M1.5 14h13M5 5.5h2M5 8.5h2M5 11.5h2',
  blogs: 'M9.5 1.5h-5a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1v-9zM9.5 1.5v3h3M6 8h4M6 11h4',
  team: 'M6 7.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5M1.5 13.5c0-2.5 2-4 4.5-4s4.5 1.5 4.5 4M10.5 2.8a2.5 2.5 0 0 1 0 4.4M12 9.8c1.6.5 2.5 1.8 2.5 3.7',
  signout: 'M6 2.5H3.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1H6M10.5 11l3-3-3-3M13.5 8H6',
  menu: 'M2.5 4.5h11M2.5 8h11M2.5 11.5h11',
  sun: 'M8 10.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5M8 1.5v1M8 13.5v1M1.5 8h1M13.5 8h1M3.4 3.4l.7.7M11.9 11.9l.7.7M3.4 12.6l.7-.7M11.9 4.1l.7-.7',
  moon: 'M13.5 9.3A5.8 5.8 0 0 1 6.7 2.5a5.8 5.8 0 1 0 6.8 6.8z',
  chevron: 'M6 4l4 4-4 4',
  plus: 'M8 3v10M3 8h10',
  close: 'M4 4l8 8M12 4l-8 8',
  edit: 'M2.5 13.5l.7-3 7.6-7.6a1 1 0 0 1 1.4 0l.9.9a1 1 0 0 1 0 1.4l-7.6 7.6zM9.5 4.2l2.3 2.3',
  pause: 'M5.5 3.5v9M10.5 3.5v9',
  play: 'M5 3.2v9.6L12.5 8z',
  status: 'M2.5 5.5h10M10 3l2.5 2.5L10 8M13.5 10.5h-10M6 8l-2.5 2.5L6 13',
  history: 'M2.5 8a5.5 5.5 0 1 0 1.8-4.1L2.5 5.5M2.5 2.5v3h3M8 5v3l2 1.5',
  trash: 'M2.5 4.5h11M6 4.5v-2h4v2M4 4.5l.6 9h6.8l.6-9M6.7 7v4M9.3 7v4',
  copy: 'M5.5 5.5h8v8h-8zM10.5 5.5v-3h-8v8h3',
  check: 'M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12M5.5 8.2l1.8 1.8 3.4-3.8',
  key: 'M5.5 13a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5M7.3 8.7L13 3M10.5 5.5l2 2',
  upload: 'M8 10.5v-8M5 5l3-3 3 3M2.5 10.5v2a1 1 0 0 0 1 1h9a1 1 0 0 0 1-1v-2',
};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', ICONS[name]);
  for (const [k, v] of [['class', 'icon'], ['viewBox', '0 0 16 16'], ['aria-hidden', 'true']]) svg.setAttribute(k, v);
  svg.append(path);
  return svg;
}

// Theme: the system setting until someone picks the other one. Picking the system's own again goes back to following it.
const THEME_KEY = 'blog-admin-theme';
const systemTheme = () => (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
const root = document.documentElement;
try { const t = window.localStorage.getItem(THEME_KEY); if (t === 'light' || t === 'dark') root.dataset.theme = t; } catch { /* storage blocked: follow the system */ }
function themeButton() {
  const btn = h('button', { type: 'button', class: 'btn btn-quiet btn-icon theme' });
  const other = () => ((root.dataset.theme || systemTheme()) === 'dark' ? 'light' : 'dark');
  const draw = () => { btn.replaceChildren(icon(other() === 'dark' ? 'moon' : 'sun')); btn.setAttribute('aria-label', `Switch to ${other()} theme`); };
  btn.addEventListener('click', () => {
    const next = other();
    if (next === systemTheme()) delete root.dataset.theme; else root.dataset.theme = next;
    try { if (root.dataset.theme) window.localStorage.setItem(THEME_KEY, next); else window.localStorage.removeItem(THEME_KEY); } catch { /* lasts until reload */ }
    draw();
  });
  draw();
  return btn;
}

// Every screen goes through here. A finished screen names the tab and, unless something in it already
// has the focus, puts the focus on its heading so keyboard and screen-reader users land on the new page.
const render = (node) => {
  app.replaceChildren(node);
  window.scrollTo(0, 0);
  const h1 = app.querySelector('h1');
  if (!h1 || app.querySelector('[aria-busy="true"]')) return;
  document.title = `${h1.textContent} · Blog Agent Admin`;
  if (document.activeElement === document.body) { h1.tabIndex = -1; h1.focus({ preventScroll: true }); }
};
const go = (path) => { if (location.hash !== `#${path}`) location.hash = path; else route(); };
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '');

const toasts = h('div', { class: 'toasts', role: 'status' });   // in the page from the start, so additions are announced
document.body.append(toasts);
function toast(message, kind = 'ok') {
  document.querySelectorAll('.toast').forEach((t) => t.remove());
  const t = h('div', { class: `notice ${kind} toast`, role: kind === 'error' ? 'alert' : null }, message,
    h('button', { type: 'button', 'aria-label': 'Dismiss', onclick: () => t.remove() }, icon('close')));
  toasts.append(t);
  setTimeout(() => t.remove(), kind === 'error' ? 9000 : 4000);
}

function friendly(error) {
  if (!error) return 'Something went wrong.';
  const code = error.code || '';
  const msg = error.message || String(error);
  if (code === '23505') return 'A client with this website already exists. Search the list for it instead.';
  if (code === '23503') return 'This client has blogs on record, so it cannot be deleted. Pause it instead.';
  if (code === '23514') {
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
  button.textContent = 'Working…';
  try { return await fn(); } finally { button.disabled = false; button.replaceChildren(...label); }
}

// Label, control, hint and error, tied together for screen readers.
function field(id, label, input, hint) {
  const described = [hint && `${id}-hint`, `${id}-err`, input.getAttribute('aria-describedby')].filter(Boolean).join(' ');
  input.setAttribute('aria-describedby', described);
  return h('div', { class: 'f' },
    h('label', { for: id }, label, input.required ? h('span', { class: 'req', 'aria-hidden': 'true' }, ' *') : null), input,
    hint ? h('span', { class: 'hint', id: `${id}-hint` }, hint) : null, h('span', { class: 'err', id: `${id}-err` }));
}

// Ask before something that matters. The first paragraph of `message` is the question, the rest explains it.
function ask(message, action, danger = false) {
  const dlg = h('dialog', { class: 'ask', 'aria-labelledby': 'ask-title', 'aria-describedby': 'ask-text' });
  if (!dlg.showModal) return Promise.resolve(window.confirm(message));   // jsdom (tests) and very old browsers
  const [title, ...rest] = message.split('\n\n');
  const no = h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, 'Cancel');
  const yes = h('button', { type: 'button', class: `btn ${danger ? 'btn-danger' : 'btn-primary'}`, onclick: () => dlg.close('yes') }, action);
  dlg.append(h('h2', { id: 'ask-title' }, title), h('div', { id: 'ask-text' }, rest.map((t) => h('p', {}, t))), h('div', { class: 'btn-row' }, no, yes));
  document.body.append(dlg);
  dlg.showModal();
  (danger ? no : yes).focus();
  return new Promise((done) => dlg.addEventListener('close', () => { dlg.remove(); done(dlg.returnValue === 'yes'); }));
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
  sb.auth.onAuthStateChange((event) => {
    if (event === 'PASSWORD_RECOVERY') state.needPassword = true;
    if (event === 'SIGNED_OUT') { state.role = undefined; state.email = ''; }
    if (event === 'SIGNED_IN' || event === 'SIGNED_OUT' || event === 'PASSWORD_RECOVERY') setTimeout(route, 0);
  });
  window.addEventListener('hashchange', route);
  await route();
}

function currentPath() {
  const raw = location.hash.replace(/^#/, '');
  return raw.startsWith('/') ? raw : '/clients';   // auth tokens and errors in the hash are not routes
}

async function route() {
  const { data } = await sb.auth.getSession();
  const session = data.session;
  if (!session) return renderLogin();
  state.email = session.user.email || '';
  if (state.needPassword) return renderSetPassword();
  if (state.role === undefined) {
    const { data: role, error } = await sb.rpc('my_team_role');
    if (error) return renderFatal(friendly(error));
    state.role = role || null;
  }
  if (!state.role) return renderNotOnTeam();
  if (!location.hash.startsWith('#/')) history.replaceState(null, '', `${location.pathname}${location.search}#/clients`);

  const path = currentPath();
  let m;
  if (path === '/clients') return renderClientList();
  if (path === '/clients/new') return renderClientForm(null);
  if ((m = path.match(/^\/clients\/(CL-\d{4,})\/edit$/))) return renderClientForm(m[1]);
  if ((m = path.match(/^\/clients\/(CL-\d{4,})$/))) return renderClientDetail(m[1]);
  if (path === '/team') return state.role === 'admin' ? renderTeam() : go('/clients');
  return go('/clients');
}

// ---------------------------------------------------------------------------
// Sign in
// ---------------------------------------------------------------------------
function authCard(title, body) {
  return h('div', { class: 'auth' }, h('main', { class: 'auth-card' },
    h('div', { class: 'brand' }, h('div', { class: 'brand-mark', 'aria-hidden': 'true' }, 'B'), 'Blog Agent Admin'),
    h('div', {}, h('h1', {}, title)),
    body));
}

function renderLogin() {
  const email = h('input', { type: 'email', id: 'email', autocomplete: 'username', placeholder: 'you@company.com', required: true, 'aria-describedby': 'auth-msg' });
  const password = h('input', { type: 'password', id: 'password', autocomplete: 'current-password', required: true, 'aria-describedby': 'auth-msg' });
  const msg = h('div', { role: 'status', id: 'auth-msg' });
  if (state.linkError) msg.replaceChildren(h('div', { class: 'notice error' }, `${state.linkError}. Ask for a new link.`));
  const show = (text, kind = 'info') => msg.replaceChildren(h('div', { class: `notice ${kind}` }, text));
  const redirectTo = `${location.origin}${location.pathname}`;
  const sent = 'If that email belongs to a team account, a link is on its way. It works once and expires soon.';

  const signIn = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Sign in');
  const magic = h('button', { type: 'button', class: 'btn' }, 'Email me a magic link');
  const forgot = h('button', { type: 'button', class: 'link-btn' }, 'Forgot password?');

  const form = h('form', {
    class: 'auth-form', novalidate: true,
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
  field('password', 'Password', password),
  signIn);

  magic.addEventListener('click', () => {
    if (!email.value.trim()) return show('Enter your work email first.', 'error');
    busy(magic, async () => {
      // shouldCreateUser: false. A magic link never creates an account (no public sign-up).
      const { error } = await sb.auth.signInWithOtp({ email: email.value.trim(), options: { shouldCreateUser: false, emailRedirectTo: redirectTo } });
      if (error && !/signups not allowed|not found/i.test(error.message)) return show(friendly(error), 'error');
      show(sent, 'ok');
    });
  });
  forgot.addEventListener('click', () => {
    if (!email.value.trim()) return show('Enter your work email first.', 'error');
    busy(forgot, async () => {
      await sb.auth.resetPasswordForEmail(email.value.trim(), { redirectTo });
      show(sent, 'ok');
    });
  });

  render(authCard('Sign in', [
    h('p', {}, 'Team members only. Accounts are added by an admin; there is no public sign-up.'),
    msg, form, magic, h('div', { class: 'actions' }, forgot),
    h('div', { class: 'notice info' }, 'Your account must also be on the team list. Nobody else can see or change any data.'),
  ]));
  email.focus();
}

function renderSetPassword() {
  const pw = h('input', { type: 'password', id: 'pw', autocomplete: 'new-password', minlength: MIN_PASSWORD, required: true, 'aria-describedby': 'auth-msg' });
  const pw2 = h('input', { type: 'password', id: 'pw2', autocomplete: 'new-password', required: true, 'aria-describedby': 'auth-msg' });
  const msg = h('div', { role: 'status', id: 'auth-msg' });
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save password');
  const form = h('form', {
    class: 'auth-form', novalidate: true,
    onsubmit: (e) => {
      e.preventDefault();
      if (pw.value.length < MIN_PASSWORD) return msg.replaceChildren(h('div', { class: 'notice error' }, `Use at least ${MIN_PASSWORD} characters.`));
      if (pw.value !== pw2.value) return msg.replaceChildren(h('div', { class: 'notice error' }, 'The two passwords do not match.'));
      busy(save, async () => {
        const { error } = await sb.auth.updateUser({ password: pw.value });
        if (error) return msg.replaceChildren(h('div', { class: 'notice error' }, friendly(error)));
        state.needPassword = false;
        toast('Password saved.');
        history.replaceState(null, '', `${location.pathname}#/clients`);
        route();
      });
    },
  },
  field('pw', 'New password', pw, `At least ${MIN_PASSWORD} characters.`),
  field('pw2', 'Repeat it', pw2),
  save);
  render(authCard('Set your password', [h('p', {}, `Signed in as ${state.email}. Choose a password for next time.`), msg, form]));
  pw.focus();
}

function renderNotOnTeam() {
  render(authCard('No access', [
    h('p', {}, `${state.email} is signed in but is not on the team list, so no data is shown.`),
    h('p', {}, 'Ask an admin to add you under Team members.'),
    h('button', { type: 'button', class: 'btn', onclick: () => sb.auth.signOut() }, 'Sign out'),
  ]));
}

function renderFatal(message) {
  render(authCard('Something went wrong', [h('div', { class: 'notice error' }, message),
    h('button', { type: 'button', class: 'btn', onclick: () => location.reload() }, 'Try again')]));
}

// ---------------------------------------------------------------------------
// App shell
// ---------------------------------------------------------------------------
// crumbs: [label, path] pairs above the current page; `title` is the current page itself.
function shell(active, title, content, { narrow = false, crumbs = [], loading = false } = {}) {
  const main = h('main', { class: `main${narrow ? ' narrow' : ''}`, 'aria-busy': loading ? 'true' : null }, content);
  const link = (path, label, key) => h('a', { href: `#${path}`, 'aria-current': active === key ? 'page' : null, onclick: () => nav.hidePopover?.() }, icon(key), label);
  const nav = h('nav', { class: 'nav', id: 'nav', popover: 'auto', 'aria-label': 'Main' },
    h('div', { class: 'brand' }, h('div', { class: 'brand-mark', 'aria-hidden': 'true' }, 'B'), 'Blog Agent Admin'),
    link('/clients', 'Clients', 'clients'),
    h('span', { class: 'nav-off' }, icon('blogs'), h('span', {}, 'Blogs ', h('small', {}, '· coming next'))),
    state.role === 'admin' ? link('/team', 'Team members', 'team') : null,
    h('div', { class: 'nav-foot' },
      h('span', {}, 'Signed in as'), h('strong', {}, state.email),
      h('span', {}, 'Role: ', h('strong', {}, state.role)),
      h('button', { type: 'button', class: 'btn btn-quiet', onclick: () => sb.auth.signOut() }, icon('signout'), 'Sign out')));
  return h('div', { class: 'shell' },
    nav,
    h('div', { class: 'page' },
      h('header', { class: 'topbar' },
        h('button', { type: 'button', class: 'btn btn-quiet btn-icon menu', popovertarget: 'nav', 'aria-label': 'Menu' }, icon('menu')),
        h('nav', { class: 'crumbs', 'aria-label': 'Breadcrumb' }, h('ol', {},
          crumbs.map(([label, path]) => h('li', {}, h('a', { href: `#${path}` }, label), icon('chevron'))),
          h('li', { 'aria-current': 'page' }, h('span', {}, title)))),
        themeButton()),
      main));
}

// A page whose data is on its way, and one whose data did not come.
const renderLoading = (active, title, text, opts) => render(shell(active, title, [h('h1', {}, title),
  h('p', { class: 'sr-only', role: 'status' }, text),
  h('div', { class: 'card skeleton', 'aria-hidden': 'true' }, Array.from({ length: 9 }, () => h('span')))], { ...opts, loading: true }));
const renderProblem = (active, title, message, opts, retry = true) => render(shell(active, title, [h('h1', {}, title),
  h('div', { class: 'notice error', role: 'alert' }, message),
  h('div', { class: 'btn-row' }, retry ? h('button', { type: 'button', class: 'btn', onclick: route }, 'Try again')
    : h('a', { class: 'btn', href: '#/clients' }, 'Back to clients'))], opts));

const statusPill = (status) => h('span', { class: `pill ${status}` }, status === 'active' ? 'Active' : 'Paused');
const platformPill = (p) => h('span', { class: 'pill' }, PLATFORM_LABEL[p] || p);

async function setStatus(client, status) {
  const verb = status === 'paused' ? 'Pause' : 'Reactivate';
  const note = status === 'paused'
    ? 'Research, topic planning and generation skip it until it is reactivated. Its queued rows wait.'
    : 'It is researched and generated again from the next run.';
  if (!await ask(`${verb} ${client.name} (${client.client_id})?\n\n${note}`, verb)) return false;
  const { error } = await sb.from('clients').update({ status }).eq('client_id', client.client_id);
  if (error) { toast(friendly(error), 'error'); return false; }
  toast(`${client.name} is ${status === 'paused' ? 'paused' : 'active again'}.`);
  return true;
}

// ---------------------------------------------------------------------------
// Client list
// ---------------------------------------------------------------------------
async function renderClientList() {
  renderLoading('clients', 'Clients', 'Loading clients…');
  const { data, error } = await sb.from('clients')
    .select('client_id,name,website_url,platform,niche,status').order('client_id');
  if (error) return renderProblem('clients', 'Clients', friendly(error));
  const clients = data || [];
  const f = state.filters;

  const tbody = h('tbody');
  const count = h('p', { class: 'hint count', role: 'status' });
  const statusButtons = [['all', 'All'], ['active', 'Active'], ['paused', 'Paused']].map(([v, label]) =>
    h('button', { type: 'button', 'aria-pressed': String(f.status === v), onclick: () => { f.status = v; refresh(); } }, label));
  const search = h('input', { type: 'search', id: 'q', value: f.q, placeholder: 'Name, URL, niche or client ID',
    oninput: (e) => { f.q = e.target.value; refresh(); } });
  const platform = h('select', { id: 'platform', onchange: (e) => { f.platform = e.target.value; refresh(); } },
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
      && (!q || [c.name, c.website_url, c.niche, c.client_id].some((v) => (v || '').toLowerCase().includes(q))));
    tbody.replaceChildren(...shown.map((c) => {
      const verb = c.status === 'active' ? 'Pause' : 'Reactivate';
      const toggle = h('button', { type: 'button', id: `toggle-${c.client_id}`, 'aria-label': `${verb} ${c.name}`, class: `link-btn ${c.status === 'active' ? 'warn' : 'ok'}` },
        icon(c.status === 'active' ? 'pause' : 'play'), verb);
      toggle.addEventListener('click', async () => {
        const next = c.status === 'active' ? 'paused' : 'active';
        if (await setStatus(c, next)) {
          c.status = next;
          refresh();   // rebuilds the rows: put the focus back on this one, or on the filter that hid it
          (document.getElementById(toggle.id) || statusButtons.find((b) => b.getAttribute('aria-pressed') === 'true')).focus();
        }
      });
      return h('tr', {},
        h('th', { scope: 'row' }, h('div', { class: 'cell-main' },
          h('a', { class: 'name', href: `#/clients/${c.client_id}` }, c.name), h('span', { class: 'id' }, c.client_id))),
        h('td', { class: 'muted wrap', 'data-label': 'Website' }, c.website_url),
        h('td', { 'data-label': 'Platform' }, platformPill(c.platform)),
        h('td', { 'data-label': 'Niche' }, c.niche || h('span', { class: 'muted' }, 'Auto-detected')),
        h('td', { 'data-label': 'Status' }, statusPill(c.status)),
        h('td', {}, h('div', { class: 'actions' }, h('a', { class: 'link-btn', href: `#/clients/${c.client_id}/edit`, 'aria-label': `Edit ${c.name}` }, icon('edit'), 'Edit'), toggle)));
    }));
    if (!shown.length) {
      tbody.append(h('tr', {}, h('td', { colspan: 6, class: 'empty' },
        clients.length ? 'No client matches these filters.' : 'No clients yet. Add the first one.',
        h('div', {}, clients.length ? h('button', { type: 'button', class: 'btn', onclick: clearFilters }, 'Clear filters')
          : h('a', { class: 'btn', href: '#/clients/new' }, icon('plus'), 'Add client')))));
    }
    count.textContent = `Showing ${shown.length} of ${clients.length} client${clients.length === 1 ? '' : 's'}`;
  }

  render(shell('clients', 'Clients', [
    h('div', { class: 'page-head' },
      h('div', {}, h('h1', {}, 'Clients'),
        h('p', {}, 'Central registry. Research, topic planning and generation read their settings from here. Paused clients are skipped.')),
      h('a', { class: 'btn btn-primary', href: '#/clients/new' }, icon('plus'), 'Add client')),
    h('div', { class: 'filters' },
      h('div', { class: 'f grow' }, h('label', { for: 'q' }, 'Search'), search),
      h('div', { class: 'f auto', role: 'group', 'aria-labelledby': 'status-label' }, h('span', { id: 'status-label', class: 'label' }, 'Status'), h('div', { class: 'seg' }, statusButtons)),
      h('div', { class: 'f' }, h('label', { for: 'platform' }, 'Platform'), platform)),
    h('div', { class: 'card table-wrap' }, h('table', { class: 't' },
      h('thead', {}, h('tr', {},
        h('th', { scope: 'col' }, 'Client'), h('th', { scope: 'col' }, 'Website'),
        h('th', { scope: 'col' }, 'Platform'), h('th', { scope: 'col' }, 'Niche'),
        h('th', { scope: 'col' }, 'Status'), h('th', { scope: 'col' }, 'Actions'))),
      tbody), h('div', { class: 'card-foot' }, count)),
  ]));
  refresh();
}

// ---------------------------------------------------------------------------
// Add / edit client
// ---------------------------------------------------------------------------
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

async function renderClientForm(clientId) {
  const editing = Boolean(clientId);
  const page = { narrow: true, crumbs: [['Clients', '/clients']] };
  if (editing) page.crumbs.push([clientId, `/clients/${clientId}`]);
  let c = {
    name: '', website_url: '', platform: 'wordpress', status: 'active', niche: '', tone_of_voice: '',
    target_audience: '', keywords: [], content_pillars: [], logo_url: '', logo_path: '', notes: '',
    min_queue: null, max_per_day: null,
  };
  if (editing) {
    renderLoading('clients', 'Edit client', 'Loading…', page);
    const { data, error } = await sb.from('clients').select('*').eq('client_id', clientId).maybeSingle();
    if (error) return renderProblem('clients', 'Edit client', friendly(error), page);
    if (!data) return renderProblem('clients', 'Client not found', `${clientId} was not found.`, { crumbs: page.crumbs.slice(0, 1) }, false);
    c = data;
    page.crumbs[1][0] = c.name;
  }
  let sched = null;
  if (editing) {
    const { data: row, error: sErr } = await sb.from('client_schedules').select('*').eq('client_id', clientId).maybeSingle();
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
  const pillarChips = h('div', { class: 'chips' });
  const pillarInput = h('input', { type: 'text', id: 'pillars', placeholder: 'Add a pillar and press Enter', maxlength: 150, 'aria-describedby': 'pillars-hint pillars-err' });
  const drawPillars = () => pillarChips.replaceChildren(...pillars.map((p, i) => h('span', { class: 'chip' }, p,
    h('button', { type: 'button', 'aria-label': `Remove pillar ${p}`, onclick: () => { pillars.splice(i, 1); drawPillars(); pillarInput.focus(); } }, icon('close')))));
  const addPillars = () => {
    for (const p of splitList(pillarInput.value)) {
      if (pillars.length >= 12) { setErr('pillars', 'Up to 12 pillars.'); break; }
      if (!pillars.some((x) => x.toLowerCase() === p.toLowerCase())) pillars.push(p);
    }
    pillarInput.value = '';
    drawPillars();
  };
  pillarInput.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); addPillars(); } });
  pillarInput.addEventListener('blur', addPillars);
  drawPillars();

  const radios = (nameAttr, options, current) => h('div', { class: 'choices' }, options.map(([v, label, extra]) =>
    h('label', { class: 'choice' }, h('input', { type: 'radio', name: nameAttr, value: v, checked: current === v }), label,
      extra ? h('span', { class: 'hint' }, extra) : null)));
  const platformGroup = radios('platform', PLATFORMS, c.platform);
  const statusGroup = radios('status', [['active', 'Active'], ['paused', 'Paused', '— skipped by research and generation']], c.status);

  // Logo
  let pendingFile = null;
  let removeLogo = false;
  const logoBox = h('div', { class: 'logo-box' }, 'Logo');
  const showLogo = (src) => logoBox.replaceChildren(src ? logoImg(src, 'Client logo') : 'Logo');
  const fileInput = h('input', { type: 'file', accept: Object.keys(LOGO_TYPES).join(','), class: 'sr-only', id: 'logo-file' });
  const logoUrl = h('input', { type: 'url', id: 'logo_url', value: c.logo_url, placeholder: 'https://example.com/logo.png' });
  const removeBtn = h('button', { type: 'button', class: 'link-btn warn' }, icon('trash'), 'Remove uploaded logo');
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
  const minQueue = h('input', { type: 'number', id: 'min_queue', min: 0, max: 50, step: 1, value: c.min_queue ?? '', placeholder: 'Default' });
  const maxPerDay = h('input', { type: 'number', id: 'max_per_day', min: 0, max: 100, step: 1, value: c.max_per_day ?? '', placeholder: 'Default' });

  // Publishing schedule (TK-1523)
  const s0 = sched || { enabled: false, period: 'week', blogs_per_period: 2, days: [], time_of_day: '10:00', timezone: 'Asia/Kolkata', start_date: null };
  const schedOn = h('input', { type: 'checkbox', id: 'sched_enabled', checked: Boolean(s0.enabled) });
  const periodGroup = radios('sched_period', [['week', 'Per week'], ['month', 'Per month']], s0.period);
  const schedCount = h('input', { type: 'number', id: 'sched_count', min: 1, max: 31, step: 1, value: s0.blogs_per_period });
  const dayBoxes = h('div', { class: 'choices', id: 'sched_days' }, WEEKDAYS.map(([v, label]) =>
    h('label', { class: 'choice' }, h('input', { type: 'checkbox', name: 'sched_day', value: v, checked: (s0.days || []).includes(v) }), label)));
  const schedTime = h('input', { type: 'time', id: 'sched_time', value: String(s0.time_of_day || '10:00').slice(0, 5), required: true });
  const schedTz = h('input', { type: 'text', id: 'sched_tz', value: s0.timezone, list: 'tz-list', maxlength: 64, autocomplete: 'off' });
  const tzList = h('datalist', { id: 'tz-list' }, COMMON_ZONES.map((z) => h('option', { value: z })));
  const schedStart = h('input', { type: 'date', id: 'sched_start', value: s0.start_date || '' });
  const schedFields = h('div', { class: 'sched-fields' },
    h('div', { class: 'grid-2' },
      h('fieldset', {}, h('legend', {}, 'Frequency'), periodGroup),
      field('sched_count', 'Blogs per period', schedCount)),
    h('fieldset', { 'aria-describedby': 'sched_days-hint sched_days-err' }, h('legend', {}, 'Preferred days'), dayBoxes,
      h('span', { class: 'hint', id: 'sched_days-hint' }, 'Weekly: pick as many days as blogs. Monthly: blogs are spread over the chosen weekdays. None = spread evenly.'),
      h('span', { class: 'err', id: 'sched_days-err' })),
    h('div', { class: 'grid-2' },
      field('sched_time', 'Time of day', schedTime),
      field('sched_tz', 'Time zone', schedTz, 'Default Asia/Kolkata (IST).')),
    tzList,
    h('div', { class: 'grid-2' }, field('sched_start', 'Start date (optional)', schedStart, 'No blogs are scheduled before this date.')));
  const showSched = () => schedFields.classList.toggle('hidden', !schedOn.checked);
  schedOn.addEventListener('change', showSched);
  showSched();

  const formError = h('div', { role: 'alert' });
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

  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, editing ? 'Save changes' : 'Save client');
  const form = h('form', { class: 'client-form', novalidate: true, onsubmit: (e) => { e.preventDefault(); submit(); } },
    h('section', { class: 'card pad', 'aria-labelledby': 'h-basics' },
      h('h2', { id: 'h-basics' }, 'Basics'),
      h('div', { class: 'grid-2' },
        field('name', 'Client name', name),
        field('website_url', 'Website URL (research site)', url, urlHint)),
      h('fieldset', {}, h('legend', {}, 'Platform'), platformGroup),
      h('fieldset', {}, h('legend', {}, 'Status'), statusGroup)),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-profile' },
      h('div', {}, h('h2', { id: 'h-profile' }, 'Content profile'),
        h('p', { class: 'sub' }, 'Used by site research, topic planning and blog generation. Leave any field blank to use what site research detects.')),
      h('div', { class: 'grid-2' },
        field('niche', 'Niche / industry', niche),
        field('tone', 'Tone of voice', tone),
        field('audience', 'Target audience', audience),
        field('keywords', 'Keywords', keywords, 'Topic planning builds articles around these, one focus keyword per article.')),
      h('div', { class: 'f' }, h('label', { for: 'pillars' }, 'Content pillars'), pillarChips, pillarInput,
        h('span', { class: 'hint', id: 'pillars-hint' }, 'Each pillar becomes a topic-planning theme. Up to 12.'), h('span', { class: 'err', id: 'pillars-err' }))),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-brand' },
      h('h2', { id: 'h-brand' }, 'Branding & notes'),
      h('div', { class: 'logo-row' }, logoBox,
        h('div', { class: 'logo-side' },
          h('div', { class: 'btn-row' },
            fileInput, h('label', { class: 'btn', for: 'logo-file' }, icon('upload'), 'Upload logo'), removeBtn),
          field('logo_url', '…or logo URL', logoUrl, 'Used on featured images. An uploaded logo is used before the URL. PNG, JPEG or WebP.'))),
      field('notes', 'Notes', notes)),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-sched' },
      h('div', {}, h('h2', { id: 'h-sched' }, 'Publishing schedule'),
        h('p', { class: 'sub' }, 'With a schedule, planned topics wait and one is generated at each scheduled time. Without one, they are generated as soon as they are queued. Changes apply from the next scheduled run.')),
      h('label', { class: 'choice choice-solo', for: 'sched_enabled' }, schedOn, 'Publish on a schedule'),
      schedFields),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-plan' },
      h('div', {}, h('h2', { id: 'h-plan' }, 'Planning queue (optional)'),
        h('p', { class: 'sub' }, 'Leave blank to use the defaults. With a schedule, topics are planned ahead for the next three weeks of slots.')),
      h('div', { class: 'grid-2' },
        field('min_queue', 'Keep this many planned topics waiting', minQueue),
        field('max_per_day', 'Plan at most this many topics a day', maxPerDay))),
    formError,
    h('div', { class: 'form-foot' },
      h('a', { class: 'btn', href: editing ? `#/clients/${clientId}` : '#/clients' }, 'Cancel'), save));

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
    const schedule = {
      enabled: schedOn.checked,
      period: form.querySelector('input[name=sched_period]:checked')?.value || 'week',
      blogs_per_period: Number(schedCount.value),
      days: [...form.querySelectorAll('input[name=sched_day]:checked')].map((b) => Number(b.value)),
      time_of_day: schedTime.value || '10:00',
      timezone: schedTz.value.trim() || 'Asia/Kolkata',
      start_date: schedStart.value || null,
    };
    if (schedule.enabled) {
      const problem = scheduleProblem({ period: schedule.period, count: schedule.blogs_per_period, days: schedule.days, tz: schedule.timezone });
      if (problem) {
        setErr(problem[0], problem[1]);
        bad = bad || { sched_count: schedCount, sched_days: dayBoxes.querySelector('input'), sched_tz: schedTz }[problem[0]];
      }
    }
    if (bad) { bad.focus(); return; }
    url.value = site.url;

    const payload = {
      name: name.value.trim(), website_url: site.url,
      platform: form.querySelector('input[name=platform]:checked')?.value || 'other',
      status: form.querySelector('input[name=status]:checked')?.value || 'active',
      niche: niche.value.trim(), tone_of_voice: tone.value.trim(), target_audience: audience.value.trim(),
      keywords: splitList(keywords.value), content_pillars: pillars,
      logo_url: logo.url, notes: notes.value.trim(), min_queue: mq.value, max_per_day: mpd.value,
    };
    if (removeLogo) payload.logo_path = '';

    await busy(save, async () => {
      const query = editing
        ? sb.from('clients').update(payload).eq('client_id', clientId).select('client_id,logo_path').single()
        : sb.from('clients').insert(payload).select('client_id,logo_path').single();
      const { data: saved, error } = await query;
      if (error) {
        formError.replaceChildren(h('div', { class: 'notice error' }, friendly(error)));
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

  const title = editing ? 'Edit client' : 'Add client';
  render(shell('clients', title, [
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, title),
      h('p', {}, editing ? `${clientId} · the ID never changes.` : 'The client gets its ID when you save.'))),
    form,
  ], page));
  name.focus();
}

// ---------------------------------------------------------------------------
// Client detail
// ---------------------------------------------------------------------------
async function renderClientDetail(clientId, inPlace = false) {
  const page = { crumbs: [['Clients', '/clients']] };
  if (!inPlace) renderLoading('clients', clientId, 'Loading…', page);
  const [{ data: c, error }, blogs, schedRes, slots, flow, poolRes, wpRes, deliveryRes] = await Promise.all([
    sb.from('clients').select('*').eq('client_id', clientId).maybeSingle(),
    sb.from('blogs').select('blog_id,title,status,legacy_sheet_row,published_url,created_at,status_changed_at,'
      + 'status_changed_by,scheduled_for,published_at,review_flag,last_error')
      .eq('client_id', clientId).order('created_at', { ascending: false }).limit(200),
    sb.from('client_schedules').select('*').eq('client_id', clientId).maybeSingle(),
    sb.from('schedule_slots').select('slot_at,status,blog_id,note').eq('client_id', clientId)
      .order('slot_at', { ascending: false }).limit(20),
    sb.from('blog_status_transitions').select('from_status,to_status,by_team'),
    sb.from('client_link_pools').select('website_host,targets,sources,notes,refreshed_at,attempted_at,last_error')
      .eq('client_id', clientId).maybeSingle(),
    sb.from('client_wordpress').select('site_url,username,set_at,set_by,tested_at,test_ok,test_message')
      .eq('client_id', clientId).maybeSingle(),
    sb.from('wordpress_deliveries').select('blog_id,state,wp_status,wp_link,wp_date,last_error,attempts')
      .eq('client_id', clientId),
  ]);
  const wpLogin = wpRes.data;
  const deliveries = Object.fromEntries((deliveryRes.data || []).map((d) => [d.blog_id, d]));
  const pool = poolRes.data;
  const poolTargets = (pool && pool.targets) || [];
  const poolPages = poolTargets.filter((t) => t.kind === 'page').length;
  const sch = schedRes.data;
  if (error) return renderProblem('clients', clientId, friendly(error), page);
  if (!c) return renderProblem('clients', 'Client not found', `${clientId} was not found.`, page, false);

  const badge = (fromRegistry) => h('span', { class: `pill${fromRegistry ? ' registry' : ''}` }, fromRegistry ? 'Registry' : 'Auto-detected');
  const view = (label, value, fromRegistry, blankText = 'Blank — uses site research') => h('div', { class: 'field-view' },
    h('div', { class: 'label' }, label, badge(fromRegistry)),
    fromRegistry ? value : h('div', { class: 'muted' }, blankText));
  const chipList = (items) => h('div', { class: 'chips' }, items.map((t) => h('span', { class: 'chip' }, t)));

  const logoBox = h('div', { class: 'logo-box sm' }, 'Logo');
  logoSrc(c).then((src) => { if (src) logoBox.replaceChildren(logoImg(src, `${c.name} logo`)); });

  const toggle = h('button', { type: 'button', class: 'btn' },
    icon(c.status === 'active' ? 'pause' : 'play'), c.status === 'active' ? 'Pause client' : 'Reactivate client');
  toggle.addEventListener('click', async () => {
    if (await setStatus(c, c.status === 'active' ? 'paused' : 'active')) renderClientDetail(clientId);
  });
  const del = state.role === 'admin' ? h('button', { type: 'button', class: 'btn btn-danger' }, icon('trash'), 'Delete') : null;
  if (del) {
    del.addEventListener('click', async () => {
      if (!await ask(`Delete ${c.name} (${c.client_id}) for good?\n\nOnly clients with no blogs can be deleted; otherwise pause it.`, 'Delete', true)) return;
      const { error: e } = await sb.from('clients').delete().eq('client_id', c.client_id);
      if (e) return toast(friendly(e), 'error');
      if (c.logo_path) await sb.storage.from(LOGO_BUCKET).remove([c.logo_path]);
      toast(`${c.name} deleted.`);
      go('/clients');
    });
  }

  const cmd = `python src/runner.py --plan-topics --client ${c.client_id} --dry-run`;
  const copy = h('button', { type: 'button', class: 'btn' }, icon('copy'), 'Copy');
  copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(cmd); toast('Command copied.'); } catch { toast('Select the command and copy it.', 'error'); }
  });

  const transitions = flow.data || [];
  const COLS = 5;
  const blogRows = (blogs.data || []).flatMap((b) => {
    const moves = teamMoves(b.status, transitions);
    const extra = h('tr', { class: 'extra hidden', id: `extra-${b.blog_id}` }, h('td', { colspan: COLS }));
    const panel = extra.firstChild;
    const subject = b.title || b.blog_id;
    const historyBtn = h('button', { type: 'button', class: 'link-btn', id: `history-${b.blog_id}`, 'aria-expanded': 'false', 'aria-controls': extra.id,
      'aria-label': `History: ${subject}` }, icon('history'), 'History');
    historyBtn.addEventListener('click', async () => {
      const open = historyBtn.getAttribute('aria-expanded') !== 'true';
      historyBtn.setAttribute('aria-expanded', String(open));
      if (!open) return extra.classList.add('hidden');
      panel.replaceChildren(await statusHistory(b.blog_id));
      extra.classList.toggle('hidden', historyBtn.getAttribute('aria-expanded') !== 'true');   // closed again while loading
    });
    const changeBtn = moves.length ? h('button', { type: 'button', class: 'link-btn', id: `change-${b.blog_id}`, 'aria-haspopup': 'dialog',
      'aria-label': `Change status: ${subject}` }, icon('status'), 'Change status') : null;
    // After a change the page is redrawn where it was, with the focus back on this blog.
    const changed = async () => {
      const y = window.scrollY;
      await renderClientDetail(clientId, true);
      window.scrollTo(0, y);
      (document.getElementById(`change-${b.blog_id}`) || document.getElementById(`history-${b.blog_id}`))?.focus({ preventScroll: true });
    };
    if (changeBtn) changeBtn.addEventListener('click', () => statusDialog(b, moves, changed));
    const flag = b.status === 'failed' ? h('div', { class: 'bs-flag error' }, b.last_error || 'No error recorded')
      : REVIEW_FLAG[b.review_flag] ? h('div', { class: 'bs-flag' }, REVIEW_FLAG[b.review_flag]) : null;
    const when = b.status === 'scheduled' && b.scheduled_for ? `Goes live ${fmtDate(b.scheduled_for)}`
      : b.status === 'published' && b.published_at ? `Published ${fmtDate(b.published_at)}` : '';
    const sent = deliveryLine(deliveries[b.blog_id]);
    const title = b.title || '(untitled)';
    return [h('tr', {},
      h('th', { scope: 'row' }, h('div', { class: 'cell-main' },
        b.published_url ? h('a', { class: 'name', href: b.published_url, target: '_blank', rel: 'noopener noreferrer' }, title) : h('span', { class: 'name' }, title),
        h('span', { class: 'id' }, b.blog_id))),
      h('td', { 'data-label': 'Status' }, h('div', {}, h('span', { class: `pill bs-${b.status}` }, BLOG_STATUS[b.status] || b.status), flag,
        when ? h('div', { class: 'muted small' }, when) : null, sent)),
      h('td', { class: 'muted', 'data-label': 'Last change' }, h('div', {}, fmtDate(b.status_changed_at || b.created_at),
        b.status_changed_by ? h('div', { class: 'small wrap' }, b.status_changed_by) : null)),
      h('td', { class: 'muted', 'data-label': 'Legacy Sheet1 row' }, b.legacy_sheet_row ?? '—'),
      h('td', {}, h('div', { class: 'actions' }, changeBtn, historyBtn))), extra];
  });
  const blogCount = (blogs.data || []).length;
  const failed = (what, res) => (res.error ? h('div', { class: 'notice error inset', role: 'alert' }, `${what}: ${friendly(res.error)}`) : null);

  render(shell('clients', c.name, [
    h('div', { class: 'detail-head' },
      h('div', { class: 'who' }, logoBox, h('div', { class: 'who-text' },
        h('div', { class: 'who-name' }, h('h1', {}, c.name), statusPill(c.status)),
        h('div', { class: 'meta' }, h('span', { class: 'mono' }, c.client_id),
          h('a', { href: c.website_url, target: '_blank', rel: 'noopener noreferrer' }, c.website_url),
          h('span', {}, PLATFORM_LABEL[c.platform] || c.platform),
          blogCount ? h('button', { type: 'button', class: 'link-btn jump', onclick: () => {
            const target = document.getElementById('h-blogs'); target.tabIndex = -1; target.focus(); target.scrollIntoView(); } }, `Go to blogs (${blogCount})`) : null))),
      h('div', { class: 'btn-row' }, toggle, h('a', { class: 'btn btn-primary', href: `#/clients/${c.client_id}/edit` }, icon('edit'), 'Edit settings'), del)),
    c.status === 'paused' ? h('div', { class: 'notice warn' },
      'Paused: research, topic planning and generation skip this client. Its queued rows wait until it is reactivated.') : null,
    h('div', { class: 'cols' },
      h('section', { class: 'card pad', 'aria-labelledby': 'h-used' },
        h('div', {}, h('h2', { id: 'h-used' }, 'Content profile'),
          h('p', { class: 'sub' }, 'Used to research, plan and write blogs. Each field is either set here or detected by site research.')),
        h('div', { class: 'grid-2' },
          view('Niche / industry', h('div', {}, c.niche), Boolean(c.niche)),
          view('Tone of voice', h('div', {}, c.tone_of_voice), Boolean(c.tone_of_voice)),
          view('Target audience', h('div', { class: 'prewrap' }, c.target_audience), Boolean(c.target_audience)),
          view('Keywords', chipList(c.keywords || []), (c.keywords || []).length > 0, 'None set — the model chooses keywords'),
          view('Content pillars', chipList(c.content_pillars || []), (c.content_pillars || []).length > 0),
          view('Logo', h('div', {}, c.logo_path ? 'Uploaded · used on featured images' : 'URL · used on featured images'),
            Boolean(c.logo_path || c.logo_url), 'None — found on the website automatically'))),
      h('aside', { class: 'col-side' },
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-site' },
          h('h2', { id: 'h-site' }, 'Website & platform'),
          h('div', {}, h('div', { class: 'k' }, 'Research site'), h('div', { class: 'wrap' }, c.website_url)),
          h('div', {}, h('div', { class: 'k' }, 'Platform'), h('div', {}, PLATFORM_LABEL[c.platform] || c.platform)),
          h('div', {}, h('div', { class: 'k' }, 'Approved blogs go to'), h('div', {},
            c.platform === 'wordpress' && wpLogin ? `The client's WordPress site (${hostOf(wpLogin.site_url)})`
              : c.platform === 'wordpress' ? 'The test site, until a WordPress login is saved below'
                : 'Copy-paste from the Blog Library tab')),
          h('div', {}, h('div', { class: 'k' }, 'Planning queue'), h('div', {},
            `${c.min_queue ?? 'default'} waiting · ${c.max_per_day ?? 'default'} a day at most`))),
        wordpressCard(c, wpRes, () => renderClientDetail(clientId)),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-sch' },
          h('h2', { id: 'h-sch' }, 'Publishing schedule'),
          schedRes.error ? h('div', { class: 'notice error' }, friendly(schedRes.error)) : [
            h('div', { class: sch && sch.enabled ? '' : 'muted' }, describeSchedule(sch)),
            sch && sch.enabled ? h('div', {}, h('div', { class: 'k' }, 'Next slot'),
              h('div', {}, sch.next_slot_at ? fmtDate(sch.next_slot_at) : 'Shown after the next scheduled run')) : null,
            sch && sch.enabled && c.status === 'paused' ? h('div', { class: 'muted' }, 'Paused: no slots are filled until it is reactivated.') : null,
            slots.error ? h('div', { class: 'notice error', role: 'alert' }, `Could not load recent slots: ${friendly(slots.error)}`) : null,
            (slots.data || []).length ? h('div', {}, h('div', { class: 'k' }, 'Recent slots'),
              h('ul', { class: 'slot-list' }, slots.data.map((sl) => h('li', {},
                `${fmtDate(sl.slot_at)} · ${SLOT_LABEL[sl.status] || sl.status}`, sl.blog_id ? h('span', { class: 'muted mono' }, ` · ${sl.blog_id}`) : null,
                sl.note ? h('div', { class: 'muted small' }, sl.note) : null)))) : null,
          ]),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-pool' },
          h('h2', { id: 'h-pool' }, 'Internal-link pool'),
          poolRes.error ? h('div', { class: 'notice error' }, friendly(poolRes.error))
            : pool && pool.refreshed_at ? [
              h('div', {}, `${poolPages} page${poolPages === 1 ? '' : 's'} and ${poolTargets.length - poolPages} post`
                + `${poolTargets.length - poolPages === 1 ? '' : 's'} on ${pool.website_host}`),
              h('div', { class: 'muted' }, `From ${(pool.sources || []).join(', ') || 'a crawl'} · refreshed ${fmtDate(pool.refreshed_at)}`),
              pool.last_error ? h('div', { class: 'bs-flag error' }, `Last refresh failed: ${pool.last_error}`) : null,
            ]
            : h('div', { class: 'muted' }, pool && pool.last_error ? `Not built: ${pool.last_error}`
              : 'Built from the client\'s own website before its next article.')),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-last' },
          h('h2', { id: 'h-last' }, 'Last planning run'),
          c.last_planned_at ? [h('div', {}, fmtDate(c.last_planned_at)), h('div', { class: 'muted prewrap' }, c.last_result)]
            : h('div', { class: 'muted' }, 'Not planned yet.')),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-notes' },
          h('h2', { id: 'h-notes' }, 'Notes'),
          h('p', { class: `prewrap${c.notes ? '' : ' muted'}` }, c.notes || 'No notes.'))),
    h('section', { class: 'card', 'aria-labelledby': 'h-blogs' },
      h('div', { class: 'card-head' },
        h('div', {}, h('h2', { id: 'h-blogs' }, 'Blogs for this client'),
          h('p', { class: 'sub' }, 'Blog ID = client ID + plan ID, so no two clients can share a record. Old sheet rows kept for reference only.')),
        h('div', { class: 'run-cmd' },
          h('span', { class: 'k' }, 'Run topic planning for this client (drop --dry-run to queue)'),
          h('div', { class: 'cmd' }, h('span', {}, cmd), copy))),
      failed('Could not load the status rules, so statuses cannot be changed right now', flow),
      failed('Could not load what was sent to WordPress', deliveryRes),
      blogs.error ? h('div', { class: 'notice error inset' }, friendly(blogs.error))
        : h('div', { class: 'table-wrap' }, h('table', { class: 't t-blogs' },
          h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, 'Topic / Blog ID'), h('th', { scope: 'col' }, 'Status'), h('th', { scope: 'col' }, 'Last change'),
            h('th', { scope: 'col' }, 'Legacy Sheet1 row'), h('th', { scope: 'col' }, 'Actions'))),
          h('tbody', {}, blogRows.length ? blogRows
            : h('tr', {}, h('td', { colspan: COLS, class: 'empty' }, 'No blogs yet. They appear here after the first planning run.'))))))),
  ], page));
}

// ---------------------------------------------------------------------------
// WordPress publishing (TK-1527). The application password goes to the database once,
// through set_client_wordpress(), which keeps it in Supabase Vault. The panel can never
// read it back: it shows only that one is set, when, and by whom.
// ---------------------------------------------------------------------------
const WP_STATE = { draft: 'draft', pending: 'pending review', private: 'private', future: 'scheduled', publish: 'published', trash: 'in the trash', deleted: 'deleted' };
const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; } };

function deliveryLine(d) {
  if (!d) return null;
  const small = (cls, ...kids) => h('div', { class: `${cls} small` }, ...kids);
  if (d.state === 'pending') return small('muted', 'Waiting to be sent to the client\'s WordPress site');
  if (d.state === 'failed') return small('bs-flag error', `Sending to WordPress failed (attempt ${d.attempts}): ${d.last_error || 'no error recorded'}`);
  if (d.state === 'cancelled') return small('muted', `Not sent to WordPress: ${d.last_error || 'cancelled'}`);
  const what = WP_STATE[d.wp_status] || d.wp_status || 'sent';
  const label = `On the client's site: ${what}${d.wp_status === 'future' && d.wp_date ? ` for ${fmtDate(d.wp_date)}` : ''}`;
  return small('muted', d.wp_link && /^https:\/\//.test(d.wp_link)
    ? h('a', { href: d.wp_link, target: '_blank', rel: 'noopener noreferrer' }, label) : label,
  d.last_error ? h('div', { class: 'bs-flag error' }, d.last_error) : null);
}

function wordpressForm(c, login, done) {
  const url = h('input', { id: 'wp_url', 'aria-describedby': 'wp-msg', type: 'url', required: true, value: login ? login.site_url : c.website_url, autocomplete: 'off' });
  const user = h('input', { id: 'wp_user', 'aria-describedby': 'wp-msg', type: 'text', required: true, maxlength: 200, value: login ? login.username : '', autocomplete: 'off' });
  const pw = h('input', { id: 'wp_pw', 'aria-describedby': 'wp-msg', type: 'password', autocomplete: 'new-password', spellcheck: 'false',
    placeholder: login ? 'Leave blank to keep the saved password' : 'xxxx xxxx xxxx xxxx xxxx xxxx' });
  const msg = h('div', { role: 'status', id: 'wp-msg' });
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save login');
  const cancel = h('button', { type: 'button', class: 'btn' }, 'Cancel');
  cancel.addEventListener('click', done);
  const form = h('form', { class: 'wp-form', 'aria-label': 'WordPress login' },
    field('wp_url', 'WordPress site URL (https://)', url),
    field('wp_user', 'WordPress user name', user),
    field('wp_pw', 'Application password', pw,
      'In WordPress: Users → Profile → Application Passwords. Use an Author or Editor account. '
      + 'The password is stored encrypted and cannot be read back here.'),
    h('div', { class: 'btn-row' }, save, cancel), msg);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fail = (text) => msg.replaceChildren(h('div', { class: 'notice error' }, text));
    const site = url.value.trim();
    const secret = pw.value.replace(/\s/g, '');
    if (!/^https:\/\//i.test(site)) return fail('The site URL must start with https:// (the password is never sent over plain http).');
    if (!user.value.trim()) return fail('Enter the WordPress user name.');
    if (!login && !secret) return fail('Enter the application password.');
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
  const login = wpRes.data;
  const body = h('div', { class: 'stack' });
  const card = h('section', { class: 'card pad-s', 'aria-labelledby': 'h-wp' },
    h('h2', { id: 'h-wp' }, 'WordPress publishing'), body);
  const show = (node) => body.replaceChildren(node);
  const edit = (current) => { show(wordpressForm(c, current, refresh)); document.getElementById('wp_url').focus(); };
  if (wpRes.error) { show(h('div', { class: 'notice error' }, friendly(wpRes.error))); return card; }

  const removeBtn = h('button', { type: 'button', class: 'btn btn-danger' }, icon('trash'), 'Remove login');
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
      h('div', { class: 'muted' }, `Copy-paste from the Blog Library tab: automatic publishing is for WordPress clients only (this one is ${PLATFORM_LABEL[c.platform] || c.platform}).`),
      login ? [h('div', { class: 'notice warn' }, `A WordPress login for ${hostOf(login.site_url)} is saved but not used.`), removeBtn] : null));
    return card;
  }
  if (!login) {
    const setup = h('button', { type: 'button', class: 'btn btn-primary' }, icon('key'), 'Set up WordPress publishing');
    setup.addEventListener('click', () => edit(null));
    show(h('div', { class: 'stack' }, h('p', { class: 'muted' },
      'Not set up: approved blogs are published on the test site. With a login, they go to the client\'s own site as drafts (or scheduled posts), never published without approval.'), setup));
    return card;
  }
  const result = login.tested_at
    ? h('div', { class: login.test_ok ? 'notice ok' : 'notice error' },
      `${login.test_ok ? 'Connection works' : 'Connection failed'}: ${login.test_message} (${fmtDate(login.tested_at)})`)
    : h('div', { class: 'muted' }, 'Not tested yet.');
  const testBtn = h('button', { type: 'button', class: 'btn' }, icon('check'), 'Test connection');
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
  const change = h('button', { type: 'button', class: 'btn' }, icon('key'), 'Change login');
  change.addEventListener('click', () => edit(login));
  show(h('div', { class: 'stack' },
    h('div', {}, h('div', { class: 'k' }, 'Site'), h('div', { class: 'wrap' }, login.site_url)),
    h('div', {}, h('div', { class: 'k' }, 'User'), h('div', {}, login.username)),
    h('div', {}, h('div', { class: 'k' }, 'Application password'),
      h('div', {}, `Set ${fmtDate(login.set_at)}${login.set_by ? ` by ${login.set_by.replace(/^panel:/, '')}` : ''}`)),
    result,
    h('div', { class: 'btn-row' }, testBtn, change, removeBtn)));
  return card;
}

// Change a blog's status (TK-1525). The database checks the move and records who made it.
function statusDialog(b, moves, done) {
  const close = () => { dlg.close?.(); dlg.remove(); };
  const select = h('select', { id: 'mv_status' }, moves.map((m) =>
    h('option', { value: m }, m === b.status ? SAME_LABEL[m] : `${MOVE_LABEL[m] || BLOG_STATUS[m]} → ${BLOG_STATUS[m]}`)));
  const url = h('input', { id: 'mv_url', 'aria-describedby': 'mv-msg', type: 'url', placeholder: 'https://client-site.com/blog/post', value: b.published_url || '' });
  const when = h('input', { id: 'mv_when', 'aria-describedby': 'mv-msg', type: 'datetime-local' });
  const note = h('input', { id: 'mv_note', type: 'text', maxlength: 1000, placeholder: 'Optional, e.g. posted on Webflow' });
  const urlField = field('mv_url', 'Live URL', url);
  const whenField = field('mv_when', 'Goes live (your local time)', when);
  const msg = h('div', { role: 'status', id: 'mv-msg' });
  const sync = () => {
    urlField.classList.toggle('hidden', select.value !== 'published');
    whenField.classList.toggle('hidden', select.value !== 'scheduled');
  };
  select.addEventListener('change', sync);
  sync();
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save');
  const form = h('form', { class: 'status-form', 'aria-label': `Change the status of ${b.blog_id}` },
    field('mv_status', 'New status', select), urlField, whenField, field('mv_note', 'Note', note),
    msg, h('div', { class: 'btn-row' }, h('button', { type: 'button', class: 'btn', onclick: close }, 'Cancel'), save));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const to = select.value;
    const args = { p_blog_id: b.blog_id, p_status: to, p_note: note.value.trim() };
    if (to === 'published') {
      const live = url.value.trim();
      if (!/^https?:\/\/\S+$/i.test(live)) { msg.replaceChildren(h('div', { class: 'notice error' }, 'Enter the live URL of the published blog (https://…).')); return; }
      args.p_live_url = live;
    }
    if (to === 'scheduled') {
      const at = when.value ? new Date(when.value) : null;
      if (!at || Number.isNaN(at.getTime())) { msg.replaceChildren(h('div', { class: 'notice error' }, 'Pick the date and time it goes live.')); return; }
      args.p_scheduled_for = at.toISOString();
    }
    await busy(save, async () => {
      const { error } = await sb.rpc('move_blog_status', args);
      if (error) { msg.replaceChildren(h('div', { class: 'notice error' }, friendly(error))); return; }
      await done();   // redraws the page, which takes this dialog with it
      toast(`${b.blog_id}: ${BLOG_STATUS[to]}.`);
    });
  });
  const dlg = h('dialog', { class: 'ask', 'aria-labelledby': 'mv-title' },
    h('div', { class: 'ask-head' }, h('h2', { id: 'mv-title' }, 'Change status'),
      h('button', { type: 'button', class: 'btn btn-quiet btn-icon', 'aria-label': 'Close', onclick: close }, icon('close'))),
    h('div', { class: 'ask-subject' }, h('div', { class: 'cell-main' }, h('strong', {}, b.title || '(untitled)'), h('span', { class: 'muted small mono' }, b.blog_id)),
      h('span', { class: `pill bs-${b.status}` }, BLOG_STATUS[b.status] || b.status)),
    form);
  dlg.addEventListener('close', () => dlg.remove());   // Esc
  app.append(dlg);   // inside #app, so leaving the page closes it
  if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');   // jsdom (tests) has no showModal
  select.focus();
}

async function statusHistory(blogId) {
  const { data, error } = await sb.from('blog_status_history').select('from_status,to_status,changed_at,changed_by,note')
    .eq('blog_id', blogId).order('changed_at', { ascending: false }).limit(50);
  if (error) return h('div', { class: 'notice error' }, friendly(error));
  if (!data || !data.length) return h('div', { class: 'muted' }, 'No status changes recorded yet.');
  return h('ol', { class: 'history', reversed: true }, data.map((r) => h('li', {},
    `${fmtDate(r.changed_at)} · `,
    r.from_status && r.from_status !== r.to_status ? `${BLOG_STATUS[r.from_status] || r.from_status} → ` : '',
    h('strong', {}, BLOG_STATUS[r.to_status] || r.to_status), ` · ${r.changed_by || 'unknown'}`,
    r.note ? h('span', { class: 'muted' }, ` · ${r.note}`) : null)));
}

// ---------------------------------------------------------------------------
// Team members (admins)
// ---------------------------------------------------------------------------
async function renderTeam() {
  renderLoading('team', 'Team members', 'Loading…');
  const { data, error } = await sb.from('team_members').select('user_id,email,role,created_at').order('created_at');
  if (error) return renderProblem('team', 'Team members', friendly(error));
  const { data: me } = await sb.auth.getUser();
  const myId = me && me.user ? me.user.id : '';

  const email = h('input', { type: 'email', id: 'new-email', placeholder: 'teammate@company.com', required: true, 'aria-describedby': 'team-msg' });
  const role = h('select', { id: 'new-role' }, h('option', { value: 'member' }, 'Member'), h('option', { value: 'admin' }, 'Admin'));
  const add = h('button', { type: 'submit', class: 'btn btn-primary' }, icon('plus'), 'Add to team');
  const msg = h('div', { role: 'status', id: 'team-msg' });
  const form = h('form', { novalidate: true, class: 'filters', onsubmit: (e) => {
    e.preventDefault();
    if (!email.value.trim()) return msg.replaceChildren(h('div', { class: 'notice error' }, 'Enter their email.'));
    busy(add, async () => {
      const { error: e2 } = await sb.rpc('add_team_member', { p_email: email.value.trim(), p_role: role.value });
      if (e2) return msg.replaceChildren(h('div', { class: 'notice error' }, friendly(e2)));
      toast(`${email.value.trim()} added.`);
      renderTeam();
    });
  } },
  h('div', { class: 'f grow' }, h('label', { for: 'new-email' }, 'Email of an invited account'), email),
  h('div', { class: 'f' }, h('label', { for: 'new-role' }, 'Role'), role), add);

  const rows = (data || []).map((m) => {
    const sel = h('select', { 'aria-label': `Role of ${m.email}`, class: 'role-select' },
      h('option', { value: 'member', selected: m.role === 'member' }, 'Member'), h('option', { value: 'admin', selected: m.role === 'admin' }, 'Admin'));
    sel.addEventListener('change', async () => {
      const self = m.user_id === myId ? 'This is you. ' : '';
      const sure = sel.value === 'admin'
        ? await ask(`Make ${m.email} an admin?\n\nAdmins can delete clients and add, remove or change team members.`, 'Make admin', true)
        : await ask(`Make ${m.email} a member?\n\n${self}Members can no longer delete clients or manage the team.`, 'Make member', true);
      if (!sure) { sel.value = m.role; return; }
      const { error: e } = await sb.rpc('set_team_member_role', { p_user_id: m.user_id, p_role: sel.value });
      if (e) { toast(friendly(e), 'error'); sel.value = m.role; return; }
      m.role = sel.value;
      toast(`${m.email} is now ${sel.value === 'admin' ? 'an admin' : 'a member'}.`);
      if (m.user_id === myId) { state.role = undefined; route(); }
    });
    const remove = h('button', { type: 'button', class: 'link-btn danger', 'aria-label': `Remove ${m.email}` }, icon('trash'), 'Remove');
    remove.addEventListener('click', async () => {
      const self = m.user_id === myId;
      if (!await ask(`Remove ${m.email} from the team?${self ? '\n\nThis is you: you lose access straight away.' : ''}\n\nTheir Supabase account stays; delete it in the Supabase dashboard if they are leaving.`, 'Remove', true)) return;
      const { error: e } = await sb.rpc('remove_team_member', { p_user_id: m.user_id });
      if (e) return toast(friendly(e), 'error');
      toast(`${m.email} removed.`);
      if (self) { state.role = undefined; route(); } else renderTeam();
    });
    return h('tr', {}, h('th', { scope: 'row', class: 'wrap' }, m.email, m.user_id === myId ? h('span', { class: 'muted' }, ' (you)') : null),
      h('td', { 'data-label': 'Role' }, sel), h('td', { class: 'muted', 'data-label': 'Added' }, fmtDate(m.created_at)), h('td', {}, remove));
  });

  render(shell('team', 'Team members', [
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Team members'),
      h('p', {}, 'Only people on this list can see or change anything. Admins manage clients and the team; members view and edit clients.'))),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-add' },
      h('div', {}, h('h2', { id: 'h-add' }, 'Add a teammate'),
        h('p', { class: 'sub' }, 'First invite them in the Supabase dashboard (Authentication → Users → Invite user). Once the invite is sent, add their email here.')),
      form, msg),
    h('div', { class: 'card table-wrap' }, h('table', { class: 't' },
      h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'Email'), h('th', { scope: 'col' }, 'Role'),
        h('th', { scope: 'col' }, 'Added'), h('th', { scope: 'col' }, 'Actions'))),
      h('tbody', {}, rows))),
  ]));
}

boot().catch((e) => renderFatal(friendly(e)));
