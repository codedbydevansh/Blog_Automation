// npm run test:ui : drives app.js in jsdom against an in-memory fake of supabase-js,
// once per role (node tests/ui.test.mjs admin|manager|contributor|viewer|deactivated|none). Checks every screen,
// the filters, add/edit/pause, form validation and that data is rendered as text.
// It tests the panel's behaviour, not access control: that is the database's job
// (tests/database.test.mjs).
import { readFileSync } from 'node:fs';
import { JSDOM } from 'jsdom';

const role = process.argv[2] || 'admin';
// What my_access() answers per role (the database's has_permission(), TK-1530).
const PERMS = {
  admin: ['alerts.view', 'audits.run', 'audits.view', 'blogs.edit', 'blogs.publish', 'blogs.read', 'blogs.review', 'clients.read', 'clients.write', 'credentials.manage', 'schedule.write', 'users.manage'],
  manager: ['alerts.view', 'audits.run', 'audits.view', 'blogs.edit', 'blogs.publish', 'blogs.read', 'blogs.review', 'clients.read', 'clients.write', 'schedule.write'],
  contributor: ['audits.view', 'blogs.edit', 'blogs.read', 'clients.read'],
  viewer: ['alerts.view', 'audits.view', 'blogs.read', 'clients.read'],
};
const signedInRole = PERMS[role] ? role : null;
const readOnly = role === 'contributor' || role === 'viewer';
const dom = new JSDOM('<!doctype html><html><body><div id="app"></div></body></html>', { url: 'https://admin.example/#/clients', pretendToBeVisual: true });
const { window } = dom;
for (const k of ['window', 'document', 'location', 'history', 'navigator', 'Node', 'HTMLElement', 'Event', 'KeyboardEvent', 'URLSearchParams']) {
  try { globalThis[k] = k === 'window' ? window : window[k]; } catch { Object.defineProperty(globalThis, k, { value: window[k], configurable: true }); }
}
window.scrollTo = () => {};
window.confirm = () => true;
globalThis.URL.createObjectURL = () => 'blob:x';
// An empty value passed straight to the DOM (el.replaceChildren(null)) shows as the text "null". Watch every screen.
const strayText = [];
new window.MutationObserver((records) => {
  for (const r of records) for (const n of r.addedNodes) {
    if (n.nodeType === 3 && /^(null|undefined)$/.test(n.data.trim())) strayText.push(n.parentElement ? n.parentElement.outerHTML.slice(0, 120) : n.data);
  }
}).observe(document.body, { childList: true, subtree: true });

// ---- fake supabase ----
const db = {
  clients: [
    { client_id: 'CL-0001', name: 'Bakshi & Associates', website_url: 'https://bakshiandassociates.com', platform: 'wordpress', niche: 'Accounting', status: 'active', tone_of_voice: '', target_audience: '', keywords: ['gst'], content_pillars: ['Tax'], logo_url: '', logo_path: 'CL-0001/logo-1.png', notes: '<img src=x onerror=alert(1)>', min_queue: null, max_per_day: null, last_planned_at: null, last_result: '' },
    { client_id: 'CL-0002', name: 'POSH Workplace', website_url: 'https://poshworkplace.com', platform: 'custom', niche: '', status: 'paused', tone_of_voice: 'Warm', target_audience: '', keywords: [], content_pillars: [], logo_url: '', logo_path: '', notes: '', min_queue: 2, max_per_day: null, last_planned_at: null, last_result: '' },
  ],
  blogs: [
    { blog_id: 'CL-0001-tp_0123456789', client_id: 'CL-0001', title: 'GST guide', status: 'in_review', review_flag: 'needs_review', last_error: '', text_version: 4, approval_needs_reason: true,
      legacy_sheet_row: 32, published_url: '', created_at: '2026-12-10T10:00:00Z', status_changed_at: '2026-12-11T10:00:00Z', status_changed_by: 'pipeline' },
    { blog_id: 'CL-0001-tp_aaaaaaaaaa', client_id: 'CL-0001', title: 'TDS guide', status: 'failed', review_flag: '', last_error: 'wordpress_draft: 401 <b>Unauthorized</b>',
      library_row_url: 'javascript:alert(1)',
      legacy_sheet_row: null, published_url: '', created_at: '2026-12-09T10:00:00Z', status_changed_at: '2026-12-09T11:00:00Z', status_changed_by: 'pipeline' },
    { blog_id: 'CL-0001-tp_bbbbbbbbbb', client_id: 'CL-0001', title: 'ITR guide', status: 'scheduled', review_flag: '', last_error: '', scheduled_for: '2026-12-20T04:30:00Z',
      library_row_url: 'https://docs.google.com/spreadsheets/d/sheet1/edit#gid=5&range=A3',
      legacy_sheet_row: null, published_url: 'https://bakshiandassociates.com/itr-guide/', created_at: '2026-12-08T10:00:00Z', status_changed_at: '2026-12-12T11:00:00Z', status_changed_by: 'wordpress:bakshiandassociates.com' },
  ],
  client_wordpress: [],
  generate_requests: [],
  seo_audits: [
    { audit_id: 1, client_id: 'CL-0001', type: 'full', target_url: 'https://bakshiandassociates.com', status: 'completed', message: 'Audit complete', error: '',
      health_score: 72, score_label: 'SEO Health Score', findings_count: 2, critical_count: 1, cost: 4.2, run_by_email: 'me@team.test',
      created_at: '2026-12-17T09:00:00Z', started_at: '2026-12-17T09:00:05Z', finished_at: '2026-12-17T09:31:00Z',
      pdf_status: 'ready', pdf_path: 'CL-0001/1-20261217T093100Z.pdf',
      category_scores: [{ name: 'Technical SEO', score: 64, weight: 22 }],
      findings: [],
      report: { overall_score: 72, score_label: 'SEO Health Score', summary: 'Solid base; <b>fix indexing</b> first.',
        category_scores: [{ name: 'Technical SEO', score: 64, weight: 22 }, { name: 'Content', score: 81, weight: 23 }],
        findings: [
          { severity: 'Low', category: 'Content', title: 'Thin about page', evidence: '180 words', affected_url: null, recommended_fix: 'Expand it', effort: 'Low' },
          { severity: 'Critical', category: 'Technical SEO', title: '<img src=x onerror=alert(1)> noindex on home', evidence: '<meta name="robots" content="noindex">',
            affected_url: 'javascript:alert(1)', recommended_fix: 'Remove the noindex tag', effort: 'Low' },
        ],
        action_plan: [{ priority: 1, title: 'Remove noindex', why: 'The home page cannot rank', severity: 'Critical', effort: 'Low', timeframe: 'Week 1' },
          { priority: 2, title: 'Expand the about page', why: 'Trust', severity: 'Low', effort: 'Medium', timeframe: 'Month 2' }],
        limitations: ['No Search Console data'], details: { business_type: 'Accounting firm', pages_crawled: 42, crawl_complete: true },
        run: { duration_s: 1850, model: 'sonnet', skill_version: '2.7.1', providers: [] } } },
    { audit_id: 2, client_id: 'CL-0001', type: 'schema', target_url: 'https://bakshiandassociates.com', status: 'completed', message: '', error: '',
      health_score: 40, score_label: 'Structured Data Score', findings_count: 0, critical_count: 0, cost: 1.1, run_by_email: 'me@team.test',
      created_at: '2026-12-18T08:00:00Z', finished_at: '2026-12-18T08:06:00Z', pdf_status: '', pdf_path: '',
      report: { overall_score: 40, score_label: 'Structured Data Score', summary: 'No Organization markup.', category_scores: [], findings: [], action_plan: [],
        limitations: [], details: { detected_types: ['WebPage'], generated_jsonld: [{ schema_type: 'Organization', purpose: 'Brand facts',
          jsonld: '{"@context":"https://schema.org","@type":"Organization","name":"Bakshi"}', to_confirm: ['Phone number'] }] }, run: {} } },
    { audit_id: 3, client_id: 'CL-0002', type: 'page', target_url: 'https://poshworkplace.com/training/', status: 'failed', message: 'Audit failed',
      error: 'stopped at the $3.00 spending cap <b>boom</b>', health_score: null, score_label: '', findings_count: 0, critical_count: 0, cost: 3.01,
      run_by_email: 'writer@team.test', created_at: '2026-12-16T08:00:00Z', finished_at: '2026-12-16T08:09:00Z', pdf_status: '', pdf_path: '', report: null },
  ],
  blog_actions: [],
  wordpress_deliveries: [{ blog_id: 'CL-0001-tp_bbbbbbbbbb', client_id: 'CL-0001', state: 'sent', wp_status: 'future',
    wp_link: 'https://bakshiandassociates.com/?p=812', wp_date: '2026-12-20T04:30:00Z', last_error: '', attempts: 1 },
  { blog_id: 'CL-0001-tp_aaaaaaaaaa', client_id: 'CL-0001', state: 'failed', wp_status: '', wp_link: '', wp_date: null,
    last_error: 'WordPress refused <i>login</i> (401)', attempts: 2 }],
  blog_status_transitions: [
    ['created', 'generating', false], ['generating', 'draft', false], ['draft', 'in_review', true, 'blogs.edit'], ['failed', 'generating', false],
    ['in_review', 'approved', true, 'blogs.review'], ['in_review', 'rejected', true, 'blogs.review'], ['approved', 'scheduled', true, 'blogs.publish'],
    ['approved', 'published', true, 'blogs.publish'], ['approved', 'in_review', true, 'blogs.review'], ['scheduled', 'published', true, 'blogs.publish'],
    ['scheduled', 'approved', true, 'blogs.publish'],
  ].map(([from_status, to_status, by_team, permission = null]) => ({ from_status, to_status, by_team, permission })),
  client_link_pools: [{ client_id: 'CL-0001', website_host: 'bakshiandassociates.com', sources: ['sitemap'], notes: [], last_error: '',
    refreshed_at: '2026-12-14T08:00:00Z', targets: [{ url: 'https://bakshiandassociates.com/services/', title: 'Services', kind: 'page' },
      { url: 'https://bakshiandassociates.com/blog/gst/', title: 'GST', kind: 'post' }, { url: 'https://bakshiandassociates.com/blog/tds/', title: 'TDS', kind: 'post' }] }],
  // Site research saved for CL-0002 only: CL-0001 shows what a client without research looks like.
  site_profiles: [{ client_id: 'CL-0002', profile_updated_at: '2026-12-09T10:15:33Z', logo_url: 'https://poshworkplace.com/logo.png',
    logo_checked_at: '2026-12-14T10:00:00Z', profile: { niche: 'POSH Act compliance', brand_tone: 'Formal', target_audience: 'HR teams in India',
      business_purpose: 'Trains <b>internal committees</b>.', offerings: ['IC training', 'Audits'], geography: 'India',
      content_pillars: ['POSH basics', 'Inquiry practice', 42] } }],
  blog_status_history: [{ blog_id: 'CL-0001-tp_0123456789', from_status: 'draft', to_status: 'in_review', changed_at: '2026-12-11T10:00:00Z', override_reason: '',
    changed_by: 'pipeline', note: '<script>x</script>' }],
  team_members: [
    { user_id: 'u1', email: 'me@team.test', role: signedInRole || 'viewer', active: true, created_at: '2026-12-01T00:00:00Z', added_by_email: '',
      deactivated_at: null, last_sign_in_at: '2026-12-14T08:00:00Z' },
    { user_id: 'u2', email: 'writer@team.test', role: 'contributor', active: true, created_at: '2026-12-02T00:00:00Z', added_by_email: 'me@team.test',
      deactivated_at: null, last_sign_in_at: null }],
  rbac_audit_log: [
    { id: 2, at: '2026-12-14T09:00:00Z', actor_email: 'writer@team.test', action: 'access_denied', target_email: '', old_role: null, new_role: null,
      permission: 'blogs.review', attempted: 'move_blog_status', target_ref: 'CL-0001-tp_0123456789: in_review -> approved' },
    { id: 1, at: '2026-12-02T00:00:00Z', actor_email: 'me@team.test', action: 'member_added', target_email: 'writer@team.test', old_role: null,
      new_role: 'contributor', permission: null, attempted: '', target_ref: '' }],
  client_schedules: [{ client_id: 'CL-0001', enabled: true, period: 'week', blogs_per_period: 2, days: [2, 4], time_of_day: '10:00:00', timezone: 'Asia/Kolkata', start_date: null, next_slot_at: '2026-12-15T04:30:00Z' }],
  schedule_slots: [{ client_id: 'CL-0001', slot_at: '2026-12-10T04:30:00Z', status: 'missed', blog_id: '', note: 'not filled within 6.0 h' }],
  topic_plans: [],
  notifications: [
    { id: 1, client_id: 'CL-0001', blog_id: 'CL-0001-tp_aaaaaaaaaa', kind: 'generation_failed', title: 'Blog failed', resolved_at: null,
      message: 'Bakshi & Associates (CL-0001): blog CL-0001-tp_aaaaaaaaaa <b>TDS guide</b> failed: 401', created_at: '2026-12-14T09:00:00Z',
      sent_at: '2026-12-14T09:00:00Z', times_sent: 1, read_at: null, read_by: '' },
    { id: 2, client_id: 'CL-0001', blog_id: '', kind: 'low_queue', title: 'Topic queue running low', resolved_at: null,
      message: 'Bakshi & Associates (CL-0001): 1 of the 2 planned slot(s) in the next 7 day(s) have no topic', created_at: '2026-12-14T08:00:00Z',
      sent_at: '2026-12-14T08:00:00Z', times_sent: 2, read_at: '2026-12-14T08:30:00Z', read_by: 'panel:me@team.test' },
    { id: 3, client_id: 'CL-0002', blog_id: '', kind: 'behind', title: 'Client behind its schedule', resolved_at: '2026-12-13T00:00:00Z',
      message: 'Resolved one', created_at: '2026-12-12T08:00:00Z', sent_at: null, times_sent: 0, read_at: null, read_by: '' },
  ],
};
// Activity feed: what the triggers write; `need` decides who sees each (Row Level Security, faked in run()).
const recent = (min) => new Date(Date.now() - min * 60e3).toISOString();
db.activity = [
  { id: 1, client_id: 'CL-0001', client_name: 'Bakshi & Associates', blog_id: 'CL-0001-tp_0123456789', kind: 'blog_in_review', tone: 'success',
    title: 'Blog ready for review', message: '“GST <b>guide</b>” is In Review.', link: '', actor: 'pipeline', need: 'blogs.read', created_at: recent(1) },
  { id: 2, client_id: 'CL-0001', client_name: 'Bakshi & Associates', blog_id: 'CL-0001-tp_0123456789', kind: 'wordpress_draft_done', tone: 'success',
    title: 'WordPress draft sent', message: '“GST guide” is a draft on example.com.', link: 'https://example.com/?p=1', actor: 'me@team.test', need: 'blogs.review', created_at: recent(2) },
  { id: 3, client_id: 'CL-0001', client_name: 'Bakshi & Associates', blog_id: '', kind: 'schedule_saved', tone: 'info',
    title: 'Publishing schedule saved', message: 'Blogs 1 a week at 22:27 Asia/Kolkata.', link: '', actor: 'me@team.test', need: 'schedule.write', created_at: recent(3) },
  { id: 4, client_id: '', client_name: '', blog_id: '', kind: 'member_added', tone: 'success',
    title: 'Team member added', message: 'new@team.test as viewer.', link: '', actor: 'me@team.test', need: 'users.manage', created_at: recent(4) },
  { id: 5, client_id: 'CL-0001', client_name: 'Bakshi & Associates', blog_id: '', kind: 'slot_missed', tone: 'warning',
    title: 'Scheduled blog missed', message: 'The blog planned for 16 Dec 22:27 was not written: no topic.', link: '', actor: 'pipeline', need: 'blogs.read', created_at: recent(5) },
];
db.activity_reads = [];
// Overview (TK-1529): what client_overview() returns.
const overviewRow = (period) => [
  { client_id: 'CL-0001', name: 'Bakshi & Associates', client_status: 'active', schedule_enabled: true, schedule_period: 'week', blogs_per_period: 2,
    timezone: 'Asia/Kolkata', planned: period === 'week' ? 2 : 7, drafted: 1, in_review: 3, approved: 0, scheduled: 1, published: period === 'week' ? 0 : 4,
    rejected: 0, failed: 1, period_done: 1, on_track: 'behind', behind_reason: '1 slot(s) missed this week', unread_alerts: 1,
    last_generated_at: '2026-12-13T10:00:00Z', last_generated_title: 'GST <i>guide</i>', last_generated_blog_id: 'CL-0001-tp_0123456789',
    next_planned_at: '2026-12-16T04:30:00Z', next_planned_title: 'GST late fee', queued_topics: 4, slots_soon: 2, slots_soon_without_topic: 1 },
  { client_id: 'CL-0002', name: 'POSH Workplace', client_status: 'paused', schedule_enabled: false, schedule_period: null, blogs_per_period: null,
    timezone: 'Asia/Kolkata', planned: 0, drafted: 0, in_review: 0, approved: 0, scheduled: 0, published: 1, rejected: 0, failed: 0,
    period_done: 0, on_track: 'paused', behind_reason: null, unread_alerts: 0, last_generated_at: null, last_generated_title: null,
    last_generated_blog_id: null, next_planned_at: null, next_planned_title: null, queued_topics: 1, slots_soon: 0, slots_soon_without_topic: 0 },
];
// Content calendar (TK-1528): slots relative to now, minutes rounded.
const DAY = 24 * 3600e3;
const at = (ms) => new Date(Math.floor((Date.now() + ms) / 60e3) * 60e3).toISOString();
const calSlot = (slot_id, ms, extra = {}) => ({ slot_id, client_id: 'CL-0001', slot_at: at(ms), planned_at: at(ms), status: 'planned',
  plan_id: null, blog_id: '', pinned: false, changed_by: '', changed_at: null, note: '', ...extra });
