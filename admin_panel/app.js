// Blog Agent Admin: the client registry.
//
// Everything here runs in the browser with the public anon key. Access is
// enforced by Supabase Row Level Security (supabase/migrations/), not by this
// file: hiding a button is convenience, the database is the gate.
//
// Data is always rendered as text (h() below); innerHTML is never used.

import { normalizeLogoUrl, normalizeSiteUrl, splitList } from './urls.js';
import { DEFAULT_ZONE, calendarWindow, editable, groupByDay, localParts, slotLabel, zonedToUtc } from './calendar.js';
import { ALERT_KIND, COUNT_COLUMNS, frequency, libraryLink, sortAlerts, total, track } from './overview.js';
import { ATTEMPT_LABEL, AUDIT_LABEL, ROLES, ROLE_HELP, ROLE_LABEL, can as hasPerm, teamMoves } from './roles.js';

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
  filters: { q: '', status: 'all', platform: '' },
  calendarWeeks: 4,
  overviewPeriod: 'week',
};
let sb = null;
const app = document.getElementById('app');
// Can the signed-in user do this? Only decides what to show: every write is checked again in Supabase.
const can = (key) => hasPerm(state.perms, key);

// ---------------------------------------------------------------------------
// Tiny DOM helpers
// ---------------------------------------------------------------------------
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
const render = (node) => { app.replaceChildren(node); window.scrollTo(0, 0); };
const go = (path) => { if (location.hash !== `#${path}`) location.hash = path; else route(); };
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '');

function toast(message, kind = 'ok') {
  document.querySelectorAll('.toast').forEach((t) => t.remove());
  const t = h('div', { class: `notice ${kind} toast`, role: kind === 'error' ? 'alert' : 'status' }, message);
  document.body.append(t);
  setTimeout(() => t.remove(), kind === 'error' ? 9000 : 4000);
}

function friendly(error) {
  if (!error) return 'Something went wrong.';
  const code = error.code || '';
  const msg = error.message || String(error);
  if (code === '23505') return 'A client with this website already exists. Search the list for it instead.';
  if (code === '23503') return 'This client has blogs on record, so it cannot be deleted. Pause it instead.';
  if (code === '23514') {
    if (/^Calendar: /.test(msg)) { const m = msg.replace(/^Calendar: /, ''); return m.charAt(0).toUpperCase() + m.slice(1); }
    if (/blog status|live URL|scheduled blog|date and time/.test(msg)) return msg.charAt(0).toUpperCase() + msg.slice(1) + '.';
    if (/^WordPress login: /.test(msg)) { const m = msg.replace(/^WordPress login: /, ''); return m.charAt(0).toUpperCase() + m.slice(1) + '.'; }
    if (/client_wordpress/.test(msg)) return 'That WordPress site URL is not allowed: use the public https:// address of the site (no IP address or localhost).';
    if (/website_url/.test(msg)) return 'That website URL is not allowed: use the public https:// address of the site (no IP address or localhost).';
    return 'One of the values is not allowed (too long, or in the wrong format).';
  }
  if (code === '22023' && /time zone/i.test(msg)) return 'Unknown time zone. Use a name like Asia/Kolkata.';
  if (code === '42501' || /row-level security|permission denied/i.test(msg)) return 'You do not have permission to do that.';
  if (/Failed to fetch|NetworkError/i.test(msg)) return 'Could not reach Supabase. Check your connection and try again.';
  return msg;
}

async function busy(button, fn) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = 'Working…';
  try { return await fn(); } finally { button.disabled = false; button.textContent = label; }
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
    if (event === 'SIGNED_OUT') { state.role = undefined; state.perms = new Set(); state.email = ''; }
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
  // Asked on every page: a role change or deactivation shows on the next click, not the next sign-in.
  const { data: access, error } = await sb.rpc('my_access');
  if (error) return renderFatal(friendly(error));
  state.role = (access && access.role) || null;
  state.perms = new Set((access && access.permissions) || []);
  state.deactivated = Boolean(access && access.deactivated);
  if (!state.role) return renderNotOnTeam();
  if (!location.hash.startsWith('#/')) history.replaceState(null, '', `${location.pathname}${location.search}#/clients`);

  const path = currentPath();
  let m;
  if (path === '/clients') return renderClientList();
  if (path === '/clients/new') return can('clients.write') ? renderClientForm(null) : go('/clients');
  if ((m = path.match(/^\/clients\/(CL-\d{4,})\/edit$/))) return can('clients.write') ? renderClientForm(m[1]) : go(`/clients/${m[1]}`);
  if ((m = path.match(/^\/clients\/(CL-\d{4,})$/))) return renderClientDetail(m[1]);
  if (path === '/overview') return renderOverview();
  if (path === '/calendar') return renderCalendar('');
  if ((m = path.match(/^\/calendar\/(CL-\d{4,})$/))) return renderCalendar(m[1]);
  if (path === '/team') return can('users.manage') ? renderTeam() : go('/clients');
  return go('/clients');
}

// ---------------------------------------------------------------------------
// Sign in
// ---------------------------------------------------------------------------
function authCard(title, body) {
  return h('div', { class: 'auth' }, h('main', { class: 'auth-card' },
    h('div', { class: 'brand', style: 'padding:0' }, h('div', { class: 'brand-mark', 'aria-hidden': 'true' }, 'B'), 'Blog Agent Admin'),
    h('div', {}, h('h1', {}, title)),
    body));
}

function renderLogin() {
  const email = h('input', { type: 'email', id: 'email', autocomplete: 'username', placeholder: 'you@company.com', required: true });
  const password = h('input', { type: 'password', id: 'password', autocomplete: 'current-password', required: true });
  const msg = h('div', { role: 'status' });
  if (state.linkError) msg.replaceChildren(h('div', { class: 'notice error' }, `${state.linkError}. Ask for a new link.`));
  const show = (text, kind = 'info') => msg.replaceChildren(h('div', { class: `notice ${kind}` }, text));
  const redirectTo = `${location.origin}${location.pathname}`;
  const sent = 'If that email belongs to a team account, a link is on its way. It works once and expires soon.';

  const signIn = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Sign in');
  const magic = h('button', { type: 'button', class: 'btn' }, 'Email me a magic link');
  const forgot = h('button', { type: 'button', class: 'link-btn' }, 'Forgot password?');

  const form = h('form', {
    class: 'auth-form', style: 'display:flex;flex-direction:column;gap:20px', novalidate: true,
    onsubmit: (e) => {
      e.preventDefault();
      if (!email.value || !password.value) return show('Enter your work email and password.', 'error');
      busy(signIn, async () => {
        const { error } = await sb.auth.signInWithPassword({ email: email.value.trim(), password: password.value });
        if (error) show(/invalid/i.test(error.message) ? 'Email or password is wrong.' : friendly(error), 'error');
      });
    },
  },
  h('label', { class: 'f', for: 'email' }, 'Work email', email),
  h('label', { class: 'f', for: 'password' }, 'Password', password),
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
    msg, form, magic, h('div', {}, forgot),
    h('div', { class: 'notice info' }, 'Supabase Auth signs you in; your account must also be on the team list. ',
      'Row Level Security blocks every table for anyone else, including direct API calls.'),
  ]));
  email.focus();
}

