// npm run test:ui : drives app.js in jsdom against an in-memory fake of supabase-js,
// once per role (node tests/ui.test.mjs admin|member|none). Checks every screen,
// the filters, add/edit/pause, form validation and that data is rendered as text.
// It tests the panel's behaviour, not access control: that is the database's job
// (tests/database.test.mjs).
import { JSDOM } from 'jsdom';

const role = process.argv[2] || 'admin';
const dom = new JSDOM('<!doctype html><html><body><div id="app"></div></body></html>', { url: 'https://admin.example/#/clients', pretendToBeVisual: true });
const { window } = dom;
for (const k of ['window', 'document', 'location', 'history', 'navigator', 'Node', 'HTMLElement', 'Event', 'KeyboardEvent', 'URLSearchParams']) {
  try { globalThis[k] = k === 'window' ? window : window[k]; } catch { Object.defineProperty(globalThis, k, { value: window[k], configurable: true }); }
}
window.scrollTo = () => {};
window.confirm = () => true;
globalThis.URL.createObjectURL = () => 'blob:x';

// ---- fake supabase ----
const db = {
  clients: [
    { client_id: 'CL-0001', name: 'Bakshi & Associates', website_url: 'https://bakshiandassociates.com', platform: 'wordpress', niche: 'Accounting', status: 'active', tone_of_voice: '', target_audience: '', keywords: ['gst'], content_pillars: ['Tax'], logo_url: '', logo_path: 'CL-0001/logo-1.png', notes: '<img src=x onerror=alert(1)>', min_queue: null, max_per_day: null, last_planned_at: null, last_result: '' },
    { client_id: 'CL-0002', name: 'POSH Workplace', website_url: 'https://poshworkplace.com', platform: 'custom', niche: '', status: 'paused', tone_of_voice: 'Warm', target_audience: '', keywords: [], content_pillars: [], logo_url: '', logo_path: '', notes: '', min_queue: 2, max_per_day: null, last_planned_at: null, last_result: '' },
  ],
  blogs: [{ blog_id: 'CL-0001-tp_0123456789', client_id: 'CL-0001', title: 'GST guide', status: 'QUEUED', legacy_sheet_row: 32, published_url: '', created_at: '2026-12-10T10:00:00Z' }],
  team_members: [{ user_id: 'u1', email: 'me@team.test', role, created_at: '2026-12-01T00:00:00Z' }],
  client_schedules: [{ client_id: 'CL-0001', enabled: true, period: 'week', blogs_per_period: 2, days: [2, 4], time_of_day: '10:00:00', timezone: 'Asia/Kolkata', start_date: null, next_slot_at: '2026-12-15T04:30:00Z' }],
  schedule_slots: [{ client_id: 'CL-0001', slot_at: '2026-12-10T04:30:00Z', status: 'missed', blog_id: '', note: 'not filled within 6.0 h' }],
};
const log = [];
let session = null;
let authCb = () => {};
function builder(table) {
  const q = { table, op: 'select', filters: [], payload: null, single: false };
  const api = {
    select() { return api; }, order() { return api; }, limit() { return api; },
    eq(col, val) { q.filters.push([col, val]); return api; },
    single() { q.single = true; return api; }, maybeSingle() { q.single = 'maybe'; return api; },
    insert(p) { q.op = 'insert'; q.payload = p; return api; },
    update(p) { q.op = 'update'; q.payload = p; return api; },
    upsert(p) { q.op = 'upsert'; q.payload = p; return api; },
    delete() { q.op = 'delete'; return api; },
    then(res, rej) { return Promise.resolve(run(q)).then(res, rej); },
  };
  return api;
}
function run(q) {
  log.push({ table: q.table, op: q.op, filters: q.filters, payload: q.payload });
  let rows = db[q.table].filter((r) => q.filters.every(([c, v]) => r[c] === v));
  if (q.op === 'insert') {
    if (db.clients.some((c) => c.website_url === q.payload.website_url)) return { data: null, error: { code: '23505', message: 'duplicate key' } };
    const row = { ...q.payload, client_id: `CL-${String(db.clients.length + 1).padStart(4, '0')}`, logo_path: '' };
    db.clients.push(row); rows = [row];
  } else if (q.op === 'update') { rows.forEach((r) => Object.assign(r, q.payload)); }
  else if (q.op === 'delete') { db[q.table] = db[q.table].filter((r) => !rows.includes(r)); }
  else if (q.op === 'upsert') {
    const hit = db[q.table].find((r) => r.client_id === q.payload.client_id);
    if (hit) Object.assign(hit, q.payload); else db[q.table].push({ ...q.payload });
    rows = [];
  }
  if (q.single) return { data: rows[0] ?? null, error: rows[0] || q.single === 'maybe' ? null : { message: 'not found' } };
  return { data: rows, error: null };
}
window.supabase = {
  createClient: () => ({
    from: builder,
    rpc: async (name, args) => { log.push({ rpc: name, args }); return name === 'my_team_role' ? { data: role === 'none' ? null : role, error: null } : { data: null, error: null }; },
    auth: {
      getSession: async () => ({ data: { session } }),
      getUser: async () => ({ data: { user: { id: 'u1' } } }),
      onAuthStateChange: (cb) => { authCb = cb; },
      signInWithPassword: async ({ email }) => { session = { user: { email } }; authCb('SIGNED_IN'); return { error: null }; },
      signOut: async () => { session = null; authCb('SIGNED_OUT'); },
    },
    storage: { from: () => ({
      createSignedUrl: async (p) => ({ data: { signedUrl: `https://proj.supabase.co/sign/${p}` } }),
      upload: async (p) => { log.push({ upload: p }); return { error: null }; },
      remove: async (p) => { log.push({ remove: p }); return { error: null }; },
    }) },
  }),
};
window.ADMIN_CONFIG = { supabaseUrl: 'https://proj.supabase.co', supabaseAnonKey: 'anon' };
const errors = [];
window.addEventListener('error', (e) => errors.push(e.message));
process.on('unhandledRejection', (e) => errors.push(String(e && e.stack || e)));