db.schedule_slots.push(
  calSlot(11, 2 * DAY, { plan_id: 'tp_c000000001' }),
  calSlot(12, 4 * DAY, { planned_at: at(5 * DAY), plan_id: 'tp_c000000002', pinned: true, changed_by: 'panel:me@team.test' }),
  calSlot(13, 6 * DAY),
  calSlot(14, -2 * 3600e3, { status: 'claimed', plan_id: 'tp_0123456789', blog_id: 'CL-0001-tp_0123456789' }),
  calSlot(15, 20 * DAY),
  calSlot(16, 40 * DAY, { plan_id: 'tp_c000000003' }));
db.topic_plans.push(...[['tp_c000000001', 'GST late fee <b>guide</b>', 'gst late fee', 'queued'], ['tp_c000000002', 'TDS on rent', 'tds on rent', 'queued'],
  ['tp_c000000003', 'Far topic', 'far', 'queued'], ['tp_c000000004', 'Free topic', 'free', 'queued'], ['tp_c000000005', 'Backlog idea', 'idea', 'backlog'],
  ['tp_c000000009', 'POSH topic', 'posh', 'queued', 'CL-0002']].map(([plan_id, title, focus_keyword, status, client_id = 'CL-0001'], i) =>
  ({ plan_id, client_id, title, focus_keyword, status, created_at: `2026-12-0${i + 1}T00:00:00Z` })));
db.blogs.push({ blog_id: 'CL-0001-tp_dddddddddd', client_id: 'CL-0001', title: 'Draft one', status: 'draft', review_flag: '', last_error: '',
  legacy_sheet_row: null, published_url: '', created_at: '2026-12-07T10:00:00Z', status_changed_at: '2026-12-07T10:00:00Z', status_changed_by: 'pipeline' });
db.blogs.push({ blog_id: 'CL-0001-tp_c000000001', client_id: 'CL-0001', title: 'GST late fee', status: 'created', review_flag: '', last_error: '',
  legacy_sheet_row: null, published_url: '', created_at: '2026-12-13T10:00:00Z', status_changed_at: '2026-12-13T10:00:00Z', status_changed_by: 'pipeline' });
db.blogs.push({ blog_id: 'CL-0002-tp_eeeeeeeeee', client_id: 'CL-0002', title: 'Workplace policy', focus_keyword: 'posh policy', status: 'published',
  review_flag: '', last_error: '', legacy_sheet_row: null, published_url: 'https://poshworkplace.com/policy/', published_at: '2026-12-05T10:00:00Z',
  featured_image_url: 'https://poshworkplace.com/img.webp', featured_image_alt: 'A <b>meeting</b> room', seo_title: 'POSH policy guide for small offices in India',
  meta_description: 'What a POSH policy must cover, who sits on the committee and how a complaint is handled, step by step for small offices in India.',
  slug: 'posh-policy-guide', secondary_keywords: ['internal committee'], word_count: 1450, request_id: 'req_abcdef123456', wp_post_id: 812,
  library_row_url: 'https://docs.google.com/spreadsheets/d/sheet1/edit#gid=5&range=A9',   // left over from the removed sheet: not shown
  backlink_suggestions: [{ source_url: 'https://poshworkplace.com/blog/ic-guide/', source_title: 'IC guide <b>', anchors: ['posh compliance audit'] },
    { source_url: 'javascript:alert(3)', source_title: 'bad', anchors: [] }],
  fact_check: { checked: true, checked_at: '2026-12-05T09:00:00Z', sensitive: true, categories: ['legal'], supported: 12, unsupported: 0, contradicted: 1,
    sources: [{ id: 'S1', title: 'POSH <b>Handbook</b>', url: 'https://wcd.gov.in/posh.pdf', domain: 'wcd.gov.in', kind: 'official', published: '2026-11-02', updated: '', fetched: '2026-12-05', cited: true },
      { id: 'S2', title: 'Bad', url: 'javascript:alert(4)', domain: 'bad.test', kind: 'web', published: '', updated: '', fetched: '', cited: false }],
    flagged: [{ claim: 'Members serve <i>5</i> years', verdict: 'contradicted', kind: 'law', legal: true, source_id: 'S1', evidence: 'not exceeding 3 years', note: '' }] },
  content_html: '<p>Every POSH policy needs a committee.<script>window.hacked = 1</script><a href="javascript:alert(2)">bad link</a></p>'
    + '<h2>Who is covered</h2><p onclick="window.hacked = 2">Staff <img src="http://insecure.test/x.png" alt="x"> and '
    + '<a href="https://poshworkplace.com/committee/" onclick="x()">committee guide</a></p>'
    + '<table><tr><th scope="col">Role</th></tr><tr><td>Chair</td></tr></table><iframe src="https://evil.test"></iframe><h2>Next steps</h2>',
  internal_links: [{ text: 'committee guide', url: 'https://poshworkplace.com/committee/' }, { text: 'bad', url: 'javascript:alert(1)' }],
  created_at: '2026-12-01T10:00:00Z', status_changed_at: '2026-12-05T10:00:00Z', status_changed_by: 'panel:me@team.test' });
db.clients[1].library_view_url = 'https://docs.google.com/spreadsheets/d/sheet1/edit#gid=5&fvid=77';
const log = [];
let session = null;
let authCb = () => {};
function builder(table) {
  const q = { table, op: 'select', filters: [], payload: null, single: false };
  const api = {
    select(cols) { if (table === 'seo_audits') log.push({ from: table, select: cols }); return api; },
    order() { return api; }, limit() { return api; },
    eq(col, val) {
      // website_host is generated in the database from website_url.
      q.filters.push(col === 'website_host' ? (r) => new URL(r.website_url).hostname.replace(/^www\./, '') === val : [col, val]);
      return api;
    },
    neq(col, val) { q.filters.push((r) => r[col] !== val); return api; },
    in(col, vals) { q.filters.push((r) => vals.includes(r[col])); return api; },
    gte(col, val) { q.filters.push((r) => r[col] !== undefined && r[col] >= val); return api; },
    lt(col, val) { q.filters.push((r) => r[col] !== undefined && r[col] < val); return api; },
    is(col, val) { q.filters.push((r) => (r[col] ?? null) === val); return api; },
    single() { q.single = true; return api; }, maybeSingle() { q.single = 'maybe'; return api; },
    insert(p) { q.op = 'insert'; q.payload = p; return api; },
    update(p) { q.op = 'update'; q.payload = p; return api; },
    upsert(p) { q.op = 'upsert'; q.payload = p; return api; },
    delete() { q.op = 'delete'; return api; },
    then(res, rej) { return Promise.resolve(run(q)).then(res, rej); },
  };
  return api;
}
const failing = new Set();   // tables that answer with an error
function run(q) {
  if (failing.has(q.table)) return { data: null, error: { message: 'Failed to fetch' } };
  log.push({ table: q.table, op: q.op, filters: q.filters, payload: q.payload });
  let rows = db[q.table].filter((r) => q.filters.every((f) => (typeof f === 'function' ? f(r) : r[f[0]] === f[1])));
  if (q.table === 'activity') rows = rows.filter((r) => (PERMS[role] || []).includes(r.need));   // the database's RLS
  if (q.op === 'insert') {
    if (db.clients.some((c) => c.website_url === q.payload.website_url)) return { data: null, error: { code: '23505', message: 'duplicate key' } };
    const row = { ...q.payload, client_id: `CL-${String(db.clients.length + 1).padStart(4, '0')}`, logo_path: '' };
    db.clients.push(row); rows = [row];
  } else if (q.op === 'update') { rows.forEach((r) => Object.assign(r, q.payload)); }
  else if (q.op === 'delete') { db[q.table] = db[q.table].filter((r) => !rows.includes(r)); }
  else if (q.op === 'upsert') {
    const hit = db[q.table].find((r) => r.client_id === q.payload.client_id);
    // client_schedules_before_write: a rule change moves effective_from (the scheduler has not looked yet).
    const stamp = q.table === 'client_schedules' ? { effective_from: new Date().toISOString() } : {};
    if (hit) Object.assign(hit, q.payload, stamp); else db[q.table].push({ ...q.payload, ...stamp });
    rows = [db[q.table].find((r) => r.client_id === q.payload.client_id)];
  }
  if (q.single) return { data: rows[0] ?? null, error: rows[0] || q.single === 'maybe' ? null : { message: 'not found' } };
  return { data: rows, error: null };
}
window.supabase = {
  createClient: () => ({
    from: builder,
    rpc: async (name, args) => {
      log.push({ rpc: name, args });
      if (name === 'my_access') {
        return { data: { role: signedInRole, deactivated: role === 'deactivated', permissions: PERMS[role] || [] }, error: null };
      }
      if (name === 'request_blog_generation') {
        const open = db.generate_requests.find((r) => r.client_id === args.p_client_id && ['queued', 'planning', 'writing'].includes(r.status));
        if (open) return { data: open, error: null };
        const row = { id: db.generate_requests.length + 1, client_id: args.p_client_id, status: 'queued', message: '', blog_id: '', title: '',
          requested_by_email: 'me@team.test', created_at: new Date().toISOString(), finished_at: null };
        db.generate_requests.push(row);
        return { data: row, error: null };
      }
      if (name === 'cancel_blog_generation') {
        const r = db.generate_requests.find((x) => x.id === args.p_id);
        Object.assign(r, { status: 'cancelled', message: 'Cancelled in the admin panel', finished_at: new Date().toISOString() });
        return { data: r, error: null };
      }
      if (name === 'save_blog_text') {
        const b = db.blogs.find((x) => x.blog_id === args.p_blog_id);
        Object.assign(b, { title: args.p_title.trim(), meta_description: args.p_meta_description, content_html: args.p_content_html,
          edited_at: '2026-12-16T10:00:00Z', edited_by: 'me@team.test' });
        return { data: { changed: true, blog: b }, error: null };
      }
      if (name === 'set_blog_wp_categories') {
        const b = db.blogs.find((x) => x.blog_id === args.p_blog_id);
        const opts = b.wp_category_options || [];
        b.wp_categories = args.p_ids.map((id) => opts.find((o) => o.id === id));
        b.wp_categories_set_by = 'team';
        return { data: { changed: true, blog: b }, error: null };
      }
      if (name === 'request_blog_action') {
        const row = { id: db.blog_actions.length + 1, blog_id: args.p_blog_id, kind: args.p_kind, status: 'queued', message: '', result_url: '',
          site_host: '', requested_by_email: 'me@team.test', created_at: new Date().toISOString(), finished_at: null };
        db.blog_actions.unshift(row);
        return { data: row, error: null };
      }
      if (name === 'request_image_preview') {
        const b = db.blogs.find((x) => x.blog_id === args.p_blog_id);
        if (!args.p_upload && !b.image_base_url) return { data: null, error: { code: '55000', message: 'This image was made before image editing' } };
        const row = { id: db.blog_actions.length + 100, blog_id: args.p_blog_id, kind: 'image_preview', status: 'queued', message: '', result_url: '',
          payload: { settings: args.p_settings, upload: args.p_upload, from: b.featured_image_url || '' }, result: {},
          requested_by_email: 'me@team.test', created_at: new Date().toISOString(), finished_at: null };
        db.blog_actions.unshift(row);
        return { data: row, error: null };
      }
      if (name === 'apply_image_preview') {
        const a = db.blog_actions.find((x) => x.id === args.p_action_id);
        const b = db.blogs.find((x) => x.blog_id === a.blog_id);
        Object.assign(b, { featured_image_url: a.result_url, image_base_url: a.result.base_url, image_settings: a.result.settings,
          image_edited_at: '2026-12-16T11:00:00Z', image_edited_by: 'me@team.test' });
        return { data: { changed: true, blog: b }, error: null };
      }
      if (name === 'delete_blog') {
        const i = db.blogs.findIndex((x) => x.blog_id === args.p_blog_id);
        const [gone] = db.blogs.splice(i, 1);
        return { data: { blog_id: gone.blog_id, client_id: gone.client_id, title: gone.title, wordpress_kept: true }, error: null };
      }
      if (name === 'remove_featured_image') {
        const b = db.blogs.find((x) => x.blog_id === args.p_blog_id);
        Object.assign(b, { featured_image_url: '', image_edited_at: '2026-12-16T11:05:00Z', image_edited_by: 'me@team.test' });
        return { data: { changed: true, blog: b }, error: null };
      }
      if (name === 'save_image_alt') {
        const b = db.blogs.find((x) => x.blog_id === args.p_blog_id);
        b.featured_image_alt = args.p_alt.trim();
        return { data: { changed: true, blog: b }, error: null };
      }
      if (name === 'list_seo_audits') {
        const names = Object.fromEntries(db.clients.map((c) => [c.client_id, c.name]));
        const q = (args.p_q || '').toLowerCase();
        let rows = db.seo_audits.filter((a) => (!args.p_client_id || a.client_id === args.p_client_id) && (!args.p_type || a.type === args.p_type)
          && (!args.p_status || a.status === args.p_status)
          && (!q || names[a.client_id].toLowerCase().includes(q) || a.target_url.includes(q) || a.run_by_email.includes(q)));
        const key = { client: (a) => names[a.client_id], health_score: (a) => a.health_score ?? -1, created_at: (a) => a.created_at }[args.p_sort]
          || ((a) => a[args.p_sort] ?? '');
        rows = [...rows].sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0) * (args.p_desc ? -1 : 1));
        const page = rows.slice(args.p_offset, args.p_offset + args.p_limit)
          .map(({ findings, report, raw_output, ...a }) => ({ ...a, client_name: names[a.client_id] }));
        return { data: { total: rows.length, rows: page, limit: args.p_limit, offset: args.p_offset }, error: null };
      }
      if (name === 'request_seo_audit') {
        const c = db.clients.find((x) => x.client_id === args.p_client_id);
        if (args.p_type === 'page' && !args.p_target_url.startsWith(c.website_url)) {
          return { data: null, error: { code: '22023', message: `That page is not on the client's website (${new URL(c.website_url).hostname}).` } };
        }
        const row = { audit_id: db.seo_audits.length + 10, client_id: c.client_id, type: args.p_type, target_url: args.p_type === 'page' ? args.p_target_url : c.website_url,
          status: 'queued', message: 'Waiting for the SEO worker', error: '', health_score: null, run_by_email: 'me@team.test',
          created_at: new Date().toISOString(), started_at: null, finished_at: null, pdf_status: '', pdf_path: '' };
        db.seo_audits.push(row);
        return { data: row, error: null };
      }
      if (name === 'cancel_seo_audit') {
        const a = db.seo_audits.find((x) => x.audit_id === args.p_audit_id);
        Object.assign(a, { status: 'cancelled', message: 'Cancelled in the admin panel', finished_at: new Date().toISOString() });
        return { data: a, error: null };
      }
      if (name === 'request_seo_audit_pdf') {
        const a = db.seo_audits.find((x) => x.audit_id === args.p_audit_id);
        Object.assign(a, { pdf_status: 'ready', pdf_path: `${a.client_id}/${a.audit_id}-20261218T100000Z.pdf` });   // the pipeline is quick here
        return { data: { audit_id: a.audit_id, pdf_status: 'queued' }, error: null };
      }
      if (name === 'seo_audit_queue') return { data: db.seo_audit_queue || null, error: null };
      if (name === 'client_has_wordpress_login') return { data: db.client_wordpress.some((r) => r.client_id === args.p_client_id), error: null };
      if (name === 'team_member_list') return { data: db.team_members, error: null };
      if (name === 'set_team_member_role') {
        Object.assign(db.team_members.find((m) => m.user_id === args.p_user_id), { role: args.p_role });
        return { data: {}, error: null };
      }
      if (name === 'set_team_member_active') {
        Object.assign(db.team_members.find((m) => m.user_id === args.p_user_id), { active: args.p_active, deactivated_at: args.p_active ? null : '2026-12-14T10:00:00Z' });
        return { data: {}, error: null };
      }
      if (name === 'move_blog_status') {
        const b = db.blogs.find((x) => x.blog_id === args.p_blog_id);
        if (args.p_note === 'edited meanwhile') return { data: null, error: { code: '23514', message: 'Approval: the article changed after you opened it. Reload the page and read it again before approving' } };
        if (args.p_live_url === 'https://refused.test/x') return { data: null, error: { code: '23514', message: 'blog status cannot go from in_review to published' } };
        Object.assign(b, { status: args.p_status, published_url: args.p_live_url || b.published_url, review_flag: '', status_changed_by: 'panel:me@team.test' });
        return { data: { steps: [args.p_status] }, error: null };
      }
      if (name === 'set_client_wordpress') {
        if (!/^https:\/\//.test(args.p_site_url)) return { data: null, error: { code: '23514', message: 'WordPress login: the site URL must start with https://' } };
        const row = { client_id: args.p_client_id, site_url: args.p_site_url, username: args.p_username, set_at: '2026-12-14T09:00:00Z',
          set_by: 'panel:me@team.test', tested_at: null, test_ok: null, test_message: '' };
        db.client_wordpress = db.client_wordpress.filter((r) => r.client_id !== args.p_client_id).concat([row]);
        return { data: { client_id: row.client_id, site_url: row.site_url, username: row.username }, error: null };
      }
      if (name.startsWith('calendar_')) {
        const slot = (id) => db.schedule_slots.find((x) => x.slot_id === id);
        if (name === 'calendar_move_slot') Object.assign(slot(args.p_slot_id), { planned_at: args.p_planned_at, pinned: true, changed_by: 'panel:me@team.test' });
        if (name === 'calendar_set_topic') {
          if (args.p_plan_id === 'tp_c000000004') return { data: null, error: { code: '23514', message: 'Calendar: that topic is already planned for 01 Jan 2027 10:00 (UTC). Swap the two slots instead.' } };
          Object.assign(slot(args.p_slot_id), { plan_id: args.p_plan_id, pinned: true });
        }
        if (name === 'calendar_swap_topics') {
          const [a, b] = [slot(args.p_slot_a), slot(args.p_slot_b)];
          [a.plan_id, b.plan_id] = [b.plan_id, a.plan_id];
        }
        return { data: {}, error: null };
      }
      if (name === 'client_overview') return { data: overviewRow(args.p_period), error: null };
      if (name === 'mark_activity_read') {
        const mine = db.activity.filter((a) => (PERMS[role] || []).includes(a.need) && (!args.p_ids || args.p_ids.includes(a.id)));
        mine.forEach((a) => { if (!db.activity_reads.some((r) => r.activity_id === a.id)) db.activity_reads.push({ activity_id: a.id }); });
        return { data: mine.length, error: null };
      }
      if (name === 'mark_notifications_read') {
        db.notifications.filter((n) => !n.read_at && (!args.p_ids || args.p_ids.includes(n.id))
          && (!args.p_client_id || n.client_id === args.p_client_id)).forEach((n) => Object.assign(n, { read_at: '2026-12-14T10:00:00Z', read_by: 'panel:me@team.test' }));
        return { data: { marked: 1 }, error: null };
      }
      if (name === 'remove_client_wordpress') { db.client_wordpress = db.client_wordpress.filter((r) => r.client_id !== args.p_client_id); return { data: { removed: true }, error: null }; }
      return { data: null, error: null };
    },
    functions: {
      invoke: async (fn, { body }) => {
        log.push({ fn, body });
        if (fn === 'team-invite') return { data: { ok: true, message: `Invite sent to ${body.email}; added as ${body.role}.` }, error: null };
        const row = db.client_wordpress.find((r) => r.client_id === body.client_id);
        Object.assign(row, { tested_at: '2026-12-14T09:05:00Z', test_ok: true, test_message: 'Connected as agent (author): can write, schedule and upload images' });
        return { data: { ok: true, message: row.test_message }, error: null };
      },
    },
    auth: {
      getSession: async () => ({ data: { session } }),
      getUser: async () => ({ data: { user: { id: 'u1' } } }),
      onAuthStateChange: (cb) => { authCb = cb; },
      signInWithPassword: async ({ email }) => { session = { user: { id: 'u1', email } }; authCb('SIGNED_IN', session); return { error: null }; },
      signOut: async () => { session = null; authCb('SIGNED_OUT'); },
    },
    storage: { from: () => ({
      createSignedUrl: async (p) => ({ data: { signedUrl: `https://proj.supabase.co/sign/${p}` } }),
      upload: async (p) => { log.push({ upload: p }); return { error: null }; },
      remove: async (p) => { log.push({ remove: p }); return { error: null }; },
      download: async (p) => { log.push({ download: p }); return { data: new window.Blob(['%PDF-1.7']), error: null }; },
    }) },
  }),
};
window.ADMIN_CONFIG = { supabaseUrl: 'https://proj.supabase.co', supabaseAnonKey: 'anon' };
const errors = [];
window.addEventListener('error', (e) => errors.push(e.message));
process.on('unhandledRejection', (e) => errors.push(String(e && e.stack || e)));