function renderSetPassword() {
  const pw = h('input', { type: 'password', id: 'pw', autocomplete: 'new-password', minlength: MIN_PASSWORD, required: true });
  const pw2 = h('input', { type: 'password', id: 'pw2', autocomplete: 'new-password', required: true });
  const msg = h('div', { role: 'status' });
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save password');
  const form = h('form', {
    style: 'display:flex;flex-direction:column;gap:20px', novalidate: true,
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
  h('label', { class: 'f', for: 'pw' }, 'New password', pw, h('span', { class: 'hint' }, `At least ${MIN_PASSWORD} characters.`)),
  h('label', { class: 'f', for: 'pw2' }, 'Repeat it', pw2),
  save);
  render(authCard('Set your password', [h('p', {}, `Signed in as ${state.email}. Choose a password for next time.`), msg, form]));
  pw.focus();
}

function renderNotOnTeam() {
  render(authCard('No access', [
    h('p', {}, state.deactivated
      ? `${state.email} is signed in, but its access to the panel was switched off by an admin, so no data is shown.`
      : `${state.email} is signed in but is not on the team list, so no data is shown.`),
    h('p', {}, state.deactivated ? 'Ask an admin to reactivate you under Team members.' : 'Ask an admin to add you under Team members.'),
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
function shell(active, content, { narrow = false } = {}) {
  const link = (path, label, key) => h('a', { href: `#${path}`, 'aria-current': active === key ? 'page' : null }, label);
  return h('div', { class: 'shell' },
    h('nav', { class: 'nav', 'aria-label': 'Main' },
      h('div', { class: 'brand' }, h('div', { class: 'brand-mark', 'aria-hidden': 'true' }, 'B'), 'Blog Agent Admin'),
      link('/overview', 'Overview', 'overview'),
      link('/clients', 'Clients', 'clients'),
      link('/calendar', 'Content calendar', 'calendar'),
      h('span', { class: 'nav-off' }, 'Blogs ', h('small', {}, '· coming next')),
      can('users.manage') ? link('/team', 'Team members', 'team') : null,
      h('div', { class: 'nav-foot' },
        h('span', {}, 'Signed in as'), h('strong', {}, state.email),
        h('span', {}, 'Role: ', h('strong', { 'data-role': state.role }, ROLE_LABEL[state.role] || state.role)),
        h('button', { type: 'button', onclick: () => sb.auth.signOut() }, 'Sign out'))),
    h('main', { class: `main${narrow ? ' narrow' : ''}` }, content));
}

const statusPill = (status) => h('span', { class: `pill ${status}` }, status === 'active' ? 'Active' : 'Paused');
const platformPill = (p) => h('span', { class: 'pill' }, PLATFORM_LABEL[p] || p);

async function setStatus(client, status) {
  const verb = status === 'paused' ? 'Pause' : 'Reactivate';
  const note = status === 'paused'
    ? 'Research, topic planning and generation skip it until it is reactivated. Its queued rows wait.'
    : 'It is researched and generated again from the next run.';
  if (!window.confirm(`${verb} ${client.name} (${client.client_id})?\n\n${note}`)) return false;
  const { error } = await sb.from('clients').update({ status }).eq('client_id', client.client_id);
  if (error) { toast(friendly(error), 'error'); return false; }
  toast(`${client.name} is ${status === 'paused' ? 'paused' : 'active again'}.`);
  return true;
}

// ---------------------------------------------------------------------------
// Client list
// ---------------------------------------------------------------------------
async function renderClientList() {
  render(shell('clients', h('p', { class: 'muted' }, 'Loading clients…')));
  const { data, error } = await sb.from('clients')
    .select('client_id,name,website_url,platform,niche,status').order('client_id');
  if (error) return render(shell('clients', h('div', { class: 'notice error' }, friendly(error))));
  const clients = data || [];
  const f = state.filters;

  const tbody = h('tbody');
  const count = h('p', { class: 'hint', style: 'margin:0', role: 'status' });
  const statusButtons = [['all', 'All'], ['active', 'Active'], ['paused', 'Paused']].map(([v, label]) =>
    h('button', { type: 'button', 'aria-pressed': String(f.status === v), onclick: () => { f.status = v; refresh(); } }, label));
  const search = h('input', { type: 'search', id: 'q', value: f.q, placeholder: 'Name, URL, niche or client ID',
    oninput: (e) => { f.q = e.target.value; refresh(); } });
  const platform = h('select', { id: 'platform', onchange: (e) => { f.platform = e.target.value; refresh(); } },
    h('option', { value: '' }, 'All platforms'),
    PLATFORMS.map(([v, label]) => h('option', { value: v, selected: f.platform === v }, label)));

  function refresh() {
    statusButtons.forEach((b, i) => b.setAttribute('aria-pressed', String(['all', 'active', 'paused'][i] === f.status)));
    const q = f.q.trim().toLowerCase();
    const shown = clients.filter((c) => (f.status === 'all' || c.status === f.status)
      && (!f.platform || c.platform === f.platform)
      && (!q || [c.name, c.website_url, c.niche, c.client_id].some((v) => (v || '').toLowerCase().includes(q))));
    tbody.replaceChildren(...shown.map((c) => {
      const toggle = h('button', { type: 'button', class: `link-btn ${c.status === 'active' ? 'warn' : 'ok'}` },
        c.status === 'active' ? 'Pause' : 'Reactivate');
      toggle.addEventListener('click', async () => {
        const next = c.status === 'active' ? 'paused' : 'active';
        if (await setStatus(c, next)) {
          c.status = next;
          refresh();
        }
      });
      return h('tr', {},
        h('th', { scope: 'row' }, h('div', { style: 'display:flex;flex-direction:column;gap:2px' },
          h('a', { class: 'name', href: `#/clients/${c.client_id}` }, c.name), h('span', { class: 'id' }, c.client_id))),
        h('td', { class: 'muted', style: 'overflow-wrap:anywhere' }, c.website_url),
        h('td', {}, platformPill(c.platform)),
        h('td', {}, c.niche || h('span', { class: 'muted' }, 'Auto-detected')),
        h('td', {}, statusPill(c.status)),
        h('td', {}, can('clients.write')
          ? h('div', { class: 'actions' }, h('a', { href: `#/clients/${c.client_id}/edit`, style: 'font-size:13px' }, 'Edit'), toggle)
          : h('a', { href: `#/clients/${c.client_id}`, style: 'font-size:13px' }, 'View')));
    }));
    if (!shown.length) {
      tbody.append(h('tr', {}, h('td', { colspan: 6, class: 'empty' },
        clients.length ? 'No client matches these filters.' : 'No clients yet. Add the first one.')));
    }
    count.textContent = `Showing ${shown.length} of ${clients.length} client${clients.length === 1 ? '' : 's'}`;
  }

  render(shell('clients', [
    h('div', { class: 'page-head' },
      h('div', {}, h('h1', {}, 'Clients'),
        h('p', {}, 'Central registry. Research, topic planning and generation read their settings from here. Paused clients are skipped.')),
      can('clients.write') ? h('a', { class: 'btn btn-primary', href: '#/clients/new' }, '+ Add client') : null),
    h('div', { class: 'filters' },
      h('label', { class: 'filter grow', for: 'q' }, 'Search', search),
      h('div', { class: 'filter', role: 'group', 'aria-label': 'Status' }, 'Status', h('div', { class: 'seg' }, statusButtons)),
      h('label', { class: 'filter', for: 'platform' }, 'Platform', platform)),
    h('div', { class: 'card table-wrap' }, h('table', { class: 't', style: 'min-width:860px' },
      h('thead', {}, h('tr', {},
        h('th', { scope: 'col', style: 'width:26%' }, 'Client'), h('th', { scope: 'col', style: 'width:22%' }, 'Website'),
        h('th', { scope: 'col', style: 'width:13%' }, 'Platform'), h('th', { scope: 'col', style: 'width:17%' }, 'Niche'),
        h('th', { scope: 'col', style: 'width:10%' }, 'Status'), h('th', { scope: 'col', style: 'width:12%' }, 'Actions'))),
      tbody)),
    count,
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
  let c = {
    name: '', website_url: '', platform: 'wordpress', status: 'active', niche: '', tone_of_voice: '',
    target_audience: '', keywords: [], content_pillars: [], logo_url: '', logo_path: '', notes: '',
    min_queue: null, max_per_day: null,
  };
  if (editing) {
    render(shell('clients', h('p', { class: 'muted' }, 'Loading…'), { narrow: true }));
    const { data, error } = await sb.from('clients').select('*').eq('client_id', clientId).maybeSingle();
    if (error || !data) return render(shell('clients', h('div', { class: 'notice error' }, error ? friendly(error) : `${clientId} was not found.`)));
    c = data;
  }
  let sched = null;
  if (editing) {
    const { data: row, error: sErr } = await sb.from('client_schedules').select('*').eq('client_id', clientId).maybeSingle();
    if (sErr) return render(shell('clients', h('div', { class: 'notice error' }, friendly(sErr))));
    sched = row;
  }

  const field = (id, label, input, hint) => h('label', { class: 'f', for: id }, label, input,
    hint ? h('span', { class: 'hint' }, hint) : null, h('span', { class: 'err', id: `${id}-err` }));
  const name = h('input', { type: 'text', id: 'name', value: c.name, maxlength: 200, placeholder: 'e.g. POSH Workplace', required: true });
  const url = h('input', { type: 'url', id: 'website_url', value: c.website_url, maxlength: 500, placeholder: 'https://example.com', required: true });
  const urlHint = h('span', { class: 'hint' }, 'Saved as https://, lower-case host, no trailing slash. Crawled with SSRF protection (TK-1508).');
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
  const pillarInput = h('input', { type: 'text', id: 'pillars', placeholder: 'Add a pillar and press Enter', maxlength: 150 });
  const drawPillars = () => pillarChips.replaceChildren(...pillars.map((p, i) => h('span', { class: 'chip' }, p,
    h('button', { type: 'button', 'aria-label': `Remove pillar ${p}`, onclick: () => { pillars.splice(i, 1); drawPillars(); } }, '×'))));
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

  const radios = (nameAttr, options, current, kinds = {}) => h('div', { class: 'choices' }, options.map(([v, label, extra]) =>
    h('label', { class: `choice ${kinds[v] || ''}` }, h('input', { type: 'radio', name: nameAttr, value: v, checked: current === v }), label,
      extra ? h('span', { class: 'hint' }, extra) : null)));
  const platformGroup = radios('platform', PLATFORMS, c.platform);
  const statusGroup = radios('status', [['active', 'Active'], ['paused', 'Paused', '— skipped by research and generation']], c.status,
    { active: 'ok', paused: 'warn' });

  // Logo
  let pendingFile = null;
  let removeLogo = false;
  const logoBox = h('div', { class: 'logo-box' }, 'Logo');
  const showLogo = (src) => logoBox.replaceChildren(src ? logoImg(src, 'Client logo') : 'Logo');
  const fileInput = h('input', { type: 'file', accept: Object.keys(LOGO_TYPES).join(','), class: 'sr-only', id: 'logo-file' });
  const logoUrl = h('input', { type: 'url', id: 'logo_url', value: c.logo_url, placeholder: 'https://example.com/logo.png' });
  const removeBtn = h('button', { type: 'button', class: 'link-btn warn' }, 'Remove uploaded logo');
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
  const schedFields = h('div', { style: 'display:flex;flex-direction:column;gap:18px' },
    h('div', { class: 'grid-2' },
      h('fieldset', {}, h('legend', {}, 'Frequency'), periodGroup),
      field('sched_count', 'Blogs per period', schedCount)),
    h('fieldset', {}, h('legend', {}, 'Preferred days'), dayBoxes,
      h('span', { class: 'hint' }, 'Weekly: pick as many days as blogs. Monthly: blogs are spread over the chosen weekdays. None = spread evenly.'),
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
  const form = h('form', { novalidate: true, style: 'display:flex;flex-direction:column;gap:24px', onsubmit: (e) => { e.preventDefault(); submit(); } },
    h('section', { class: 'card pad', 'aria-labelledby': 'h-basics' },
      h('h2', { id: 'h-basics' }, 'Basics'),
      h('div', { class: 'grid-2' },
        field('name', 'Client name', name),
        h('label', { class: 'f', for: 'website_url' }, 'Website URL (research site)', url, urlHint, h('span', { class: 'err', id: 'website_url-err' }))),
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
      h('label', { class: 'f', for: 'pillars' }, 'Content pillars', pillarChips, pillarInput,
        h('span', { class: 'hint' }, 'Each pillar becomes a topic-planning theme. Up to 12.'), h('span', { class: 'err', id: 'pillars-err' }))),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-brand' },
      h('h2', { id: 'h-brand' }, 'Branding & notes'),
      h('div', { class: 'logo-row' }, logoBox,
        h('div', { class: 'logo-side' },
          h('div', { class: 'btn-row' },
            h('label', { class: 'btn', for: 'logo-file', tabindex: 0, onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); } } }, 'Upload logo'),
            fileInput, removeBtn),
          field('logo_url', '…or logo URL', logoUrl, 'Used on featured images (TK-1504). An uploaded logo is used before the URL. PNG, JPEG or WebP.'))),
      field('notes', 'Notes', notes)),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-sched' },
      h('div', {}, h('h2', { id: 'h-sched' }, 'Publishing schedule'),
        h('p', { class: 'sub' }, 'With a schedule, the next four weeks of blogs appear in the content calendar and one topic is generated at each planned time. Without one, topics are generated as soon as they are queued. Changing these rules plans the calendar again from the next scheduler run; blogs the team moved or changed there are kept.')),
      h('label', { class: 'choice', for: 'sched_enabled', style: 'align-self:flex-start' }, schedOn, 'Publish on a schedule'),
      schedFields),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-plan' },
      h('div', {}, h('h2', { id: 'h-plan' }, 'Planning queue (optional)'),
        h('p', { class: 'sub' }, 'Blank uses the pipeline defaults (TOPIC_PLANNER_MIN_QUEUE / TOPIC_PLANNER_MAX_PER_DAY). With a schedule, topics are planned ahead for the next four weeks of slots.')),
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

  render(shell('clients', [
    h('div', {},
      h('a', { class: 'back', href: editing ? `#/clients/${clientId}` : '#/clients' }, editing ? `← ${c.name}` : '← Clients'),
      h('div', { class: 'page-head', style: 'margin-top:8px' }, h('div', {},
        h('h1', {}, editing ? 'Edit client' : 'Add client'),
        h('p', {}, editing ? `${clientId} · the ID never changes.` : 'A stable client ID is assigned on save. No code or .env changes needed.')))),
    form,
  ], { narrow: true }));
  name.focus();
}

// ---------------------------------------------------------------------------
// Client detail
// ---------------------------------------------------------------------------
async function renderClientDetail(clientId) {
  render(shell('clients', h('p', { class: 'muted' }, 'Loading…')));
  const [{ data: c, error }, blogs, schedRes, slots, flow, poolRes, wpRes, deliveryRes, alertRes] = await Promise.all([
    sb.from('clients').select('*').eq('client_id', clientId).maybeSingle(),
    sb.from('blogs').select('blog_id,title,status,legacy_sheet_row,published_url,library_row_url,created_at,status_changed_at,'
      + 'status_changed_by,scheduled_for,published_at,review_flag,last_error')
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
  ]);
  // Admins read the login itself; everyone else only whether one is saved.
  const wpLogin = can('credentials.manage') ? wpRes.data : (wpRes.data === true ? { site_url: '' } : null);
  const deliveries = Object.fromEntries((deliveryRes.data || []).map((d) => [d.blog_id, d]));
  const pool = poolRes.data;
  const poolTargets = (pool && pool.targets) || [];
  const poolPages = poolTargets.filter((t) => t.kind === 'page').length;
  const sch = schedRes.data;
  if (error || !c) return render(shell('clients', h('div', { class: 'notice error' }, error ? friendly(error) : `${clientId} was not found.`)));

  const badge = (fromRegistry) => h('span', { class: `badge ${fromRegistry ? 'registry' : 'auto'}` }, fromRegistry ? 'Registry' : 'Auto-detected');
  const view = (label, value, fromRegistry, blankText = 'Blank — uses site research (TK-1502)') => h('div', { class: 'field-view' },
    h('div', { class: 'label' }, label, badge(fromRegistry)),
    fromRegistry ? value : h('div', { class: 'muted' }, blankText));
  const chipList = (items) => h('div', { class: 'chips' }, items.map((t) => h('span', { class: 'chip' }, t)));

  const logoBox = h('div', { class: 'logo-box sm' }, 'Logo');
  logoSrc(c).then((src) => { if (src) logoBox.replaceChildren(logoImg(src, `${c.name} logo`)); });

  const toggle = can('clients.write') ? h('button', { type: 'button', class: `btn ${c.status === 'active' ? 'btn-warn' : 'btn-ok'}` },
    c.status === 'active' ? 'Pause client' : 'Reactivate client') : null;
  if (toggle) {
    toggle.addEventListener('click', async () => {
      if (await setStatus(c, c.status === 'active' ? 'paused' : 'active')) renderClientDetail(clientId);
    });
  }
  const del = state.role === 'admin' ? h('button', { type: 'button', class: 'btn btn-danger' }, 'Delete') : null;
  if (del) {
    del.addEventListener('click', async () => {
      if (!window.confirm(`Delete ${c.name} (${c.client_id}) for good?\n\nOnly clients with no blogs can be deleted; otherwise pause it.`)) return;
      const { error: e } = await sb.from('clients').delete().eq('client_id', c.client_id);
      if (e) return toast(friendly(e), 'error');
      if (c.logo_path) await sb.storage.from(LOGO_BUCKET).remove([c.logo_path]);
      toast(`${c.name} deleted.`);
      go('/clients');
    });
  }

  const cmd = `python src/runner.py --plan-topics --client ${c.client_id} --dry-run`;
  const copy = h('button', { type: 'button', class: 'btn', style: 'min-height:36px;padding:0 12px' }, 'Copy');
  copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(cmd); toast('Command copied.'); } catch { toast('Select the command and copy it.', 'error'); }
  });

  const transitions = flow.data || [];
  const COLS = 6;
  const blogRows = (blogs.data || []).flatMap((b) => {
    const moves = teamMoves(b.status, transitions, state.perms);
    const extra = h('tr', { class: 'hidden' }, h('td', { colspan: COLS }));
    const panel = extra.firstChild;
    const open = (node) => { panel.replaceChildren(node); extra.classList.remove('hidden'); };
    const changeBtn = moves.length ? h('button', { type: 'button', class: 'link-btn' }, 'Change status') : null;
    if (changeBtn) changeBtn.addEventListener('click', () => open(statusForm(b, moves, () => renderClientDetail(clientId))));
    const historyBtn = h('button', { type: 'button', class: 'link-btn' }, 'History');
    historyBtn.addEventListener('click', async () => open(await statusHistory(b.blog_id)));
    const flag = b.status === 'failed' ? h('div', { class: 'bs-flag error' }, b.last_error || 'No error recorded')
      : REVIEW_FLAG[b.review_flag] ? h('div', { class: 'bs-flag' }, REVIEW_FLAG[b.review_flag]) : null;
    const when = b.status === 'scheduled' && b.scheduled_for ? `Goes live ${fmtDate(b.scheduled_for)}`
      : b.status === 'published' && b.published_at ? `Published ${fmtDate(b.published_at)}` : '';
    const sent = deliveryLine(deliveries[b.blog_id]);
    return [h('tr', {},
      h('th', { scope: 'row', class: 'mono', style: 'font-weight:500;overflow-wrap:anywhere' }, b.blog_id),
      h('td', {}, b.published_url ? h('a', { href: b.published_url, target: '_blank', rel: 'noopener noreferrer' }, b.title || '(untitled)') : (b.title || '(untitled)')),
      h('td', {}, h('span', { class: `pill bs-${b.status}` }, BLOG_STATUS[b.status] || b.status), flag,
        when ? h('div', { class: 'muted', style: 'font-size:12px;margin-top:4px' }, when) : null, sent),
      h('td', { class: 'muted', style: 'font-size:13px' }, fmtDate(b.status_changed_at || b.created_at),
        b.status_changed_by ? h('div', { style: 'overflow-wrap:anywhere' }, b.status_changed_by) : null),
      h('td', {}, blogLinks(b)),
      h('td', {}, h('div', { style: 'display:flex;gap:12px;flex-wrap:wrap' }, changeBtn, historyBtn))), extra];
  });

  render(shell('clients', [
    h('a', { class: 'back', href: '#/clients' }, '← Clients'),
    h('div', { class: 'detail-head' },
      h('div', { class: 'who' }, logoBox, h('div', { style: 'min-width:0' },
        h('div', { style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' }, h('h1', {}, c.name), statusPill(c.status)),
        h('div', { class: 'meta' }, h('span', { class: 'mono' }, c.client_id),
          h('a', { href: c.website_url, target: '_blank', rel: 'noopener noreferrer' }, c.website_url),
          h('span', {}, PLATFORM_LABEL[c.platform] || c.platform)))),
      h('div', { class: 'btn-row' }, toggle,
        can('clients.write') ? h('a', { class: 'btn btn-primary', href: `#/clients/${c.client_id}/edit` }, 'Edit settings') : null, del)),
    c.status === 'paused' ? h('div', { class: 'notice warn' },
      'Paused: research, topic planning and generation skip this client. Its queued rows wait until it is reactivated.') : null,
    (alertRes.data || []).length ? alertsCard(alertRes.data, { clientId, reload: () => renderClientDetail(clientId) }) : null,
    h('div', { class: 'cols' },
      h('section', { class: 'card pad col-main', 'aria-labelledby': 'h-used' },
        h('div', {}, h('h2', { id: 'h-used' }, 'Content profile used by the pipeline'),
          h('p', { class: 'sub' }, 'Each field shows where the pipeline gets it: set here, or detected by site research.')),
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
          h('h2', { id: 'h-site', style: 'font-size:15px' }, 'Website & platform'),
          h('div', {}, h('div', { class: 'k' }, 'Research site'), h('div', { style: 'overflow-wrap:anywhere' }, c.website_url)),
          h('div', {}, h('div', { class: 'k' }, 'Platform'), h('div', {}, PLATFORM_LABEL[c.platform] || c.platform)),
          h('div', {}, h('div', { class: 'k' }, 'Approved blogs go to'), h('div', {},
            c.platform === 'wordpress' && wpLogin ? (wpLogin.site_url ? `The client's WordPress site (${hostOf(wpLogin.site_url)})` : 'The client\'s WordPress site')
              : c.platform === 'wordpress' ? 'The test site, until a WordPress login is saved below'
                : 'Copy-paste from the Blog Library tab')),
          h('div', {}, h('div', { class: 'k' }, 'Planning queue'), h('div', {},
            `${c.min_queue ?? 'default'} waiting · ${c.max_per_day ?? 'default'} a day at most`))),
        can('credentials.manage') ? wordpressCard(c, wpRes, () => renderClientDetail(clientId)) : null,
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-sch' },
          h('h2', { id: 'h-sch', style: 'font-size:15px' }, 'Publishing schedule'),
          schedRes.error ? h('div', { class: 'notice error' }, friendly(schedRes.error)) : [
            h('div', { class: sch && sch.enabled ? '' : 'muted' }, describeSchedule(sch)),
            sch && sch.enabled ? h('div', {}, h('div', { class: 'k' }, 'Next slot'),
              h('div', {}, sch.next_slot_at ? fmtDate(sch.next_slot_at) : 'Shown after the next scheduler run')) : null,
            sch && sch.enabled && c.status === 'paused' ? h('div', { class: 'muted' }, 'Paused: no slots are filled until it is reactivated.') : null,
            sch && sch.enabled ? h('a', { href: `#/calendar/${c.client_id}` }, 'Open in the content calendar') : null,
            (slots.data || []).length ? h('div', {}, h('div', { class: 'k' }, 'Recent slots'),
              h('ul', { class: 'slot-list', style: 'margin:4px 0 0;padding-left:18px' }, slots.data.map((sl) => h('li', {},
                `${fmtDate(sl.slot_at)} · ${SLOT_LABEL[sl.status] || sl.status}`, sl.blog_id ? h('span', { class: 'muted mono' }, ` · ${sl.blog_id}`) : null,
                sl.note ? h('div', { class: 'muted', style: 'font-size:12px' }, sl.note) : null)))) : null,
          ]),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-pool' },
          h('h2', { id: 'h-pool', style: 'font-size:15px' }, 'Internal-link pool'),
          poolRes.error ? h('div', { class: 'notice error' }, friendly(poolRes.error))
            : pool && pool.refreshed_at ? [
              h('div', {}, `${poolPages} page${poolPages === 1 ? '' : 's'} and ${poolTargets.length - poolPages} post`
                + `${poolTargets.length - poolPages === 1 ? '' : 's'} on ${pool.website_host}`),
              h('div', { class: 'muted' }, `From ${(pool.sources || []).join(', ') || 'a crawl'} · refreshed ${fmtDate(pool.refreshed_at)}`),
              pool.last_error ? h('div', { class: 'bs-flag error' }, `Last refresh failed: ${pool.last_error}`) : null,
            ]
            : h('div', { class: 'muted' }, pool && pool.last_error ? `Not built: ${pool.last_error}`
              : 'Built from the client\'s own website before its next article (or run --refresh-link-pools).')),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-last' },
          h('h2', { id: 'h-last', style: 'font-size:15px' }, 'Last planning run'),
          c.last_planned_at ? [h('div', {}, fmtDate(c.last_planned_at)), h('div', { class: 'muted prewrap' }, c.last_result)]
            : h('div', { class: 'muted' }, 'Not planned yet.')),
        h('section', { class: 'card pad-s', 'aria-labelledby': 'h-notes' },
          h('h2', { id: 'h-notes', style: 'font-size:15px' }, 'Notes'),
          h('p', { class: `prewrap${c.notes ? '' : ' muted'}`, style: 'margin:0' }, c.notes || 'No notes.')))),
    h('section', { class: 'card', 'aria-labelledby': 'h-blogs' },
      h('div', { class: 'card-head' },
        h('div', {}, h('h2', { id: 'h-blogs' }, 'Blogs for this client'),
          h('p', { class: 'sub' }, 'Blog ID = client ID + plan ID, so no two clients can share a record. Links open the blog\'s '
            + 'row in the Blog_Library tab and its live page.')),
        h('div', { style: 'display:flex;flex-direction:column;gap:6px;max-width:100%' },
          h('span', { class: 'k' }, 'Run topic planning for this client (drop --dry-run to queue)'),
          h('div', { class: 'cmd' }, h('span', {}, cmd), copy))),
      blogs.error ? h('div', { class: 'notice error', style: 'margin:16px' }, friendly(blogs.error))
        : h('div', { class: 'table-wrap' }, h('table', { class: 't', style: 'min-width:960px' },
          h('thead', {}, h('tr', {},
            h('th', { scope: 'col', style: 'width:22%' }, 'Blog ID'), h('th', { scope: 'col', style: 'width:28%' }, 'Topic'),
            h('th', { scope: 'col', style: 'width:15%' }, 'Status'), h('th', { scope: 'col', style: 'width:15%' }, 'Last change'),
            h('th', { scope: 'col', style: 'width:8%' }, 'Links'), h('th', { scope: 'col', style: 'width:12%' }, 'Actions'))),
          h('tbody', {}, blogRows.length ? blogRows
            : h('tr', {}, h('td', { colspan: COLS, class: 'empty' }, 'No blogs yet. They appear here after the first planning run.')))))),
  ]));
}

function blogLinks(b) {
  const lib = libraryLink(b.library_row_url);
  const live = /^https?:\/\/\S+$/.test(b.published_url || '') ? b.published_url : '';
  const links = [
    lib ? h('a', { href: lib, target: '_blank', rel: 'noopener noreferrer' }, 'Library row') : null,
    live ? h('a', { href: live, target: '_blank', rel: 'noopener noreferrer' }, 'Live page') : null,
  ].filter(Boolean);
  return h('div', { class: 'blog-links' }, links.length ? links : h('span', { class: 'muted' }, 'After the next library sync'),
    b.legacy_sheet_row ? h('div', { class: 'muted', style: 'font-size:12px' }, `Old Sheet1 row ${b.legacy_sheet_row}`) : null);
}

// ---------------------------------------------------------------------------
// Overview and alerts (TK-1529). The counts and on track / behind come from client_overview()
// in Supabase, the same numbers the pipeline's alert pass (src/alerts.py) checks. Alerts are the
// notifications that pass writes; the team can only mark them read (mark_notifications_read).
// ---------------------------------------------------------------------------
const ALERT_COLUMNS = 'id,client_id,blog_id,kind,title,message,created_at,sent_at,times_sent,read_at,read_by';

function alertsCard(list, { clientId = '', names = new Map(), reload }) {
  const alerts = sortAlerts(list);
  const unread = alerts.filter((a) => !a.read_at).length;
  const markAll = unread && can('clients.write') ? h('button', { type: 'button', class: 'btn btn-s', id: 'alerts_read_all' }, 'Mark all read') : null;
  if (markAll) {
    markAll.addEventListener('click', () => busy(markAll, async () => {
      const { error } = await sb.rpc('mark_notifications_read', clientId ? { p_client_id: clientId } : {});
      if (error) return toast(friendly(error), 'error');
      toast('Alerts marked read.');
      reload();
    }));
  }
  const item = (a) => {
    const read = a.read_at || !can('clients.write') ? null : h('button', { type: 'button', class: 'link-btn' }, 'Mark read');
    if (read) {
      read.addEventListener('click', () => busy(read, async () => {
        const { error } = await sb.rpc('mark_notifications_read', { p_ids: [a.id] });
        if (error) return toast(friendly(error), 'error');
        reload();
      }));
    }
    const who = a.client_id && !clientId
      ? h('a', { href: `#/clients/${a.client_id}` }, names.get(a.client_id) || a.client_id) : null;
    return h('li', { class: `alert-item${a.read_at ? ' read' : ''}`, 'data-alert': a.id },
      h('div', { class: 'alert-top' },
        h('span', { class: `pill al-${a.kind}` }, ALERT_KIND[a.kind] || a.kind), who,
        a.blog_id ? h('span', { class: 'mono muted', style: 'font-size:12px;overflow-wrap:anywhere' }, a.blog_id) : null),
      h('div', { class: 'alert-msg' }, a.message),
      h('div', { class: 'muted', style: 'font-size:12px;display:flex;gap:12px;flex-wrap:wrap;align-items:center' },
        `Raised ${fmtDate(a.created_at)}`,
        a.times_sent ? `Posted to Discord ${a.times_sent === 1 ? 'once' : `${a.times_sent} times`}` : 'Not posted to Discord yet',
        a.read_at ? `Read by ${(a.read_by || '').replace(/^panel:/, '')}` : (read || 'Unread')));
  };
  return h('section', { class: 'card', 'aria-labelledby': 'h-alerts' },
    h('div', { class: 'card-head' },
      h('div', {}, h('h2', { id: 'h-alerts' }, unread ? `Alerts · ${unread} unread` : 'Alerts'),
        h('p', { class: 'sub' }, 'Open issues the pipeline found and posted to Discord. Each is posted once, and again only '
          + 'after a while if it lasts; it disappears here when the issue is fixed.')),
      markAll),
    alerts.length ? h('ul', { class: 'alert-list' }, alerts.map(item))
      : h('p', { class: 'empty', style: 'margin:0' }, 'No open alerts.'));
}

async function renderOverview() {
  render(shell('overview', h('p', { class: 'muted' }, 'Loading the overview…')));
  const period = state.overviewPeriod;
  const [ovRes, alertRes] = await Promise.all([
    sb.rpc('client_overview', { p_period: period }),
    can('alerts.view')
      ? sb.from('notifications').select(ALERT_COLUMNS).is('resolved_at', null).order('created_at', { ascending: false }).limit(100)
      : Promise.resolve({ data: null, error: null }),
  ]);
  const failed = [ovRes, alertRes].find((r) => r.error);
  if (failed) return render(shell('overview', h('div', { class: 'notice error' }, friendly(failed.error))));
  const rows = ovRes.data || [];
  const names = new Map(rows.map((r) => [r.client_id, r.name]));
  const reload = () => renderOverview();
  const periodButtons = [['week', 'This week'], ['month', 'This month']].map(([p, label]) => h('button', {
    type: 'button', 'aria-pressed': String(p === period), onclick: () => { state.overviewPeriod = p; reload(); } }, label));
  const behind = rows.filter((r) => r.on_track === 'behind').length;
  const small = (cls, ...kids) => h('div', { class: cls, style: 'font-size:12px' }, ...kids);

  const row = (r) => {
    const t = track(r);
    return h('tr', { 'data-client': r.client_id },
      h('th', { scope: 'row' }, h('a', { href: `#/clients/${r.client_id}`, style: 'font-weight:600' }, r.name),
        small('muted mono', r.client_id), statusPill(r.client_status === 'active' ? 'active' : 'paused')),
      h('td', {}, frequency(r), r.schedule_enabled ? small('muted', r.timezone) : null),
      COUNT_COLUMNS.map(([key]) => h('td', { class: `num${Number(r[key]) ? '' : ' zero'}`, 'data-count': key }, String(r[key] ?? 0))),
      h('td', {}, h('span', { class: `pill track-${t.cls}` }, t.label), r.behind_reason ? small('bs-flag', r.behind_reason) : null,
        r.unread_alerts ? small('muted', `${r.unread_alerts} unread alert${r.unread_alerts === 1 ? '' : 's'}`) : null),
      h('td', {}, r.last_generated_at ? [h('div', {}, fmtDate(r.last_generated_at)),
        small('muted', r.last_generated_title || r.last_generated_blog_id)] : h('span', { class: 'muted' }, 'None yet')),
      h('td', {}, r.next_planned_at ? [h('div', {}, fmtDate(r.next_planned_at)),
        small('muted', r.next_planned_title || 'No topic yet')]
        : h('span', { class: 'muted' }, r.schedule_enabled ? 'None planned' : '—')),
      h('td', { class: 'num' }, String(r.queued_topics ?? 0),
        r.slots_soon_without_topic ? small('bs-flag', `${r.slots_soon_without_topic} slot${r.slots_soon_without_topic === 1 ? '' : 's'} this week without a topic`) : null));
  };

  render(shell('overview', [
    h('div', { class: 'page-head' },
      h('div', {}, h('h1', {}, 'Overview'),
        h('p', {}, 'How each client is doing. Counts are blogs whose status was set in the period, from the blog records '
          + '(the same as the Status and Status Changed columns of the Blog_Library tab); Planned is calendar slots still to '
          + 'come. On track compares the client\'s schedule this week or month with its missed, failed and overdue slots.'))),
    h('div', { class: 'filters' },
      h('div', { class: 'filter', role: 'group', 'aria-label': 'Period' }, 'Counts for', h('div', { class: 'seg' }, periodButtons)),
      h('div', { class: 'filter' }, `${rows.length} client${rows.length === 1 ? '' : 's'}`,
        behind ? h('strong', { class: 'behind-count' }, ` · ${behind} behind`) : null)),
    can('alerts.view') ? alertsCard(alertRes.data || [], { names, reload }) : null,
    h('section', { class: 'card', 'aria-labelledby': 'h-ov' },
      h('div', { class: 'card-head' }, h('h2', { id: 'h-ov' }, period === 'week' ? 'This week' : 'This month')),
      h('div', { class: 'table-wrap' }, h('table', { class: 't ov', style: 'min-width:1280px' },
        h('thead', {}, h('tr', {},
          h('th', { scope: 'col', style: 'width:13%' }, 'Client'), h('th', { scope: 'col', style: 'width:11%' }, 'Frequency'),
          COUNT_COLUMNS.map(([, label]) => h('th', { scope: 'col', class: 'num' }, label)),
          h('th', { scope: 'col', style: 'width:13%' }, 'On track'), h('th', { scope: 'col', style: 'width:11%' }, 'Last generated'),
          h('th', { scope: 'col', style: 'width:11%' }, 'Next planned'), h('th', { scope: 'col', class: 'num' }, 'Queued topics'))),
        h('tbody', {}, rows.length ? rows.map(row)
          : h('tr', {}, h('td', { colspan: 14, class: 'empty' }, 'No clients yet.'))),
        rows.length > 1 ? h('tfoot', {}, h('tr', {}, h('th', { scope: 'row' }, 'All clients'), h('td', {}),
          COUNT_COLUMNS.map(([key]) => h('td', { class: 'num' }, String(total(rows, key)))),
          h('td', { colspan: 3 }), h('td', { class: 'num' }, String(total(rows, 'queued_topics'))))) : null))),
  ]));
}

// ---------------------------------------------------------------------------
// WordPress publishing (TK-1527). The application password goes to the database once,
// through set_client_wordpress(), which keeps it in Supabase Vault. The panel can never
// read it back: it shows only that one is set, when, and by whom.
// ---------------------------------------------------------------------------
const WP_STATE = { draft: 'draft', pending: 'pending review', private: 'private', future: 'scheduled', publish: 'published', trash: 'in the trash', deleted: 'deleted' };
// As normalize_wordpress_url() in the database: trimmed, https:// added when no scheme,
// scheme and host lower-case, no trailing slash.
function normalizeWpUrl(raw) {
  let v = String(raw || '').trim();
  if (!v) return '';
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) v = 'https://' + v;
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/?#]*)([^?#]*)/.exec(v);
  if (m) v = m[1].toLowerCase() + '://' + m[2].toLowerCase() + m[3];
  return v.replace(/\/+$/, '');
}
const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; } };