const tick = () => new Promise((r) => setTimeout(r, 30));
const $ = (s) => document.querySelector(s);
const text = () => document.getElementById('app').textContent.replace(/\s+/g, ' ');
let failures = 0;
const check = (name, cond) => { console.log(`${cond ? '  ok  ' : '  FAIL'} ${name}`); if (!cond) failures++; };
const nav = async (hash) => { location.hash = hash; window.dispatchEvent(new window.HashChangeEvent('hashchange')); await tick(); await tick(); };

await import('../app.js');
await tick();
check('signed out: login screen', /Sign in/.test(text()) && $('#email') && $('#password'));
$('#email').value = 'me@team.test'; $('#password').value = 'pw';
$('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
await tick(); await tick(); await tick();
if (role === 'none') {
  check('not on the team: no data, sign-out offered', /not on the team list/.test(text()) && !/Bakshi/.test(text()));
} else {
  check('client list after sign-in', /Clients/.test(text()) && /Bakshi & Associates/.test(text()) && /POSH Workplace/.test(text()));
  check('IDs and status pills', /CL-0001/.test(text()) && /Paused/.test(text()));
  check('team link only for admins', Boolean([...document.querySelectorAll('nav a')].find((a) => a.textContent === 'Team members')) === (role === 'admin'));
  const search = $('#q'); search.value = 'posh'; search.dispatchEvent(new window.Event('input'));
  check('search filters rows', document.querySelectorAll('tbody tr').length === 1 && /POSH/.test($('tbody').textContent));
  search.value = ''; search.dispatchEvent(new window.Event('input'));
  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === 'Paused').click();
  check('status filter', document.querySelectorAll('tbody tr').length === 1);
  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === 'All').click();
  const plat = $('#platform'); plat.value = 'wordpress'; plat.dispatchEvent(new window.Event('change'));
  check('platform filter', document.querySelectorAll('tbody tr').length === 1 && /Bakshi/.test($('tbody').textContent));
  plat.value = ''; plat.dispatchEvent(new window.Event('change'));
  [...document.querySelectorAll('tbody .link-btn')].find((b) => b.textContent === 'Reactivate').click();
  await tick();
  check('reactivate from the list', db.clients[1].status === 'active');

  await nav('#/clients/CL-0001');
  check('detail page', /Content profile used by the pipeline/.test(text()) && /CL-0001-tp_0123456789/.test(text()) && /--client CL-0001/.test(text()));
  check('registry vs auto-detected badges', /Registry/.test(text()) && /Auto-detected/.test(text()));
  check('notes rendered as text, not HTML', !document.querySelector('#app img[src="x"]') && /<img src=x onerror/.test(text()));
  check('uploaded logo shown via signed URL', Boolean(document.querySelector('.logo-box img[src^="https://proj.supabase.co/sign/"]')));
  check('legacy sheet row shown for reference', /32/.test($('tbody').textContent));
  check('schedule and recent slots on the detail page', /2 a week on Tue, Thu at 10:00 Asia\/Kolkata/.test(text())
    && /Next slot/.test(text()) && /Missed/.test(text()) && /not filled within/.test(text()));
  check('delete only for admins', Boolean([...document.querySelectorAll('button')].find((b) => b.textContent === 'Delete')) === (role === 'admin'));
  [...document.querySelectorAll('button')].find((b) => b.textContent === 'Pause client').click();
  await tick(); await tick();
  check('pause from detail', db.clients[0].status === 'paused' && /Paused: research/.test(text()));

  await nav('#/clients/new');
  check('add form', /Add client/.test(text()) && $('#website_url'));
  $('#name').value = '  LetMeCheck ';
  $('#website_url').value = 'WWW.LetMeCheck.AI/';
  [...document.querySelectorAll('input[name=platform]')].find((r) => r.value === 'webflow').checked = true;
  $('#keywords').value = 'ai checks, fact checking\nai checks';
  $('#pillars').value = 'Accuracy, Trust';
  $('#pillars').dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter' }));
  $('#logo_url').value = 'http://insecure.example/logo.png';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('http logo URL refused before saving', /must start with https/.test(text()) && !db.clients.find((c) => c.name === 'LetMeCheck'));
  $('#logo_url').value = '';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const added = db.clients.find((c) => c.name === 'LetMeCheck');
  check('client saved with normalised values', added && added.website_url === 'https://www.letmecheck.ai' && added.platform === 'webflow'
    && JSON.stringify(added.content_pillars) === '["Accuracy","Trust"]' && added.keywords.length === 3 && added.status === 'active');
  check('goes to the new client', location.hash === `#/clients/${added && added.client_id}`);

  await nav('#/clients/new');
  $('#name').value = 'Dup'; $('#website_url').value = 'https://bakshiandassociates.com';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick();
  check('duplicate website explained', /already exists/.test(text()));
  $('#website_url').value = 'http://10.0.0.5';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('private address refused in the form', /public domain name/.test(text()));

  await nav('#/clients/CL-0002/edit');
  check('edit form prefilled', $('#name').value === 'POSH Workplace' && $('#tone').value === 'Warm' && $('#min_queue').value === '2');
  $('#min_queue').value = '99';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('out-of-range queue refused', /0 to 50/.test(text()));
  $('#min_queue').value = '';
  $('#niche').value = 'Workplace compliance';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  check('edit saved', db.clients[1].niche === 'Workplace compliance' && db.clients[1].min_queue === null && db.clients[1].client_id === 'CL-0002');
  check('unscheduled client: nothing saved for the schedule', !db.client_schedules.find((x) => x.client_id === 'CL-0002'));

  await nav('#/clients/CL-0002/edit');
  check('schedule fields hidden until switched on', $('#sched_count').closest('.hidden') !== null);
  $('#sched_enabled').checked = true; $('#sched_enabled').dispatchEvent(new window.Event('change'));
  check('schedule fields shown when switched on', $('#sched_count').closest('.hidden') === null);
  $('#sched_count').value = '2';
  [...document.querySelectorAll('input[name=sched_day]')].find((b) => b.value === '1').checked = true;
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('weekly days must match the count', /Pick 2 days/.test(text()) && !db.client_schedules.find((x) => x.client_id === 'CL-0002'));
  [...document.querySelectorAll('input[name=sched_day]')].find((b) => b.value === '5').checked = true;
  $('#sched_tz').value = 'Mars/Base';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('unknown time zone refused', /Unknown time zone/.test(text()));
  $('#sched_tz').value = 'Europe/London';
  $('#sched_time').value = '18:30';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const saved = db.client_schedules.find((x) => x.client_id === 'CL-0002');
  check('schedule saved', saved && saved.enabled === true && saved.period === 'week' && saved.blogs_per_period === 2
    && JSON.stringify(saved.days) === '[1,5]' && saved.time_of_day === '18:30' && saved.timezone === 'Europe/London');

  await nav('#/clients/CL-0002/edit');
  check('schedule prefilled', $('#sched_enabled').checked && $('#sched_tz').value === 'Europe/London' && $('#sched_time').value === '18:30');
  $('#sched_enabled').checked = false;
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  check('switching off keeps the rules', saved.enabled === false && saved.timezone === 'Europe/London');

  await nav('#/team');
  if (role === 'admin') {
    check('team page for admins', /Team members/.test(text()) && /me@team.test/.test(text()));
    $('#new-email').value = 'new@team.test';
    $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick();
    check('add teammate calls the admin-only function', log.some((l) => l.rpc === 'add_team_member' && l.args.p_email === 'new@team.test'));
  } else {
    check('members are sent back from the team page', location.hash === '#/clients');
  }
}
check('no runtime errors', errors.length === 0);
if (errors.length) console.log(errors.join('\n'));
console.log(failures ? `${failures} FAILED` : 'all UI checks passed');
process.exit(failures ? 1 : 0);