const tick = () => new Promise((r) => setTimeout(r, 30));
// The clipboard: what Copy wrote (text and formatted HTML).
const clip = [];
window.ClipboardItem = class { constructor(items) { this.items = items; } };
Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: {
  writeText: async (t) => { clip.push({ text: t }); },
  write: async ([item]) => { clip.push({ text: await item.items['text/plain'].text(), html: await item.items['text/html'].text() }); },
} });
const $ = (s) => document.querySelector(s);
const text = () => document.getElementById('app').textContent.replace(/\s+/g, ' ');
let failures = 0;
const check = (name, cond) => { console.log(`${cond ? '  ok  ' : '  FAIL'} ${name}`); if (!cond) failures++; };
const nav = async (hash) => { location.hash = hash; window.dispatchEvent(new window.HashChangeEvent('hashchange')); await tick(); await tick(); };

// The Blogs page, for every role: all blogs grouped by client, stages, search, details, one client.
async function blogsScenario() {
  const rows = () => [...document.querySelectorAll('tr[data-blog]')];
  check(`${role}: Blogs in the navigation`, [...document.querySelectorAll('nav a')].some((a) => a.textContent === 'Blogs' && a.getAttribute('href') === '#/blogs'));
  await nav('#/blogs');
  await tick();
  check(`${role}: blogs page lists every blog, grouped by client`, rows().length === db.blogs.length
    && Boolean(document.querySelector('tr[data-group="CL-0001"]')) && Boolean(document.querySelector('tr[data-group="CL-0002"]'))
    && document.querySelector('nav a[aria-current="page"]').textContent === 'Blogs');
  const want = db.blogs.filter((b) => b.status === 'failed' || b.status === 'in_review' || (b.review_flag && !['published', 'rejected'].includes(b.status))).length;
  check(`${role}: stage counts`, $('#stage-all .stage-count').textContent === String(db.blogs.length)
    && $('#stage-attention .stage-count').textContent === String(want) && $('#stage-published .stage-count').textContent === '1');
  $('#stage-attention').click();
  check(`${role}: needs attention filter`, rows().length === want && $('#stage-attention').getAttribute('aria-pressed') === 'true'
    && /Waiting for a person/.test($('#stage-help').textContent));
  $('#stage-all').click();
  const q = $('#blog_q');
  q.value = 'posh'; q.dispatchEvent(new window.Event('input'));
  check(`${role}: search by client name`, rows().length === 1 && rows()[0].dataset.blog === 'CL-0002-tp_eeeeeeeeee');
  q.value = 'nothing like this'; q.dispatchEvent(new window.Event('input'));
  check(`${role}: no match offers to clear the filters`, /No blog matches/.test(text()));
  [...document.querySelectorAll('button')].find((b) => b.textContent === 'Clear filters').click();
  check(`${role}: clear filters`, rows().length === db.blogs.length && q.value === '');
  const failedRow = document.querySelector('tr[data-blog="CL-0001-tp_aaaaaaaaaa"]');
  check(`${role}: errors shown as text, unsafe links dropped`, /401 <b>Unauthorized<\/b>/.test(failedRow.textContent)
    && !failedRow.querySelector('b, i') && !failedRow.querySelector('a[href^="javascript"]'));
  $('#blogview-cards').click();
  check(`${role}: cards view, with the picture or an initials tile`, document.querySelectorAll('a.blog-card').length === db.blogs.length
    && Boolean(document.querySelector('a.blog-card[data-card="CL-0002-tp_eeeeeeeeee"] img.blog-cover[src="https://poshworkplace.com/img.webp"]'))
    && Boolean(document.querySelector('a.blog-card[href="#/blog/CL-0001-tp_c000000001"] .blog-cover.is-empty'))
    && !document.querySelector('a[href*="docs.google.com/spreadsheets"]'));
  $('#blogview-list').click();
  check(`${role}: back to the list; titles open the blog's page`, rows().length === db.blogs.length
    && Boolean(document.querySelector('tr[data-blog="CL-0002-tp_eeeeeeeeee"] a[href="#/blog/CL-0002-tp_eeeeeeeeee"]')));

  await nav('#/blog/CL-0002-tp_eeeeeeeeee');
  await tick();
  const art = $('#article-body');
  check(`${role}: blog page with its picture and alt text`, $('h1').textContent === 'Workplace policy'
    && Boolean(document.querySelector('img.blog-cover.is-big[src="https://poshworkplace.com/img.webp"]'))
    && /Alt text: A <b>meeting<\/b> room/.test(text()) && document.querySelector('nav a[aria-current="page"]').textContent === 'Blogs'
    && [...document.querySelectorAll('.breadcrumb a')].map((a) => a.textContent).join('|') === 'Blogs|POSH Workplace');
  check(`${role}: chips under the title: client (initials, links to its blogs), platform and written date`,
    Boolean(document.querySelector('#blog-meta a.meta-chip.is-client[href="#/blogs/CL-0002"] .meta-chip-avatar'))
    && /POSH Workplace/.test($('#blog-meta').textContent) && $('#blog-meta').querySelectorAll('.meta-chip').length >= 3
    && /Written /.test($('#blog-meta').textContent));
  check(`${role}: no Google Sheet links on the blog page (the sheet library was removed)`,
    !document.querySelector('a[href*="docs.google.com/spreadsheets"]') && !$('#h-sheet') && !/Blog_Library/.test(text()));
  check(`${role}: suggested back-links listed as text, https only`, document.querySelectorAll('#backlinks > li').length === 1
    && Boolean(document.querySelector('#backlinks a[href="https://poshworkplace.com/blog/ic-guide/"][target="_blank"]'))
    && /IC guide <b>/.test($('#backlinks').textContent) && !document.querySelector('#backlinks b')
    && [...document.querySelectorAll('#backlinks .chip')].map((c) => c.textContent).join() === 'posh compliance audit');
  check(`${role}: Google search preview with its checks`, $('.serp-title').textContent === 'POSH policy guide for small offices in India'
    && /poshworkplace.com › posh-policy-guide/.test($('.serp-url').textContent)
    && document.querySelectorAll('.check-list[aria-label="SEO checks"] > li').length === 6 && /6 of 6 checks pass/.test($('#seo-score').textContent));
  check(`${role}: sources with dates and the flagged claims, as text, https only`, $('#fact-headline').textContent === '1 claim contradicts the sources'
    && document.querySelectorAll('#fact-sources > li').length === 2
    && Boolean(document.querySelector('#fact-sources a[href="https://wcd.gov.in/posh.pdf"][target="_blank"]'))
    && !document.querySelector('#fact-sources a[href^="javascript"]') && /POSH <b>Handbook<\/b>/.test($('#fact-sources').textContent)
    && /2 November 2026/.test($('#fact-sources').textContent) && /Cited in the article/.test($('#fact-sources').textContent)
    && /Members serve <i>5<\/i> years/.test($('#fact-flagged').textContent) && /S1 says: not exceeding 3 years/.test($('#fact-flagged').textContent)
    && !document.querySelector('#fact-flagged i, #fact-sources b'));
  check(`${role}: the article is rebuilt safely`, /Every POSH policy needs a committee/.test(art.textContent)
    && !art.querySelector('script, iframe, img, [onclick]') && !document.querySelector('a[href^="javascript"]')
    && Boolean(art.querySelector('a[href="https://poshworkplace.com/committee/"][rel="noopener noreferrer"]'))
    && Boolean(art.querySelector('.article-table th[scope="col"]')) && !window.hacked && /2 sections/.test(text()));
  $('#article-toggle').click();
  check(`${role}: the whole article unfolds`, !art.classList.contains('is-folded') && $('#article-toggle').getAttribute('aria-expanded') === 'true');
  check(`${role}: internal links, keywords and history`, $('#h-links').closest('section').querySelectorAll('.link-table > li').length === 1
    && /internal committee/.test(text()) && /#812/.test(text()) && /7 min read/.test(text()));
  check(`${role}: At a glance hides the slug, request ID and old sheet row`,
    !/URL slug|Request ID|req_abcdef123456|Old Sheet1 row/.test($('#h-glance').closest('section').textContent)
    && Boolean($('#h-glance').closest('section').querySelector('.site-pill')));
  await nav('#/blog/CL-0001-tp_c000000001');
  check(`${role}: a queued blog shows only what is known, with no empty placeholders`, /Not written yet/.test(text())
    && Boolean(document.querySelector('[data-waiting]')) && /Topics planned from the client's website/.test(text())
    && !document.querySelector('.blog-cover.is-big') && !$('.serp') && !$('#article-body') && !$('#h-links')
    && !/Not yet|Chosen when written|URL slug|Length/.test($('#h-glance').closest('section').textContent)
    && /gst late fee/i.test(text()) && !/--sync-library/.test(text()));
  await nav('#/blog/CL-0001-tp_ffffffffff');
  check(`${role}: unknown blog`, /Blog not found/.test(text()));
  await nav('#/blog/not-a-blog');
  check(`${role}: a malformed blog link goes nowhere`, location.hash === '#/clients');
  await nav('#/blogs');
  check(`${role}: status changes only with the permission`, Boolean($('#change-CL-0001-tp_0123456789')) === PERMS[role].includes('blogs.review'));
  await nav('#/blogs/CL-0002');
  check(`${role}: one client's blogs, without group rows`, rows().length === 1 && !document.querySelector('tr.table-group')
    && $('#blog_client').value === 'CL-0002' && /Blogs: POSH Workplace/.test(text()));
  await nav('#/blogs/CL-0999');
  check(`${role}: unknown client on the blogs page`, /Client not found/.test(text()));
  await nav('#/clients/CL-0001');
  check(`${role}: client page links to its blogs`, $('#open-blogs') && $('#open-blogs').getAttribute('href') === '#/blogs/CL-0001');
  await editScenario();
  await imageScenario();
  await discordScenario();
}

// The featured image box: replace, remove, logo on/off, corner and size, alt text, preview.
// Admins and managers only; nothing changes until "Use this image".
async function imageScenario() {
  const reviewer = PERMS[role].includes('blogs.review');
  const B = 'CL-0001-tp_8888888888';
  const STORE = 'https://proj.supabase.co/storage/v1/object/public/blog-images/req_img1234567/';
  const OLD = 'CL-0001-tp_7777777777';
  const base = { client_id: 'CL-0001', status: 'in_review', review_flag: '', last_error: '', meta_description: 'm', content_html: '<p>x</p>',
    slug: 's', seo_title: 'S', word_count: 1, created_at: '2026-12-15T10:00:00Z', status_changed_at: '2026-12-15T10:00:00Z', status_changed_by: 'pipeline' };
  db.blogs.push({ ...base, blog_id: B, title: 'Image blog', request_id: 'req_img1234567', featured_image_url: `${STORE}featured-1.webp`,
    featured_image_alt: 'A desk', image_base_url: `${STORE}base-1.webp`, image_settings: { logo: true, position: 'bottom-right', size: 'medium', headline: false } },
  { ...base, blog_id: OLD, title: 'Old image blog', request_id: 'req_old1234567', featured_image_url: `${STORE}featured-0.webp`, image_base_url: '', image_settings: {} });
  await nav(`#/blog/${B}`);
  await tick();
  check(`${role}: Edit image only for admins and managers`, Boolean($('#image-edit')) === reviewer && !$('#image-box'));
  if (reviewer) {
    $('#image-edit').click();
    await tick(); await tick();
    check(`${role}: the image box opens with the saved settings`, Boolean($('#image-box')) && $('#image-logo').checked
      && $('#image-position').value === 'bottom-right' && $('#image-size').value === 'medium' && $('#image-alt').value === 'A desk'
      && !$('#image-preview').disabled && Boolean($('#image-remove')) && $('#image-edit').getAttribute('aria-expanded') === 'true');
    $('#image-logo').checked = false;
    $('#image-logo').dispatchEvent(new window.Event('change'));
    check(`${role}: corner and size are off while the logo is hidden`, $('#image-position').disabled && $('#image-size').disabled);
    $('#image-logo').checked = true;
    $('#image-logo').dispatchEvent(new window.Event('change'));
    $('#image-position').value = 'top-left';
    $('#image-size').value = 'large';
    $('#image-preview').click();
    await tick(); await tick();
    const ask_ = log.filter((l) => l.rpc === 'request_image_preview').pop();
    check(`${role}: Preview asks the pipeline with the chosen corner and size`, ask_ && ask_.args.p_blog_id === B && ask_.args.p_upload === ''
      && ask_.args.p_settings.position === 'top-left' && ask_.args.p_settings.size === 'large' && ask_.args.p_settings.logo === true
      && /Waiting for the pipeline/.test($('#image-status').textContent) && $('#image-preview').disabled);
    Object.assign(db.blog_actions[0], { status: 'done', message: 'Preview ready. Check it, then click Use this image.',
      result_url: `${STORE}featured-2.webp`, result: { base_url: `${STORE}base-1.webp`, settings: ask_.args.p_settings }, finished_at: '2026-12-16T11:00:00Z' });
    await new Promise((r) => setTimeout(r, 2700));
    await tick();
    check(`${role}: the preview shows with Use this image`, Boolean($('#image-use'))
      && Boolean(document.querySelector(`#image-result img[src="${STORE}featured-2.webp"]`)));
    check(`${role}: the featured image is unchanged until then`, document.querySelector('.blog-cover.is-big').getAttribute('src') === `${STORE}featured-1.webp`);
    $('#image-use').click();
    await tick(); await tick(); await tick();
    check(`${role}: Use this image makes it the featured image`, log.some((l) => l.rpc === 'apply_image_preview')
      && document.querySelector('.blog-cover.is-big').getAttribute('src') === `${STORE}featured-2.webp`
      && $('#image-position').value === 'top-left' && /Changed .* by me@team.test/.test($('#image-box').textContent));

    // Replace with an upload
    const f = new window.File([new Uint8Array([137, 80, 78, 71])], 'team.png', { type: 'image/png' });
    Object.defineProperty($('#image-file'), 'files', { value: [f], configurable: true });
    $('#image-file').dispatchEvent(new window.Event('change'));
    $('#image-preview').click();
    await tick(); await tick(); await tick();
    const up = log.filter((l) => l.upload).pop();
    const ask2 = log.filter((l) => l.rpc === 'request_image_preview').pop();
    check(`${role}: a replacement is uploaded under uploads/ and previewed`, up && /^uploads\/[0-9a-f-]{36}\.png$/.test(up.upload)
      && ask2.args.p_upload === up.upload && /team\.png/.test($('#image-chosen').textContent));
    db.blog_actions.forEach((a) => Object.assign(a, { status: 'failed', message: 'x' }));
    const bad = new window.File(['x'], 'doc.pdf', { type: 'application/pdf' });
    Object.defineProperty($('#image-file'), 'files', { value: [bad], configurable: true });
    $('#image-file').dispatchEvent(new window.Event('change'));
    check(`${role}: a file that is not an image is refused in the browser`, !/doc\.pdf/.test($('#image-chosen').textContent));

    $('#image-alt').value = '  A chart of rates ';
    $('#image-alt-save').click();
    await tick(); await tick(); await tick();
    check(`${role}: alt text is saved`, log.some((l) => l.rpc === 'save_image_alt' && l.args.p_alt === '  A chart of rates ')
      && db.blogs.find((x) => x.blog_id === B).featured_image_alt === 'A chart of rates');

    $('#image-remove').click();
    await tick(); await tick(); await tick();
    check(`${role}: Remove image leaves the blog without one`, log.some((l) => l.rpc === 'remove_featured_image')
      && Boolean(document.querySelector('.blog-cover.is-big.is-empty')) && !$('#image-remove'));

    // An image made before editing: the logo is part of it.
    await nav(`#/blog/${OLD}`);
    await tick();
    $('#image-edit').click();
    await tick(); await tick();
    check(`${role}: an old image says the logo is part of it and asks for a replacement`, /made before image editing/.test($('#image-box').textContent)
      && $('#image-logo').disabled && $('#image-preview').disabled && !$('#image-alt').disabled);
  }
  db.blogs = db.blogs.filter((x) => x.blog_id !== B && x.blog_id !== OLD);
  db.blog_actions.length = 0;
}

// TK-1572: copy with formatting for everyone; edit in place, send to WordPress and update the
// sheet for admins and managers only (blogs.review).
async function editScenario() {
  const reviewer = PERMS[role].includes('blogs.review');
  const B = 'CL-0001-tp_9999999999';
  db.blogs.push({ blog_id: B, client_id: 'CL-0001', title: 'GST returns', status: 'in_review', review_flag: '', last_error: '',
    meta_description: 'How to file GST returns.', content_html: '<h2>Filing</h2><p>File on time, see <a href="https://www.gst.gov.in/">the portal</a>.</p><ul><li>GSTR-1</li></ul>',
    request_id: 'req_edit123456', slug: 'gst-returns', seo_title: 'GST returns', word_count: 8, created_at: '2026-12-15T10:00:00Z',
    status_changed_at: '2026-12-15T10:00:00Z', status_changed_by: 'pipeline' });
  await nav(`#/blog/${B}`);
  await tick();
  check(`${role}: copy buttons for the title, description and article`, Boolean($('#copy-title') && $('#copy-meta') && $('#copy-article')));
  $('#copy-article').click();
  await tick();
  const copied = clip[clip.length - 1] || {};
  check(`${role}: Copy article keeps the formatting and says Copied`, /<h2>Filing<\/h2>/.test(copied.html || '') && /<ul><li>GSTR-1<\/li><\/ul>/.test(copied.html)
    && /rel="noopener noreferrer nofollow"/.test(copied.html) && /^Filing\n\nFile on time/.test(copied.text) && /Copied/.test($('#copy-article').textContent));
  $('#copy-title').click();
  await tick();
  check(`${role}: Copy title copies plain text`, clip[clip.length - 1].text === 'GST returns' && clip[clip.length - 1].html === undefined);
  check(`${role}: Edit and the WordPress button only for admins and managers`,
    Boolean($('#article-edit')) === reviewer && Boolean($('#send-wordpress-draft')) === reviewer && !$('#send-sheet-sync'));
  if (reviewer) {
    $('#article-edit').click();
    await tick(); await tick();
    check(`${role}: the editor opens with the title, description and article`, $('#edit-title').value === 'GST returns'
      && $('#edit-meta').value === 'How to file GST returns.' && /File on time/.test($('#edit-article').textContent)
      && Boolean(document.querySelector('[role="toolbar"]')) && document.activeElement === $('#edit-title'));
    $('#edit-title').value = '  GST returns, step by step ';
    $('#edit-article').append(Object.assign(document.createElement('div'), { textContent: 'A new line <b>here</b>' }));
    const sc = document.createElement('script'); sc.textContent = 'window.hacked = 3'; $('#edit-article').append(sc);
    $('#edit-form').dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick(); await tick();
    const call = log.filter((l) => l.rpc === 'save_blog_text').pop();
    check(`${role}: save sends clean HTML (a new line is a paragraph, scripts dropped)`, call && call.args.p_blog_id === B
      && /<p>A new line &lt;b&gt;here&lt;\/b&gt;<\/p>$/.test(call.args.p_content_html) && !/script/.test(call.args.p_content_html)
      && /<h2>Filing<\/h2>/.test(call.args.p_content_html) && !window.hacked);
    check(`${role}: after saving the page shows the new text, who edited and when`, !$('#edit-form') && $('h1').textContent === 'GST returns, step by step'
      && /A new line <b>here<\/b>/.test($('#article-body').textContent) && /Edited .* by me@team.test/.test(text()));
    // No test site: until the client's WordPress is set up and tested, Send waits and the box offers the setup.
    check(`${role}: without a WordPress login nothing can be sent, and no test site is offered`, $('#send-wordpress-draft').disabled
      && !/test site/i.test($('#send-box').textContent)
      && (role === 'admin' ? Boolean(document.querySelector('#send-setup #wp-setup')) && /not set up for this client yet/.test($('#send-box').textContent)
        : /Ask an admin/.test($('#send-box').textContent) && !$('#send-setup')));
    if (role === 'admin') {
      [...document.querySelectorAll('#send-setup button')].find((x) => /Set up WordPress publishing/.test(x.textContent)).click();
      await tick();
      $('#wp_url').value = 'https://bakshiandassociates.com';
      $('#wp_user').value = 'editor';
      $('#wp_pw').value = 'abcd efgh ijkl mnop qrst uvwx';
      document.querySelector('#send-setup form').dispatchEvent(new window.Event('submit', { cancelable: true }));
      await tick(); await tick(); await tick(); await tick();
      check('the login is saved from the blog page, then it asks for Test connection', log.some((l) => l.rpc === 'set_client_wordpress'
        && l.args.p_client_id === 'CL-0001') && /Run Test connection below/.test($('#send-box').textContent) && $('#send-wordpress-draft').disabled
        && Boolean($('#wp-test')));
    }
    db.client_wordpress = db.client_wordpress.filter((r) => r.client_id !== 'CL-0001').concat([{ client_id: 'CL-0001',
      site_url: 'https://bakshiandassociates.com', username: 'editor', set_at: '2026-12-14T09:00:00Z', set_by: 'panel:me@team.test',
      tested_at: '2026-12-14T09:01:00Z', test_ok: true, test_message: 'Connected as editor' }]);
    await nav('#/blogs');
    await nav(`#/blog/${B}`);
    await tick();
    check(`${role}: once the login passed its test, Send works and the setup is gone`, !$('#send-wordpress-draft').disabled && !$('#send-setup'));
    $('#send-wordpress-draft').click();
    await tick(); await tick();
    check(`${role}: Send to WordPress asks the pipeline and shows it is waiting`,
      log.some((l) => l.rpc === 'request_blog_action' && l.args.p_kind === 'wordpress_draft' && l.args.p_blog_id === B)
      && /Waiting for the pipeline/.test($('#send-box').textContent) && $('#send-wordpress-draft').disabled);
    Object.assign(db.blog_actions[0], { status: 'done', message: 'Draft created on test.example (post #301). Nothing was published.',
      result_url: 'https://test.example/wp-admin/post.php?post=301&action=edit', finished_at: '2026-12-16T10:01:00Z' });
    db.blogs.find((x) => x.blog_id === B).draft_url = 'https://test.example/?p=301';
    await new Promise((r) => setTimeout(r, 2700));
    await tick(); await tick();
    check(`${role}: when the draft is made the page links to it`, /Draft created on test.example/.test(text())
      && Boolean(document.querySelector('#send-box a[href="https://test.example/wp-admin/post.php?post=301&action=edit"]'))
      && /Send again with the latest text/.test($('#send-wordpress-draft').textContent));
    check(`${role}: no Update Google Sheet button`, !$('#send-sheet-sync') && !/Google Sheet/.test($('#send-box').textContent));
    {
      // WordPress categories: chosen by the pipeline from the client's own, changed here.
      const blog = db.blogs.find((x) => x.blog_id === B);
      Object.assign(blog, { wp_categories: [{ id: 14, name: 'Legal Procedures' }], wp_categories_set_by: 'auto',
        wp_category_options: [{ id: 14, name: 'Legal Procedures' }, { id: 12, name: 'Legal Advices' }, { id: 11, name: 'Law & Policy' }] });
      await nav(`#/blog/${B}`);
      await tick();
      check(`${role}: the blog page shows the WordPress categories it will go in`,
        /Legal Procedures/.test($('#wp-categories').textContent) && /Never "Uncategorized"/.test($('#wp-categories').textContent));
      $('#edit-categories').click();
      await tick();
      const box12 = document.querySelector('#wp-categories input[value="12"]');
      box12.checked = true;
      $('#save-categories').click();
      await tick(); await tick(); await tick();
      check(`${role}: changing them saves the team's choice`,
        log.some((l) => l.rpc === 'set_blog_wp_categories' && l.args.p_blog_id === B && JSON.stringify(l.args.p_ids) === '[14,12]')
        && /Legal Advices/.test($('#wp-categories').textContent) && /Set by the team/.test($('#wp-categories').textContent));
    }
    db.blog_actions.forEach((a) => Object.assign(a, { status: 'done', finished_at: '2026-12-16T10:02:00Z' }));
    // A published blog is not editable and cannot be sent.
    await nav('#/blog/CL-0002-tp_eeeeeeeeee');
    await tick();
    check(`${role}: a published blog is locked; a client not on WordPress gets no Send button`, !$('#article-edit')
      && !$('#send-wordpress-draft') && /not WordPress: preview the blog here and copy the article/.test(text()));
  }
  db.client_wordpress = db.client_wordpress.filter((r) => r.client_id !== 'CL-0001');
  db.blogs = db.blogs.filter((x) => x.blog_id !== B);
  db.blog_actions.length = 0;
}

// Discord notifications per client: the switch on the client page.
async function discordScenario() {
  await nav('#/clients/CL-0001');
  delete db.clients[0].discord_notifications;     // never set: a new client
  await nav('#/clients/CL-0002'); await nav('#/clients/CL-0001');
  const box = $('#discord-on');
  check(`${role}: Discord notifications switch on the client page, off for a new client`, Boolean(box) && !box.checked
    && box.disabled === !PERMS[role].includes('clients.write') && /Nothing about this client is posted in Discord/.test(text()));
  if (!PERMS[role].includes('clients.write')) return;
  box.checked = true;
  box.dispatchEvent(new window.Event('change'));
  await tick(); await tick(); await tick();
  check(`${role}: turning it on saves it`, log.some((l) => l.table === 'clients' && l.op === 'update' && l.payload.discord_notifications === true)
    && $('#discord-on') && $('#discord-on').checked);
  $('#discord-on').checked = false;
  $('#discord-on').dispatchEvent(new window.Event('change'));
  await tick(); await tick(); await tick();
  check(`${role}: and back off`, db.clients[0].discord_notifications === false
    && /Nothing about this client is posted in Discord/.test(text()));
}

// Contributors and viewers (TK-1530): they see everything they may read, and none of the
// controls they may not use. (The database refuses those calls anyway: database.test.mjs.)
// Activity in the top bar: each role sees its own operations, and marks them read for itself.
async function activityScenario() {
  db.activity_reads = [];
  await nav('#/overview');
  check(`${role}: no activity or alerts cards on the Overview`, !$('main #activity') && !$('.card #h-activity') && !$('#h-alerts'));
  $('#activity-bell').click();   // jsdom has no popovers: the click opens the dropdown, which loads the list
  await tick(); await tick(); await tick();
  const seen = () => [...document.querySelectorAll('[data-activity]')].map((li) => Number(li.dataset.activity));
  const want = { admin: [1, 2, 3, 4, 5], manager: [1, 2, 3, 5], contributor: [1, 5], viewer: [1, 5] }[role];
  check(`${role}: activity shows the operations this role may do`, JSON.stringify(seen()) === JSON.stringify(want)
    && new RegExp(`${want.length} unread`).test($('#activity-menu').textContent)
    && $('#activity-bell .bell-badge').textContent === String(want.length));
  check(`${role}: activity is text, with who did it, the client and the blog`, /“GST <b>guide<\/b>” is In Review/.test($('#activity-menu').textContent)
    && !$('#activity-menu b') && /by pipeline/.test($('[data-activity="1"]').textContent)
    && $('[data-activity="1"] a[href="#/clients/CL-0001"]') && $('[data-activity="1"] a[href="#/blog/CL-0001-tp_0123456789"]'));
  if (want.includes(2)) check(`${role}: a WordPress draft message links to the draft`, Boolean($('[data-activity="2"] a[href="https://example.com/?p=1"]')));
  $('[data-activity="1"] .bell-read').click();
  await tick(); await tick();
  check(`${role}: mark one activity read (for me) hides it`, log.some((l) => l.rpc === 'mark_activity_read' && JSON.stringify(l.args.p_ids) === '[1]')
    && !seen().includes(1) && new RegExp(`${want.length - 1} unread`).test($('#activity-menu').textContent));
  $('#activity_show_read').click();
  await tick();
  check(`${role}: show read brings it back, marked Read`, seen().includes(1) && $('[data-activity="1"]').classList.contains('is-read')
    && /Read/.test($('[data-activity="1"]').textContent));
  $('#activity_read_all').click();
  await tick(); await tick();
  check(`${role}: mark all activity read`, log.some((l) => l.rpc === 'mark_activity_read' && !l.args.p_ids)
    && /nothing new/.test($('#activity-menu').textContent) && !$('#activity_read_all') && $('#activity-bell .bell-badge').hidden);
  $('#activity_show_read').click();
  await tick();
  check(`${role}: nothing new after mark all`, seen().length === 0 && /Nothing new/.test($('#activity-menu').textContent));
  $('#activity-bell').click();
  check(`${role}: activity closed again`, !$('#activity-menu .bell-head'));
  db.activity_reads = [];
}

async function readOnlyScenario() {
  const buttons = (label) => [...document.querySelectorAll('button')].filter((b) => b.textContent === label);
  const links = (label) => [...document.querySelectorAll('a')].filter((a) => a.textContent === label);
  check(`${role}: client list readable`, /Bakshi & Associates/.test(text()) && /POSH Workplace/.test(text()));
  check(`${role}: no add, edit, pause or reactivate`, !links('Add client').length && !links('Edit').length
    && !buttons('Pause').length && !buttons('Reactivate').length && links('View').length === 2);
  check(`${role}: no team link`, !links('Team members').length);
  check(`${role}: role shown`, document.querySelector('[data-role]').dataset.role === role);
  await nav('#/clients/new');
  check(`${role}: the add form is not reachable`, location.hash === '#/clients');
  await nav('#/clients/CL-0001/edit');
  check(`${role}: the edit form is not reachable`, location.hash === '#/clients/CL-0001');
  await nav('#/clients/CL-0001');
  check(`${role}: client page readable, no edit, pause or delete`, /Content profile/.test(text())
    && !links('Edit settings').length && !buttons('Pause client').length && !buttons('Delete').length);
  await tick();
  check(`${role}: no Generate blog button`, !$('#generate-blog') && $('#generate-box'));
  check(`${role}: the schedule is shown, but no Schedule blogs button`, !$('#schedule-blogs') && !$('#schedule-off')
    && /2 a week on Tue, Thu/.test($('#schedule-box').textContent));
  check(`${role}: no WordPress login card, login never read`, !/WordPress publishing/.test(text())
    && !log.some((l) => l.table === 'client_wordpress') && /Approved blogs go to/.test(text()));
  const rowOf = (id) => [...document.querySelectorAll('tbody tr')].find((r) => r.querySelector(`a[href="#/blog/${id}"]`));
  const change = (id) => [...rowOf(id).querySelectorAll('button')].find((b) => b.textContent === 'Change status');
  check(`${role}: cannot approve or publish from review`, !change('CL-0001-tp_0123456789') && !change('CL-0001-tp_bbbbbbbbbb'));
  if (role === 'contributor') {
    check('contributor: a draft can be sent for review', Boolean(change('CL-0001-tp_dddddddddd')));
    change('CL-0001-tp_dddddddddd').click();
    await tick();
    const opts = [...$('#mv_status').options];
    check('contributor: the only move is "Send for review"', opts.length === 1 && opts[0].value === 'in_review' && /Send for review/.test(opts[0].textContent));
    $('.status-form').dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick(); await tick();
    check('contributor: submit for review calls move_blog_status', log.some((l) => l.rpc === 'move_blog_status'
      && l.args.p_blog_id === 'CL-0001-tp_dddddddddd' && l.args.p_status === 'in_review'));
    check('contributor: no alerts read', !log.some((l) => l.table === 'notifications') && !/Alerts/.test(text()));
  } else {
    check('viewer: no status changes at all', !buttons('Change status').length);
    check('viewer: the client page shows its unread alerts', $('.alert-chip').textContent === '1 unread alert'
      && $('#alerts-bell .bell-badge').textContent === '1');
    $('#alerts-bell').click();
    await tick(); await tick();
    check('viewer: the bell lists this client\'s unread alerts, but not "Mark read"',
      JSON.stringify([...document.querySelectorAll('[data-bell-alert]')].map((li) => Number(li.dataset.bellAlert))) === '[1]'
      && !document.querySelector('.bell-read') && !document.querySelector('#bell_read_all'));
    $('#alerts-bell').click();
  }
  await blogsScenario();
  await nav('#/calendar');
  await tick();
  check(`${role}: calendar readable, no move, topic, swap, pause or schedule link`, Boolean(document.querySelector('tr[data-slot="11"]'))
    && !buttons('Move').length && !buttons('Change topic').length && !buttons('Swap').length && !buttons('Pause client').length
    && !links('Schedule settings').length);
  await nav('#/overview');
  check(`${role}: overview readable`, Boolean(document.querySelector('tr[data-client="CL-0001"]')));
  check(`${role}: the alerts bell only with alerts.view`, Boolean($('#alerts-bell')) === (role === 'viewer') && Boolean($('#activity-bell')));
  await nav('#/team');
  check(`${role}: sent back from the team page`, location.hash === '#/clients');
  check(`${role}: never called a write`, !log.some((l) => ['insert', 'update', 'delete', 'upsert'].includes(l.op))
    && !log.some((l) => l.rpc && /^(calendar_|set_|remove_|add_|mark_notifications)/.test(l.rpc)));
  await activityScenario();   // marking activity read is personal: allowed for every role
  await auditsScenario();
}

// SEO audits, for every role: the sidebar page, filters in the address, the audit page, the PDF,
// and a client's own audits with "Run SEO audit" for those who may run one.
const downloads = [];
window.HTMLAnchorElement.prototype.click = function click() { if (this.hasAttribute('download')) downloads.push(this.getAttribute('download')); };
async function auditsScenario() {
  const canRun = role === 'admin' || role === 'manager';
  const auditRows = (sel = '#audit-history') => [...document.querySelectorAll(`${sel} tr[data-audit]`)].map((r) => r.dataset.audit);
  const lastList = () => log.filter((l) => l.rpc === 'list_seo_audits').at(-1).args;
  check(`${role}: SEO Audits in the navigation`, [...document.querySelectorAll('nav a')].some((a) => a.textContent === 'SEO Audits' && a.getAttribute('href') === '#/audits'));
  await nav('#/audits');
  await tick();
  check(`${role}: the history lists every audit of every client, newest first`, JSON.stringify(auditRows()) === '["2","1","3"]'
    && document.querySelector('nav a[aria-current="page"]').textContent === 'SEO Audits' && /3 audits/.test($('#audits-count').textContent));
  check(`${role}: a failed audit shows its error as text`, /spending cap <b>boom<\/b>/.test($('#audit-history').textContent) && !$('#audit-history b'));
  $('#audit_client').value = 'CL-0002'; $('#audit_client').dispatchEvent(new window.Event('change'));
  await tick();
  check(`${role}: filter by client, kept in the address`, JSON.stringify(auditRows()) === '["3"]' && lastList().p_client_id === 'CL-0002'
    && location.hash === '#/audits?client=CL-0002');
  $('#audit_client').value = ''; $('#audit_client').dispatchEvent(new window.Event('change'));
  await tick();
  $('#audit_type').value = 'schema'; $('#audit_type').dispatchEvent(new window.Event('change'));
  await tick();
  check(`${role}: filter by type`, JSON.stringify(auditRows()) === '["2"]' && location.hash === '#/audits?type=schema');
  $('#audit_type').value = ''; $('#audit_type').dispatchEvent(new window.Event('change'));
  await tick();
  $('#sort-health_score').click();
  await tick();
  check(`${role}: sort by score, highest first`, JSON.stringify(auditRows()) === '["1","2","3"]' && lastList().p_sort === 'health_score'
    && $('#sort-health_score').closest('th').getAttribute('aria-sort') === 'descending' && location.hash === '#/audits?sort=health_score');
  // GitHub #46: the target URL is a column of its own, and sorts.
  const urlCell = $('#audit-history tr[data-audit="1"] td[data-label="Target URL"]');
  check(`${role}: the target URL is a column`, Boolean(urlCell) && Boolean($('#sort-target_url')));
  $('#sort-target_url').click();
  await tick();
  check(`${role}: sort by target URL, A to Z`, lastList().p_sort === 'target_url' && lastList().p_desc === false
    && $('#sort-target_url').closest('th').getAttribute('aria-sort') === 'ascending');
  $('#sort-health_score').click();
  await tick();
  const back = location.hash;
  document.querySelector('#audit-history tr[data-audit="1"] td:last-child').click();
  await tick(); await tick();
  check(`${role}: a row opens its audit`, location.hash === '#/audit/1');
  check(`${role}: the audit page has every section`, ['SEO Health Score', 'Scores by category', 'Prioritised action plan', 'Findings (2)', 'About the crawl',
    'What could not be checked', 'Accounting firm', 'Remove noindex', 'Week 1'].every((t) => text().includes(t)));
  check(`${role}: findings most severe first, everything as text, unsafe links dropped`,
    document.querySelector('.audit-findings tbody tr').dataset.severity === 'Critical' && /<img src=x onerror=alert\(1\)>/.test(text())
    && !document.querySelector('.audit-findings img') && !document.querySelector('a[href^="javascript"]') && !document.querySelector('.audit-hero b'));
  [...document.querySelectorAll('.seg button')].find((b) => /^Critical/.test(b.textContent)).click();
  check(`${role}: findings filtered by severity`, document.querySelectorAll('.audit-findings tbody tr').length === 1);
  check(`${role}: "Back to history" keeps the filters`, $('#audit-back').getAttribute('href') === back && /Back to history/.test($('#audit-back').textContent));
  $('#export-pdf').click();
  await tick(); await tick();
  check(`${role}: Export PDF downloads the stored report as Client_AuditType_date.pdf`,
    log.some((l) => l.download === 'CL-0001/1-20261217T093100Z.pdf') && downloads.at(-1) === 'Bakshi_Associates_FullSite_2026-12-17.pdf');
  await nav('#/audit/2');
  await tick();
  check(`${role}: a schema audit shows the JSON-LD laid out, with a copy button`, /"@type": "Organization"/.test($('pre.code-block').textContent)
    && Boolean($('#copy-jsonld-0')) && /Phone number/.test(text()));
  $('#copy-jsonld-0 button, #copy-jsonld-0').click();
  await tick();
  check(`${role}: Copy JSON-LD puts the script tag on the clipboard`, /^<script type="application\/ld\+json">/.test((clip.at(-1) || {}).text || ''));
  if (role === 'admin') {
    $('#export-pdf').click();
    await new Promise((r) => setTimeout(r, 2800));
    await tick();
    check('admin: a PDF not made yet is asked for, then downloaded', log.some((l) => l.rpc === 'request_seo_audit_pdf' && l.args.p_audit_id === 2)
      && downloads.at(-1) === 'Bakshi_Associates_Schema_2026-12-18.pdf');
  }
  await nav('#/audit/3');
  check(`${role}: a failed audit says why`, /This audit failed: stopped at the \$3.00 spending cap <b>boom<\/b>/.test(text()) && !$('.alert b')
    && Boolean($('#audit-again')) === (canRun && db.clients[1].status === 'active'));
  check(`${role}: no PDF before an audit completed`, $('#export-pdf').disabled);
  await nav('#/audit/999');
  check(`${role}: an audit that does not exist says so`, /Audit not found/.test(text()));

  await nav('#/clients/CL-0001');
  await tick();
  check(`${role}: the client page lists only its own audits`, JSON.stringify(auditRows('#client-audits')) === '["2","1"]'
    && $('#open-audits').getAttribute('href') === '#/audits?client=CL-0001');
  check(`${role}: "Run SEO audit" only for admins and managers`, Boolean($('#run-audit')) === canRun);
  check(`${role}: SEO Audits is a button under the header actions, closed at first`, Boolean($('.client-hero .hero-actions > #seo-audits-toggle'))
    && $('#seo-audits-toggle').getAttribute('aria-expanded') === 'false' && $('#seo-audits').hidden
    && $('#seo-audits').parentElement === $('.client-hero') && !$('.detail-main #seo-audits'));
  $('#seo-audits-toggle').click();
  check(`${role}: the SEO Audits button opens the audits in place`, !$('#seo-audits').hidden && $('#seo-audits-toggle').getAttribute('aria-expanded') === 'true');
  $('#seo-audits-toggle').click();
  check(`${role}: and closes them again`, $('#seo-audits').hidden && $('#seo-audits-toggle').getAttribute('aria-expanded') === 'false');
  document.querySelector('#client-audits tr[data-audit="1"] td:last-child').click();
  await tick(); await tick();
  check(`${role}: from the client page, the audit goes back to the client`, location.hash === '#/audit/1'
    && $('#audit-back').getAttribute('href') === '#/clients/CL-0001' && /Back to Bakshi/.test($('#audit-back').textContent));
  if (!canRun) {
    check(`${role}: never asked to run or cancel an audit`, !log.some((l) => l.rpc === 'request_seo_audit' || l.rpc === 'cancel_seo_audit'));
    return;
  }
  await nav('#/clients/CL-0001');
  await tick();
  check('the five audit types', [...document.querySelectorAll('.audit-type input')].map((i) => i.value).join() === 'full,page,geo,schema,local'
    && $('#audit-type-full').checked && $('#audit_url').closest('.field').hidden);
  $('#audit-type-page').checked = true; $('#audit-type-page').dispatchEvent(new window.Event('change'));
  check('a single-page audit asks for the page', !$('#audit_url').closest('.field').hidden && $('#audit_url').value === 'https://bakshiandassociates.com/');
  $('#audit_url').value = 'https://evil.example/page';
  $('#audit-run form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('a page on another site is refused before asking', /not on the client's website \(bakshiandassociates.com\)/.test($('#audit_url-err').textContent)
    && !log.some((l) => l.rpc === 'request_seo_audit'));
  $('#audit_url').value = 'https://bakshiandassociates.com/services/';
  $('#audit-run form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick();
  const asked = log.find((l) => l.rpc === 'request_seo_audit');
  check('Run SEO audit starts a page audit of that page', asked && asked.args.p_client_id === 'CL-0001' && asked.args.p_type === 'page'
    && asked.args.p_target_url === 'https://bakshiandassociates.com/services/');
  const started = db.seo_audits.at(-1);
  check('its progress is shown, with Cancel', /Single page waiting to start/.test($('#audit-run').textContent) && Boolean($(`#audit-cancel-${started.audit_id}`)));
  check('a running audit opens the SEO Audits dropdown', !$('#seo-audits').hidden && $('#seo-audits-toggle').getAttribute('aria-expanded') === 'true');
  $('#seo-audits-toggle').click();
  // The fake ignores order(): put the new audit first so the progress poll finds it, as the real query does.
  db.seo_audits.unshift(db.seo_audits.pop());
  // GitHub #43: queued for 10 minutes behind another client's full audit is a normal wait, not a warning.
  started.created_at = new Date(Date.now() - 10 * 60 * 1000).toISOString();
  db.seo_audit_queue = { position: 2, ahead: 1, running: { audit_id: 1, client_id: 'CL-0002', client_name: 'Other Co', type: 'full', started_at: started.created_at } };
  await new Promise((r) => setTimeout(r, 4300));   // one progress poll (AUDIT_POLL_MS)
  check('closed by hand, the dropdown stays closed while the audit runs', $('#seo-audits').hidden
    && $('#seo-audits-toggle').getAttribute('aria-expanded') === 'false' && Boolean($(`#audit-cancel-${started.audit_id}`)));
  check('a queued audit shows its place in line and what is running, without the worker warning',
    /2nd in line\. Full site audit of Other Co is running now; this one starts after it\./.test($('#audit-run').textContent)
    && !/is the SEO worker running/.test($('#audit-run').textContent) && !$('#audit-run .tracker.is-warn'));
  db.seo_audit_queue = { position: 1, ahead: 0, running: null };
  await new Promise((r) => setTimeout(r, 4300));
  check('the worker warning shows only when nothing is running', /is the SEO worker running\?/.test($('#audit-run').textContent)
    && Boolean($('#audit-run .tracker.is-warn')));
  db.seo_audit_queue = null;
  started.created_at = new Date().toISOString();
  db.seo_audits.push(db.seo_audits.shift());
  $('#seo-audits-toggle').click();
  $(`#audit-cancel-${started.audit_id}`).click();
  await tick(); await tick();
  check('cancel a queued audit', log.some((l) => l.rpc === 'cancel_seo_audit' && l.args.p_audit_id === started.audit_id) && started.status === 'cancelled'
    && Boolean($('#run-audit')));
  $('#audit-type-geo').checked = true; $('#audit-type-geo').dispatchEvent(new window.Event('change'));
  $('#audit-run form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick();
  check('a GEO audit uses the client website', log.filter((l) => l.rpc === 'request_seo_audit').at(-1).args.p_type === 'geo'
    && db.seo_audits.at(-1).target_url === 'https://bakshiandassociates.com');
  db.seo_audits.at(-1).status = 'cancelled';   // leave nothing open for the checks after this
}

await import('../app.js');
await tick();
check('signed out: login screen', /Sign in/.test(text()) && $('#email') && $('#password'));
$('#email').value = 'me@team.test'; $('#password').value = 'pw';
$('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
await tick(); await tick(); await tick();
if (role === 'none') {
  check('not on the team: no data, sign-out offered', /not on the team list/.test(text()) && !/Bakshi/.test(text()));
} else if (role === 'deactivated') {
  check('deactivated: no data, told access was switched off', /access to the panel was switched off/.test(text()) && !/Bakshi/.test(text()));
} else if (readOnly) {
  await readOnlyScenario();
} else {
  check('client list after sign-in', /Clients/.test(text()) && /Bakshi & Associates/.test(text()) && /POSH Workplace/.test(text()));
  check('status pills, client IDs never shown', !/CL-\d{4}/.test(text()) && /Paused/.test(text()));
  check('team link only for admins', Boolean([...document.querySelectorAll('nav a')].find((a) => a.textContent === 'Team members')) === (role === 'admin'));
  check('role shown in the navigation', document.querySelector('[data-role]').dataset.role === role);
  const search = $('#q'); search.value = 'posh'; search.dispatchEvent(new window.Event('input'));
  check('search filters rows', document.querySelectorAll('tbody tr').length === 1 && /POSH/.test($('tbody').textContent));
  search.value = ''; search.dispatchEvent(new window.Event('input'));
  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === 'Paused').click();
  check('status filter', document.querySelectorAll('tbody tr').length === 1);
  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === 'All').click();
  const plat = $('#platform'); plat.value = 'wordpress'; plat.dispatchEvent(new window.Event('change'));
  check('platform filter', document.querySelectorAll('tbody tr').length === 1 && /Bakshi/.test($('tbody').textContent));
  plat.value = ''; plat.dispatchEvent(new window.Event('change'));
  [...document.querySelectorAll('tbody button')].find((b) => b.textContent === 'Reactivate').click();
  await tick();
  check('reactivate from the list', db.clients[1].status === 'active');

  // ---- blogs page ----
  await blogsScenario();
  await nav('#/blogs');
  $('#change-CL-0001-tp_0123456789').click();
  await tick();
  const press = async () => { $('.status-form').dispatchEvent(new window.Event('submit', { cancelable: true })); await tick(); await tick(); await tick(); };
  const moves = () => log.filter((l) => l.rpc === 'move_blog_status');
  $('#mv_status').value = 'rejected'; $('#mv_status').dispatchEvent(new window.Event('change'));
  check('rejecting asks for no reason', $('#mv_reason').closest('.hidden') !== null && $('#mv-read').matches('.hidden'));
  $('#mv_status').value = 'approved'; $('#mv_status').dispatchEvent(new window.Event('change'));
  check('approving a blog that failed its checks asks why, with a link to read it', $('#mv_reason').closest('.hidden') === null
    && !$('#mv-read').matches('.hidden') && $('#mv-read a').getAttribute('href') === '#/blog/CL-0001-tp_0123456789');
  const sent = moves().length;
  await press();
  check('without a reason nothing is sent', moves().length === sent && /at least 10 characters/.test($('dialog').textContent) && document.activeElement.id === 'mv_reason');
  $('#mv_reason').value = 'Read every section against the Act'; $('#mv_note').value = 'edited meanwhile';
  await press();
  check('an article changed meanwhile is explained', /The article changed after you opened it/.test($('dialog').textContent) && db.blogs[0].status === 'in_review');
  $('#mv_note').value = '';
  await press();
  check('the approval says which version was read, and why', moves().at(-1).args.p_version === 4 && moves().at(-1).args.p_reason === 'Read every section against the Act');
  check('approve from the blogs page', log.some((l) => l.rpc === 'move_blog_status' && l.args.p_blog_id === 'CL-0001-tp_0123456789' && l.args.p_status === 'approved')
    && /Approved/.test(document.querySelector('tr[data-blog="CL-0001-tp_0123456789"]').textContent) && location.hash === '#/blogs');
  db.blogs[0].status = 'in_review'; db.blogs[0].review_flag = 'needs_review';   // put back for the client page checks below
  await nav('#/clients');

  // ---- content calendar (TK-1528) ----
  check('calendar in the navigation', Boolean([...document.querySelectorAll('nav a')].find((a) => a.textContent === 'Content calendar')));
  await nav('#/calendar');
  await tick();
  const slotRow = (id) => document.querySelector(`tr[data-slot="${id}"]`);
  const btnIn = (row, label) => [...row.querySelectorAll('button')].find((b) => b.textContent === label);
  const istTime = (iso) => new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(iso));
  check('calendar lists the planned slots of the next 4 weeks', slotRow(11) && slotRow(12) && slotRow(13) && slotRow(14) && slotRow(15) && !slotRow(16)
    && !text().includes('Far topic'));
  check('topic, focus keyword and blog status shown, as text', /GST late fee <b>guide<\/b>/.test(slotRow(11).textContent)
    && /Focus keyword: gst late fee/.test(slotRow(11).textContent) && /Created/.test(slotRow(11).textContent) && !document.querySelector('#app b'));
  check('times in the client\'s zone', slotRow(11).textContent.includes(istTime(db.schedule_slots.find((x) => x.slot_id === 11).planned_at))
    && /Asia\/Kolkata/.test(slotRow(11).textContent));
  check('a moved slot says so and who changed it', /Moved from/.test(slotRow(12).textContent) && /Changed by me@team.test/.test(slotRow(12).textContent));
  check('a slot being generated cannot be changed', /Generating/.test(slotRow(14).textContent) && !btnIn(slotRow(14), 'Move'));
  check('an empty slot says the scheduler fills it', /No topic yet/.test(slotRow(13).textContent));
  check('client cards: schedule, pause, unscheduled client', /2 a week on Tue, Thu at 10:00 Asia\/Kolkata/.test(text())
    && /No schedule: its topics are generated as soon as they are queued/.test(text()));

  btnIn(slotRow(11), 'Move').click();
  await tick();
  const dateIn = $('#cal_date_11'); const timeIn = $('#cal_time_11');
  check('move form prefilled with the slot\'s local date and time', /^\d{4}-\d{2}-\d{2}$/.test(dateIn.value) && timeIn.value === istTime(db.schedule_slots.find((x) => x.slot_id === 11).planned_at));
  dateIn.value = '2020-01-01';
  dateIn.closest('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('a time in the past is refused before saving', /Pick a date and time in the future/.test(text()) && !log.some((l) => l.rpc === 'calendar_move_slot'));
  const target = new Date(Date.now() + 3 * DAY).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
  dateIn.value = target; timeIn.value = '09:15';
  dateIn.closest('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const mv = log.filter((l) => l.rpc === 'calendar_move_slot').at(-1);
  const [y, mo, d] = target.split('-').map(Number);
  check('move sends the IST time as UTC', mv && mv.args.p_slot_id === 11 && mv.args.p_planned_at === new Date(Date.UTC(y, mo - 1, d, 3, 45)).toISOString());

  btnIn(slotRow(13), 'Change topic').click();
  await tick();
  const topicOpts = [...$('#cal_topic_13').options].map((o) => o.value);
  check('topic choices: this client\'s free queued topics and backlog ideas only',
    JSON.stringify(topicOpts) === '["tp_c000000004","tp_c000000005"]');
  $('#cal_topic_13').value = 'tp_c000000004';
  $('#cal_topic_13').closest('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick();
  check('a change the database refuses is explained', /That topic is already planned for 01 Jan 2027/.test(text()) && !/Calendar:/.test(text()));
  $('#cal_topic_13').value = 'tp_c000000005';
  $('#cal_topic_13').closest('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const st = log.filter((l) => l.rpc === 'calendar_set_topic').at(-1);
  check('a backlog idea is put in the slot', st.args.p_slot_id === 13 && st.args.p_plan_id === 'tp_c000000005'
    && /Backlog idea: topic planning queues it/.test(slotRow(13).textContent));

  btnIn(slotRow(11), 'Swap').click();
  await tick();
  const swapOpts = [...$('#cal_swap_11').options].map((o) => o.value);
  check('swap offers this client\'s other open slots', JSON.stringify(swapOpts.sort()) === '["12","13","15"]');
  $('#cal_swap_11').value = '12';
  $('#cal_swap_11').closest('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const sw = log.filter((l) => l.rpc === 'calendar_swap_topics').at(-1);
  check('swap sends both slots', sw.args.p_slot_a === 11 && sw.args.p_slot_b === 12 && /TDS on rent/.test(slotRow(11).textContent));

  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === '2 weeks').click();
  await tick(); await tick();
  check('2 weeks hides later slots', slotRow(13) && !slotRow(15));
  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === '4 weeks').click();
  await tick(); await tick();
  const pickClient = $('#cal_client'); pickClient.value = 'CL-0001'; pickClient.dispatchEvent(new window.Event('change'));
  await tick(); await tick(); await tick();
  check('one client at a time', location.hash === '#/calendar/CL-0001' && slotRow(11)
    && ![...document.querySelectorAll('thead th')].some((t) => t.textContent === 'Client')
    && document.querySelectorAll('[data-cal-client]').length === 1);
  [...document.querySelectorAll('button')].find((b) => b.textContent === 'Pause client').click();
  await tick(); await tick(); await tick();
  check('pause from the calendar', db.clients[0].status === 'paused' && /Paused: nothing new is planned or generated/.test(text()));
  [...document.querySelectorAll('button')].find((b) => b.textContent === 'Resume client').click();
  await tick(); await tick(); await tick();
  check('resume from the calendar', db.clients[0].status === 'active');

  // ---- overview and alerts (TK-1529) ----
  check('overview in the navigation', Boolean([...document.querySelectorAll('nav a')].find((a) => a.textContent === 'Overview')));
  await nav('#/overview');
  const ovRow = (id) => document.querySelector(`tr[data-client="${id}"]`);
  const count = (id, key) => ovRow(id) && ovRow(id).querySelector(`[data-count="${key}"]`).textContent;
  check('overview asks for this week', log.some((l) => l.rpc === 'client_overview' && l.args.p_period === 'week'));
  check('one row per client with frequency and status', ovRow('CL-0001') && ovRow('CL-0002')
    && /2 a week · 1 done this week/.test(ovRow('CL-0001').textContent) && /No schedule/.test(ovRow('CL-0002').textContent)
    && /Paused/.test(ovRow('CL-0002').textContent) && /Active/.test(ovRow('CL-0001').textContent));
  check('counts per status', count('CL-0001', 'planned') === '2' && count('CL-0001', 'in_review') === '3' && count('CL-0001', 'failed') === '1'
    && count('CL-0002', 'published') === '1');
  check('behind with its reason; paused shown as paused', /Behind/.test(ovRow('CL-0001').textContent)
    && /1 slot\(s\) missed this week/.test(ovRow('CL-0001').textContent) && /Paused/.test(ovRow('CL-0002')
      .querySelector('[data-track] .pill').textContent));
  check('last generated, next planned and queued topics', /GST <i>guide<\/i>/.test(ovRow('CL-0001').textContent)
    && !ovRow('CL-0001').querySelector('i') && /GST late fee/.test(ovRow('CL-0001').textContent)
    && /1 slot this week without a topic/.test(ovRow('CL-0001').textContent) && /None yet/.test(ovRow('CL-0002').textContent));
  check('totals line', /All clients/.test($('tfoot').textContent));
  const alertItems = () => [...document.querySelectorAll('[data-alert]')].map((li) => Number(li.dataset.alert));
  const bellItems = () => [...document.querySelectorAll('[data-bell-alert]')].map((li) => Number(li.dataset.bellAlert));
  check('overview: no alerts card', !$('#h-alerts') && !alertItems().length);
  check('bell: unread count for every client, list only when open', $('#alerts-bell .bell-badge').textContent === '1'
    && /1 unread/.test($('#alerts-bell').getAttribute('aria-label')) && !bellItems().length);
  $('#alerts-bell').click();
  await tick(); await tick();
  check('bell: open lists the unread alerts of every client, as text', JSON.stringify(bellItems()) === '[1]' && /All clients · 1 unread/.test(text())
    && /<b>TDS guide<\/b>/.test(text()) && !document.querySelector('[data-bell-alert] b') && !/Read by me@team.test/.test(text())
    && Boolean(document.querySelector('[data-bell-alert="1"] a[href="#/clients/CL-0001"]')) && Boolean($('#bell_read_all')));
  $('#bell_show_read').click();
  check('bell show read: read alerts too, unread first', JSON.stringify(bellItems()) === '[1,2]' && /Posted to Discord 2 times/.test(text())
    && /Read by me@team.test/.test(text()) && $('#bell_show_read').getAttribute('aria-pressed') === 'true');
  $('#bell_show_read').click();
  $('[data-bell-alert="1"] .bell-read').click();
  await tick(); await tick();
  check('mark one read: it leaves the bell', log.some((l) => l.rpc === 'mark_notifications_read' && JSON.stringify(l.args.p_ids) === '[1]')
    && db.notifications[0].read_at && !bellItems().length && !$('#bell_read_all') && /Nothing unread/.test(text())
    && $('#alerts-bell .bell-badge').hidden && /all caught up/.test(text()));
  $('#alerts-bell').click();
  check('bell: closed again', !document.querySelector('.bell-head'));
  [...document.querySelectorAll('.seg button')].find((b) => b.textContent === 'This month').click();
  await tick(); await tick();
  check('switch to this month', log.filter((l) => l.rpc === 'client_overview').at(-1).args.p_period === 'month'
    && count('CL-0001', 'published') === '4' && /This month/.test(text()));
  db.notifications[0].read_at = null;
  db.notifications[1].read_at = null;
  await activityScenario();

  await nav('#/clients/CL-0001');
  check('client page: its unread alerts on a chip, no alerts card', /2 unread alerts/.test(text()) && !alertItems().length
    && $('#alerts-bell .bell-badge').textContent === '2');
  $('#alerts-bell').click();
  await tick(); await tick();
  check('bell on a client page: that client\'s alerts only', JSON.stringify(bellItems()) === '[1,2]' && /Bakshi[^·]*· 2 unread/.test(text())
    && !document.querySelector('[data-bell-alert] a[href^="#/clients/"]'));
  $('.bell-read').click();
  await tick(); await tick();
  check('bell: mark one read', JSON.stringify(log.filter((l) => l.rpc === 'mark_notifications_read').at(-1).args) === '{"p_ids":[1]}' && JSON.stringify(bellItems()) === '[2]' && $('.alert-chip').textContent === '1 unread alert');
  $('#bell_read_all').click();
  await tick(); await tick();
  check('mark all read for one client', log.some((l) => l.rpc === 'mark_notifications_read' && l.args.p_client_id === 'CL-0001')
    && db.notifications.filter((n) => n.client_id === 'CL-0001').every((n) => n.read_at)
    && !bellItems().length && $('.alert-chip').hidden && $('#alerts-bell .bell-badge').hidden);
  $('#alerts-bell').click();
  {
    const main = [...document.querySelectorAll('.detail-main > section')].map((el) => el.getAttribute('aria-labelledby'));
    const side = [...document.querySelectorAll('.detail-side > section')].map((el) => el.getAttribute('aria-labelledby'));
    check('client page: header without figures; content profile, create blogs, then the blogs (SEO audits are in the header)', Boolean(document.querySelector('.client-hero .page-header'))
      && !document.querySelector('.client-hero .stats') && JSON.stringify(main) === '["h-used","h-create","h-blogs"]'
      && Boolean(document.querySelector('.create-grid #generate-box')) && Boolean(document.querySelector('.create-grid #schedule-box')));
    check('client page: website, WordPress and the schedule head the side column', JSON.stringify(side.filter((x) => x !== 'h-wp').slice(0, 3)) === '["h-site","h-sch","h-discord"]'
      && (!side.includes('h-wp') || side.indexOf('h-wp') === 1));
    check('activity, then the bell, then the theme switch', $('.topbar-actions').firstElementChild === $('#activity-bell')
      && $('#alerts-bell').previousElementSibling === $('#activity-menu') && $('#alerts-menu').nextElementSibling.matches('.theme-toggle, button'));
  }
  check('client blogs table: titles open the blog, no Links column, never the sheet', !document.querySelector('a[href*="docs.google.com/spreadsheets"]')
    && Boolean(document.querySelector('tbody a[href="#/blog/CL-0001-tp_0123456789"]'))
    && ![...document.querySelectorAll('th')].some((th) => th.textContent === 'Links')
    && !document.querySelector('a[href^="javascript:"]') && !/Old Sheet1 row/.test(text()));
  check('calendar linked from the client page', Boolean(document.querySelector('a[href="#/calendar/CL-0001"]')));
  check('detail page, no IDs shown', /Content profile/.test(text()) && !/CL-\d{4}/.test(text()) && !/--plan-topics/.test(text()));
  {
    // "Generate blog": a request for the pipeline, then its progress in place of the button.
    await tick();
    const genBtn = $('#generate-blog');
    check('generate blog button on the client page', genBtn && !genBtn.disabled && /queue limits and the publishing schedule do not apply/.test(text()));
    genBtn.click();
    await tick(); await tick();
    check('generate blog asks the pipeline for this client', log.some((l) => l.rpc === 'request_blog_generation' && l.args.p_client_id === 'CL-0001')
      && /Waiting for the pipeline to start/.test(text()) && $('#generate-box .spinner') && $('#generate-box progress').value === 10 && !$('#generate-blog'));
    [...$('#generate-box').querySelectorAll('button')].find((b) => b.textContent === 'Cancel').click();
    await tick(); await tick();
    check('a queued generation can be cancelled', log.some((l) => l.rpc === 'cancel_blog_generation') && $('#generate-blog')
      && db.generate_requests[0].status === 'cancelled');
    // Newest first: the fake ignores order(), the panel asks for the newest request.
    db.generate_requests.unshift({ id: 2, client_id: 'CL-0001', status: 'writing', message: '', blog_id: 'CL-0001-tp_ffffffffff',
      title: 'GST <b>refunds</b>', requested_by_email: 'me@team.test', created_at: new Date().toISOString(), finished_at: null });
    await nav('#/clients/CL-0001');
    await tick();
    check('a running generation shows its step and title as text', /Writing “GST <b>refunds<\/b>”/.test(text())
      && $('#generate-box progress').value === 70 && /3\. Writing the blog/.test($('.generate-steps li.is-current').textContent)
      && !$('#generate-box b'));
    Object.assign(db.generate_requests[0], { status: 'failed', message: 'No new topic could be planned', finished_at: new Date().toISOString() });
    await nav('#/clients/CL-0001');
    await tick();
    check('a failed generation says why and offers the button again', /Generate blog failed: No new topic could be planned/.test(text()) && $('#generate-blog'));
    // Taken but unchanged for over 10 minutes: the pipeline may have stopped, so it can be stopped here.
    const old = new Date(Date.now() - 11 * 60 * 1000).toISOString();
    db.generate_requests.unshift({ id: 4, client_id: 'CL-0001', status: 'planning', message: '', blog_id: '', title: '',
      requested_by_email: 'me@team.test', created_at: old, started_at: old, updated_at: old, finished_at: null });
    await nav('#/clients/CL-0001');
    await tick();
    check('a request with no progress for 10 minutes offers Stop', /No progress for over 10 minutes/.test(text()) && $('#generate-cancel')
      && $('#generate-cancel').textContent === 'Stop' && !$('#generate-box .spinner'));
    $('#generate-cancel').click();
    await tick(); await tick();
    check('stopping it brings the button back', log.some((l) => l.rpc === 'cancel_blog_generation' && l.args.p_id === 4) && $('#generate-blog'));
    {
      // Just added: site research runs now, so Content profile shows a loader until it is saved.
      db.clients[0].created_at = new Date().toISOString();
      await nav('#/clients/CL-0001');
      check('a new client shows a research loader under Content profile', $('#research-progress .spinner') && !$('#content-profile')
        && /Auto-detecting the content profile from bakshiandassociates\.com/.test(text())
        && /1\. Reading the website/.test($('#research-progress .generate-steps li.is-current').textContent));
      db.site_profiles.push({ client_id: 'CL-0001', profile: { target_audience: 'Chartered accountants' }, profile_updated_at: new Date().toISOString(),
        logo_url: '', logo_checked_at: null, image_style: null, image_style_checked_at: null });
      await nav('#/clients/CL-0001');
      check('the loader waits for the image style once the profile is in (the uploaded logo skips the logo step)',
        /3\. Learning the featured image style/.test($('#research-progress .generate-steps li.is-current').textContent));
      db.site_profiles.at(-1).image_style_checked_at = new Date().toISOString();
      await nav('#/clients/CL-0001');
      check('the profile shows once research is complete', !$('#research-progress') && /Chartered accountants/.test($('#content-profile').textContent));
      // A content profile setting edited later: researched again with the change, shown as updating.
      db.site_profiles.at(-1).profile_updated_at = new Date(Date.now() - 60_000).toISOString();
      db.clients[0].profile_changed_at = new Date().toISOString();
      await nav('#/clients/CL-0001');
      check('an edited profile shows "updating with your changes" until it is researched again', $('#research-progress')
        && /Updating the content profile with your changes/.test(text()) && /Saved topic ideas made for the old profile were removed/.test(text()));
      db.site_profiles.at(-1).profile_updated_at = new Date(Date.now() + 1000).toISOString();
      await nav('#/clients/CL-0001');
      check('the updated profile shows once research saved it', !$('#research-progress') && Boolean($('#content-profile')));
      delete db.clients[0].profile_changed_at;
      db.site_profiles.pop();
      delete db.clients[0].created_at;
    }
    const was = db.clients[1].status;
    db.clients[1].status = 'paused';   // earlier steps may have reactivated it
    await nav('#/clients/CL-0002');
    await tick();
    db.clients[1].status = was;
    check('a paused client cannot generate', $('#generate-blog') && $('#generate-blog').disabled);
    {
      // "Schedule blogs": the publishing schedule set on the client page, then followed until it is planned.
      await nav('#/clients/CL-0001');
      await tick(); await tick();
      check('a scheduled client shows its schedule and Change schedule', $('#schedule-blogs')?.textContent === 'Change schedule'
        && $('#schedule-off') && /2 a week on Tue, Thu at 10:00 Asia\/Kolkata/.test($('#schedule-box').textContent));
      // The slot being written (slot 14, claimed): its progress under the schedule, as Generate blog shows it.
      const s14 = db.schedule_slots.find((x) => x.slot_id === 14);
      check('a scheduled blog being written shows its progress', $('#schedule-progress .spinner')
        && /Writing the scheduled blog for .*“GST/.test($('#schedule-progress').textContent)
        && /2\. Writing the blog/.test($('#schedule-progress .generate-steps li.is-current').textContent) && $('#schedule-blogs'));
      Object.assign(s14, { status: 'filled', updated_at: new Date().toISOString() });
      await nav('#/clients/CL-0001');
      await tick(); await tick();
      check('a scheduled blog that just finished is announced', !$('#schedule-progress')
        && /is ready In Review below/.test($('#schedule-box .alert.is-success')?.textContent || ''));
      Object.assign(s14, { status: 'failed', note: 'quality gate <b>failed</b>' });
      await nav('#/clients/CL-0001');
      await tick(); await tick();
      check('a scheduled blog that failed says why, as text', /The scheduled blog for .* failed: quality gate <b>failed<\/b>/.test($('#schedule-box .alert.is-danger')?.textContent || '')
        && !$('#schedule-box b'));
      Object.assign(s14, { updated_at: new Date(Date.now() - 3600e3).toISOString() });
      db.schedule_slots.push(calSlot(99, -60e3));
      await nav('#/clients/CL-0001');
      await tick(); await tick();
      check('a due slot without a topic shows its topic being planned', /is due: planning its topic first/.test($('#schedule-progress')?.textContent || ''));
      Object.assign(db.schedule_slots.at(-1), { status: 'missed', note: 'not filled within 6.0 h', updated_at: new Date().toISOString() });
      await nav('#/clients/CL-0001');
      await tick(); await tick();
      check('a missed slot is reported', /was missed: not filled within 6\.0 h/.test($('#schedule-box .alert.is-warning')?.textContent || ''));
      db.schedule_slots.pop();
      Object.assign(s14, { status: 'claimed', note: '' });
      delete s14.updated_at;
      await nav('#/clients/CL-0002');
      check('an unscheduled client offers Schedule blogs', $('#schedule-blogs')?.textContent === 'Schedule blogs' && !$('#schedule-off'));
      $('#schedule-blogs').click();
      await tick();
      check('Schedule blogs opens the schedule fields in place', $('#schedule-box #sched_count') && $('#schedule-save') && $('#schedule-cancel'));
      $('#sched_tz').value = 'Mars/Base';
      const writes = () => log.filter((l) => l.table === 'client_schedules' && l.op === 'upsert').length;
      const before = writes();
      $('#schedule-box form').dispatchEvent(new window.Event('submit', { cancelable: true }));
      await tick(); await tick();
      check('a bad schedule is not saved and says why', writes() === before && /Unknown time zone/.test($('#schedule-box').textContent));
      $('#sched_tz').value = 'Asia/Kolkata';
      $('#sched_count').value = '3';
      $('#schedule-box form').dispatchEvent(new window.Event('submit', { cancelable: true }));
      await tick(); await tick(); await tick();
      const row = db.client_schedules.find((x) => x.client_id === 'CL-0002');
      check('Schedule blogs saves a switched-on schedule for this client', row && row.enabled === true && row.blogs_per_period === 3
        && row.timezone === 'Asia/Kolkata' && writes() === before + 1);
      check('then it shows the calendar being planned', $('#schedule-box .spinner') && $('#schedule-box progress')
        && /Planning the content calendar/.test($('#schedule-box').textContent)
        && /2\. Planning the content calendar/.test($('#schedule-box .generate-steps li.is-current').textContent) && !$('#schedule-blogs'));
      Object.assign(row, { last_checked_at: new Date(Date.now() + 1000).toISOString(), next_slot_at: '2026-12-21T04:30:00Z' });
      await nav('#/clients/CL-0002');
      check('once the scheduler has looked, the next blog is shown', $('#schedule-blogs')?.textContent === 'Change schedule'
        && /3 a week at 10:00 Asia\/Kolkata/.test($('#schedule-box').textContent) && /Next blog:/.test($('#schedule-box').textContent));
      $('#schedule-off').click();
      await tick(); await tick(); await tick();
      check('Turn off switches the schedule off and keeps its rules', row.enabled === false && row.blogs_per_period === 3
        && $('#schedule-blogs')?.textContent === 'Schedule blogs');
      db.client_schedules = db.client_schedules.filter((x) => x.client_id !== 'CL-0002');   // later steps expect none
    }
    await nav('#/clients/CL-0001');
  }
  check('registry vs auto-detected badges', /Registry/.test(text()) && /Auto-detected/.test(text())
    && /Site research has not run for this client yet/.test(text()) && /Not researched yet/.test(text()));
  check('notes rendered as text, not HTML', !document.querySelector('#app img[src="x"]') && /<img src=x onerror/.test(text()));
  check('uploaded logo shown via signed URL', Boolean(document.querySelector('.avatar img[src^="https://proj.supabase.co/sign/"]')));
  check('no logo-size note on the client page', !$('#logo-small-note') && !/looks soft when enlarged/.test(text()));
  check('schedule and recent slots on the detail page', /2 a week on Tue, Thu at 10:00 Asia\/Kolkata/.test(text())
    && /Next slot/.test(text()) && /Missed/.test(text()) && /not filled within/.test(text()));
  check('blog status, flag and error shown as text', /In Review/.test(text()) && /Needs review \(quality gate\)/.test(text())
    && /401 <b>Unauthorized<\/b>/.test(text()) && !document.querySelector('#app b'));
  const rowOf = (id) => [...document.querySelectorAll('tbody tr')].find((r) => r.querySelector(`a[href="#/blog/${id}"]`));
  check('no status change offered for a failed blog (the pipeline retries it)',
    ![...rowOf('CL-0001-tp_aaaaaaaaaa').querySelectorAll('button')].some((b) => b.textContent === 'Change status'));
  [...rowOf('CL-0001-tp_0123456789').querySelectorAll('button')].find((b) => b.textContent === 'History').click();
  await tick();
  check('status history listed, notes as text', /Draft → In Review/.test(text()) && /<script>x<\/script>/.test(text()) && !document.querySelector('#app script'));
  check('the history opens in a dialog naming the blog', /GST guide/.test($('dialog').textContent) && Boolean($('dialog .history')));
  $('dialog button[aria-label="Close"]').click();
  check('the history dialog closes', !$('dialog'));
  [...rowOf('CL-0001-tp_0123456789').querySelectorAll('button')].find((b) => b.textContent === 'Change status').click();
  await tick();
  check('the status form opens in a dialog naming the blog and its status', /GST guide/.test($('dialog').textContent) && /In Review/.test($('dialog .pill').textContent) && Boolean($('dialog .status-form')));
  check('errors and hints are tied to their inputs', $('#mv_url').getAttribute('aria-describedby').split(' ').every((id) => document.getElementById(id)));
  const opts = [...$('#mv_status').options].map((o) => o.value);
  check('from review: approve, reject or mark published', JSON.stringify(opts) === '["approved","rejected","published"]');
  check('live URL only asked for when publishing', $('#mv_url').closest('.hidden') !== null);
  $('#mv_status').value = 'published'; $('#mv_status').dispatchEvent(new window.Event('change'));
  check('live URL field shown for published', $('#mv_url').closest('.hidden') === null);
  $('#mv_url').value = 'not a url';
  $('.status-form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick();
  check('a bad live URL is refused before saving', /Enter the live URL/.test(text()) && !log.some((l) => l.rpc === 'move_blog_status' && l.args.p_status === 'published'));
  $('#mv_url').value = 'https://refused.test/x'; $('#mv_reason').value = 'Posted by hand after a full read';
  $('.status-form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick();
  check('a move the database refuses is explained', /Blog status cannot go from in_review to published/.test(text()));
  $('#mv_url').value = 'https://bakshiandassociates.com/blog/gst'; $('#mv_note').value = 'posted on Webflow';
  $('.status-form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const call = log.filter((l) => l.rpc === 'move_blog_status').at(-1);
  check('mark published sends the live URL and note', call.args.p_status === 'published'
    && call.args.p_live_url === 'https://bakshiandassociates.com/blog/gst' && call.args.p_note === 'posted on Webflow');
  check('saving closes the dialog, focus back on that blog', !$('dialog') && document.activeElement.id === 'change-CL-0001-tp_0123456789');
  check('published blog shows its status', /Published/.test(rowOf('CL-0001-tp_0123456789').textContent));
  [...rowOf('CL-0001-tp_0123456789').querySelectorAll('button')].find((b) => b.textContent === 'Change status').click();
  await tick();
  check('published: only the live URL can be corrected', JSON.stringify([...$('#mv_status').options].map((o) => o.value)) === '["published"]');
  [...$('dialog').querySelectorAll('button')].find((b) => b.textContent === 'Cancel').click();
  check('cancel closes the dialog', !$('dialog'));
  check('link pool shown on the client page', /Internal-link pool/.test(text()) && /1 page and 2 posts on bakshiandassociates.com/.test(text())
    && /From sitemap/.test(text()));
  // WordPress publishing (TK-1527): logins are admins' (credentials.manage, TK-1530)
  if (role !== 'admin') {
    check('no WordPress login card or login read for a manager', !/WordPress publishing/.test(text())
      && !log.some((l) => l.table === 'client_wordpress') && log.some((l) => l.rpc === 'client_has_wordpress_login'));
  } else {
    // WordPress publishing (TK-1527)
    const mark = log.length;   // calls from here on (the blog page may have saved a login before)
    const btn = (label) => [...document.querySelectorAll('button')].find((b) => b.textContent === label);
    check('WordPress client without a login: previewed in the panel, no test site, and a set-up button',
      /Not set up: blogs stay in this panel, where you preview them/.test(text()) && /Nowhere yet: preview them here/.test(text())
      && !/test site/i.test(text()) && Boolean(btn('Set up WordPress publishing')));
    check('a sent blog shows its post on the client\'s site', Boolean(document.querySelector('a[href="https://bakshiandassociates.com/?p=812"]'))
      && /On the client's site: scheduled for/.test(text()));
    check('a failed send shows its error as text', /Sending to WordPress failed \(attempt 2\): WordPress refused <i>login<\/i> \(401\)/.test(text())
      && !document.querySelector('#app i'));
    btn('Set up WordPress publishing').click();
    await tick();
    check('login form prefilled with the website, password masked', $('#wp_url').value === 'https://bakshiandassociates.com' && $('#wp_pw').type === 'password'
      && $('#wp_pw').autocomplete === 'new-password');
    const wpForm = () => document.querySelector('.wp-form');
    for (const pasted of ['https://bakshiandassociates.com/wp-login.php', 'https://BakshiandAssociates.com/wp-admin/post-new.php?x=1']) {
      $('#wp_url').value = pasted; $('#wp_url').dispatchEvent(new window.Event('blur'));
      check(`a pasted ${pasted.includes('login') ? 'login' : 'dashboard'} address becomes the site address`, $('#wp_url').value === 'https://bakshiandassociates.com');
    }
    $('#wp_url').value = 'https://example.com/blog/wp-admin/'; $('#wp_url').dispatchEvent(new window.Event('blur'));
    check('a sub-folder install keeps its folder', $('#wp_url').value === 'https://example.com/blog');
    $('#wp_url').value = 'http://bakshiandassociates.com'; $('#wp_user').value = 'agent'; $('#wp_pw').value = 'abcd EFGH 1234 ijkl MNOP 5678';
    wpForm().dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick();
    check('http:// refused before saving', /must start with https:\/\//.test(text()) && !log.slice(mark).some((l) => l.rpc === 'set_client_wordpress'));
    $('#wp_url').value = 'https://bakshiandassociates.com'; $('#wp_pw').value = 'hunter2';
    wpForm().dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick();
    check('a value that is not an application password is refused', /not an application password/.test(text()) && !log.slice(mark).some((l) => l.rpc === 'set_client_wordpress'));
    $('#wp_pw').value = 'abcd EFGH 1234 ijkl MNOP 5678';
    wpForm().dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick(); await tick();
    const setCall = log.filter((l) => l.rpc === 'set_client_wordpress').at(-1);
    check('saving sends the login once, spaces dropped', setCall && setCall.args.p_app_password === 'abcdEFGH1234ijklMNOP5678'
      && setCall.args.p_site_url === 'https://bakshiandassociates.com' && setCall.args.p_username === 'agent');
    check('the password is never shown', !document.body.innerHTML.includes('abcdEFGH1234') && !document.body.innerHTML.includes('abcd EFGH 1234'));
    check('the card shows the login without its password', /Application password/.test(text()) && /Set .* by me@team.test/.test(text())
      && /Not tested yet/.test(text()) && /The client's WordPress site/.test(text())
      && Boolean(document.querySelector('#h-site ~ * a.site-pill[href="https://bakshiandassociates.com"], .detail-side a.site-pill[href="https://bakshiandassociates.com"]')));
    btn('Test connection').click();
    await tick(); await tick(); await tick();
    check('test connection runs the edge function and shows the result', log.some((l) => l.fn === 'wp-connection-test' && l.body.client_id === 'CL-0001')
      && /Connection works: Connected as agent \(author\)/.test(text()));
    btn('Change login').click();
    await tick();
    check('changing the login keeps the saved password unless a new one is typed', /Leave blank to keep the saved password/.test($('#wp_pw').placeholder));
    // #29: the saved password is kept only for the same site and user.
    const sets = () => log.filter((l) => l.rpc === 'set_client_wordpress').length;
    const before = sets();
    $('#wp_url').value = 'https://attacker.example';
    $('#wp_url').dispatchEvent(new window.Event('input'));
    check('a new site URL asks for the password again', $('#wp_pw').required && /Enter the password again/.test($('#wp_pw').placeholder));
    wpForm().dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick();
    check('a new site URL with a blank password is refused before saving', /Enter the application password again/.test(text()) && sets() === before);
    $('#wp_url').value = 'https://bakshiandassociates.com'; $('#wp_user').value = 'editor';
    $('#wp_user').dispatchEvent(new window.Event('input'));
    wpForm().dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick();
    check('a new user name with a blank password is refused before saving', /Enter the application password again/.test(text()) && sets() === before);
    $('#wp_url').value = ' https://BakshiAndAssociates.com/ '; $('#wp_user').value = 'agent';
    $('#wp_user').dispatchEvent(new window.Event('input'));
    check('the same login, typed differently, keeps the saved password', !$('#wp_pw').required && /Leave blank/.test($('#wp_pw').placeholder));
    wpForm().dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick(); await tick(); await tick();
    check('a blank password is sent as null (kept)', sets() === before + 1 && log.filter((l) => l.rpc === 'set_client_wordpress').at(-1).args.p_app_password === null);
    btn('Remove login').click();
    await tick(); await tick(); await tick();
    check('remove login', log.some((l) => l.rpc === 'remove_client_wordpress') && /Set up WordPress publishing/.test(text()));
  }
  check('delete only for admins', Boolean([...document.querySelectorAll('button')].find((b) => b.textContent === 'Delete')) === (role === 'admin'));
  [...document.querySelectorAll('button')].find((b) => b.textContent === 'Pause client').click();
  await tick(); await tick();
  check('pause from detail', db.clients[0].status === 'paused' && /Paused: research/.test(text()));

  const btn = (label) => [...document.querySelectorAll('button')].find((b) => b.textContent === label);
  failing.add('blog_status_transitions').add('wordpress_deliveries').add('schedule_slots');
  await nav('#/clients/CL-0001');
  check('parts that did not load are named, the rest is shown', /statuses cannot be changed right now/.test(text()) && /Could not load what was sent to WordPress/.test(text())
    && /Could not load recent slots/.test(text()) && /GST guide/.test(text()));
  failing.clear();
  failing.add('clients');
  await nav('#/clients');
  check('a list that did not load offers another try', Boolean(btn('Try again')));
  failing.clear();
  btn('Try again').click();
  await tick(); await tick();
  check('trying again shows the list', /Bakshi & Associates/.test(text()));
  const pause = () => [...document.querySelectorAll('tbody button')].find((b) => b.textContent === 'Pause');
  const toggled = pause().id;
  pause().click();
  await tick();
  check('pausing from the list keeps the focus on that client', document.activeElement.id === toggled && document.activeElement.textContent === 'Reactivate');
  document.activeElement.click();
  await tick();

  await nav('#/clients/CL-0002');
  await tick();
  const profile = () => $('#content-profile').textContent.replace(/\s+/g, ' ');
  check('blank settings show the saved site research, marked as such', /Site research ran on/.test(text())
    && /POSH Act compliance/.test(profile()) && /HR teams in India/.test(profile()) && /POSH basics/.test(profile())
    && /IC training/.test(profile()) && /Main market/.test(profile()) && /Site research/.test(profile()) && !/42/.test(profile()));
  check('a setting made in the panel wins over research', /Warm/.test(profile()) && !/Formal/.test(profile()));
  check('research text is shown as text, not HTML', /<b>internal committees<\/b>/.test(profile()) && !document.querySelector('#content-profile b'));
  check('the website logo is shown in the header', Boolean(document.querySelector('#client-logo.has-logo img[src="https://poshworkplace.com/logo.png"]'))
    && !/Found on the website/.test(profile()) && !/Logo/.test(profile()) && !/Article layout/.test(profile())
    && Boolean(document.querySelector('.site-pill[href="https://poshworkplace.com"]')) && $('.site-pill').textContent === 'poshworkplace.com');
  check('the logo falls back to the initials if it cannot load', (() => {
    $('#client-logo img').dispatchEvent(new window.Event('error'));
    return !$('#client-logo img') && $('#client-logo').textContent === 'PW';
  })());
  check('a client on another platform stays copy-paste', (role !== 'admin' || /automatic publishing is for WordPress clients only/.test(text()))
    && /Copy-paste from the blog's page here/.test(text()) && !document.querySelector('#wp_pw'));

  const toggle = $('.sidebar-toggle');
  toggle.click();
  check('the sidebar collapses and is remembered', document.documentElement.dataset.sidebar === 'collapsed'
    && window.localStorage.getItem('blog-admin-sidebar') === 'collapsed' && toggle.getAttribute('aria-expanded') === 'false');
  toggle.click();
  check('and expands again', !document.documentElement.dataset.sidebar && window.localStorage.getItem('blog-admin-sidebar') === null);

  await nav('#/clients/new');
  check('the summary starts empty', /New client/.test($('.summary').textContent) && /0 of 10 details/.test($('.summary').textContent));
  $('#niche').value = 'Fact checking'; $('#niche').dispatchEvent(new window.Event('input', { bubbles: true }));
  check('the summary follows the form', /Fact checking/.test($('.summary').textContent) && /1 of 10 details/.test($('.summary').textContent));
  check('the featured image style and title setting are on the form', Boolean($('#image_style'))
    && [...document.querySelectorAll('input[name=image_text]')].map((r) => r.value).join() === 'auto,on,off'
    && document.querySelector('input[name=image_text]:checked')?.value === 'auto');
  // supabase-js reports SIGNED_IN again when the browser tab regains focus: the page must stay as it is.
  $('#niche').value = 'Typed before switching tabs';
  authCb('SIGNED_IN', session); await tick(); await tick();
  check('switching browser tabs does not reload the page', $('#niche') && $('#niche').value === 'Typed before switching tabs');
  authCb('SIGNED_IN', { user: { id: 'someone-else', email: 'other@team.test' } }); await tick(); await tick();
  check('a different person signing in does redraw it', $('#niche') && $('#niche').value === '');
  $('#niche').value = '';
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
  check('article layout: contents box on and every graphic kind allowed for a new client', $('#show_toc').checked
    && [...document.querySelectorAll('input[name=graphic_kind]')].length === 9
    && [...document.querySelectorAll('input[name=graphic_kind]')].every((b) => b.checked));
  $('#show_toc').checked = false;
  document.querySelector('input[name=graphic_kind][value=checklist]').checked = false;
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  const added = db.clients.find((c) => c.name === 'LetMeCheck');
  check('article layout saved: no contents box, no checklist graphics', added && added.show_toc === false
    && JSON.stringify(added.hidden_graphics) === '["checklist"]');
  check('client saved with normalised values', added && added.website_url === 'https://www.letmecheck.ai' && added.platform === 'webflow'
    && JSON.stringify(added.content_pillars) === '["Accuracy","Trust"]' && added.keywords.length === 3 && added.status === 'active');
  check('goes to the new client', location.hash === `#/clients/${added && added.client_id}`);

  await nav('#/clients/new');
  $('#name').value = 'Dup'; $('#website_url').value = 'https://bakshiandassociates.com';
  $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await tick(); await tick(); await tick();
  check('duplicate website names the client that has it', /Bakshi & Associates already uses this website/.test(text())
    && document.querySelector('.alert a[href="#/clients/CL-0001"]'));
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

  // Delete a blog: admins only; the database copy goes, the WordPress post is left alone.
  await nav('#/blogs');
  await tick();
  const delId = 'CL-0001-tp_aaaaaaaaaa';
  const delBtn = $(`#delete-${delId}`);
  check(`${role}: delete blog button only for admins`, Boolean(delBtn) === (role === 'admin'));
  if (delBtn) {
    const before = db.blogs.length;
    window.confirm = () => false;
    delBtn.click();
    await tick(); await tick();
    check('a blog delete that is not confirmed does nothing', db.blogs.length === before && !log.some((l) => l.rpc === 'delete_blog'));
    window.confirm = () => true;
    $(`#delete-${delId}`).click();
    await tick(); await tick(); await tick();
    check('delete a blog: only that blog, row gone from the list', log.some((l) => l.rpc === 'delete_blog' && l.args.p_blog_id === delId)
      && db.blogs.length === before - 1 && !document.querySelector(`tr[data-blog="${delId}"]`));
  }

  await nav('#/team');
  if (role === 'admin') {
    check('team page for admins', /Team members/.test(text()) && /me@team.test/.test(text()));
    const tr = (email) => document.querySelector(`tr[data-row="${email}"]`);
    check('roles explained, four to pick from', /Contributor/.test(text()) && JSON.stringify([...$('#new-role').options].map((o) => o.value))
      === '["admin","manager","contributor","viewer"]' && $('#new-role').value === 'viewer');
    check('last sign-in, status and who added them', /Never/.test(tr('writer@team.test').textContent) && /Active/.test(tr('writer@team.test').textContent)
      && /Added by me@team.test/.test(tr('writer@team.test').textContent));
    check('the only admin cannot be demoted or deactivated from the page', tr('me@team.test').querySelector('select').disabled
      && tr('me@team.test').querySelector('[data-toggle]').disabled);
    check('access log: refused attempts and changes', /Refused/.test(text()) && /Tried to change a blog status/.test(text())
      && /without blogs.review/.test(text()) && /writer@team.test as Contributor/.test(text()));
    $('#new-email').value = 'new@team.test';
    $('#new-role').value = 'contributor'; $('#new-role').dispatchEvent(new window.Event('change'));
    check('role help follows the picked role', /send a finished draft for review/.test($('#new-role-help').textContent));
    $('form').dispatchEvent(new window.Event('submit', { cancelable: true }));
    await tick(); await tick();
    check('add teammate calls the admin-only function with the role', log.some((l) => l.rpc === 'add_team_member' && l.args.p_email === 'new@team.test' && l.args.p_role === 'contributor'));
    await tick();
    $('#new-email').value = 'invitee@team.test';
    $('#invite').click();
    await tick(); await tick(); await tick();
    check('invite runs the team-invite function (no service key in the panel)', log.some((l) => l.fn === 'team-invite' && l.body.email === 'invitee@team.test'
      && l.body.role === 'viewer' && /^https:\/\/admin.example\//.test(l.body.redirect_to)));
    await tick();
    const sel = tr('writer@team.test').querySelector('select');
    const roleCalls = () => log.filter((l) => l.rpc === 'set_team_member_role').length;
    window.confirm = () => false;
    sel.value = 'manager'; sel.dispatchEvent(new window.Event('change'));
    await tick(); await tick();
    check('a role change that is not confirmed is put back', sel.value === 'contributor' && roleCalls() === 0);
    window.confirm = () => true;
    sel.value = 'manager'; sel.dispatchEvent(new window.Event('change'));
    await tick(); await tick(); await tick();
    check('change a role', log.some((l) => l.rpc === 'set_team_member_role' && l.args.p_user_id === 'u2' && l.args.p_role === 'manager'));
    tr('writer@team.test').querySelector('[data-toggle]').click();
    await tick(); await tick(); await tick();
    check('deactivate someone', log.some((l) => l.rpc === 'set_team_member_active' && l.args.p_user_id === 'u2' && l.args.p_active === false)
      && /Deactivated/.test(tr('writer@team.test').textContent) && tr('writer@team.test').querySelector('[data-toggle]').textContent === 'Reactivate');
  } else {
    check('non-admins are sent back from the team page', location.hash === '#/clients');
  }
  await auditsScenario();
}
check('the audit page never loads the raw CLI answer (GitHub #46)', log.filter((l) => l.from === 'seo_audits').every((l) => l.select && l.select !== '*' && !/raw_output/.test(l.select))
  && (['deactivated', 'none'].includes(role) || log.some((l) => l.from === 'seo_audits')));
check('no inline styles (the Content-Security-Policy blocks them)', !/\bstyle:/.test(readFileSync(new URL('../app.js', import.meta.url), 'utf8'))
  && !document.querySelector('[style]'));
check('no ticket numbers or setting names in what people read', !/'[^'\n]*(TK-\d|TOPIC_PLANNER|SSRF|Row Level)[^'\n]*'/.test(readFileSync(new URL('../app.js', import.meta.url), 'utf8')));
check('no "null" or "undefined" shown where a value is empty, on any screen', !strayText.length);
if (strayText.length) console.log('stray text in:', strayText.slice(0, 5).join(' | '));
check('content is replaced with fill(), which skips empty values', !/\.replaceChildren\((?!\))/.test(readFileSync(new URL('../app.js', import.meta.url), 'utf8').replace(/^.*\/\/.*$/gm, '')));
check('no runtime errors', errors.length === 0);
if (errors.length) console.log(errors.join('\n'));
console.log(failures ? `${failures} FAILED` : 'all UI checks passed');
process.exit(failures ? 1 : 0);