function deliveryLine(d) {
  if (!d) return null;
  const small = (cls, ...kids) => h('div', { class: cls, style: 'font-size:12px;margin-top:4px' }, ...kids);
  if (d.state === 'pending') return small('muted', 'Waiting to be sent to the client\'s WordPress site');
  if (d.state === 'sending') return small('muted', 'Being sent to the client\'s WordPress site now');
  if (d.state === 'failed') return small('bs-flag error', `Sending to WordPress failed (attempt ${d.attempts}): ${d.last_error || 'no error recorded'}`);
  if (d.state === 'cancelled') return small('muted', `Not sent to WordPress: ${d.last_error || 'cancelled'}`);
  const what = WP_STATE[d.wp_status] || d.wp_status || 'sent';
  const label = `On the client's site: ${what}${d.wp_status === 'future' && d.wp_date ? ` for ${fmtDate(d.wp_date)}` : ''}`;
  return small('muted', d.wp_link && /^https:\/\//.test(d.wp_link)
    ? h('a', { href: d.wp_link, target: '_blank', rel: 'noopener noreferrer' }, label) : label,
  d.last_error ? h('div', { class: 'bs-flag error' }, d.last_error) : null);
}

function wordpressForm(c, login, done) {
  const url = h('input', { id: 'wp_url', type: 'url', required: true, value: login ? login.site_url : c.website_url, autocomplete: 'off' });
  const user = h('input', { id: 'wp_user', type: 'text', required: true, maxlength: 200, value: login ? login.username : '', autocomplete: 'off' });
  const pw = h('input', { id: 'wp_pw', type: 'password', autocomplete: 'new-password', spellcheck: 'false' });
  // The saved password stays with its site and user (#29): changing either needs it again.
  const sameLogin = () => !!login && normalizeWpUrl(url.value) === login.site_url && user.value.trim() === login.username;
  const pwHint = () => {
    const keep = sameLogin();
    pw.required = !keep;
    pw.placeholder = keep ? 'Leave blank to keep the saved password'
      : login ? 'Enter the password again: the site or user changed' : 'xxxx xxxx xxxx xxxx xxxx xxxx';
  };
  url.addEventListener('input', pwHint);
  user.addEventListener('input', pwHint);
  pwHint();
  const msg = h('div', { role: 'status' });
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save login');
  const cancel = h('button', { type: 'button', class: 'btn' }, 'Cancel');
  cancel.addEventListener('click', done);
  const form = h('form', { class: 'wp-form', 'aria-label': 'WordPress login' },
    h('label', {}, 'WordPress site URL (https://)', url),
    h('label', {}, 'WordPress user name', user),
    h('label', {}, 'Application password', pw),
    h('p', { class: 'muted', style: 'font-size:12px;margin:0' },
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
  const login = wpRes.data;
  const body = h('div', { style: 'display:flex;flex-direction:column;gap:10px' });
  const card = h('section', { class: 'card pad-s', 'aria-labelledby': 'h-wp' },
    h('h2', { id: 'h-wp', style: 'font-size:15px' }, 'WordPress publishing'), body);
  const show = (node) => body.replaceChildren(node);
  if (wpRes.error) { show(h('div', { class: 'notice error' }, friendly(wpRes.error))); return card; }

  const removeBtn = h('button', { type: 'button', class: 'btn btn-danger' }, 'Remove login');
  removeBtn.addEventListener('click', async () => {
    if (!window.confirm(`Remove the WordPress login of ${c.name}?\n\nApproved blogs not sent yet will not be sent. Posts already on the site stay there.`)) return;
    await busy(removeBtn, async () => {
      const { error } = await sb.rpc('remove_client_wordpress', { p_client_id: c.client_id });
      if (error) return toast(friendly(error), 'error');
      toast('WordPress login removed.');
      refresh();
    });
  });

  if (c.platform !== 'wordpress') {
    show(h('div', {},
      h('div', { class: 'muted' }, `Copy-paste from the Blog Library tab: automatic publishing is for WordPress clients only (this one is ${PLATFORM_LABEL[c.platform] || c.platform}).`),
      login ? [h('div', { class: 'notice warn', style: 'margin-top:8px' }, `A WordPress login for ${hostOf(login.site_url)} is saved but not used.`), removeBtn] : null));
    return card;
  }
  if (!login) {
    const setup = h('button', { type: 'button', class: 'btn btn-primary' }, 'Set up WordPress publishing');
    setup.addEventListener('click', () => show(wordpressForm(c, null, refresh)));
    show(h('div', {}, h('p', { class: 'muted', style: 'margin:0 0 8px' },
      'Not set up: approved blogs are published on the test site. With a login, they go to the client\'s own site as drafts (or scheduled posts), never published without approval.'), setup));
    return card;
  }
  const result = login.tested_at
    ? h('div', { class: login.test_ok ? 'notice ok' : 'notice error', style: 'margin:0' },
      `${login.test_ok ? 'Connection works' : 'Connection failed'}: ${login.test_message} (${fmtDate(login.tested_at)})`)
    : h('div', { class: 'muted' }, 'Not tested yet.');
  const testBtn = h('button', { type: 'button', class: 'btn btn-primary' }, 'Test connection');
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
  const change = h('button', { type: 'button', class: 'btn' }, 'Change login');
  change.addEventListener('click', () => show(wordpressForm(c, login, refresh)));
  show(h('div', { style: 'display:flex;flex-direction:column;gap:8px' },
    h('div', {}, h('div', { class: 'k' }, 'Site'), h('div', { style: 'overflow-wrap:anywhere' }, login.site_url)),
    h('div', {}, h('div', { class: 'k' }, 'User'), h('div', {}, login.username)),
    h('div', {}, h('div', { class: 'k' }, 'Application password'),
      h('div', {}, `Set ${fmtDate(login.set_at)}${login.set_by ? ` by ${login.set_by.replace(/^panel:/, '')}` : ''}`)),
    result,
    h('div', { class: 'btn-row', style: 'flex-wrap:wrap' }, testBtn, change, removeBtn)));
  return card;
}

// Change a blog's status (TK-1525). The database checks the move and records who made it.
function statusForm(b, moves, done) {
  const select = h('select', { id: 'mv_status' }, moves.map((m) =>
    h('option', { value: m }, m === b.status ? SAME_LABEL[m]
      : `${m === 'in_review' && b.status === 'draft' ? 'Send for review' : MOVE_LABEL[m] || BLOG_STATUS[m]} → ${BLOG_STATUS[m]}`)));
  const url = h('input', { id: 'mv_url', type: 'url', placeholder: 'https://client-site.com/blog/post', value: b.published_url || '' });
  const when = h('input', { id: 'mv_when', type: 'datetime-local' });
  const note = h('input', { id: 'mv_note', type: 'text', maxlength: 1000, placeholder: 'Optional, e.g. posted on Webflow' });
  const urlField = h('label', {}, 'Live URL', url);
  const whenField = h('label', {}, 'Goes live (your local time)', when);
  const msg = h('div', { role: 'status' });
  const sync = () => {
    urlField.classList.toggle('hidden', select.value !== 'published');
    whenField.classList.toggle('hidden', select.value !== 'scheduled');
  };
  select.addEventListener('change', sync);
  sync();
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save');
  const form = h('form', { class: 'status-form', 'aria-label': `Change the status of ${b.blog_id}` },
    h('label', {}, 'New status', select), urlField, whenField, h('label', {}, 'Note', note), h('div', {}, save), msg);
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
      toast(`${b.blog_id}: ${BLOG_STATUS[to]}.`);
      done();
    });
  });
  return form;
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
// Content calendar (TK-1528). The scheduler writes each scheduled client's coming slots
// (schedule_slots, status planned) and gives them topics from the queue. The team moves a
// slot, swaps two slots' topics or picks another queued topic or backlog idea through the
// calendar_* functions, which check every change; the scheduler follows them on its next
// run. Times are shown and entered in the client's own time zone.
// ---------------------------------------------------------------------------
const SLOT_STATE = { planned: 'Planned', claimed: 'Generating', filled: 'Generated', failed: 'Failed', missed: 'Missed' };

async function renderCalendar(clientId) {
  render(shell('calendar', h('p', { class: 'muted' }, 'Loading the calendar…')));
  const now = Date.now();
  const weeks = state.calendarWeeks;
  const win = calendarWindow(now, weeks);
  const one = (q) => (clientId ? q.eq('client_id', clientId) : q);
  const results = await Promise.all([
    sb.from('clients').select('client_id,name,status').order('client_id'),
    sb.from('client_schedules').select('client_id,enabled,period,blogs_per_period,days,time_of_day,timezone,start_date,next_slot_at'),
    one(sb.from('schedule_slots').select('slot_id,client_id,slot_at,planned_at,status,plan_id,blog_id,pinned,changed_by,changed_at,note'))
      .gte('planned_at', win.from).lt('planned_at', win.to).order('planned_at'),
    one(sb.from('topic_plans').select('plan_id,client_id,title,focus_keyword,status')).in('status', ['queued', 'backlog']).order('created_at'),
    // Topics already in a slot anywhere (also beyond the window): not offered again.
    sb.from('schedule_slots').select('plan_id').in('status', ['planned', 'claimed']),
  ]);
  const failed = results.find((r) => r.error);
  if (failed) return render(shell('calendar', h('div', { class: 'notice error' }, friendly(failed.error))));
  const [clientsRes, schedRes, slotsRes, topicsRes, takenRes] = results;
  const clients = clientsRes.data || [];
  if (clientId && !clients.some((c) => c.client_id === clientId)) {
    return render(shell('calendar', h('div', { class: 'notice error' }, `${clientId} was not found.`)));
  }
  const slots = (slotsRes.data || []).filter((s) => s.status !== 'skipped');
  const topics = new Map((topicsRes.data || []).map((t) => [t.plan_id, t]));
  const blogIdOf = (s) => s.blog_id || (s.plan_id ? `${s.client_id}-${s.plan_id}` : '');
  const missing = [...new Set(slots.map((s) => s.plan_id).filter((p) => p && !topics.has(p)))];
  const blogIds = [...new Set(slots.map(blogIdOf).filter(Boolean))];
  const [moreRes, blogsRes] = await Promise.all([
    missing.length ? sb.from('topic_plans').select('plan_id,client_id,title,focus_keyword,status').in('plan_id', missing) : { data: [] },
    blogIds.length ? sb.from('blogs').select('blog_id,status,review_flag').in('blog_id', blogIds) : { data: [] },
  ]);
  (moreRes.data || []).forEach((t) => topics.set(t.plan_id, t));
  const blogs = new Map((blogsRes.data || []).map((b) => [b.blog_id, b]));
  const schedules = new Map((schedRes.data || []).map((x) => [x.client_id, x]));
  const taken = new Set((takenRes.data || []).map((r) => r.plan_id).filter(Boolean));
  const byId = new Map(clients.map((c) => [c.client_id, c]));
  const zoneOf = (cid) => { const z = (schedules.get(cid) || {}).timezone; return z && validZone(z) ? z : DEFAULT_ZONE; };
  const reload = () => renderCalendar(clientId);
  const shown = clientId ? clients.filter((c) => c.client_id === clientId) : clients;

  const pick = h('select', { id: 'cal_client', onchange: (e) => go(e.target.value ? `/calendar/${e.target.value}` : '/calendar') },
    h('option', { value: '' }, 'All clients'),
    clients.map((c) => h('option', { value: c.client_id, selected: c.client_id === clientId }, `${c.name} (${c.client_id})`)));
  const weekButtons = [2, 3, 4].map((w) => h('button', { type: 'button', 'aria-pressed': String(w === weeks),
    onclick: () => { state.calendarWeeks = w; reload(); } }, `${w} weeks`));

  const small = (cls, ...kids) => h('div', { class: cls, style: 'font-size:12px' }, ...kids);
  const smallBtn = (label, onclick) => h('button', { type: 'button', class: 'link-btn', onclick }, label);

  function clientCard(c) {
    const sch = schedules.get(c.client_id);
    const on = Boolean(sch && sch.enabled);
    const toggle = can('clients.write') ? h('button', { type: 'button', class: `btn ${c.status === 'active' ? 'btn-warn' : 'btn-ok'} btn-s` },
      c.status === 'active' ? 'Pause client' : 'Resume client') : null;
    if (toggle) toggle.addEventListener('click', async () => { if (await setStatus(c, c.status === 'active' ? 'paused' : 'active')) reload(); });
    const planned = slots.filter((s) => s.client_id === c.client_id && s.status === 'planned').length;
    return h('section', { class: 'card pad-s cal-client', 'aria-label': c.name },
      h('div', { class: 'cal-client-head' }, h('a', { class: 'name', href: `#/clients/${c.client_id}` }, c.name),
        h('span', { class: 'id mono muted' }, c.client_id), statusPill(c.status)),
      h('div', { class: on ? '' : 'muted' }, on ? describeSchedule(sch) : 'No schedule: its topics are generated as soon as they are queued.'),
      c.status === 'paused' ? h('div', { class: 'bs-flag' }, 'Paused: nothing new is planned or generated. Slots that pass while it is paused are missed.')
        : on ? small('muted', planned ? `${planned} planned in the next ${weeks} weeks` : 'Its slots appear after the next scheduler run.') : null,
      h('div', { class: 'btn-row' }, toggle,
        can('clients.write') && can('schedule.write')
          ? h('a', { class: 'btn btn-s', href: `#/clients/${c.client_id}/edit` }, on ? 'Schedule settings' : 'Set a schedule') : null));
  }

  const COLS = clientId ? 4 : 5;
  function slotRows(s) {
    const tz = zoneOf(s.client_id);
    const c = byId.get(s.client_id);
    const t = s.plan_id ? topics.get(s.plan_id) : null;
    const blog = blogs.get(blogIdOf(s));
    const moved = new Date(s.planned_at).getTime() !== new Date(s.slot_at).getTime();
    const extra = h('tr', { class: 'hidden' }, h('td', { colspan: COLS }));
    const open = (node) => { extra.firstChild.replaceChildren(node); extra.classList.remove('hidden'); };
    const others = slots.filter((o) => o.client_id === s.client_id && o.slot_id !== s.slot_id && editable(o, now));
    const choices = [...topics.values()].filter((x) => x.client_id === s.client_id && ['queued', 'backlog'].includes(x.status)
      && !taken.has(x.plan_id));
    const actions = editable(s, now) && can('schedule.write') ? [
      smallBtn('Move', () => open(moveForm(s, tz, reload))),
      smallBtn('Change topic', () => open(topicForm(s, choices, reload))),
      others.length ? smallBtn('Swap', () => open(swapForm(s, others, tz, (o) => (topics.get(o.plan_id) || {}).title, reload))) : null,
    ] : [];

    let status;
    if (s.status === 'missed') status = [h('span', { class: 'pill bs-failed' }, 'Missed'), s.note ? small('muted', s.note) : null];
    else if (s.status === 'claimed') status = h('span', { class: 'pill bs-generating' }, 'Generating');
    else if (blog) {
      status = [h('span', { class: `pill bs-${blog.status}` }, BLOG_STATUS[blog.status] || blog.status),
        REVIEW_FLAG[blog.review_flag] ? h('div', { class: 'bs-flag' }, REVIEW_FLAG[blog.review_flag]) : null];
    } else status = h('span', { class: 'pill' }, SLOT_STATE[s.status] || s.status);

    const topic = t ? [h('div', { style: 'font-weight:500' }, t.title || s.plan_id),
      t.focus_keyword ? small('muted', `Focus keyword: ${t.focus_keyword}`) : null,
      t.status === 'backlog' ? small('bs-flag', 'Backlog idea: topic planning queues it before its slot') : null]
      : s.plan_id ? h('span', { class: 'mono' }, s.plan_id)
        : h('span', { class: 'muted' }, s.status === 'planned' ? 'No topic yet: the next scheduler run gives it the oldest waiting topic' : '—');

    return [h('tr', { 'data-slot': s.slot_id },
      h('th', { scope: 'row' }, h('div', { style: 'font-weight:600' }, localParts(s.planned_at, tz).time), small('muted', tz),
        moved ? small('muted', `Moved from ${slotLabel(s.slot_at, tz)}`) : null,
        s.pinned && s.changed_by ? small('muted', `Changed by ${s.changed_by.replace(/^panel:/, '')}`) : null),
      clientId ? null : h('td', {}, c ? h('a', { href: `#/calendar/${c.client_id}` }, c.name) : s.client_id),
      h('td', {}, topic),
      h('td', {}, status),
      h('td', {}, h('div', { class: 'actions', style: 'flex-wrap:wrap' }, actions))), extra];
  }

  const rows = [];
  for (const [label, daySlots] of groupByDay(slots, zoneOf)) {
    rows.push(h('tr', { class: 'cal-day' }, h('th', { scope: 'colgroup', colspan: COLS }, label)));
    daySlots.forEach((s) => rows.push(...slotRows(s)));
  }
  const anyScheduled = shown.some((c) => (schedules.get(c.client_id) || {}).enabled);

  render(shell('calendar', [
    h('div', { class: 'page-head' },
      h('div', {}, h('h1', {}, 'Content calendar'),
        h('p', {}, 'The coming blogs of each scheduled client, made from its publishing schedule. Move a blog, swap topics or '
          + 'pick another topic: the scheduler follows your changes on its next run. Times are in each client\'s time zone.'))),
    h('div', { class: 'filters' },
      h('label', { class: 'filter', for: 'cal_client' }, 'Client', pick),
      h('div', { class: 'filter', role: 'group', 'aria-label': 'Weeks shown' }, 'Show', h('div', { class: 'seg' }, weekButtons))),
    h('div', { class: 'cal-clients' }, shown.map(clientCard)),
    h('section', { class: 'card', 'aria-labelledby': 'h-cal' },
      h('div', { class: 'card-head' }, h('h2', { id: 'h-cal' }, `Next ${weeks} weeks`)),
      h('div', { class: 'table-wrap' }, h('table', { class: 't cal', style: `min-width:${clientId ? 760 : 900}px` },
        h('thead', {}, h('tr', {},
          h('th', { scope: 'col', style: 'width:14%' }, 'Time'),
          clientId ? null : h('th', { scope: 'col', style: 'width:18%' }, 'Client'),
          h('th', { scope: 'col' }, 'Topic'), h('th', { scope: 'col', style: 'width:16%' }, 'Blog status'),
          h('th', { scope: 'col', style: 'width:18%' }, 'Change'))),
        h('tbody', {}, rows.length ? rows : h('tr', {}, h('td', { colspan: COLS, class: 'empty' },
          anyScheduled ? `Nothing planned in the next ${weeks} weeks yet. The scheduler adds the slots on its next run.`
            : 'No client shown here has a publishing schedule. Set one in a client\'s settings to plan its blogs.')))))),
  ]));
}

function calForm(label, fields, submitLabel, onSubmit) {
  const msg = h('div', { role: 'status' });
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, submitLabel);
  const form = h('form', { class: 'status-form cal-form', 'aria-label': label }, fields, h('div', {}, save), msg);
  const fail = (text) => msg.replaceChildren(h('div', { class: 'notice error' }, text));
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    busy(save, () => onSubmit(fail));
  });
  return form;
}

async function calendarCall(fn, args, fail, done, message) {
  const { error } = await sb.rpc(fn, args);
  if (error) return fail(friendly(error));
  toast(message);
  done();
}

function moveForm(s, tz, done) {
  const cur = localParts(s.planned_at, tz);
  const date = h('input', { id: `cal_date_${s.slot_id}`, type: 'date', value: cur.date, required: true });
  const time = h('input', { id: `cal_time_${s.slot_id}`, type: 'time', value: cur.time, required: true });
  return calForm('Move this blog', [h('label', {}, `Date (${tz})`, date), h('label', {}, `Time (${tz})`, time)], 'Move', async (fail) => {
    const at = zonedToUtc(date.value, time.value, tz);
    if (!at) return fail(`Pick a date and a time that exists in ${tz}.`);
    if (new Date(at).getTime() <= Date.now() + 5 * 60e3) return fail('Pick a date and time in the future.');
    await calendarCall('calendar_move_slot', { p_slot_id: s.slot_id, p_planned_at: at }, fail, done, `Moved to ${slotLabel(at, tz)} (${tz}).`);
  });
}

function topicForm(s, choices, done) {
  if (!choices.length) return h('div', { class: 'muted' }, 'No other topic of this client is free: topic planning adds more on its next run.');
  const group = (label, list) => (list.length ? h('optgroup', { label }, list.map((t) =>
    h('option', { value: t.plan_id }, t.focus_keyword ? `${t.title} — ${t.focus_keyword}` : t.title))) : null);
  const select = h('select', { id: `cal_topic_${s.slot_id}` },
    group('Queued topics', choices.filter((t) => t.status === 'queued')),
    group('Backlog ideas (queued before the slot)', choices.filter((t) => t.status === 'backlog')));
  return calForm('Pick another topic', [h('label', {}, 'Topic', select)], 'Use this topic', (fail) =>
    calendarCall('calendar_set_topic', { p_slot_id: s.slot_id, p_plan_id: select.value }, fail, done, 'Topic changed.'));
}

function swapForm(s, others, tz, titleOf, done) {
  const select = h('select', { id: `cal_swap_${s.slot_id}` }, others.map((o) =>
    h('option', { value: String(o.slot_id) }, `${slotLabel(o.planned_at, tz)} · ${titleOf(o) || (o.plan_id ? o.plan_id : 'no topic yet')}`)));
  return calForm('Swap topics with another slot', [h('label', {}, 'Swap topics with', select)], 'Swap', (fail) =>
    calendarCall('calendar_swap_topics', { p_slot_a: s.slot_id, p_slot_b: Number(select.value) }, fail, done, 'Topics swapped.'));
}

// ---------------------------------------------------------------------------
// Team members and the access log (users.manage: admins). Every change goes through an
// admin-only function in Supabase, which also writes rbac_audit_log.
// ---------------------------------------------------------------------------
const roleOptions = (selected) => ROLES.map((r) => h('option', { value: r, selected: r === selected }, ROLE_LABEL[r]));

async function renderTeam() {
  render(shell('team', h('p', { class: 'muted' }, 'Loading…')));
  const [listRes, logRes, meRes] = await Promise.all([
    sb.rpc('team_member_list'),
    sb.from('rbac_audit_log').select('id,at,actor_email,action,target_email,old_role,new_role,permission,attempted,target_ref')
      .order('at', { ascending: false }).order('id', { ascending: false }).limit(50),
    sb.auth.getUser(),
  ]);
  if (listRes.error) return render(shell('team', h('div', { class: 'notice error' }, friendly(listRes.error))));
  const myId = meRes.data && meRes.data.user ? meRes.data.user.id : '';
  const members = listRes.data || [];
  const activeAdmins = members.filter((m) => m.role === 'admin' && m.active).length;
  const afterChange = (m) => { if (m.user_id === myId) route(); else renderTeam(); };

  const email = h('input', { type: 'email', id: 'new-email', placeholder: 'teammate@company.com', required: true });
  const role = h('select', { id: 'new-role' }, roleOptions('viewer'));
  const roleHelp = h('span', { class: 'hint', id: 'new-role-help' }, ROLE_HELP.viewer);
  role.addEventListener('change', () => { roleHelp.textContent = ROLE_HELP[role.value]; });
  const add = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Add to team');
  const invite = h('button', { type: 'button', class: 'btn', id: 'invite' }, 'Invite by email and add');
  const msg = h('div', { role: 'status' });
  const fail = (text) => msg.replaceChildren(h('div', { class: 'notice error' }, text));
  const target = () => {
    const v = email.value.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v)) { fail('Enter their email.'); return ''; }
    return v;
  };
  const form = h('form', { novalidate: true, class: 'filters', onsubmit: (e) => {
    e.preventDefault();
    const who = target();
    if (!who) return;
    busy(add, async () => {
      const { error: e2 } = await sb.rpc('add_team_member', { p_email: who, p_role: role.value });
      if (e2) return fail(friendly(e2));
      toast(`${who} added as ${ROLE_LABEL[role.value]}.`);
      renderTeam();
    });
  } },
  h('label', { class: 'filter grow', for: 'new-email' }, 'Email', email),
  h('label', { class: 'filter', for: 'new-role' }, 'Role', role), add, invite);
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
      renderTeam();
    });
  });

  const rows = members.map((m) => {
    const self = m.user_id === myId;
    const lastAdmin = m.role === 'admin' && m.active && activeAdmins <= 1;
    const sel = h('select', { 'aria-label': `Role of ${m.email}`, 'data-member': m.email, disabled: lastAdmin,
      title: lastAdmin ? 'The team needs at least one active admin: make someone else an admin first.' : null,
      style: 'height:36px;border:1px solid var(--field);border-radius:8px;padding:0 8px;font:inherit' }, roleOptions(m.role));
    sel.addEventListener('change', async () => {
      const next = sel.value;
      if (self && next !== 'admin' && !window.confirm(`Change your own role to ${ROLE_LABEL[next]}?\n\nYou lose admin access straight away.`)) { sel.value = m.role; return; }
      const { error: e } = await sb.rpc('set_team_member_role', { p_user_id: m.user_id, p_role: next });
      if (e) { toast(friendly(e), 'error'); sel.value = m.role; return; }
      toast(`${m.email} is now ${ROLE_LABEL[next]}.`);
      afterChange(m);
    });
    const toggle = h('button', { type: 'button', class: `link-btn${m.active ? ' warn' : ''}`, disabled: lastAdmin,
      'data-toggle': m.email }, m.active ? 'Deactivate' : 'Reactivate');
    toggle.addEventListener('click', async () => {
      if (m.active && !window.confirm(`Deactivate ${m.email}?${self ? '\n\nThis is you: you lose access straight away.' : ''}\n\n`
        + 'They lose access at once, on every device. Their account and history stay; reactivate them any time.')) return;
      const { error: e } = await sb.rpc('set_team_member_active', { p_user_id: m.user_id, p_active: !m.active });
      if (e) return toast(friendly(e), 'error');
      toast(`${m.email} ${m.active ? 'deactivated' : 'reactivated'}.`);
      afterChange(m);
    });
    const remove = h('button', { type: 'button', class: 'link-btn warn', disabled: lastAdmin }, 'Remove');
    remove.addEventListener('click', async () => {
      if (!window.confirm(`Remove ${m.email} from the team?${self ? '\n\nThis is you: you lose access straight away.' : ''}\n\nTheir Supabase account stays; delete it in the Supabase dashboard if they are leaving.`)) return;
      const { error: e } = await sb.rpc('remove_team_member', { p_user_id: m.user_id });
      if (e) return toast(friendly(e), 'error');
      toast(`${m.email} removed.`);
      afterChange(m);
    });
    return h('tr', { class: m.active ? '' : 'inactive', 'data-row': m.email },
      h('th', { scope: 'row' }, m.email, self ? h('span', { class: 'muted' }, ' (you)') : null,
        m.added_by_email ? h('div', { class: 'muted', style: 'font-size:12px;font-weight:400' }, `Added by ${m.added_by_email}`) : null),
      h('td', {}, sel),
      h('td', {}, m.active ? h('span', { class: 'pill active' }, 'Active')
        : [h('span', { class: 'pill paused' }, 'Deactivated'), m.deactivated_at ? h('div', { class: 'muted', style: 'font-size:12px' }, fmtDate(m.deactivated_at)) : null]),
      h('td', { class: 'muted' }, m.last_sign_in_at ? fmtDate(m.last_sign_in_at) : 'Never'),
      h('td', { class: 'muted' }, fmtDate(m.created_at)),
      h('td', {}, h('div', { class: 'actions' }, toggle, remove)));
  });

  const describe = (r) => {
    const who = r.target_email || '';
    if (r.action === 'access_denied') {
      return `Tried to ${ATTEMPT_LABEL[r.attempted] || r.attempted || 'do something'}${r.target_ref ? ` (${r.target_ref})` : ''} without ${r.permission}`;
    }
    if (r.action === 'role_changed') return `${who}: ${ROLE_LABEL[r.old_role] || r.old_role} → ${ROLE_LABEL[r.new_role] || r.new_role}`;
    if (r.action === 'member_added') return `${who} as ${ROLE_LABEL[r.new_role] || r.new_role}`;
    return who;
  };
  const logRows = (logRes.data || []).map((r) => h('tr', { 'data-audit': r.action },
    h('td', { class: 'muted', style: 'white-space:nowrap' }, fmtDate(r.at)),
    h('td', {}, h('span', { class: `pill audit-${r.action}` }, AUDIT_LABEL[r.action] || r.action)),
    h('td', { style: 'overflow-wrap:anywhere' }, describe(r)),
    h('td', { class: 'muted', style: 'overflow-wrap:anywhere' }, r.actor_email || 'Supabase dashboard or pipeline')));

  render(shell('team', [
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Team members'),
      h('p', {}, 'Only active people on this list can see or change anything, and only what their role allows. '
        + 'Supabase checks every request, so a change here applies at once.'))),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-roles' },
      h('h2', { id: 'h-roles' }, 'Roles'),
      h('dl', { class: 'roles' }, ROLES.map((r) => [h('dt', {}, ROLE_LABEL[r]), h('dd', {}, ROLE_HELP[r])]))),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-add' },
      h('div', {}, h('h2', { id: 'h-add' }, 'Add a teammate'),
        h('p', { class: 'sub' }, 'Invite by email sends them a link to set a password and adds them with the role you pick. '
          + 'Someone who already has an account (or was invited in Supabase: Authentication → Users → Invite user) can be added straight away. '
          + 'There is no public sign-up.')),
      form, roleHelp, msg),
    h('div', { class: 'card table-wrap' }, h('table', { class: 't', style: 'min-width:860px' },
      h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'Email'), h('th', { scope: 'col' }, 'Role'),
        h('th', { scope: 'col' }, 'Status'), h('th', { scope: 'col' }, 'Last sign-in'),
        h('th', { scope: 'col' }, 'Added'), h('th', { scope: 'col' }, 'Actions'))),
      h('tbody', {}, rows))),
    h('section', { class: 'card', 'aria-labelledby': 'h-audit' },
      h('div', { class: 'card-head' }, h('div', {}, h('h2', { id: 'h-audit' }, 'Access log'),
        h('p', { class: 'sub' }, 'Changes to the team and refused attempts, newest first (last 50).'))),
      logRes.error ? h('div', { class: 'notice error' }, friendly(logRes.error))
        : h('div', { class: 'table-wrap' }, h('table', { class: 't', style: 'min-width:760px' },
          h('thead', {}, h('tr', {}, h('th', { scope: 'col', style: 'width:18%' }, 'When'), h('th', { scope: 'col', style: 'width:14%' }, 'What'),
            h('th', { scope: 'col' }, 'Details'), h('th', { scope: 'col', style: 'width:24%' }, 'By'))),
          h('tbody', {}, logRows.length ? logRows : h('tr', {}, h('td', { colspan: 4, class: 'empty' }, 'Nothing logged yet.')))))),
  ]));
}

boot().catch((e) => renderFatal(friendly(e)));
