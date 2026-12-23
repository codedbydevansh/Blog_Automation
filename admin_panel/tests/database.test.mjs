// npm run test:db : runs the migration on PGlite (real Postgres, in process) with
// stand-ins for Supabase's auth/storage schemas and its default grants, then
// checks what anon, a signed-in outsider, a member, an admin and the pipeline
// (service role) can and cannot do. Exits non-zero on any failure.
import { PGlite } from '@electric-sql/pglite';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const dir = fileURLToPath(new URL('../supabase/migrations/', import.meta.url));
const migration = readdirSync(dir).filter((f) => f.endsWith('.sql')).sort()
  .map((f) => readFileSync(dir + f, 'utf8')).join('\n');
const db = new PGlite();
let failures = 0;
const ok = (name) => console.log('  ok   ' + name);
const bad = (name, why) => { failures++; console.log('  FAIL ' + name + ': ' + why); };

await db.exec(`
create role anon nologin; create role authenticated nologin; create role service_role nologin bypassrls;
create schema auth;
create table auth.users (id uuid primary key default gen_random_uuid(), email varchar(255) unique, last_sign_in_at timestamptz);   -- as on Supabase: email is varchar
create function auth.uid() returns uuid language sql stable as
  $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
grant usage on schema auth to anon, authenticated, service_role;
grant execute on function auth.uid() to anon, authenticated, service_role;
create schema storage;
create table storage.buckets (id text primary key, name text, public boolean, file_size_limit bigint, allowed_mime_types text[]);
create table storage.objects (id uuid primary key default gen_random_uuid(), bucket_id text, name text);
create unique index bucketid_objname on storage.objects (bucket_id, name);   -- as in Supabase: what an upsert conflicts on
alter table storage.objects enable row level security;
grant usage on schema storage to anon, authenticated, service_role;
grant all on storage.objects to anon, authenticated, service_role;
-- Supabase Vault stand-in (TK-1527): same functions, the secret kept in plain text here.
-- As on Supabase, only the owner (postgres) reaches the vault schema.
create schema vault;
create table vault.secrets (id uuid primary key default gen_random_uuid(), name text unique, description text default '', secret text not null);
create view vault.decrypted_secrets as select id, name, description, secret, secret as decrypted_secret from vault.secrets;
create function vault.create_secret(new_secret text, new_name text default null, new_description text default '', new_key_id uuid default null)
  returns uuid language sql as $$ insert into vault.secrets (secret, name, description) values (new_secret, new_name, new_description) returning id $$;
create function vault.update_secret(secret_id uuid, new_secret text default null, new_name text default null, new_description text default null, new_key_id uuid default null)
  returns void language sql as $$ update vault.secrets set secret = coalesce(new_secret, secret), name = coalesce(new_name, name) where id = secret_id $$;
revoke all on schema vault from public;
grant usage on schema public to anon, authenticated, service_role;
-- Supabase's defaults: new public objects are granted to anon and authenticated.
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;
alter default privileges in schema public grant all on functions to anon, authenticated, service_role;
insert into auth.users (id, email) values
  ('00000000-0000-0000-0000-00000000000a', 'admin@team.test'),
  ('00000000-0000-0000-0000-00000000000b', 'member@team.test'),
  ('00000000-0000-0000-0000-00000000000c', 'outsider@gmail.test');
`);
await db.exec(migration);
console.log('migration applied');
await db.exec(`insert into public.team_members (user_id, email, role)
  select id, email, 'admin' from auth.users where email = 'admin@team.test';`);

const ADMIN = '00000000-0000-0000-0000-00000000000a';
const MEMBER = '00000000-0000-0000-0000-00000000000b';
const OUTSIDER = '00000000-0000-0000-0000-00000000000c';

async function as(role, sub, sql, params = []) {
  await db.exec('reset role');
  await db.query(`select set_config('request.jwt.claim.sub', $1, false)`, [sub || '']);
  await db.exec(`set role ${role}`);
  try { return await db.query(sql, params); } finally { await db.exec('reset role'); }
}
async function expectError(name, role, sub, sql, pattern) {
  try { await as(role, sub, sql); bad(name, 'no error'); }
  catch (e) { pattern.test(e.message) ? ok(name) : bad(name, e.message); }
}
async function expectRows(name, role, sub, sql, n) {
  try { const r = await as(role, sub, sql); (r.rows.length === n || r.affectedRows === n) && (r.rows.length === n) ? ok(name) : bad(name, `rows=${r.rows.length} affected=${r.affectedRows}`); }
  catch (e) { bad(name, e.message); }
}
// A panel function refused for the caller's role: it answers a 42501 body (HTTP 403 through
// PostgREST) instead of raising, so the access_denied row in rbac_audit_log is kept.
async function expectDenied(name, sub, sql) {
  try {
    const r = await as('authenticated', sub, sql);
    const v = r.rows[0] && Object.values(r.rows[0])[0];
    v && v.code === '42501' ? ok(name) : bad(name, JSON.stringify(v));
  } catch (e) { bad(name, e.message); }
}
async function expectAffected(name, role, sub, sql, n) {
  try { const r = await as(role, sub, sql); r.affectedRows === n ? ok(name) : bad(name, `affected=${r.affectedRows}`); }
  catch (e) { bad(name, e.message); }
}

// What an approval must say since the approval-version migration: the version that was read, a reason (these
// test blogs were never fact-checked) and, for the pipeline's key, the person in Discord who decided.
const READ = (id, by = '') => `, p_version => (select text_version from public.blogs where blog_id = '${id}'), p_reason => 'read by hand in this test'${by ? `, p_by => '${by}'` : ''}`;

console.log('admin adds the member');
await expectRows('admin add_team_member', 'authenticated', ADMIN, `select * from public.add_team_member('Member@Team.test', 'manager')`, 1);
await expectDenied('member cannot add team members', MEMBER, `select public.add_team_member('outsider@gmail.test', 'admin')`);
await expectError('unknown email is refused', 'authenticated', ADMIN, `select public.add_team_member('nobody@x.test')`, /No account/);
await expectError('member cannot insert team_members directly', 'authenticated', MEMBER, `insert into public.team_members (user_id, email, role) values ('${MEMBER}', 'm', 'admin')`, /permission denied|row-level security/);
await expectError('outsider cannot make itself admin', 'authenticated', OUTSIDER, `insert into public.team_members (user_id, email, role) values ('${OUTSIDER}', 'o', 'admin')`, /permission denied|row-level security/);

console.log('clients: normalisation and IDs');
const ins = await as('authenticated', MEMBER, `insert into public.clients (name, website_url, platform, keywords, content_pillars)
  values ('  Bakshi & Associates ', 'HTTPS://WWW.BakshiAndAssociates.com/', 'wordpress', array[' tax ', '', 'Tax', 'gst'], array['A','a ','B'])
  returning client_id, name, website_url, website_host, keywords, content_pillars, created_by`);
const c = ins.rows[0];
c.client_id === 'CL-0001' ? ok('first client id is CL-0001') : bad('client id', c.client_id);
c.website_url === 'https://www.bakshiandassociates.com' ? ok('url normalised (scheme/host lower, no trailing slash)') : bad('url', c.website_url);
c.website_host === 'bakshiandassociates.com' ? ok('host without www') : bad('host', c.website_host);
JSON.stringify(c.keywords) === '["tax","gst"]' ? ok('keywords trimmed, blanks and repeats dropped') : bad('keywords', JSON.stringify(c.keywords));
JSON.stringify(c.content_pillars) === '["A","B"]' ? ok('pillars de-duplicated') : bad('pillars', JSON.stringify(c.content_pillars));
c.name === 'Bakshi & Associates' ? ok('name trimmed') : bad('name', c.name);
c.created_by === MEMBER ? ok('created_by = signed-in user') : bad('created_by', c.created_by);
const r2 = await as('authenticated', MEMBER, `insert into public.clients (name, website_url) values ('LMC', 'letmecheck.ai') returning client_id, website_url`);
r2.rows[0].client_id === 'CL-0002' && r2.rows[0].website_url === 'https://letmecheck.ai' ? ok('bare host gets https://, CL-0002') : bad('bare host', JSON.stringify(r2.rows[0]));
await expectError('same site twice is refused', 'authenticated', MEMBER, `insert into public.clients (name, website_url) values ('dup', 'http://bakshiandassociates.com/blog')`, /duplicate key|unique/);
for (const [label, url] of [['IP literal', 'http://127.0.0.1'], ['localhost', 'http://localhost:8080'], ['credentials in URL', 'https://user:pw@example.com'], ['ftp scheme', 'ftp://example.com'], ['metadata IP', 'http://169.254.169.254/latest'], ['spaces', 'https://exa mple.com']]) {
  await expectError(`rejects ${label}`, 'authenticated', MEMBER, `insert into public.clients (name, website_url) values ('x', '${url}')`, /check constraint|violates/);
}
await expectError('logo_url must be https', 'authenticated', MEMBER, `insert into public.clients (name, website_url, logo_url) values ('x', 'https://ok-site.com', 'http://ok-site.com/l.png')`, /check constraint/);
await as('authenticated', MEMBER, `update public.clients set client_id = 'CL-9999', created_by = '${OUTSIDER}', status = 'paused' where client_id = 'CL-0002'`);
const after = (await as('authenticated', MEMBER, `select client_id, status, created_by, updated_by from public.clients where name = 'LMC'`)).rows[0];
after.client_id === 'CL-0002' && after.created_by === MEMBER ? ok('client_id and created_by cannot be changed') : bad('immutable', JSON.stringify(after));
after.status === 'paused' ? ok('member can pause a client') : bad('pause', after.status);
await expectAffected('member can reactivate a client', 'authenticated', MEMBER, `update public.clients set status = 'active' where client_id = 'CL-0002'`, 1);

console.log('access by role');
await expectError('anon cannot read clients', 'anon', '', `select * from public.clients`, /permission denied/);
await expectError('anon cannot insert clients', 'anon', '', `insert into public.clients (name, website_url) values ('x', 'https://anon.com')`, /permission denied/);
await expectError('anon cannot read blogs', 'anon', '', `select * from public.blogs`, /permission denied/);
await expectError('anon cannot read team', 'anon', '', `select * from public.team_members`, /permission denied/);
await expectError('anon cannot call add_team_member', 'anon', '', `select public.add_team_member('a@b.c')`, /permission denied/);
await expectError('anon cannot call is_team_member', 'anon', '', `select public.is_team_member()`, /permission denied/);
await expectRows('outsider sees no clients', 'authenticated', OUTSIDER, `select * from public.clients`, 0);
await expectRows('outsider sees no team', 'authenticated', OUTSIDER, `select * from public.team_members`, 0);
await expectError('outsider cannot add a client', 'authenticated', OUTSIDER, `insert into public.clients (name, website_url) values ('x', 'https://outsider.com')`, /row-level security/);
await expectAffected('outsider cannot edit a client', 'authenticated', OUTSIDER, `update public.clients set status = 'paused'`, 0);
await expectAffected('outsider cannot delete a client', 'authenticated', OUTSIDER, `delete from public.clients`, 0);
await expectRows('outsider my_team_role is null', 'authenticated', OUTSIDER, `select 1 from (select public.my_team_role() r) s where r is null`, 1);
await expectRows('member sees clients', 'authenticated', MEMBER, `select * from public.clients`, 2);
await expectAffected('member cannot delete a client', 'authenticated', MEMBER, `delete from public.clients where client_id = 'CL-0002'`, 0);
await expectError('member cannot write blogs', 'authenticated', MEMBER, `insert into public.blogs (blog_id, client_id, plan_id) values ('CL-0001-tp_0123456789', 'CL-0001', 'tp_0123456789')`, /permission denied/);
await expectError('member cannot write team_members (no privilege)', 'authenticated', MEMBER, `update public.team_members set role = 'admin'`, /permission denied/);

console.log('blogs (pipeline = service role)');
await expectAffected('service role writes a blog', 'service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title) values ('CL-0001-tp_0123456789', 'CL-0001', 'tp_0123456789', 'T')`, 1);
await expectError('blog_id must be client_id + plan_id', 'service_role', '', `insert into public.blogs (blog_id, client_id, plan_id) values ('CL-0002-tp_aaaaaaaaaa', 'CL-0001', 'tp_aaaaaaaaaa')`, /check constraint/);
await expectError('one plan cannot belong to two clients', 'service_role', '', `insert into public.blogs (blog_id, client_id, plan_id) values ('CL-0002-tp_0123456789', 'CL-0002', 'tp_0123456789')`, /duplicate key|unique/);
await expectRows('member reads blogs', 'authenticated', MEMBER, `select * from public.blogs`, 1);
await expectRows('outsider reads no blogs', 'authenticated', OUTSIDER, `select * from public.blogs`, 0);
await expectError('a client with blogs cannot be deleted (pause instead)', 'authenticated', ADMIN, `delete from public.clients where client_id = 'CL-0001'`, /foreign key/);
await expectAffected('admin deletes a client without blogs', 'authenticated', ADMIN, `delete from public.clients where client_id = 'CL-0002'`, 1);

console.log('publishing schedules');
await expectError('anon cannot read schedules', 'anon', '', `select * from public.client_schedules`, /permission denied/);
await expectError('anon cannot read slots', 'anon', '', `select * from public.schedule_slots`, /permission denied/);
await expectError('outsider cannot add a schedule', 'authenticated', OUTSIDER, `insert into public.client_schedules (client_id) values ('CL-0001')`, /row-level security/);
await expectAffected('member adds a schedule', 'authenticated', MEMBER,
  `insert into public.client_schedules (client_id, period, blogs_per_period, days, time_of_day, timezone, next_slot_at, effective_from)
   values ('CL-0001', 'week', 2, array[4, 2, 2]::smallint[], '10:00', 'Asia/Kolkata', '2030-01-01', '2000-01-01')`, 1);
let sc = (await as('authenticated', MEMBER, `select days, next_slot_at, effective_from > now() - interval '1 minute' as fresh from public.client_schedules`)).rows[0];
JSON.stringify(sc.days) === '[2,4]' ? ok('days sorted and de-duplicated') : bad('days', JSON.stringify(sc.days));
sc.next_slot_at === null && sc.fresh ? ok('panel cannot set next_slot_at or effective_from') : bad('pipeline fields', JSON.stringify(sc));
await expectError('unknown time zone refused', 'authenticated', MEMBER, `update public.client_schedules set timezone = 'Mars/Base'`, /time zone/);
await expectError('weekly days must match the blog count', 'authenticated', MEMBER, `update public.client_schedules set days = array[1]::smallint[]`, /check constraint/);
await expectError('weekday out of range refused', 'authenticated', MEMBER, `update public.client_schedules set days = array[1, 8]::smallint[]`, /check constraint/);
await expectError('more than 7 a week refused', 'authenticated', MEMBER, `update public.client_schedules set blogs_per_period = 8, days = '{}'`, /check constraint/);
await expectAffected('up to 4 a month per chosen weekday', 'authenticated', MEMBER, `update public.client_schedules set period = 'month', blogs_per_period = 8, days = array[1, 3]::smallint[]`, 1);
await expectError('... and no more', 'authenticated', MEMBER, `update public.client_schedules set blogs_per_period = 9`, /check constraint/);
await db.exec(`alter table public.client_schedules disable trigger client_schedules_before_write;
  update public.client_schedules set effective_from = '2000-01-01';
  alter table public.client_schedules enable trigger client_schedules_before_write;`);
await as('service_role', '', `update public.client_schedules set next_slot_at = '2030-01-01', last_checked_at = now()`);
sc = (await db.query(`select next_slot_at is not null as has_next, effective_from < '2001-01-01' as kept from public.client_schedules`)).rows[0];
sc.has_next && sc.kept ? ok('pipeline writes next_slot_at; effective_from unchanged without a rule change') : bad('pipeline write', JSON.stringify(sc));
await as('authenticated', MEMBER, `update public.client_schedules set time_of_day = '11:00'`);
sc = (await db.query(`select effective_from > now() - interval '1 minute' as fresh, next_slot_at is not null as has_next from public.client_schedules`)).rows[0];
sc.fresh && sc.has_next ? ok('a rule change resets effective_from; next_slot_at is kept') : bad('rule change', JSON.stringify(sc));
await expectAffected('member cannot delete a schedule', 'authenticated', MEMBER, `delete from public.client_schedules`, 0);
await expectError('member cannot write slots', 'authenticated', MEMBER, `insert into public.schedule_slots (client_id, slot_at, status) values ('CL-0001', now(), 'missed')`, /permission denied/);
await expectAffected('pipeline claims a slot', 'service_role', '', `insert into public.schedule_slots (client_id, slot_at, status, plan_id) values ('CL-0001', '2026-12-15T04:30:00Z', 'claimed', 'tp_0123456789')`, 1);
await expectAffected('a second claim of the same slot is ignored', 'service_role', '', `insert into public.schedule_slots (client_id, slot_at, status, plan_id) values ('CL-0001', '2026-12-15T04:30:00Z', 'claimed', 'tp_aaaaaaaaaa') on conflict (client_id, slot_at) do nothing`, 0);
await expectError('one topic cannot fill two slots', 'service_role', '', `insert into public.schedule_slots (client_id, slot_at, status, plan_id) values ('CL-0001', '2026-12-17T04:30:00Z', 'claimed', 'tp_0123456789')`, /duplicate key|unique/);
await expectRows('member reads slots', 'authenticated', MEMBER, `select * from public.schedule_slots`, 1);
await expectRows('outsider reads no slots', 'authenticated', OUTSIDER, `select * from public.schedule_slots`, 0);
await expectError('trigger function not callable', 'authenticated', MEMBER, `select public.client_schedules_before_write()`, /permission denied|trigger functions can only be called as triggers/);

console.log('topic planner state');
const TP = (id, status, title, kw, client = 'CL-0001') =>
  `insert into public.topic_plans (plan_id, client_id, status, title, focus_keyword) values ('${id}', '${client}', '${status}', '${title}', '${kw}')`;
await expectError('anon cannot read topic plans', 'anon', '', `select * from public.topic_plans`, /permission denied/);
await expectError('anon cannot read site profiles', 'anon', '', `select * from public.site_profiles`, /permission denied/);
await expectError('member cannot write topic plans', 'authenticated', MEMBER, TP('tp_1111111111', 'queued', 'x', 'y'), /permission denied/);
await expectError('member cannot write site profiles', 'authenticated', MEMBER, `insert into public.site_profiles (client_id) values ('CL-0001')`, /permission denied/);
const other = (await db.query(`insert into public.clients (name, website_url) values ('Other', 'other-client.example') returning client_id`)).rows[0].client_id;
await expectAffected('pipeline saves a site profile', 'service_role', '', `insert into public.site_profiles (client_id, profile, profile_version) values ('CL-0001', '{"niche":"law"}', 2)`, 1);
await expectAffected('pipeline saves the website logo it found', 'service_role', '', `update public.site_profiles set logo_url = 'https://law.example/logo.png', logo_checked_at = now() where client_id = 'CL-0001'`, 1);
await expectError('a logo link that is not https is refused', 'service_role', '', `update public.site_profiles set logo_url = 'http://law.example/logo.png' where client_id = 'CL-0001'`, /check constraint|violates/);
await expectError('a logo link with markup is refused', 'service_role', '', `update public.site_profiles set logo_url = 'https://x.example/"><script>' where client_id = 'CL-0001'`, /check constraint|violates/);
await expectError('member cannot change the saved logo', 'authenticated', MEMBER, `update public.site_profiles set logo_url = ''`, /permission denied/);
await expectAffected('pipeline queues a topic', 'service_role', '', TP('tp_1111111111', 'queued', 'How to Choose a CRM?', 'choose a crm'), 1);
await expectError('the same title again is refused (case and punctuation ignored)', 'service_role', '', TP('tp_2222222222', 'backlog', 'how to choose a CRM', 'other keyword'), /duplicate key|unique/);
await expectError('the same focus keyword again is refused', 'service_role', '', TP('tp_2222222222', 'queued', 'A different title', 'Choose a CRM'), /duplicate key|unique/);
await expectAffected('another client may use the same topic', 'service_role', '', TP('tp_3333333333', 'queued', 'How to Choose a CRM?', 'choose a crm', other), 1);
await expectAffected('a dropped repeat keeps its plan ID', 'service_role', '', TP('tp_4444444444', 'dropped', 'How to choose a CRM', 'choose a crm'), 1);
await expectAffected('a backlog idea', 'service_role', '', TP('tp_5555555555', 'backlog', 'Lead scoring basics', 'lead scoring'), 1);
await expectAffected('the backlog idea becomes a plan under its own ID', 'service_role', '', `update public.topic_plans set status = 'queued' where plan_id = 'tp_5555555555' and status = 'backlog'`, 1);
await expectAffected('... only once: a second run finds it taken', 'service_role', '', `update public.topic_plans set status = 'queued' where plan_id = 'tp_5555555555' and status = 'backlog'`, 0);
await expectError('reviving a dropped repeat is refused', 'service_role', '', `update public.topic_plans set status = 'queued' where plan_id = 'tp_4444444444'`, /duplicate key|unique/);
await expectError('bad plan ID refused', 'service_role', '', TP('tp_XYZ', 'queued', 't', 'k'), /check constraint|violates/);
await expectError('blog_id must be client + plan', 'service_role', '', `update public.topic_plans set blog_id = 'CL-0002-tp_1111111111' where plan_id = 'tp_1111111111'`, /check constraint|violates/);
await expectError('an unknown client is refused', 'service_role', '', TP('tp_6666666666', 'queued', 't', 'k', 'CL-9999'), /foreign key/);
await expectRows('member reads topic plans', 'authenticated', MEMBER, `select * from public.topic_plans`, 4);
await expectRows('member reads site profiles', 'authenticated', MEMBER, `select * from public.site_profiles`, 1);
await expectRows('outsider reads no topic plans', 'authenticated', OUTSIDER, `select * from public.topic_plans`, 0);
const keys = (await db.query(`select title_key, keyword_key from public.topic_plans where plan_id = 'tp_1111111111'`)).rows[0];
keys && keys.title_key === 'how to choose a crm' && keys.keyword_key === 'choose a crm' ? ok('titles and keywords are normalised') : bad('keys', JSON.stringify(keys));
await expectError('touch trigger not callable', 'authenticated', MEMBER, `select public.planner_state_touch()`, /permission denied|trigger functions can only be called as triggers/);

console.log('blog library (TK-1524)');
await expectAffected('a typed-in row of a client site: client + request ID, no plan', 'service_role', '',
  `insert into public.blogs (blog_id, client_id, request_id, title, content_html) values ('CL-0001-req_abcdef123456', 'CL-0001', 'req_abcdef123456', 'Typed', '<p>x</p>')`, 1);
await expectError('without a plan, blog_id must be client + request ID', 'service_role', '',
  `insert into public.blogs (blog_id, client_id, request_id) values ('CL-0001-req_zzzzzz999999', 'CL-0001', 'req_abcdef999999')`, /check constraint/);
await expectError('without a plan, a request ID is required', 'service_role', '',
  `insert into public.blogs (blog_id, client_id) values ('CL-0001-', 'CL-0001')`, /check constraint/);
await expectError('a featured image link must be a URL', 'service_role', '',
  `update public.blogs set featured_image_url = 'javascript:alert(1)' where blog_id = 'CL-0001-tp_0123456789'`, /check constraint/);
await expectError('member cannot edit library content', 'authenticated', MEMBER,
  `update public.blogs set content_html = '<p>hacked</p>'`, /permission denied/);
{
  const rev = async () => (await as('service_role', '', `select revision, sheet_dirty, updated_at from public.blogs where blog_id = 'CL-0001-req_abcdef123456'`)).rows[0];
  const r0 = await rev();
  await as('service_role', '', `update public.blogs set sheet_dirty = false where blog_id = 'CL-0001-req_abcdef123456' and revision = ${r0.revision}`);
  const r1 = await rev();
  r1.sheet_dirty === false && r1.revision === r0.revision && +r1.updated_at === +r0.updated_at
    ? ok('marking a blog mirrored changes nothing else') : bad('marking a blog mirrored changes nothing else', JSON.stringify(r1));
  await as('service_role', '', `update public.blogs set title = 'Typed again' where blog_id = 'CL-0001-req_abcdef123456'`);
  const r2 = await rev();
  r2.sheet_dirty === true && r2.revision === r0.revision + 1
    ? ok('a real change bumps the revision and marks the sheet row behind') : bad('a real change bumps the revision', JSON.stringify(r2));
  await as('service_role', '', `update public.blogs set title = 'Typed again' where blog_id = 'CL-0001-req_abcdef123456'`);
  (await rev()).revision === r2.revision ? ok('writing the same values is not a change') : bad('writing the same values is not a change', 'revision moved');
  await expectAffected('a stale mirror mark is ignored', 'service_role', '',
    `update public.blogs set sheet_dirty = false where blog_id = 'CL-0001-req_abcdef123456' and revision = ${r0.revision}`, 0);
}

console.log('team management');
await expectError('the last admin cannot be demoted', 'authenticated', ADMIN, `select public.set_team_member_role('${ADMIN}', 'manager')`, /at least one active admin/);
await expectError('the last admin cannot be removed', 'authenticated', ADMIN, `select public.remove_team_member('${ADMIN}')`, /at least one active admin/);
await expectDenied('member cannot change roles', MEMBER, `select public.set_team_member_role('${MEMBER}', 'admin')`);
await as('authenticated', ADMIN, `select public.set_team_member_role('${MEMBER}', 'admin')`);
await as('authenticated', ADMIN, `select public.set_team_member_role('${ADMIN}', 'manager')`);
await expectRows('with two admins, one can step down', 'authenticated', ADMIN, `select 1 from (select public.my_team_role() r) s where r = 'manager'`, 1);
await expectRows('new admin removes the old one', 'authenticated', MEMBER, `select public.remove_team_member('${ADMIN}')`, 1);
await expectRows('... and then sees nothing', 'authenticated', ADMIN, `select * from public.clients`, 0);

console.log('logo storage');
await expectAffected('member uploads a logo', 'authenticated', MEMBER, `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/logo.png')`, 1);
await expectError('outsider cannot upload a logo', 'authenticated', OUTSIDER, `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/x.png')`, /row-level security/);
await expectRows('outsider cannot list logos', 'authenticated', OUTSIDER, `select * from storage.objects`, 0);
await expectRows('anon cannot list logos', 'anon', '', `select * from storage.objects`, 0);
const bucket = (await db.query(`select public from storage.buckets where id = 'client-logos'`)).rows[0];
bucket && bucket.public === false ? ok('logo bucket is private') : bad('bucket', JSON.stringify(bucket));

console.log('registry hardening (issue #27)');
// After "team management" MEMBER is the only admin; OUTSIDER joins as a plain member.
await as('authenticated', MEMBER, `select public.add_team_member('outsider@gmail.test', 'manager')`);
{
  const c = (await as('authenticated', OUTSIDER, `insert into public.clients (name, website_url, created_by, updated_by, created_at, last_planned_at, last_result)
    values ('Forged', 'https://forged-author.example', '${MEMBER}', '${MEMBER}', '2000-01-01', now(), 'fake: 99 topics planned')
    returning client_id, created_by, updated_by, created_at, last_planned_at, last_result`)).rows[0];
  c.created_by === OUTSIDER && c.updated_by === OUTSIDER ? ok('insert: created_by / updated_by are the signed-in user') : bad('client authorship', JSON.stringify(c));
  new Date(c.created_at).getFullYear() > 2000 ? ok('insert: created_at cannot be backdated') : bad('created_at', c.created_at);
  c.last_planned_at === null && c.last_result === '' ? ok('insert: member cannot set pipeline results') : bad('pipeline fields on insert', JSON.stringify(c));
  await as('authenticated', OUTSIDER, `update public.clients set last_result = 'fake', last_planned_at = now() where client_id = '${c.client_id}'`);
  const u = (await as('authenticated', OUTSIDER, `select last_planned_at, last_result from public.clients where client_id = '${c.client_id}'`)).rows[0];
  u.last_planned_at === null && u.last_result === '' ? ok('update: member cannot set pipeline results') : bad('pipeline fields on update', JSON.stringify(u));
  await as('service_role', '', `update public.clients set last_result = 'Planned 3 topics', last_planned_at = now() where client_id = '${c.client_id}'`);
  const p = (await as('service_role', '', `select last_planned_at, last_result from public.clients where client_id = '${c.client_id}'`)).rows[0];
  p.last_planned_at !== null && p.last_result === 'Planned 3 topics' ? ok('the pipeline still writes its results') : bad('pipeline write', JSON.stringify(p));
  await as('authenticated', OUTSIDER, `update public.clients set notes = 'edited' where client_id = '${c.client_id}'`);
  const kept = (await as('service_role', '', `select last_result from public.clients where client_id = '${c.client_id}'`)).rows[0];
  kept.last_result === 'Planned 3 topics' ? ok('a member edit keeps the pipeline results') : bad('kept', JSON.stringify(kept));
  const s = (await as('authenticated', OUTSIDER, `insert into public.client_schedules (client_id, created_by, updated_by)
    values ('${c.client_id}', '${MEMBER}', '${MEMBER}') returning created_by, updated_by`)).rows[0];
  s.created_by === OUTSIDER && s.updated_by === OUTSIDER ? ok('schedule insert: authorship is the signed-in user') : bad('schedule authorship', JSON.stringify(s));
}
{
  await as('service_role', '', `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/live.png'), ('client-logos', 'CL-0001/old-1.png'), ('client-logos', 'CL-0001/old-2.png')`);
  await as('service_role', '', `update public.clients set logo_path = 'CL-0001/live.png' where client_id = 'CL-0001'`);
  await expectAffected('member cannot delete a client\'s current logo', 'authenticated', OUTSIDER,
    `delete from storage.objects where bucket_id = 'client-logos' and name = 'CL-0001/live.png'`, 0);
  await expectAffected('member can delete a logo no client uses (after replacing it)', 'authenticated', OUTSIDER,
    `delete from storage.objects where bucket_id = 'client-logos' and name = 'CL-0001/old-1.png'`, 1);
  await expectAffected('member deleting a whole folder removes only unused files', 'authenticated', OUTSIDER,
    `delete from storage.objects where bucket_id = 'client-logos' and name in ('CL-0001/live.png', 'CL-0001/old-2.png')`, 1);
  await expectAffected('admin can delete a current logo', 'authenticated', MEMBER,
    `delete from storage.objects where bucket_id = 'client-logos' and name = 'CL-0001/live.png'`, 1);
  await expectAffected('a signed-in non-member deletes nothing', 'authenticated', '00000000-0000-0000-0000-0000000000ff',
    `delete from storage.objects where bucket_id = 'client-logos'`, 0);
  // Overwriting or moving a live logo breaks it as surely as deleting it (#27 follow-up).
  await as('service_role', '', `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/live.png')`);
  const upsertLive = `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/live.png')
    on conflict (bucket_id, name) do update set name = excluded.name`;
  const moveLive = (to) => `update storage.objects set name = '${to}' where bucket_id = 'client-logos' and name = 'CL-0001/live.png'`;
  await expectError('member cannot upsert over a client\'s current logo', 'authenticated', OUTSIDER, upsertLive, /row-level security/);
  await expectAffected('member cannot move a client\'s current logo', 'authenticated', OUTSIDER, moveLive('CL-0001/moved.png'), 0);
  await expectAffected('admin can upsert over a logo', 'authenticated', MEMBER, upsertLive, 1);
  await expectAffected('admin can move a logo', 'authenticated', MEMBER, moveLive('CL-0001/moved.png'), 1);
  await expectAffected('member can still upload a new logo file', 'authenticated', OUTSIDER,
    `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/new.png')`, 1);
}
{
  const src = (await db.query(`select prosrc from pg_proc where proname = 'keep_one_admin'`)).rows[0].prosrc;
  /pg_advisory_xact_lock/.test(src) ? ok('admin changes take the advisory lock before the check') : bad('keep_one_admin', 'no lock');
  await expectError('the last admin still cannot step down', 'authenticated', MEMBER, `select public.set_team_member_role('${MEMBER}', 'manager')`, /at least one active admin/);
  await expectError('trigger functions stay uncallable', 'authenticated', OUTSIDER, `select public.keep_one_admin()`, /permission denied|trigger functions can only be called as triggers/);
}

console.log('blog status flow (TK-1525)');
{
  const B = 'CL-0001-tp_0123456789';
  const NOBODY = '00000000-0000-0000-0000-0000000000ff';
  const st = async () => (await as('service_role', '', `select status, status_changed_by, review_flag, last_error, published_url,
    published_at, scheduled_for, status_changed_at from public.blogs where blog_id = '${B}'`)).rows[0];
  const move = (role, sub, to, extra = '') => as(role, sub, `select public.move_blog_status('${B}', '${to}'${extra}) as r`);
  const steps = async (role, sub, to, extra = '') => (await move(role, sub, to, extra)).rows[0].r.steps;

  (await st()).status === 'created' ? ok('a new blog starts as created') : bad('new blog status', (await st()).status);
  await expectError('a new blog cannot start in another status', 'service_role', '',
    `insert into public.blogs (blog_id, client_id, plan_id, status) values ('CL-0001-tp_bbbbbbbbbb', 'CL-0001', 'tp_bbbbbbbbbb', 'published')`, /starts as created/);
  await expectError('status cannot be updated directly, even by the pipeline', 'service_role', '',
    `update public.blogs set status = 'published', published_url = 'https://x.test/a' where blog_id = '${B}'`, /move_blog_status/);
  await expectError('an unknown status is refused', 'service_role', '', `select public.move_blog_status('${B}', 'live')`, /not a blog status/);
  await expectError('anon cannot move a blog', 'anon', '', `select public.move_blog_status('${B}', 'approved')`, /permission denied/);
  await expectDenied('a signed-in non-member cannot move a blog', NOBODY, `select public.move_blog_status('${B}', 'approved')`);
  await expectError('the team cannot start generation', 'authenticated', MEMBER, `select public.move_blog_status('${B}', 'generating')`, /cannot go from created to generating/);

  JSON.stringify(await steps('service_role', '', 'generating', `, p_by => 'pipeline'`)) === '["generating"]' ? ok('pipeline: created -> generating') : bad('created -> generating', '');
  await move('service_role', '', 'failed', `, p_error => 'OpenRouter timed out'`);
  let s = await st();
  s.status === 'failed' && s.last_error === 'OpenRouter timed out' ? ok('failed keeps the error') : bad('failed', JSON.stringify(s));
  const chain = await steps('service_role', '', 'in_review', `, p_flag => 'needs_review'`);
  s = await st();
  JSON.stringify(chain) === '["generating","draft","in_review"]' && s.review_flag === 'needs_review' && s.last_error === ''
    ? ok('a retry walks failed -> generating -> draft -> in_review, flags it and clears the error') : bad('retry chain', JSON.stringify([chain, s]));
  const hist = (await as('authenticated', MEMBER, `select from_status, to_status, changed_by from public.blog_status_history where blog_id = '${B}' order by id`)).rows;
  hist.length === 6 && hist[0].from_status === null && hist.at(-1).to_status === 'in_review' && hist.every((h) => h.changed_by === 'pipeline')
    ? ok('every step is in the history, readable by the team') : bad('history', JSON.stringify(hist));
  await expectError('the team cannot write history', 'authenticated', MEMBER,
    `insert into public.blog_status_history (blog_id, to_status) values ('${B}', 'published')`, /permission denied/);

  await expectError('published needs a live URL', 'authenticated', MEMBER, `select public.move_blog_status('${B}', 'published')`, /live URL/);
  await expectError('a live URL must be http(s)', 'authenticated', MEMBER,
    `select public.move_blog_status('${B}', 'published', p_live_url => 'javascript:alert(1)')`, /live URL/);
  await expectError('scheduled needs a time', 'authenticated', MEMBER, `select public.move_blog_status('${B}', 'scheduled')`, /cannot go from in_review to scheduled/);
  await move('authenticated', MEMBER, 'approved', READ(B));
  await expectError('scheduled needs a time (from approved)', 'authenticated', MEMBER, `select public.move_blog_status('${B}', 'scheduled')`, /date and time/);
  await move('authenticated', MEMBER, 'scheduled', `, p_scheduled_for => '2026-12-20T10:00:00Z'`);
  s = await st();
  s.status === 'scheduled' && s.scheduled_for && s.status_changed_by === 'panel:member@team.test' && s.review_flag === ''
    ? ok('the team schedules it; recorded as panel:<email>, review flag cleared') : bad('schedule', JSON.stringify(s));
  await move('authenticated', MEMBER, 'published', `, p_live_url => 'https://client.test/blog/gst', p_note => 'posted on Webflow'`);
  s = await st();
  s.status === 'published' && s.published_url === 'https://client.test/blog/gst' && s.published_at
    ? ok('the team marks it published with its live URL') : bad('publish', JSON.stringify(s));
  await move('authenticated', MEMBER, 'published', `, p_live_url => 'https://client.test/blog/gst-guide'`);
  (await st()).published_url === 'https://client.test/blog/gst-guide' ? ok('a live URL can be corrected') : bad('url fix', '');
  await move('authenticated', MEMBER, 'published', `, p_live_url => 'https://client.test/blog/gst-guide'`);   // same URL
  const urlNotes = (await as('service_role', '', `select note from public.blog_status_history
    where blog_id = '${B}' and from_status = 'published' and to_status = 'published'`)).rows.map((r) => r.note);
  JSON.stringify(urlNotes) === '["live URL changed to https://client.test/blog/gst-guide"]'
    ? ok('a live URL correction is in the history; resending the same URL is not') : bad('url history', JSON.stringify(urlNotes));
  await expectError('published is final', 'service_role', '', `select public.move_blog_status('${B}', 'generating')`, /cannot go from published to generating/);
  await expectError('published cannot go back to review', 'authenticated', MEMBER, `select public.move_blog_status('${B}', 'in_review')`, /cannot go from published/);

  // A second blog for review decisions.
  const R = 'CL-0001-req_abcdef123456';
  const mv = (role, sub, to, extra = '') => as(role, sub, `select public.move_blog_status('${R}', '${to}'${extra}) as r`);
  await mv('service_role', '', 'in_review');
  await mv('service_role', '', 'in_review', `, p_flag => 'expired', p_by => 'discord:SYSTEM_TIMEOUT'`);
  const exp = (await as('service_role', '', `select status, review_flag from public.blogs where blog_id = '${R}'`)).rows[0];
  exp.status === 'in_review' && exp.review_flag === 'expired' ? ok('expired stays in review, flagged') : bad('expired', JSON.stringify(exp));
  await mv('service_role', '', 'in_review', `, p_flag => 'expired', p_by => 'discord:SYSTEM_TIMEOUT'`);   // again: no change
  const flagged = (await as('service_role', '', `select from_status, to_status, changed_by, note from public.blog_status_history
    where blog_id = '${R}' and from_status = to_status order by id`)).rows;
  flagged.length === 1 && flagged[0].to_status === 'in_review' && flagged[0].note === 'flagged: approval expired'
    && flagged[0].changed_by === 'discord:SYSTEM_TIMEOUT'
    ? ok('a flag set without a status change is in the history, once') : bad('flag history', JSON.stringify(flagged));
  await mv('service_role', '', 'rejected', `, p_by => 'discord:vikas'`);
  await expectError('rejected -> published is blocked', 'service_role', '', `select public.move_blog_status('${R}', 'published', p_live_url => 'https://x.test/a')`, /cannot go from rejected to published/);
  await expectError('rejected -> approved is blocked', 'authenticated', MEMBER, `select public.move_blog_status('${R}', 'approved')`, /cannot go from rejected to approved/);
  await expectError('the team cannot re-run a rejected blog', 'authenticated', MEMBER, `select public.move_blog_status('${R}', 'in_review')`, /cannot go from rejected/);
  const back = (await mv('service_role', '', 'in_review')).rows[0].r.steps;
  JSON.stringify(back) === '["generating","draft","in_review"]' ? ok('a rejected blog rewritten by the pipeline is back in review') : bad('rewrite', JSON.stringify(back));
  const pub = (await mv('service_role', '', 'published', `, p_live_url => 'https://wp.test/p'${READ(R, 'discord:vikas')}`)).rows[0].r.steps;
  JSON.stringify(pub) === '["approved","published"]' ? ok('Discord approve & publish records approved, then published') : bad('discord publish', JSON.stringify(pub));
  await expectError('approved cannot be regenerated through review', 'service_role', '',
    `select public.move_blog_status('${R}', 'generating')`, /cannot go from published/);
  const rev = (await as('service_role', '', `select sheet_dirty from public.blogs where blog_id = '${R}'`)).rows[0];
  rev.sheet_dirty ? ok('a status change marks the sheet row behind') : bad('sheet_dirty', '');

  const flow = (await as('authenticated', MEMBER, `select count(*)::int as n, count(*) filter (where by_team)::int as t from public.blog_status_transitions`)).rows[0];
  flow.n === 17 && flow.t === 8 ? ok('the team reads the transition table') : bad('transitions', JSON.stringify(flow));
  await expectError('the team cannot change the transition table', 'authenticated', MEMBER,
    `insert into public.blog_status_transitions values ('rejected', 'published', true)`, /permission denied/);
}

console.log('client link pools (TK-1526)');
await expectAffected('pipeline saves a link pool', 'service_role', '',
  `insert into public.client_link_pools (client_id, website_host, targets, sources, refreshed_at)
   values ('CL-0001', 'bakshiandassociates.com', '[{"url": "https://bakshiandassociates.com/services/", "title": "Services", "kind": "page"}]', '{sitemap}', now())`, 1);
await expectRows('member reads link pools', 'authenticated', MEMBER, `select * from public.client_link_pools`, 1);
await expectError('anon cannot read link pools', 'anon', '', `select * from public.client_link_pools`, /permission denied/);
await expectRows('a signed-in non-member reads no link pools', 'authenticated', '00000000-0000-0000-0000-0000000000ff', `select * from public.client_link_pools`, 0);
await expectError('member cannot write link pools', 'authenticated', MEMBER, `update public.client_link_pools set targets = '[]'`, /permission denied/);
await expectError('targets must be a list', 'service_role', '', `update public.client_link_pools set targets = '{}'`, /check constraint/);
await expectAffected('back-link suggestions are stored on the blog', 'service_role', '',
  `update public.blogs set backlink_suggestions = '[{"source_url": "https://bakshiandassociates.com/blog/a/", "anchors": ["gst audit"]}]' where blog_id = 'CL-0001-tp_0123456789'`, 1);
await expectError('back-link suggestions must be a list', 'service_role', '',
  `update public.blogs set backlink_suggestions = '"x"' where blog_id = 'CL-0001-tp_0123456789'`, /check constraint/);

console.log('WordPress publishing (TK-1527)');
{
  const PW = 'abcdEFGH1234ijklMNOP5678';
  const NOBODY = '00000000-0000-0000-0000-0000000000ff';
  const login = (who, url, user = 'agent', pw = PW) =>
    as('authenticated', who, `select public.set_client_wordpress('CL-0001', $1, $2, $3) as r`, [url, user, pw]);
  await expectError('anon cannot set a WordPress login', 'anon', '',
    `select public.set_client_wordpress('CL-0001', 'https://bakshiandassociates.com', 'agent', '${PW}')`, /permission denied/);
  await expectDenied('a signed-in non-member cannot set a login', NOBODY,
    `select public.set_client_wordpress('CL-0001', 'https://bakshiandassociates.com', 'agent', '${PW}')`);
  try { await login(MEMBER, 'http://bakshiandassociates.com'); bad('http:// is refused', 'saved'); }
  catch (e) { /https:\/\//.test(e.message) ? ok('an http:// WordPress URL is refused') : bad('http refused', e.message); }
  try { await login(MEMBER, 'https://127.0.0.1'); bad('IP is refused', 'saved'); }
  catch (e) { /check constraint/.test(e.message) ? ok('an IP-address WordPress URL is refused') : bad('ip refused', e.message); }
  try { await login(MEMBER, 'https://bakshiandassociates.com', 'agent', 'hunter2'); bad('weak password refused', 'saved'); }
  catch (e) { /application password/.test(e.message) ? ok('a value that is not an application password is refused') : bad('pw format', e.message); }
  const SHOP = (await db.query(`insert into public.clients (name, website_url, platform) values ('Shop', 'https://shop-client.example', 'shopify') returning client_id`)).rows[0].client_id;
  try { await as('authenticated', MEMBER, `select public.set_client_wordpress('${SHOP}', 'https://shop-client.example', 'a', '${PW}')`); bad('non-WP client refused', 'saved'); }
  catch (e) { /platform is WordPress/.test(e.message) ? ok('a client on another platform cannot get a WordPress login') : bad('platform', e.message); }

  const r = (await login(MEMBER, ' HTTPS://BakshiAndAssociates.com/ ', ' agent ', 'abcd EFGH 1234 ijkl MNOP 5678')).rows[0].r;
  r.site_url === 'https://bakshiandassociates.com' && r.username === 'agent' && !JSON.stringify(r).includes(PW)
    ? ok('a member saves a login (URL normalised, spaces in the password dropped, no secret returned)') : bad('save login', JSON.stringify(r));
  const row = (await as('authenticated', MEMBER, `select site_url, username, set_by, test_ok from public.client_wordpress`)).rows[0];
  row && row.set_by === 'panel:member@team.test' ? ok('the team sees the login and who set it') : bad('team read', JSON.stringify(row));
  await expectError('the team cannot read the Vault id', 'authenticated', MEMBER, `select secret_id from public.client_wordpress`, /permission denied/);
  await expectError('the team cannot read Vault', 'authenticated', MEMBER, `select * from vault.decrypted_secrets`, /permission denied/);
  await expectError('the team cannot read the password through the pipeline function', 'authenticated', MEMBER,
    `select * from public.client_wordpress_login('CL-0001')`, /permission denied/);
  await expectError('anon cannot read the password', 'anon', '', `select * from public.client_wordpress_login('CL-0001')`, /permission denied/);
  await expectError('the team cannot write logins directly', 'authenticated', MEMBER,
    `update public.client_wordpress set site_url = 'https://evil.test'`, /permission denied/);
  await expectError('the team cannot record a test result', 'authenticated', MEMBER,
    `select public.record_client_wordpress_test('CL-0001', true, 'ok')`, /permission denied/);
  const pl = (await as('service_role', '', `select * from public.client_wordpress_login('CL-0001')`)).rows[0];
  pl && pl.app_password === PW && pl.site_url === 'https://bakshiandassociates.com' ? ok('the pipeline reads the login with its password') : bad('pipeline login', JSON.stringify(pl));
  const stored = (await db.query(`select count(*)::int as n, bool_and(secret = '${PW}') as same from vault.secrets`)).rows[0];
  stored.n === 1 && stored.same ? ok('the password is kept in Vault, once') : bad('vault', JSON.stringify(stored));

  await as('service_role', '', `select public.record_client_wordpress_test('CL-0001', true, 'Connected as agent (author)')`);
  await login(MEMBER, 'https://bakshiandassociates.com', 'agent', '');
  const kept = (await as('authenticated', MEMBER, `select test_ok from public.client_wordpress`)).rows[0];
  const same = (await as('service_role', '', `select app_password from public.client_wordpress_login('CL-0001')`)).rows[0];
  kept.test_ok === true && same.app_password === PW ? ok('saving without a password keeps it (and an unchanged login keeps its test result)') : bad('keep password', JSON.stringify([kept, same]));
  const NEWPW = 'zyxwVUTS9876rqpoNMLK5432';
  await login(MEMBER, 'https://bakshiandassociates.com', 'agent', NEWPW);
  const rot = (await as('service_role', '', `select app_password from public.client_wordpress_login('CL-0001')`)).rows[0];
  const after = (await as('authenticated', MEMBER, `select test_ok, set_by from public.client_wordpress`)).rows[0];
  rot.app_password === NEWPW && after.test_ok === null && after.set_by === 'panel:member@team.test'
    && (await db.query(`select count(*)::int as n from vault.secrets`)).rows[0].n === 1
    ? ok('rotating the password replaces it in Vault and clears the old test result') : bad('rotate', JSON.stringify([rot, after]));

  // A blog reaching Approved is queued for the client's site; one sent back is not sent.
  const B = 'CL-0001-tp_ab00000001';
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title) values ('${B}', 'CL-0001', 'tp_ab00000001', 'WP')`);
  await as('service_role', '', `select public.move_blog_status('${B}', 'in_review')`);
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'approved'${READ(B)})`);
  const q = (await as('authenticated', MEMBER, `select state, client_id from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0];
  q && q.state === 'pending' ? ok('approving a WordPress client\'s blog queues it for the client\'s site') : bad('queue', JSON.stringify(q));
  await expectError('the team cannot write deliveries', 'authenticated', MEMBER,
    `update public.wordpress_deliveries set state = 'sent'`, /permission denied/);
  await expectError('anon cannot read deliveries', 'anon', '', `select * from public.wordpress_deliveries`, /permission denied/);
  await expectRows('a signed-in non-member reads no deliveries', 'authenticated', NOBODY, `select * from public.wordpress_deliveries`, 0);
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'in_review')`);
  const c1 = (await as('service_role', '', `select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0];
  c1.state === 'cancelled' ? ok('sending it back to review before it was sent cancels it') : bad('cancel', c1.state);
  await as('service_role', '', `update public.wordpress_deliveries set state = 'failed', attempts = 3, last_error = 'x' where blog_id = '${B}'`);
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'approved'${READ(B)})`);
  const re = (await as('service_role', '', `select state, attempts, last_error from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0];
  re.state === 'pending' && re.attempts === 0 && re.last_error === '' ? ok('approving it again queues it again, with a clean slate') : bad('requeue', JSON.stringify(re));
  // #29: the saved password never follows a new site or user, and blogs waiting for the
  // old site are not sent to a new one.
  const saved = async () => (await as('service_role', '', `select site_url, username, app_password from public.client_wordpress_login('CL-0001')`)).rows[0];
  try { await login(MEMBER, 'https://attacker.example', 'agent', ''); bad('new URL keeps password', 'saved'); }
  catch (e) { /enter the application password again/.test(e.message) ? ok('changing the site URL without the password is refused') : bad('url rebind', e.message); }
  try { await login(MEMBER, 'https://bakshiandassociates.com/blog', 'agent', ''); bad('new path keeps password', 'saved'); }
  catch (e) { /enter the application password again/.test(e.message) ? ok('... any change to the URL, even on the same host') : bad('path rebind', e.message); }
  try { await login(MEMBER, 'https://bakshiandassociates.com', 'someone-else', ''); bad('new user keeps password', 'saved'); }
  catch (e) { /enter the application password again/.test(e.message) ? ok('changing the user name without the password is refused') : bad('user rebind', e.message); }
  const still = await saved();
  still.site_url === 'https://bakshiandassociates.com' && still.username === 'agent' && still.app_password === NEWPW
    && (await db.query(`select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0].state === 'pending'
    ? ok('... and the login and the waiting blog are untouched') : bad('untouched', JSON.stringify(still));
  await login(MEMBER, 'https://bakshiandassociates.com/', 'agent', '');
  (await db.query(`select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0].state === 'pending'
    ? ok('the same URL typed differently still keeps the password and the queue') : bad('same url', 'changed');
  await login(MEMBER, 'https://bakshiandassociates.com/blog', 'agent', PW);
  (await db.query(`select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0].state === 'pending'
    ? ok('a new path on the same host, with the password, keeps the queue') : bad('same host', 'cancelled');
  await login(MEMBER, 'https://new.bakshiandassociates.com', 'agent', PW);
  const moved = (await as('service_role', '', `select state, last_error from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0];
  const nowSaved = await saved();
  moved.state === 'cancelled' && /site changed to new\.bakshiandassociates\.com/.test(moved.last_error)
    && nowSaved.site_url === 'https://new.bakshiandassociates.com' && nowSaved.app_password === PW
    ? ok('a new host, with the password, cancels the blogs waiting for the old site') : bad('host change', JSON.stringify([moved, nowSaved]));
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'in_review')`);
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'approved'${READ(B)})`);
  (await db.query(`select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0].state === 'pending'
    ? ok('... and approving one again sends it to the new site') : bad('requeue after move', 'not pending');
  // #32: one sender per delivery. The claim takes a pending row once; a second claim gets nothing.
  const claim = async () => (await as('service_role', '', `select * from public.claim_wordpress_delivery('${B}')`)).rows;
  const first = await claim();
  const again = await claim();
  first.length === 1 && first[0].state === 'sending' && again.length === 0
    ? ok('claiming a delivery takes it once: a second sender gets nothing') : bad('claim', JSON.stringify([first, again]));
  await expectError('the team cannot claim a delivery', 'authenticated', MEMBER,
    `select * from public.claim_wordpress_delivery('${B}')`, /permission denied/);
  await expectError('anon cannot claim a delivery', 'anon', '', `select * from public.claim_wordpress_delivery('${B}')`, /permission denied/);
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'in_review')`);
  (await db.query(`select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0].state === 'sending'
    ? ok('withdrawing the approval leaves a send in progress to its sender') : bad('withdraw while sending', 'changed');
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'approved'${READ(B)})`);
  (await db.query(`select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0].state === 'sending'
    ? ok('approving again while it is being sent does not hand it to a second sender') : bad('requeue while sending', 'pending');
  await db.query(`update public.wordpress_deliveries set updated_at = now() - interval '16 minutes' where blog_id = '${B}'`);
  (await claim()).length === 1 ? ok('a claim left by a crashed sender is taken over after 15 minutes') : bad('stale claim', 'not taken');
  await as('service_role', '', `update public.wordpress_deliveries set state = 'failed' where blog_id = '${B}'`);
  (await claim()).length === 1 ? ok('a failed delivery can be claimed for its retry') : bad('claim failed', 'not taken');
  await as('service_role', '', `update public.wordpress_deliveries set state = 'pending' where blog_id = '${B}'`);
  await expectError('a delivery state must be known', 'service_role', '',
    `update public.wordpress_deliveries set state = 'published' where blog_id = '${B}'`, /check constraint/);

  // Another client's blogs (not on WordPress) are never queued.
  const SB = `${SHOP}-tp_ab00000002`;
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title) values ('${SB}', '${SHOP}', 'tp_ab00000002', 'X')`);
  await as('service_role', '', `select public.move_blog_status('${SB}', 'in_review')`);
  await as('authenticated', MEMBER, `select public.move_blog_status('${SB}', 'approved'${READ(SB)})`);
  await expectRows('a client on another platform is never queued', 'service_role', '',
    `select * from public.wordpress_deliveries where blog_id = '${SB}'`, 0);

  await expectDenied('a non-member cannot remove a login', NOBODY, `select public.remove_client_wordpress('CL-0001')`);
  await as('authenticated', MEMBER, `select public.remove_client_wordpress('CL-0001')`);
  const gone = (await db.query(`select (select count(*)::int from vault.secrets) as secrets, (select count(*)::int from public.client_wordpress) as logins,
    (select state from public.wordpress_deliveries where blog_id = '${B}') as state`)).rows[0];
  gone.secrets === 0 && gone.logins === 0 && gone.state === 'cancelled'
    ? ok('removing a login deletes its Vault secret and cancels unsent blogs') : bad('remove', JSON.stringify(gone));
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'in_review')`);
  await as('authenticated', MEMBER, `select public.move_blog_status('${B}', 'approved'${READ(B)})`);
  const none = (await as('service_role', '', `select state from public.wordpress_deliveries where blog_id = '${B}'`)).rows[0];
  none.state === 'cancelled' ? ok('without a login, an approved blog is not queued') : bad('no login', none.state);
}

console.log('content calendar (TK-1528)');
{
  const CAL = (await db.query(`insert into public.clients (name, website_url) values ('Cal', 'https://calendar-client.example') returning client_id`)).rows[0].client_id;
  const OTHER = (await db.query(`insert into public.clients (name, website_url) values ('Cal2', 'https://calendar-other.example') returning client_id`)).rows[0].client_id;
  await db.exec(`insert into public.client_schedules (client_id, period, blogs_per_period, days) values ('${CAL}', 'week', 2, array[2, 4]::smallint[]);
    insert into public.topic_plans (plan_id, client_id, title, focus_keyword, status) values
      ('tp_ca00000001', '${CAL}', 'One', 'one', 'queued'), ('tp_ca00000002', '${CAL}', 'Two', 'two', 'queued'),
      ('tp_ca00000003', '${CAL}', 'Idea', 'idea', 'backlog'), ('tp_ca00000004', '${CAL}', 'Old', 'old', 'used'),
      ('tp_ca00000005', '${OTHER}', 'Theirs', 'theirs', 'queued');`);
  const slot = async (at, plan, status = 'planned') => (await as('service_role', '', `insert into public.schedule_slots (client_id, slot_at, status, plan_id)
    values ('${CAL}', now() + interval '${at}', '${status}', ${plan ? `'${plan}'` : 'null'}) returning slot_id, planned_at = slot_at as same`)).rows[0];
  const s1 = await slot('2 days', 'tp_ca00000001');
  const s2 = await slot('4 days', 'tp_ca00000002');
  const s3 = await slot('6 days', null);
  const due = await slot('-1 hour', null);
  const gen = await slot('-2 hours', null, 'claimed');
  s1.same ? ok('a new slot is planned at its rule time') : bad('planned_at default', JSON.stringify(s1));
  const one = async (id) => (await db.query(`select * from public.schedule_slots where slot_id = ${id}`)).rows[0];

  await expectError('anon cannot move a slot', 'anon', '', `select public.calendar_move_slot(${s1.slot_id}, now() + interval '3 days')`, /permission denied/);
  // OUTSIDER joined the team above: a signed-in user who is not on the team.
  const STRANGER = '00000000-0000-0000-0000-0000000000ee';
  await expectDenied('a non-member cannot move a slot', STRANGER, `select public.calendar_move_slot(${s1.slot_id}, now() + interval '3 days')`);
  await expectDenied('a non-member cannot swap topics', STRANGER, `select public.calendar_swap_topics(${s1.slot_id}, ${s2.slot_id})`);
  await expectDenied('a non-member cannot set a topic', STRANGER, `select public.calendar_set_topic(${s1.slot_id}, 'tp_ca00000003')`);
  await expectRows('a non-member reads no slots', 'authenticated', STRANGER, `select * from public.schedule_slots`, 0);
  await expectError('a member cannot write slots directly', 'authenticated', MEMBER, `update public.schedule_slots set planned_at = now() + interval '9 days'`, /permission denied/);
  await expectError('helpers are not callable', 'authenticated', MEMBER, `select public.calendar_open_slot(${s1.slot_id})`, /permission denied/);

  await as('authenticated', MEMBER, `select public.calendar_move_slot(${s1.slot_id}, now() + interval '3 days 5 minutes 30 seconds')`);
  let r = await one(s1.slot_id);
  r.pinned && r.changed_by === 'panel:member@team.test' && new Date(r.planned_at).getUTCSeconds() === 0 && +new Date(r.planned_at) !== +new Date(r.slot_at)
    ? ok('a member moves a slot: pinned, recorded, rule time kept') : bad('move', JSON.stringify(r));
  await expectError('not into the past', 'authenticated', MEMBER, `select public.calendar_move_slot(${s1.slot_id}, now() - interval '1 day')`, /Calendar: pick a date and time in the future/);
  await expectError('not more than 90 days ahead', 'authenticated', MEMBER, `select public.calendar_move_slot(${s1.slot_id}, now() + interval '100 days')`, /at most 90 days/);
  await expectError('a due slot cannot be changed', 'authenticated', MEMBER, `select public.calendar_move_slot(${due.slot_id}, now() + interval '1 day')`, /due now/);
  await expectError('a slot being generated cannot be changed', 'authenticated', MEMBER, `select public.calendar_move_slot(${gen.slot_id}, now() + interval '1 day')`, /being generated/);
  await expectError('an unknown slot is explained', 'authenticated', MEMBER, `select public.calendar_move_slot(999999, now() + interval '1 day')`, /no longer exists/);

  await as('authenticated', MEMBER, `select public.calendar_swap_topics(${s1.slot_id}, ${s2.slot_id})`);
  r = [await one(s1.slot_id), await one(s2.slot_id)];
  r[0].plan_id === 'tp_ca00000002' && r[1].plan_id === 'tp_ca00000001' && r[1].pinned ? ok('a member swaps two slots\' topics') : bad('swap', JSON.stringify(r));
  await as('authenticated', MEMBER, `select public.calendar_swap_topics(${s1.slot_id}, ${s3.slot_id})`);
  r = [await one(s1.slot_id), await one(s3.slot_id)];
  r[0].plan_id === null && r[1].plan_id === 'tp_ca00000002' ? ok('swapping with an empty slot moves the topic') : bad('swap empty', JSON.stringify(r));
  await expectError('the same slot twice is refused', 'authenticated', MEMBER, `select public.calendar_swap_topics(${s1.slot_id}, ${s1.slot_id})`, /two different slots/);

  await as('authenticated', MEMBER, `select public.calendar_set_topic(${s1.slot_id}, 'tp_ca00000003')`);
  (await one(s1.slot_id)).plan_id === 'tp_ca00000003' ? ok('a backlog idea can be put in a slot') : bad('set backlog', 'not set');
  await expectError('no topic in two slots', 'authenticated', MEMBER, `select public.calendar_set_topic(${s1.slot_id}, 'tp_ca00000001')`, /already planned for/);
  await expectError('not another client\'s topic', 'authenticated', MEMBER, `select public.calendar_set_topic(${s1.slot_id}, 'tp_ca00000005')`, /not one of this client's topics/);
  await expectError('not a used topic', 'authenticated', MEMBER, `select public.calendar_set_topic(${s1.slot_id}, 'tp_ca00000004')`, /is used and cannot be planned again/);
  await as('service_role', '', `insert into public.schedule_slots (client_id, slot_at, status, plan_id) values ('${OTHER}', now() + interval '3 days', 'planned', null)`);
  const o1 = (await db.query(`select slot_id from public.schedule_slots where client_id = '${OTHER}'`)).rows[0].slot_id;
  await expectError('no swap across clients', 'authenticated', MEMBER, `select public.calendar_swap_topics(${s1.slot_id}, ${o1})`, /same client/);
  await expectError('a slot never changes client', 'service_role', '', `update public.schedule_slots set status = 'planning' where slot_id = ${s1.slot_id}`, /check constraint/);

  // A rule change re-plans untouched future slots; the team's changes stay.
  const s4 = await slot('8 days', null);
  await as('authenticated', MEMBER, `update public.client_schedules set time_of_day = '11:00' where client_id = '${CAL}'`);
  const left = (await db.query(`select slot_id from public.schedule_slots where client_id = '${CAL}' order by slot_id`)).rows.map((x) => x.slot_id);
  !left.includes(s4.slot_id) && left.includes(s1.slot_id) && left.includes(due.slot_id) && left.includes(gen.slot_id)
    ? ok('a rule change removes untouched future slots and keeps pinned, due and started ones') : bad('rule change', JSON.stringify(left));
  await as('authenticated', MEMBER, `update public.client_schedules set enabled = false where client_id = '${CAL}'`);
  const off = (await db.query(`select count(*)::int as n from public.schedule_slots where client_id = '${CAL}' and status = 'planned' and planned_at > now()`)).rows[0].n;
  off === 0 ? ok('switching the schedule off removes every future planned slot') : bad('switch off', String(off));
  r = [await one(due.slot_id), await one(gen.slot_id)];
  r[0] === undefined && r[1]?.status === 'claimed'
    ? ok('switching off removes a due planned slot too and leaves a started one') : bad('switch off due', JSON.stringify(r));
}

console.log('overview and alerts (TK-1529)');
{
  const STRANGER = '00000000-0000-0000-0000-0000000000ee';
  const OV = (await db.query(`insert into public.clients (name, website_url) values ('Overview', 'https://overview-client.example') returning client_id`)).rows[0].client_id;
  const IDLE = (await db.query(`insert into public.clients (name, website_url, status) values ('Idle', 'https://idle-client.example', 'paused') returning client_id`)).rows[0].client_id;
  await db.exec(`insert into public.client_schedules (client_id, period, blogs_per_period, timezone)
      values ('${OV}', 'month', 4, 'Asia/Kolkata');`);
  const checked = (when) => as('service_role', '', `update public.client_schedules set last_checked_at = ${when} where client_id = '${OV}'`);
  {
    const w = (await as('authenticated', MEMBER, `select on_track from public.client_overview()`)).rows;
    w.some((x) => x.on_track === 'waiting') ? ok('a schedule the scheduler has not checked yet is waiting') : bad('waiting', JSON.stringify(w));
  }
  await checked('now()');
  await db.exec(`
    insert into public.topic_plans (plan_id, client_id, title, focus_keyword, status) values
      ('tp_0a00000001', '${OV}', 'Queued one', 'q1', 'queued'), ('tp_0a00000002', '${OV}', 'Queued two', 'q2', 'queued'),
      ('tp_0a00000003', '${OV}', 'Idea', 'idea', 'backlog');`);
  // Blogs: two drafts and one in review this month, one published long ago (not counted).
  const blog = async (n, status, changed) => {
    const id = `${OV}-tp_0b0000000${n}`;
    await db.exec(`insert into public.blogs (blog_id, client_id, plan_id, title, generated_at) values ('${id}', '${OV}', 'tp_0b0000000${n}', 'Blog ${n}', now() - interval '${n} hours')`);
    await db.exec(`select set_config('app.blog_status_move', 'on', false);
      update public.blogs set status = '${status}', status_changed_at = ${changed},
        published_url = case when '${status}' = 'published' then 'https://overview-client.example/p${n}' else published_url end
      where blog_id = '${id}';
      select set_config('app.blog_status_move', '', false);`);
    return id;
  };
  await blog(1, 'draft', 'now()');
  await blog(2, 'draft', 'now()');
  const review = await blog(3, 'in_review', 'now()');
  await blog(4, 'published', `now() - interval '70 days'`);
  // Calendar: an upcoming planned slot with a topic, one without, and a missed one this month.
  await db.exec(`insert into public.schedule_slots (client_id, slot_at, status, plan_id) values
      ('${OV}', now() + interval '2 days', 'planned', 'tp_0a00000001'),
      ('${OV}', now() + interval '3 days', 'planned', null);`);
  const row = async (period = 'week') => (await as('authenticated', MEMBER, `select * from public.client_overview('${period}')`)).rows;

  await expectError('anon cannot read the overview', 'anon', '', `select * from public.client_overview()`, /permission denied/);
  await expectError('a non-member cannot read the overview', 'authenticated', STRANGER, `select * from public.client_overview()`, /only team members/);
  await expectError('the period is week or month', 'authenticated', MEMBER, `select * from public.client_overview('year')`, /week or month/);
  let rows = await row('month');
  let o = rows.find((x) => x.client_id === OV);
  o && o.drafted === 2 && o.in_review === 1 && o.published === 0 && o.planned >= 0
    ? ok('counts come from the blogs, by current status changed this month') : bad('counts', JSON.stringify(o));
  o && o.queued_topics === 2 && o.slots_soon === 2 && o.slots_soon_without_topic === 1
    ? ok('queued topics and upcoming slots without a topic') : bad('queue', JSON.stringify(o));
  o && o.last_generated_blog_id === `${OV}-tp_0b00000001` && o.next_planned_title === 'Queued one'
    ? ok('last generated and next planned blog') : bad('last/next', JSON.stringify(o));
  o && o.on_track === 'on_track' && o.behind_reason === null ? ok('a client with nothing missed is on track') : bad('on track', JSON.stringify(o));
  const idle = rows.find((x) => x.client_id === IDLE);
  idle && idle.on_track === 'paused' && idle.client_status === 'paused' ? ok('a paused client is shown as paused') : bad('paused', JSON.stringify(idle));

  await db.exec(`insert into public.schedule_slots (client_id, slot_at, status) values ('${OV}', now() - interval '1 minute', 'missed')`);
  o = (await row()).find((x) => x.client_id === OV);
  o.on_track === 'behind' && /1 slot\(s\) missed this month/.test(o.behind_reason)
    ? ok('a missed slot this period puts the client behind') : bad('behind', JSON.stringify(o));
  await checked(`now() - interval '2 days'`);
  o = (await row()).find((x) => x.client_id === OV);
  /has not checked this client since/.test(o.behind_reason) ? ok('a scheduler that stopped checking is reported') : bad('stale', JSON.stringify(o));

  // Notifications: the pipeline writes them; the team reads them and marks them read.
  await as('service_role', '', `insert into public.notifications (client_id, blog_id, kind, dedupe_key, message) values
      ('${OV}', '${review}', 'review_waiting', 'review_waiting:${review}', 'Waiting in review'),
      ('${OV}', '', 'low_queue', 'low_queue:${OV}', 'Queue low')`);
  await expectError('one open notification per issue', 'service_role', '', `insert into public.notifications (client_id, kind, dedupe_key, message)
      values ('${OV}', 'low_queue', 'low_queue:${OV}', 'Again')`, /duplicate key|unique/);
  await as('service_role', '', `update public.notifications set resolved_at = now() where dedupe_key = 'low_queue:${OV}'`);
  await expectAffected('a resolved issue can open again', 'service_role', '', `insert into public.notifications (client_id, kind, dedupe_key, message)
      values ('${OV}', 'low_queue', 'low_queue:${OV}', 'Again')`, 1);
  await expectError('only known kinds', 'service_role', '', `insert into public.notifications (kind, dedupe_key, message) values ('chatter', 'x', 'y')`, /check constraint/);
  await expectError('anon reads no notifications', 'anon', '', `select * from public.notifications`, /permission denied/);
  await expectRows('a non-member reads no notifications', 'authenticated', STRANGER, `select * from public.notifications`, 0);
  await expectRows('a member reads notifications', 'authenticated', MEMBER, `select * from public.notifications where client_id = '${OV}'`, 3);
  await expectError('a member cannot write notifications', 'authenticated', MEMBER, `update public.notifications set read_at = now()`, /permission denied/);
  await expectDenied('a non-member cannot mark read', STRANGER, `select public.mark_notifications_read()`);
  (await row()).find((x) => x.client_id === OV).unread_alerts === 2 ? ok('the overview counts unread open alerts') : bad('unread', 'count');
  const first = (await db.query(`select id from public.notifications where dedupe_key = 'review_waiting:${review}'`)).rows[0].id;
  const marked = (await as('authenticated', MEMBER, `select public.mark_notifications_read(array[${first}]::bigint[]) as n`)).rows[0].n.marked;
  const after = (await db.query(`select read_at is not null as read, read_by from public.notifications where id = ${first}`)).rows[0];
  marked === 1 && after.read && after.read_by === 'panel:member@team.test' ? ok('a member marks one notification read') : bad('mark one', JSON.stringify(after));
  const rest = (await as('authenticated', MEMBER, `select public.mark_notifications_read(null, '${OV}') as n`)).rows[0].n.marked;
  rest === 2 ? ok('mark all read for a client') : bad('mark all', String(rest));

  // The sheet row link is bookkeeping: it does not mark the blog changed again.
  await db.exec(`update public.blogs set sheet_dirty = false where blog_id = '${review}'`);
  const before = (await db.query(`select revision from public.blogs where blog_id = '${review}'`)).rows[0].revision;
  await as('service_role', '', `update public.blogs set library_row_url = 'https://docs.google.com/spreadsheets/d/abc/edit#gid=1&range=A5' where blog_id = '${review}'`);
  const lib = (await db.query(`select revision, sheet_dirty, library_row_url from public.blogs where blog_id = '${review}'`)).rows[0];
  lib.revision === before && !lib.sheet_dirty && lib.library_row_url.endsWith('A5') ? ok('a library row link does not re-sync the blog') : bad('library link', JSON.stringify(lib));
  await expectError('a library row link must be a Google Sheets URL', 'service_role', '', `update public.blogs set library_row_url = 'javascript:alert(1)' where blog_id = '${review}'`, /check constraint/);
}

console.log('roles and permissions (TK-1530)');
{
  // Here MEMBER is the only admin and OUTSIDER a manager (see "team management").
  const CONTRIB = '00000000-0000-0000-0000-0000000000c1';
  const VIEWER = '00000000-0000-0000-0000-0000000000c2';
  const MANAGER = OUTSIDER;
  await db.exec(`insert into auth.users (id, email, last_sign_in_at) values
    ('${CONTRIB}', 'writer@team.test', now() - interval '2 hours'), ('${VIEWER}', 'viewer@team.test', null)`);
  const KEYS = ['users.manage', 'credentials.manage', 'clients.read', 'clients.write', 'schedule.write',
    'blogs.read', 'blogs.edit', 'blogs.review', 'blogs.publish', 'alerts.view', 'audits.run', 'audits.view'];
  const MATRIX = {
    admin: KEYS,
    manager: ['clients.read', 'clients.write', 'schedule.write', 'blogs.read', 'blogs.edit', 'blogs.review', 'blogs.publish', 'alerts.view',
      'audits.run', 'audits.view'],
    contributor: ['clients.read', 'blogs.read', 'blogs.edit', 'audits.view'],
    viewer: ['clients.read', 'blogs.read', 'alerts.view', 'audits.view'],
  };
  {
    const r = (await db.query(`select r, k, public.has_permission(r, k) as yes
      from unnest(array['admin', 'manager', 'contributor', 'viewer', 'member', 'owner']) r, unnest(public.permission_keys()) k`)).rows;
    const wrong = r.filter((x) => x.yes !== (MATRIX[x.r] || []).includes(x.k));
    wrong.length === 0 && r.length === 72 ? ok('has_permission matches the role table (unknown roles get nothing)') : bad('matrix', JSON.stringify(wrong.slice(0, 3)));
    const unknown = (await db.query(`select public.has_permission('admin', 'everything') as yes`)).rows[0].yes;
    unknown === false ? ok('an unknown permission key is refused, even for admins') : bad('unknown key', String(unknown));
  }
  await expectError('a role outside the list cannot be stored', 'service_role', '',
    `insert into public.team_members (user_id, email, role) values ('${VIEWER}', 'v', 'member')`, /check constraint/);

  console.log('  adding people with roles');
  await as('authenticated', MEMBER, `select public.add_team_member('writer@team.test', 'contributor')`);
  await as('authenticated', MEMBER, `select public.add_team_member('Viewer@Team.test', 'viewer')`);
  await expectError('an unknown role is refused', 'authenticated', MEMBER, `select public.add_team_member('viewer@team.test', 'owner')`, /Unknown role/);
  await expectDenied('a manager cannot add team members', MANAGER, `select public.add_team_member('viewer@team.test', 'admin')`);
  await expectDenied('a manager cannot change roles', MANAGER, `select public.set_team_member_role('${MANAGER}', 'admin')`);
  await expectDenied('a contributor cannot deactivate anyone', CONTRIB, `select public.set_team_member_active('${VIEWER}', false)`);
  await expectDenied('a viewer cannot remove anyone', VIEWER, `select public.remove_team_member('${CONTRIB}')`);
  const access = (who) => as('authenticated', who, `select public.my_access() as a`).then((r) => r.rows[0].a);
  for (const [who, role] of [[MEMBER, 'admin'], [MANAGER, 'manager'], [CONTRIB, 'contributor'], [VIEWER, 'viewer']]) {
    const a = await access(who);
    a.role === role && JSON.stringify(a.permissions) === JSON.stringify([...MATRIX[role]].sort()) && a.deactivated === false
      ? ok(`my_access: ${role} gets its permissions`) : bad(`my_access ${role}`, JSON.stringify(a));
  }
  const stranger = await access('00000000-0000-0000-0000-0000000000ee');
  stranger.role === null && stranger.permissions.length === 0 ? ok('my_access: not on the team = no permissions') : bad('stranger access', JSON.stringify(stranger));

  console.log('  team list (users.manage)');
  {
    const list = (await as('authenticated', MEMBER, `select * from public.team_member_list()`)).rows;
    const w = list.find((m) => m.email === 'writer@team.test');
    list.length === 4 && w && w.role === 'contributor' && w.active && w.last_sign_in_at && w.added_by_email === 'member@team.test'
      ? ok('admins see everyone with role, status, last sign-in and who added them') : bad('team list', JSON.stringify(list));
    await expectError('a manager cannot list the team', 'authenticated', MANAGER, `select * from public.team_member_list()`, /Only admins/);
    await expectRows('a contributor reads only their own team row', 'authenticated', CONTRIB, `select * from public.team_members`, 1);
    await expectRows('an admin reads every team row', 'authenticated', MEMBER, `select * from public.team_members`, 4);
  }

  console.log('  clients, schedules and logins');
  await as('authenticated', MEMBER, `select public.set_client_wordpress('CL-0001', 'https://bakshiandassociates.com', 'agent', 'abcdEFGH1234ijklMNOP5678')`);
  for (const [who, label] of [[CONTRIB, 'contributor'], [VIEWER, 'viewer']]) {
    const n = (await as('authenticated', who, `select count(*)::int as n from public.clients`)).rows[0].n;
    n > 0 ? ok(`a ${label} reads clients`) : bad(`${label} reads clients`, String(n));
    await expectError(`a ${label} cannot add a client`, 'authenticated', who, `insert into public.clients (name, website_url) values ('x', 'https://${label}-adds.example')`, /row-level security/);
    await expectAffected(`a ${label} cannot edit a client`, 'authenticated', who, `update public.clients set notes = 'x'`, 0);
    await expectError(`a ${label} cannot add a schedule`, 'authenticated', who,
      `insert into public.client_schedules (client_id) values ('CL-0002')`, /row-level security/);
    await expectAffected(`a ${label} cannot change a schedule`, 'authenticated', who, `update public.client_schedules set enabled = false`, 0);
    await expectError(`a ${label} cannot upload a logo`, 'authenticated', who,
      `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/${label}.png')`, /row-level security/);
  }
  await expectAffected('a manager edits a client', 'authenticated', MANAGER, `update public.clients set notes = 'by the manager' where client_id = 'CL-0001'`, 1);
  for (const [who, label, n] of [[MEMBER, 'an admin', 1], [MANAGER, 'a manager', 0], [CONTRIB, 'a contributor', 0], [VIEWER, 'a viewer', 0]]) {
    await expectRows(`${label} ${n ? 'reads' : 'cannot read'} WordPress logins`, 'authenticated', who, `select client_id, site_url, username from public.client_wordpress`, n);
  }
  const has = (await as('authenticated', VIEWER, `select public.client_has_wordpress_login('CL-0001') as y`)).rows[0].y;
  has === true ? ok('everyone who reads clients can see that a login is set (not the login)') : bad('has login', String(has));
  await expectDenied('a manager cannot set a WordPress login', MANAGER,
    `select public.set_client_wordpress('CL-0001', 'https://bakshiandassociates.com', 'evil', 'abcdEFGH1234ijklMNOP5678')`);
  await expectDenied('a manager cannot point the saved login at another site', MANAGER,
    `select public.set_client_wordpress('CL-0001', 'https://attacker.example', 'agent', null)`);
  await expectDenied('a manager cannot change the saved login\'s user', MANAGER,
    `select public.set_client_wordpress('CL-0001', 'https://bakshiandassociates.com', 'evil', '')`);
  const kept29 = (await as('service_role', '', `select site_url, username from public.client_wordpress_login('CL-0001')`)).rows[0];
  kept29.site_url === 'https://bakshiandassociates.com' && kept29.username === 'agent'
    ? ok('... and the saved login stays as it was') : bad('manager rebind', JSON.stringify(kept29));
  await expectDenied('a manager cannot remove a WordPress login', MANAGER, `select public.remove_client_wordpress('CL-0001')`);
  await expectAffected('a manager cannot delete a client', 'authenticated', MANAGER, `delete from public.clients where client_id = 'CL-0002'`, 0);

  console.log('  blog status by role');
  const RB = 'CL-0001-tp_0b0c0d0e01';
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title) values ('${RB}', 'CL-0001', 'tp_0b0c0d0e01', 'Role test')`);
  await as('service_role', '', `select public.move_blog_status('${RB}', 'draft')`);
  const status = async () => (await db.query(`select status from public.blogs where blog_id = '${RB}'`)).rows[0].status;
  await expectDenied('a viewer cannot send a draft for review', VIEWER, `select public.move_blog_status('${RB}', 'in_review')`);
  await as('authenticated', CONTRIB, `select public.move_blog_status('${RB}', 'in_review', 'ready')`);
  (await status()) === 'in_review' ? ok('a contributor sends a finished draft for review') : bad('submit', await status());
  await expectDenied('a contributor cannot approve', CONTRIB, `select public.move_blog_status('${RB}', 'approved')`);
  await expectDenied('a contributor cannot reject', CONTRIB, `select public.move_blog_status('${RB}', 'rejected')`);
  await expectDenied('a contributor cannot mark published', CONTRIB, `select public.move_blog_status('${RB}', 'published', '', 'https://x.example/p')`);
  (await status()) === 'in_review' ? ok('... and the blog stays in review') : bad('still in review', await status());
  await expectError('a move that does not exist is still a plain error', 'authenticated', CONTRIB,
    `select public.move_blog_status('${RB}', 'generating')`, /cannot go from in_review to generating/);
  await as('authenticated', MANAGER, `select public.move_blog_status('${RB}', 'approved'${READ(RB)})`);
  (await status()) === 'approved' ? ok('a manager approves') : bad('approve', await status());
  await as('authenticated', MANAGER, `select public.move_blog_status('${RB}', 'published', 'by hand', 'https://bakshiandassociates.com/p')`);
  await expectDenied('a viewer cannot correct a live URL', VIEWER, `select public.move_blog_status('${RB}', 'published', '', 'https://bakshiandassociates.com/q')`);
  (await status()) === 'published' ? ok('a manager marks a blog published') : bad('publish', await status());

  console.log('  calendar and alerts by role');
  for (const [who, label] of [[CONTRIB, 'contributor'], [VIEWER, 'viewer']]) {
    await expectDenied(`a ${label} cannot move a calendar slot`, who, `select public.calendar_move_slot(1, now() + interval '3 days')`);
    await expectDenied(`a ${label} cannot mark alerts read`, who, `select public.mark_notifications_read()`);
  }
  const nAlerts = (who) => as('authenticated', who, `select count(*)::int as n from public.notifications`).then((r) => r.rows[0].n);
  const [va, ca, ma] = [await nAlerts(VIEWER), await nAlerts(CONTRIB), await nAlerts(MANAGER)];
  va > 0 && ca === 0 && ma === va ? ok('viewers and managers read alerts, contributors do not') : bad('alerts by role', `${va}/${ca}/${ma}`);

  console.log('  deactivation takes effect at once');
  await as('authenticated', MEMBER, `select public.set_team_member_active('${VIEWER}', false)`);
  const off = await access(VIEWER);
  off.role === null && off.deactivated === true && off.permissions.length === 0 ? ok('a deactivated member has no role or permissions') : bad('deactivated access', JSON.stringify(off));
  await expectRows('a deactivated member reads no clients', 'authenticated', VIEWER, `select * from public.clients`, 0);
  await expectRows('... and no blogs', 'authenticated', VIEWER, `select * from public.blogs`, 0);
  await expectRows('... and my_team_role is null', 'authenticated', VIEWER, `select 1 from (select public.my_team_role() r) s where r is null`, 1);
  const tl = (await as('authenticated', MEMBER, `select active, deactivated_at from public.team_member_list() where email = 'viewer@team.test'`)).rows[0];
  tl.active === false && tl.deactivated_at ? ok('the team list shows who is deactivated and when') : bad('team list deactivated', JSON.stringify(tl));
  await as('authenticated', MEMBER, `select public.set_team_member_active('${VIEWER}', true)`);
  await expectRows('reactivated: reads clients again', 'authenticated', VIEWER, `select 1 from public.clients limit 1`, 1);

  console.log('  the last active admin');
  await expectError('the last admin cannot deactivate themselves', 'authenticated', MEMBER,
    `select public.set_team_member_active('${MEMBER}', false)`, /at least one active admin/);
  await as('authenticated', MEMBER, `select public.set_team_member_role('${MANAGER}', 'admin')`);
  await as('authenticated', MEMBER, `select public.set_team_member_active('${MANAGER}', false)`);
  await expectError('a deactivated admin does not count as the other admin', 'authenticated', MEMBER,
    `select public.set_team_member_role('${MEMBER}', 'manager')`, /at least one active admin/);
  await expectError('... nor can the last active admin be removed', 'authenticated', MEMBER,
    `select public.remove_team_member('${MEMBER}')`, /at least one active admin/);
  await as('authenticated', MEMBER, `select public.set_team_member_active('${MANAGER}', true)`);
  await as('authenticated', MEMBER, `select public.set_team_member_role('${MANAGER}', 'manager')`);

  console.log('  audit log');
  {
    const log = (await as('authenticated', MEMBER, `select action, actor_email, target_email, old_role, new_role, permission, attempted, target_ref
      from public.rbac_audit_log order by id`)).rows;
    const has = (pred) => log.some(pred);
    has((r) => r.action === 'member_added' && r.target_email === 'writer@team.test' && r.new_role === 'contributor' && r.actor_email === 'member@team.test')
      ? ok('adding a member is logged with who did it') : bad('log add', '');
    has((r) => r.action === 'role_changed' && r.old_role === 'manager' && r.new_role === 'admin')
      ? ok('a role change is logged with the old and new role') : bad('log role', '');
    has((r) => r.action === 'deactivated' && r.target_email === 'viewer@team.test') && has((r) => r.action === 'reactivated' && r.target_email === 'viewer@team.test')
      ? ok('deactivation and reactivation are logged') : bad('log active', '');
    has((r) => r.action === 'removed' && r.target_email === 'admin@team.test')
      ? ok('a removal is logged') : bad('log removed', '');
    has((r) => r.action === 'access_denied' && r.actor_email === 'writer@team.test' && r.permission === 'blogs.review' && r.attempted === 'move_blog_status' && r.target_ref.startsWith(RB))
      ? ok('a refused approval is logged with the missing permission') : bad('log denied move', '');
    has((r) => r.action === 'access_denied' && r.actor_email === 'member@team.test' && r.attempted === 'set_client_wordpress') === false
      && has((r) => r.action === 'access_denied' && r.permission === 'credentials.manage' && r.attempted === 'set_client_wordpress')
      ? ok('a refused login change is logged; allowed calls are not') : bad('log denied login', '');
    const before = log.filter((r) => r.action === 'access_denied').length;
    await as('authenticated', CONTRIB, `select public.move_blog_status('${RB}', 'approved')`).catch(() => {});
    await as('authenticated', VIEWER, `select public.mark_notifications_read()`);
    await as('authenticated', VIEWER, `select public.mark_notifications_read()`);
    const after = (await as('authenticated', MEMBER, `select count(*)::int as n from public.rbac_audit_log where action = 'access_denied'`)).rows[0].n;
    after === before ? ok('the same refused call within a minute is logged once') : bad('dedupe', `${before} -> ${after}`);
    const st = (await as('authenticated', VIEWER, `select public.mark_notifications_read() as r, current_setting('response.status', true) as s`)).rows[0];
    st.s === '403' && st.r.code === '42501' ? ok('a refused call answers HTTP 403 with a 42501 body') : bad('403', JSON.stringify(st));
    await expectRows('a manager reads no audit log', 'authenticated', MANAGER, `select * from public.rbac_audit_log`, 0);
    await expectError('anon reads no audit log', 'anon', '', `select * from public.rbac_audit_log`, /permission denied/);
    await expectError('nobody writes the audit log directly', 'authenticated', MEMBER,
      `insert into public.rbac_audit_log (action) values ('removed')`, /permission denied/);
    await expectError('the denial helper is not callable', 'authenticated', MEMBER, `select public.rbac_allowed('users.manage', 'x')`, /permission denied/);
    await expectError('anon cannot call my_access', 'anon', '', `select public.my_access()`, /permission denied/);
    await expectError('anon cannot call has_permission', 'anon', '', `select public.has_permission('admin', 'users.manage')`, /permission denied/);
    const dash = (await db.query(`update public.team_members set role = 'contributor' where user_id = '${VIEWER}' returning role`)).rows[0];
    const last = (await db.query(`select actor_id, action, new_role from public.rbac_audit_log order by id desc limit 1`)).rows[0];
    dash.role === 'contributor' && last.action === 'role_changed' && last.actor_id === null && last.new_role === 'contributor'
      ? ok('a change made outside the panel (SQL editor) is logged too') : bad('log outside', JSON.stringify(last));
  }
}

console.log('client sheet view link');
{
  const VIEW = 'https://docs.google.com/spreadsheets/d/abc_DEF-123/edit#gid=99&fvid=12345';
  const cid = (await db.query(`select client_id from public.clients order by client_id limit 1`)).rows[0].client_id;
  await as('service_role', '', `update public.clients set library_view_url = '${VIEW}' where client_id = '${cid}'`);
  const set = (await db.query(`select library_view_url from public.clients where client_id = '${cid}'`)).rows[0];
  set.library_view_url === VIEW ? ok('the pipeline records a client\'s sheet view link') : bad('view link write', JSON.stringify(set));
  const PLAIN = 'https://docs.google.com/spreadsheets/d/abc_DEF-123#gid=99&fvid=12345';   // as the sync writes it
  await as('service_role', '', `update public.clients set library_view_url = '${PLAIN}' where client_id = '${cid}'`);
  (await db.query(`select library_view_url from public.clients where client_id = '${cid}'`)).rows[0].library_view_url === PLAIN
    ? ok('the link without /edit is accepted too') : bad('plain view link', 'refused');
  await as('service_role', '', `update public.clients set library_view_url = '${VIEW}' where client_id = '${cid}'`);
  await as('authenticated', MEMBER, `update public.clients set library_view_url = 'https://docs.google.com/spreadsheets/d/evil/edit#gid=1&fvid=1', notes = 'x' where client_id = '${cid}'`);
  const kept = (await db.query(`select library_view_url from public.clients where client_id = '${cid}'`)).rows[0];
  kept.library_view_url === VIEW ? ok('a panel edit keeps the sheet view link') : bad('view link kept', JSON.stringify(kept));
  const made = (await as('authenticated', MEMBER, `insert into public.clients (name, website_url, library_view_url)
    values ('View test', 'https://view-test.example', '${VIEW}') returning library_view_url`)).rows[0];
  made.library_view_url === '' ? ok('a panel insert cannot set the sheet view link') : bad('view link on insert', JSON.stringify(made));
  for (const badUrl of ['javascript:alert(1)', 'https://evil.example/spreadsheets/d/a/edit#gid=1&fvid=1', `${VIEW} x`]) {
    await expectError(`not a sheet view link: ${badUrl}`, 'service_role', '', `update public.clients set library_view_url = '${badUrl}' where client_id = '${cid}'`, /check constraint/);
  }
}

console.log('delete a client with all its data (admins only, paused, name typed)');
{
  // Here MEMBER is the only admin and OUTSIDER a manager (see "roles and permissions").
  const BOSS = MEMBER;
  const MANAGER = OUTSIDER;
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Doomed Co', 'https://doomed.example') returning client_id`)).rows[0].client_id;
  await as('service_role', '', `insert into public.topic_plans (plan_id, client_id, status, title, focus_keyword) values
    ('tp_dddddddddd', '${cid}', 'used', 'Doomed one', 'doomed one'), ('tp_eeeeeeeeee', '${cid}', 'queued', 'Doomed two', 'doomed two')`);
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title) values ('${cid}-tp_dddddddddd', '${cid}', 'tp_dddddddddd', 'Doomed one')`);
  await as('service_role', '', `insert into public.client_schedules (client_id) values ('${cid}')`);
  const call = (name) => `select public.delete_client_fully('${cid}', '${name}')`;
  await expectDenied('a manager cannot delete a client fully', MANAGER, call('Doomed Co'));
  await expectError('an active client must be paused first', 'authenticated', BOSS, call('Doomed Co'), /Pause Doomed Co first/);
  await as('authenticated', BOSS, `update public.clients set status = 'paused' where client_id = '${cid}'`);
  await expectError('the typed name must match', 'authenticated', BOSS, call('Doomed'), /does not match/);
  await expectError('a plain delete is still refused', 'authenticated', BOSS, `delete from public.clients where client_id = '${cid}'`, /foreign key/);
  const res = (await as('authenticated', BOSS, `${call('  Doomed Co ')} as r`)).rows[0].r;
  res && res.blogs === 1 && res.topic_plans === 2 ? ok('admin deletes the client, its blog and its topic plans') : bad('delete_client_fully', JSON.stringify(res));
  const left = (await db.query(`select
      (select count(*) from public.clients where client_id = '${cid}')::int c,
      (select count(*) from public.blogs where client_id = '${cid}')::int b,
      (select count(*) from public.topic_plans where client_id = '${cid}')::int p,
      (select count(*) from public.client_schedules where client_id = '${cid}')::int s,
      (select count(*) from public.blog_status_history where blog_id = '${cid}-tp_dddddddddd')::int h`)).rows[0];
  Object.values(left).every((n) => n === 0) ? ok('nothing of the client is left') : bad('leftovers', JSON.stringify(left));
  const log = (await db.query(`select actor_email, attempted, target_ref from public.rbac_audit_log where action = 'client_deleted'`)).rows;
  log.length === 1 && log[0].actor_email === 'member@team.test' && log[0].target_ref === `${cid} Doomed Co` && /1 blog/.test(log[0].attempted)
    ? ok('the delete is in the access log') : bad('audit', JSON.stringify(log));
  await expectError('anon cannot call it', 'anon', '', call('Doomed Co'), /permission denied/);
}

console.log('generate blog requests (admin panel button -> pipeline)');
{
  // Here MEMBER is the only admin and OUTSIDER a manager.
  const MANAGER = OUTSIDER;
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Gen Co', 'https://gen.example') returning client_id`)).rows[0].client_id;
  const ask = (sub) => as('authenticated', sub, `select public.request_blog_generation('${cid}') as r`).then((x) => x.rows[0].r);
  const first = await ask(MANAGER);
  first && first.status === 'queued' && first.requested_by_email === 'outsider@gmail.test'
    ? ok('a manager asks for a blog: queued, with who asked') : bad('request', JSON.stringify(first));
  const again = await ask(MEMBER);
  again.id === first.id ? ok('a second click returns the open request, not a new one') : bad('second click', JSON.stringify(again));
  await expectError('the panel cannot write requests directly', 'authenticated', MEMBER,
    `insert into public.generate_requests (client_id) values ('${cid}')`, /permission denied|row-level security/);
  await expectError('the panel cannot take a request', 'authenticated', MEMBER, `select * from public.claim_generate_request()`, /permission denied/);
  await expectError('anon cannot ask', 'anon', '', `select public.request_blog_generation('${cid}')`, /permission denied/);
  await expectRows('the team sees the progress', 'authenticated', MANAGER, `select * from public.generate_requests where client_id = '${cid}'`, 1);

  const claimed = (await as('service_role', '', `select * from public.claim_generate_request()`)).rows;
  claimed.length === 1 && claimed[0].id === first.id && claimed[0].status === 'planning' && claimed[0].started_at
    ? ok('the pipeline takes it (queued -> planning)') : bad('claim', JSON.stringify(claimed));
  const none = (await as('service_role', '', `select * from public.claim_generate_request()`)).rows;
  none.length === 0 ? ok('a taken request is not taken twice') : bad('claim twice', JSON.stringify(none));
  await expectError('a request being worked on cannot be stopped yet', 'authenticated', MEMBER, `select public.cancel_blog_generation(${first.id})`, /working on it/);

  await as('service_role', '', `update public.generate_requests set updated_at = now() - interval '2 hours' where id = ${first.id}`);
  await as('service_role', '', `select * from public.claim_generate_request()`);
  const stale = (await db.query(`select status, message from public.generate_requests where id = ${first.id}`)).rows[0];
  stale.status === 'failed' && /stopped before it finished/.test(stale.message) ? ok('a request left running by a dead process is closed') : bad('stale', JSON.stringify(stale));

  const next = await ask(MANAGER);
  next.id !== first.id && next.status === 'queued' ? ok('after it closed, the client can ask again') : bad('ask again', JSON.stringify(next));
  // A restarted pipeline frees what it had taken; another machine's requests are left alone.
  const taken = (await as('service_role', '', `select * from public.claim_generate_request('vps-1')`)).rows[0];
  taken && taken.worker === 'vps-1' ? ok('the pipeline that took it is recorded') : bad('worker', JSON.stringify(taken));
  const other = (await as('service_role', '', `select public.release_generate_requests('laptop') as n`)).rows[0].n;
  const mine = (await as('service_role', '', `select public.release_generate_requests('vps-1') as n`)).rows[0].n;
  const freed = (await db.query(`select status, message from public.generate_requests where id = ${next.id}`)).rows[0];
  other === 0 && mine === 1 && freed.status === 'failed' && /restarted/.test(freed.message)
    ? ok('a restarted pipeline frees only its own requests') : bad('release', JSON.stringify({ other, mine, freed }));
  await expectError('the panel cannot free requests', 'authenticated', MEMBER, `select public.release_generate_requests('vps-1')`, /permission denied/);
  const stuck = await ask(MANAGER);
  await as('service_role', '', `select * from public.claim_generate_request('gone')`);
  await as('service_role', '', `update public.generate_requests set updated_at = now() - interval '11 minutes' where id = ${stuck.id}`);
  const stopped = (await as('authenticated', MANAGER, `select public.cancel_blog_generation(${stuck.id}) as r`)).rows[0].r;
  stopped.status === 'failed' && /Stopped in the admin panel/.test(stopped.message)
    ? ok('a request that has not moved for 10 minutes can be stopped from the panel') : bad('stop stuck', JSON.stringify(stopped));
  const after = await ask(MANAGER);
  const cancelled = (await as('authenticated', MANAGER, `select public.cancel_blog_generation(${after.id}) as r`)).rows[0].r;
  cancelled.status === 'cancelled' ? ok('a queued request can be cancelled') : bad('cancel', JSON.stringify(cancelled));

  await as('service_role', '', `update public.clients set status = 'paused' where client_id = '${cid}'`);
  await expectError('a paused client cannot ask', 'authenticated', MANAGER, `select public.request_blog_generation('${cid}')`, /is paused/);
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
  const gone = (await db.query(`select count(*)::int n from public.generate_requests where client_id = '${cid}'`)).rows[0].n;
  gone === 0 ? ok('deleting the client removes its requests') : bad('cascade', String(gone));
}

console.log('article layout per client');
{
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Layout Co', 'https://layout.example') returning client_id`)).rows[0].client_id;
  const row = (await db.query(`select show_toc, hidden_graphics from public.clients where client_id = '${cid}'`)).rows[0];
  row.show_toc === true && row.hidden_graphics.length === 0 ? ok('a new client has the contents box and every graphic kind') : bad('defaults', JSON.stringify(row));
  await expectAffected('the team turns the contents box and checklists off', 'authenticated', MEMBER,
    `update public.clients set show_toc = false, hidden_graphics = array['checklist'] where client_id = '${cid}'`, 1);
  await expectError('an unknown graphic kind is refused', 'authenticated', MEMBER,
    `update public.clients set hidden_graphics = array['pie'] where client_id = '${cid}'`, /check constraint/);
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
}

console.log('blog text edits, the WordPress draft and sheet buttons, Discord per client');
{
  // Here MEMBER is the only admin, OUTSIDER a manager and CONTRIB a contributor.
  const MANAGER = OUTSIDER;
  const CONTRIB = '00000000-0000-0000-0000-0000000000c1';
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Edit Co', 'https://edit.example') returning client_id`)).rows[0].client_id;
  const B = `${cid}-tp_eeeeeeeeee`;
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title, request_id, meta_description, content_html)
    values ('${B}', '${cid}', 'tp_eeeeeeeeee', 'Old title', 'req_edit123456', 'Old meta', '<h2>A</h2><p>one two</p>')`);
  const save = (sub, title, meta, html) => as('authenticated', sub,
    `select public.save_blog_text('${B}', $1, $2, $3) as r`, [title, meta, html]).then((x) => x.rows[0].r);
  const askAction = (sub, kind) => as('authenticated', sub, `select public.request_blog_action('${B}', '${kind}') as r`).then((x) => x.rows[0].r);

  await expectError('an unwritten blog cannot be edited', 'authenticated', MANAGER,
    `select public.save_blog_text('${B}', 'T', '', '<p>x</p>')`, /not written yet/);
  for (const to of ['generating', 'draft', 'in_review']) await as('service_role', '', `select public.move_blog_status('${B}', '${to}')`);

  const saved = await save(MANAGER, '  New   title ', 'New meta', '<h2>Intro</h2><p>Three words here</p><ul><li>four</li></ul>');
  saved.changed && saved.blog.title === 'New title' && saved.blog.meta_description === 'New meta' && saved.blog.word_count === 5
    && saved.blog.edited_by === 'outsider@gmail.test' && saved.blog.edited_at
    ? ok('a manager saves the title, description and article (words counted, who and when kept)') : bad('save', JSON.stringify(saved));
  const row = (await db.query(`select status, sheet_dirty from public.blogs where blog_id = '${B}'`)).rows[0];
  row.status === 'in_review' && row.sheet_dirty ? ok('the status stays and the sheet row is marked behind') : bad('after save', JSON.stringify(row));
  const hist = (await db.query(`select from_status, to_status, changed_by, note from public.blog_status_history
    where blog_id = '${B}' order by id desc limit 1`)).rows[0];
  hist.from_status === 'in_review' && hist.to_status === 'in_review' && hist.changed_by === 'panel:outsider@gmail.test'
    && /title, description, article/.test(hist.note) ? ok('the edit is in the blog history') : bad('history', JSON.stringify(hist));
  const same = await save(MANAGER, 'New title', 'New meta', '<h2>Intro</h2><p>Three words here</p><ul><li>four</li></ul>');
  same.changed === false ? ok('saving unchanged text changes nothing') : bad('unchanged', JSON.stringify(same));

  await expectDenied('a contributor cannot edit', CONTRIB, `select public.save_blog_text('${B}', 'T', '', '<p>x</p>')`);
  await expectError('anon cannot edit', 'anon', '', `select public.save_blog_text('${B}', 'T', '', '<p>x</p>')`, /permission denied/);
  await expectError('the panel cannot update the text directly', 'authenticated', MEMBER,
    `update public.blogs set title = 'x' where blog_id = '${B}'`, /permission denied/);
  for (const [label, html] of [['a script', '<p>x</p><script>alert(1)</script>'], ['an event handler', '<p onclick="x()">x</p>'],
    ['a javascript: link', '<a href="javascript:alert(1)">x</a>'], ['an iframe', '<iframe src="https://x.example"></iframe>']]) {
    await expectError(`an article with ${label} is refused`, 'authenticated', MANAGER,
      `select public.save_blog_text('${B}', 'T', '', '${html.replace(/'/g, "''")}')`, /not allowed/);
  }
  const prose = await save(MANAGER, 'New title', 'New meta', '<p>Key data: one = two, only = three</p>');
  prose.changed ? ok('ordinary text that looks like code (data:, " on =") is allowed') : bad('prose', JSON.stringify(prose));
  await expectError('an empty title is refused', 'authenticated', MANAGER, `select public.save_blog_text('${B}', '  ', '', '<p>x</p>')`, /title cannot be empty/);
  await expectError('an empty article is refused', 'authenticated', MANAGER, `select public.save_blog_text('${B}', 'T', '', '<p> </p>')`, /article cannot be empty/);

  // The buttons
  const draft = await askAction(MANAGER, 'wordpress_draft');
  draft.status === 'queued' && draft.kind === 'wordpress_draft' && draft.requested_by_email === 'outsider@gmail.test'
    ? ok('a manager asks for a WordPress draft: queued') : bad('draft request', JSON.stringify(draft));
  (await askAction(MEMBER, 'wordpress_draft')).id === draft.id ? ok('a second click returns the open request') : bad('second click', '');
  const sheet = await askAction(MEMBER, 'sheet_sync');
  sheet.id !== draft.id && sheet.kind === 'sheet_sync' ? ok('the sheet update is its own request') : bad('sheet request', JSON.stringify(sheet));
  await expectDenied('a contributor cannot send a draft', CONTRIB, `select public.request_blog_action('${B}', 'wordpress_draft')`);
  await expectError('an unknown action is refused', 'authenticated', MEMBER, `select public.request_blog_action('${B}', 'publish')`, /Unknown action/);
  await expectError('the panel cannot write actions directly', 'authenticated', MEMBER,
    `insert into public.blog_actions (blog_id, kind) values ('${B}', 'sheet_sync')`, /permission denied|row-level security/);
  await expectError('the panel cannot take an action', 'authenticated', MEMBER, `select * from public.claim_blog_action()`, /permission denied/);
  await expectRows('the team sees the actions', 'authenticated', CONTRIB, `select * from public.blog_actions where blog_id = '${B}'`, 2);

  const took = (await as('service_role', '', `select * from public.claim_blog_action('vps-1')`)).rows;
  took.length === 1 && took[0].id === draft.id && took[0].status === 'working' && took[0].worker === 'vps-1'
    ? ok('the pipeline takes the oldest (queued -> working)') : bad('claim', JSON.stringify(took));
  const freed = (await as('service_role', '', `select public.release_blog_actions('vps-1') as n`)).rows[0].n;
  const fr = (await db.query(`select status, message from public.blog_actions where id = ${draft.id}`)).rows[0];
  freed === 1 && fr.status === 'failed' && /restarted/.test(fr.message) ? ok('a restarted pipeline frees what it had taken') : bad('release', JSON.stringify(fr));
  await as('service_role', '', `select * from public.claim_blog_action('vps-1')`);   // the sheet request
  await as('service_role', '', `update public.blog_actions set updated_at = now() - interval '20 minutes' where id = ${sheet.id}`);
  await as('service_role', '', `select * from public.claim_blog_action('vps-1')`);
  const st = (await db.query(`select status from public.blog_actions where id = ${sheet.id}`)).rows[0].status;
  st === 'failed' ? ok('a request left working by a dead process is closed') : bad('stale', st);

  // Locks: approved and sent to the client's site, scheduled, published
  await as('service_role', '', `select public.move_blog_status('${B}', 'approved'${READ(B, 'discord:test')})`);
  const approvedNoSite = await askAction(MANAGER, 'wordpress_draft');
  approvedNoSite.status === 'queued' ? ok('an approved blog with no client site can still get a draft') : bad('approved draft', JSON.stringify(approvedNoSite));
  await as('service_role', '', `update public.blog_actions set status = 'done' where id = ${approvedNoSite.id}`);
  await as('service_role', '', `insert into public.wordpress_deliveries (blog_id, client_id, state) values ('${B}', '${cid}', 'sent')
    on conflict (blog_id) do update set state = 'sent'`);
  await expectError('after it went to the client site on approval, edits are refused', 'authenticated', MANAGER,
    `select public.save_blog_text('${B}', 'T', '', '<p>x</p>')`, /client''s site|client's site/);
  await expectError('and so is a draft', 'authenticated', MANAGER, `select public.request_blog_action('${B}', 'wordpress_draft')`, /client's site/);
  (await askAction(MANAGER, 'sheet_sync')).status === 'queued' ? ok('the sheet can always be updated') : bad('sheet any status', '');
  await as('service_role', '', `select public.move_blog_status('${B}', 'published', '', 'https://edit.example/p')`);
  await expectError('a published blog cannot be edited', 'authenticated', MANAGER,
    `select public.save_blog_text('${B}', 'T', '', '<p>x</p>')`, /published/);

  // Discord notifications per client
  const d0 = (await db.query(`select discord_notifications, discord_changed_at from public.clients where client_id = '${cid}'`)).rows[0];
  d0.discord_notifications === false && d0.discord_changed_at === null ? ok('Discord notifications are off for a new client') : bad('discord default', JSON.stringify(d0));
  await expectAffected('a manager turns them on', 'authenticated', MANAGER, `update public.clients set discord_notifications = true where client_id = '${cid}'`, 1);
  await expectAffected('a manager turns them off again', 'authenticated', MANAGER, `update public.clients set discord_notifications = false where client_id = '${cid}'`, 1);
  const d1 = (await db.query(`select discord_notifications, discord_changed_at, discord_changed_by from public.clients where client_id = '${cid}'`)).rows[0];
  d1.discord_notifications === false && d1.discord_changed_at && d1.discord_changed_by === 'outsider@gmail.test'
    ? ok('who turned them off, and when, is kept') : bad('discord stamp', JSON.stringify(d1));
  await as('authenticated', MANAGER, `update public.clients set notes = 'x', discord_changed_by = 'someone else' where client_id = '${cid}'`);
  const d2 = (await db.query(`select discord_changed_by from public.clients where client_id = '${cid}'`)).rows[0];
  d2.discord_changed_by === 'outsider@gmail.test' ? ok('the stamp cannot be forged by another edit') : bad('forge', JSON.stringify(d2));
  await expectAffected('a contributor cannot change it', 'authenticated', CONTRIB, `update public.clients set discord_notifications = true where client_id = '${cid}'`, 0);

  const bucket = (await db.query(`select public from storage.buckets where id = 'blog-images'`)).rows[0];
  bucket && bucket.public === true ? ok('the blog-images bucket is public') : bad('bucket', JSON.stringify(bucket));
  await as('service_role', '', `delete from public.wordpress_deliveries where blog_id = '${B}'`);
  await as('service_role', '', `delete from public.blogs where blog_id = '${B}'`);
  const gone = (await db.query(`select count(*)::int n from public.blog_actions where blog_id = '${B}'`)).rows[0].n;
  gone === 0 ? ok('deleting the blog removes its actions') : bad('cascade', String(gone));
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
}

console.log('featured image edits: replace, remove, logo, headline, alt text, preview');
{
  const MANAGER = OUTSIDER;
  const CONTRIB = '00000000-0000-0000-0000-0000000000c1';
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Image Co', 'https://image.example') returning client_id`)).rows[0].client_id;
  const B = `${cid}-tp_aaaaaaaaaa`;
  const OLD = 'https://x.supabase.co/storage/v1/object/public/blog-images/req_img1234567/featured-1.webp';
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title, request_id, content_html, featured_image_url)
    values ('${B}', '${cid}', 'tp_aaaaaaaaaa', 'Image title', 'req_img1234567', '<p>one</p>', '${OLD}')`);
  for (const to of ['generating', 'draft']) await as('service_role', '', `select public.move_blog_status('${B}', '${to}')`);
  const S = { logo: true, position: 'top-left', size: 'large', headline: false };
  const preview = (sub, settings, upload = '') => as('authenticated', sub,
    `select public.request_image_preview('${B}', $1::jsonb, $2) as r`, [JSON.stringify(settings), upload]).then((x) => x.rows[0].r);
  const UP = 'uploads/0b6f3c1e-4a8d-4c2b-9e7f-1a2b3c4d5e6f.png';

  await expectError('an image made before editing needs a replacement for logo changes', 'authenticated', MANAGER,
    `select public.request_image_preview('${B}', '${JSON.stringify(S)}'::jsonb, '')`, /made before image editing/);
  await expectError('an upload that is not there is refused', 'authenticated', MANAGER,
    `select public.request_image_preview('${B}', '${JSON.stringify(S)}'::jsonb, '${UP}')`, /was not found/);
  await expectAffected('a manager uploads a replacement', 'authenticated', MANAGER,
    `insert into storage.objects (bucket_id, name) values ('blog-images', '${UP}')`, 1);
  await expectError('an upload outside uploads/ is refused', 'authenticated', MANAGER,
    `insert into storage.objects (bucket_id, name) values ('blog-images', 'req_img1234567/featured-1.webp')`, /row-level security/);
  await expectError('a contributor cannot upload', 'authenticated', CONTRIB,
    `insert into storage.objects (bucket_id, name) values ('blog-images', 'uploads/1b6f3c1e-4a8d-4c2b-9e7f-1a2b3c4d5e6f.png')`, /row-level security/);
  for (const [label, bad_] of [['a made-up corner', { ...S, position: 'middle' }], ['a made-up size', { ...S, size: 'huge' }],
    ['a logo that is not on or off', { ...S, logo: 'yes' }]]) {
    await expectError(`${label} is refused`, 'authenticated', MANAGER,
      `select public.request_image_preview('${B}', '${JSON.stringify(bad_)}'::jsonb, '${UP}')`, /must be/);
  }
  await expectError('a path that is not an upload is refused', 'authenticated', MANAGER,
    `select public.request_image_preview('${B}', '${JSON.stringify(S)}'::jsonb, '../client-logos/x.png')`, /not an uploaded image/);
  await expectDenied('a contributor cannot ask for a preview', CONTRIB, `select public.request_image_preview('${B}', '${JSON.stringify(S)}'::jsonb, '${UP}')`);

  const p1 = await preview(MANAGER, { ...S, extra: 'dropped' }, UP);
  p1.kind === 'image_preview' && p1.status === 'queued' && p1.payload.upload === UP && p1.payload.from === OLD
    && Object.keys(S).every((k) => p1.payload.settings[k] === S[k]) && !('extra' in p1.payload.settings) ? ok('a preview is queued with clean settings') : bad('preview', JSON.stringify(p1));
  const p2 = await preview(MANAGER, { ...S, position: 'bottom-right' }, UP);
  p2.id === p1.id && p2.payload.settings.position === 'bottom-right' ? ok('a second preview while waiting changes the queued one') : bad('second preview', JSON.stringify(p2));
  await expectError('a preview that is not ready cannot be used', 'authenticated', MANAGER, `select public.apply_image_preview(${p1.id})`, /not ready/);

  await as('service_role', '', `select * from public.claim_blog_action('vps-1')`);
  await expectError('while it is being made another preview waits', 'authenticated', MANAGER,
    `select public.request_image_preview('${B}', '${JSON.stringify(S)}'::jsonb, '${UP}')`, /being made/);
  const NEW = 'https://x.supabase.co/storage/v1/object/public/blog-images/req_img1234567/featured-2.webp';
  const BASE = 'https://x.supabase.co/storage/v1/object/public/blog-images/req_img1234567/base-2.webp';
  await as('service_role', '', `update public.blog_actions set status = 'done', result_url = '${NEW}',
    result = '{"base_url": "${BASE}", "settings": {"logo": true, "position": "bottom-right", "size": "large", "headline": false}}'
    where id = ${p1.id}`);
  await expectDenied('a contributor cannot use a preview', CONTRIB, `select public.apply_image_preview(${p1.id})`);
  const used = (await as('authenticated', MANAGER, `select public.apply_image_preview(${p1.id}) as r`)).rows[0].r;
  used.changed && used.blog.featured_image_url === NEW && used.blog.image_base_url === BASE && used.blog.image_settings.position === 'bottom-right'
    && used.blog.featured_image_alt === 'Image title' && used.blog.image_edited_by === 'outsider@gmail.test'
    ? ok('"Use this image" makes the preview the featured image (clean copy and settings kept)') : bad('apply', JSON.stringify(used));
  const h1 = (await db.query(`select note, sheet_dirty from public.blog_status_history h join public.blogs b using (blog_id)
    where blog_id = '${B}' order by h.id desc limit 1`)).rows[0];
  /Featured image replaced/.test(h1.note) && h1.sheet_dirty ? ok('the change is in the history and the sheet row is behind') : bad('image history', JSON.stringify(h1));
  await expectError('the same preview cannot be used twice over a newer image', 'authenticated', MANAGER,
    `select public.apply_image_preview(${p1.id})`, /changed after this preview/);

  const p3 = await preview(MANAGER, { ...S, logo: false });
  p3.payload.upload === '' && p3.payload.from === NEW ? ok('with a clean copy, the logo changes without an upload') : bad('no-upload preview', JSON.stringify(p3));

  const alt = (await as('authenticated', MANAGER, `select public.save_image_alt('${B}', '  A <b>chart</b>  of rates ') as r`)).rows[0].r;
  alt.changed && alt.blog.featured_image_alt === 'A chart of rates' ? ok('alt text is saved (tags and spaces cleaned)') : bad('alt', JSON.stringify(alt));
  await expectError('alt text over 500 characters is refused', 'authenticated', MANAGER,
    `select public.save_image_alt('${B}', '${'x'.repeat(501)}')`, /longer than 500/);
  await expectDenied('a contributor cannot change the alt text', CONTRIB, `select public.save_image_alt('${B}', 'x')`);

  const rm = (await as('authenticated', MANAGER, `select public.remove_featured_image('${B}') as r`)).rows[0].r;
  rm.changed && rm.blog.featured_image_url === '' && rm.blog.image_base_url === BASE
    ? ok('remove: no featured image, the clean copy stays to bring it back') : bad('remove', JSON.stringify(rm));
  (await as('authenticated', MANAGER, `select public.remove_featured_image('${B}') as r`)).rows[0].r.changed === false
    ? ok('removing again changes nothing') : bad('remove twice', '');
  await expectDenied('a contributor cannot remove it', CONTRIB, `select public.remove_featured_image('${B}')`);
  await expectError('the panel cannot write the image columns directly', 'authenticated', MANAGER,
    `update public.blogs set featured_image_url = '' where blog_id = '${B}'`, /permission denied/);

  for (const to of ['in_review', 'approved']) await as('service_role', '', `select public.move_blog_status('${B}', '${to}'${READ(B, 'discord:test')})`);
  await as('service_role', '', `select public.move_blog_status('${B}', 'published', '', 'https://image.example/p')`);
  await expectError('a published blog\'s image cannot be changed', 'authenticated', MANAGER,
    `select public.remove_featured_image('${B}')`, /published/);
  await expectError('nor previewed', 'authenticated', MANAGER,
    `select public.request_image_preview('${B}', '${JSON.stringify(S)}'::jsonb, '')`, /published/);
  await as('service_role', '', `delete from public.blogs where blog_id = '${B}'`);
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
}

console.log('editing the content profile researches it again');
{
  const cid = (await db.query(`insert into public.clients (name, website_url, tone_of_voice) values ('Profile Co', 'profile-co.example', 'Warm') returning client_id`)).rows[0].client_id;
  const stamp = async () => (await db.query(`select profile_changed_at from public.clients where client_id = '${cid}'`)).rows[0].profile_changed_at;
  await as('service_role', '', TP('tp_7000000001', 'backlog', 'Old backlog idea', 'old idea', cid));
  await as('service_role', '', TP('tp_7000000002', 'queued', 'Queued topic', 'queued topic', cid));
  await as('authenticated', MEMBER, `update public.clients set notes = 'just a note' where client_id = '${cid}'`);
  (await stamp()) === null ? ok('a change outside the profile (notes) does not stamp it') : bad('notes stamp', String(await stamp()));
  await as('authenticated', MEMBER, `update public.clients set tone_of_voice = ' Warm ' where client_id = '${cid}'`);
  (await stamp()) === null ? ok('the same tone with spaces is no change') : bad('trimmed tone', String(await stamp()));
  await as('authenticated', MEMBER, `update public.clients set tone_of_voice = 'Formal', content_pillars = array['Divorce'] where client_id = '${cid}'`);
  const first = await stamp();
  first ? ok('a changed tone or pillar stamps profile_changed_at') : bad('tone stamp', 'null');
  const plans = (await db.query(`select plan_id, status from public.topic_plans where client_id = '${cid}' order by plan_id`)).rows;
  plans[0].status === 'dropped' && plans[1].status === 'queued'
    ? ok('its backlog ideas are dropped; queued topics are kept') : bad('backlog drop', JSON.stringify(plans));
  await as('authenticated', MEMBER, `update public.clients set profile_changed_at = null where client_id = '${cid}'`);
  String(await stamp()) === String(first) ? ok('the panel cannot clear or set the stamp itself') : bad('stamp write', String(await stamp()));
  await expectError('the stamp trigger function is not callable', 'authenticated', ADMIN, `select public.clients_profile_stamp()`, /permission denied|trigger functions can only be called as triggers/);
  await as('service_role', '', `delete from public.topic_plans where client_id = '${cid}'`);
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
}

console.log('WordPress categories: chosen by the pipeline, changed in the panel');
{
  const MANAGER = OUTSIDER;
  const CONTRIB = '00000000-0000-0000-0000-0000000000c1';
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Cat Co', 'https://cat.example') returning client_id`)).rows[0].client_id;
  const B = `${cid}-tp_cccccccccc`;
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title, request_id, content_html)
    values ('${B}', '${cid}', 'tp_cccccccccc', 'Contested divorce', 'req_cat123456789', '<p>one</p>')`);
  for (const to of ['generating', 'draft', 'in_review']) await as('service_role', '', `select public.move_blog_status('${B}', '${to}')`);
  const OPTS = [{ id: 14, name: 'Legal Procedures' }, { id: 12, name: 'Legal Advices' }, { id: 11, name: 'Law & Policy' }];
  await expectAffected('the pipeline saves its choice and the site\'s list', 'service_role', '',
    `update public.blogs set wp_categories = '[{"id":14,"name":"Legal Procedures"}]', wp_category_options = '${JSON.stringify(OPTS)}',
       wp_categories_set_by = 'auto' where blog_id = '${B}'`, 1);
  await expectError('a made-up chooser is refused', 'service_role', '',
    `update public.blogs set wp_categories_set_by = 'someone' where blog_id = '${B}'`, /check constraint/);
  await expectError('the panel cannot write the columns directly', 'authenticated', MANAGER,
    `update public.blogs set wp_categories = '[]' where blog_id = '${B}'`, /permission denied/);
  await expectDenied('a contributor cannot change categories', CONTRIB, `select public.set_blog_wp_categories('${B}', array[12])`);
  await expectError('a category the site does not have is refused', 'authenticated', MANAGER,
    `select public.set_blog_wp_categories('${B}', array[12, 99])`, /not one of the client/);
  await expectError('no category at all is refused', 'authenticated', MANAGER,
    `select public.set_blog_wp_categories('${B}', array[]::integer[])`, /at least one/);
  const r = (await as('authenticated', MANAGER, `select public.set_blog_wp_categories('${B}', array[12, 14]) as r`)).rows[0].r;
  const saved = (await db.query(`select wp_categories, wp_categories_set_by from public.blogs where blog_id = '${B}'`)).rows[0];
  r.changed && JSON.stringify(saved.wp_categories) === '[{"id":12,"name":"Legal Advices"},{"id":14,"name":"Legal Procedures"}]'
    && saved.wp_categories_set_by === 'team'
    ? ok('a manager sets categories (in the order chosen, names from the site\'s list)') : bad('set categories', JSON.stringify(saved));
  const hist = (await db.query(`select note from public.blog_status_history where blog_id = '${B}' order by changed_at desc limit 1`)).rows[0];
  /Legal Advices, Legal Procedures/.test(hist.note) ? ok('the change is in the blog\'s history') : bad('history', JSON.stringify(hist));
  for (const to of ['approved', 'published']) await as('service_role', '', `select public.move_blog_status('${B}', '${to}', '', 'https://cat.example/p'${READ(B, 'discord:test')})`);
  await expectError('a published blog\'s categories are changed in WordPress', 'authenticated', MANAGER,
    `select public.set_blog_wp_categories('${B}', array[11])`, /published/);
  await as('service_role', '', `delete from public.blogs where blog_id = '${B}'`);
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
}

console.log('SEO audits (TK-1563)');
{
  // Here MEMBER is the only admin, OUTSIDER a manager, CONTRIB a contributor, VIEWER a viewer.
  const MANAGER = OUTSIDER;
  const CONTRIB = '00000000-0000-0000-0000-0000000000c1';
  const VIEWER = '00000000-0000-0000-0000-0000000000c2';
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Audit Co', 'https://www.audit.example') returning client_id`)).rows[0].client_id;
  const other = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Zeta Other', 'https://zeta.example') returning client_id`)).rows[0].client_id;
  const run = (sub, type, url = '', id = cid) => as('authenticated', sub, `select public.request_seo_audit($1, $2, $3) as r`, [id, type, url]).then((x) => x.rows[0].r);

  const full = await run(MANAGER, 'full');
  full && full.status === 'queued' && full.type === 'full' && full.target_url === 'https://www.audit.example' && full.run_by_email === 'outsider@gmail.test'
    ? ok('a manager starts a full audit: queued, on the client\'s website, with who ran it') : bad('request', JSON.stringify(full));
  const again = await run(MEMBER, 'full');
  again.audit_id === full.audit_id ? ok('a second click on the same audit returns it, not a new one') : bad('second click', JSON.stringify(again));
  await expectError('one open audit per client: another type waits', 'authenticated', MEMBER,
    `select public.request_seo_audit('${cid}', 'geo')`, /already queued/);
  await expectDenied('a contributor cannot start an audit', CONTRIB, `select public.request_seo_audit('${cid}', 'geo')`);
  await expectDenied('a viewer cannot start an audit', VIEWER, `select public.request_seo_audit('${cid}', 'geo')`);
  const denied = (await db.query(`select permission, attempted from public.rbac_audit_log where action = 'access_denied' and attempted = 'request_seo_audit'`)).rows;
  denied.length >= 1 && denied[0].permission === 'audits.run' ? ok('a refused audit is in the access log') : bad('denied log', JSON.stringify(denied));
  await expectError('anon cannot start one', 'anon', '', `select public.request_seo_audit('${cid}', 'full')`, /permission denied/);
  await expectError('an unknown type is refused', 'authenticated', MEMBER, `select public.request_seo_audit('${other}', 'speed')`, /five audit types/);
  await expectError('the panel cannot write audits directly', 'authenticated', MEMBER,
    `insert into public.seo_audits (client_id, type, target_url) values ('${cid}', 'full', 'https://audit.example')`, /permission denied/);
  await expectError('the panel cannot take an audit', 'authenticated', MEMBER, `select * from public.claim_seo_audit('x')`, /permission denied/);
  for (const who of [['a contributor', CONTRIB], ['a viewer', VIEWER], ['an admin', MEMBER]]) {
    await expectRows(`${who[0]} sees the audit`, 'authenticated', who[1], `select * from public.seo_audits where client_id = '${cid}'`, 1);
  }

  console.log('  page URLs');
  for (const [label, url, re] of [
    ['another site', 'https://evil.example/page', /not on the client/],
    ['a look-alike host', 'https://notaudit.example/', /not on the client/],
    ['an IP address', 'http://127.0.0.1/', /IP address|public website/],
    ['a port', 'https://audit.example:8443/', /port/],
    ['a user name', 'https://me@audit.example/', /user name/],
    ['ftp', 'ftp://audit.example/', /https/],
    ['spaces', 'https://audit.example/a b', /spaces/],
    ['nothing', '', /address of the page/],
  ]) {
    await expectError(`a page on ${label} is refused`, 'authenticated', MEMBER, `select public.request_seo_audit('${other}', 'page', '${url}')`, re);
  }
  const p1 = (await db.query(`select public.seo_audit_url_problem('https://blog.audit.example/post?x=1', 'https://www.audit.example') as p`)).rows[0].p;
  const p2 = (await db.query(`select public.seo_audit_url_problem('https://AUDIT.example/Post', 'https://www.audit.example') as p`)).rows[0].p;
  p1 === '' && p2 === '' ? ok('a page on the client\'s host or a subdomain is allowed') : bad('allowed', JSON.stringify([p1, p2]));
  const page = await run(MANAGER, 'page', 'https://zeta.example/pricing', other);
  page.type === 'page' && page.target_url === 'https://zeta.example/pricing' ? ok('a page audit keeps the page URL') : bad('page', JSON.stringify(page));

  console.log('  pipeline');
  const claimed = (await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`)).rows;
  claimed.length === 1 && claimed[0].audit_id === full.audit_id && claimed[0].status === 'running' && claimed[0].worker === 'vps-1' && claimed[0].started_at
    ? ok('the pipeline takes the oldest (queued -> running)') : bad('claim', JSON.stringify(claimed));
  await expectError('a running audit cannot be cancelled yet', 'authenticated', MEMBER, `select public.cancel_seo_audit(${full.audit_id})`, /running it/);
  await expectAffected('the pipeline writes the result', 'service_role', '',
    `update public.seo_audits set status = 'completed', health_score = 72, findings = '[{"severity":"High"}]', findings_count = 1,
       report = '{"summary":"ok"}', cost = 3.2105, finished_at = now() where audit_id = ${full.audit_id}`, 1);
  await expectError('a score over 100 is refused', 'service_role', '', `update public.seo_audits set health_score = 101 where audit_id = ${full.audit_id}`, /check constraint/);
  const geo = await run(MANAGER, 'geo');
  geo.audit_id !== full.audit_id ? ok('after it finished, the client can start another') : bad('another', JSON.stringify(geo));
  const cancelled = (await as('authenticated', MANAGER, `select public.cancel_seo_audit(${geo.audit_id}) as r`)).rows[0].r;
  cancelled.status === 'cancelled' ? ok('a queued audit can be cancelled') : bad('cancel', JSON.stringify(cancelled));
  await expectDenied('a viewer cannot cancel', VIEWER, `select public.cancel_seo_audit(${page.audit_id})`);
  const n = (await db.query(`select count(*)::int as n from public.seo_audits where client_id = '${cid}'`)).rows[0].n;
  n === 2 ? ok('every audit is kept: history is never overwritten') : bad('history', String(n));

  // Paused clients: no new audits, the old ones stay; a queued audit of a client paused meanwhile fails.
  await as('service_role', '', `update public.clients set status = 'paused' where client_id = '${other}'`);
  await expectError('a paused client cannot start an audit', 'authenticated', MEMBER, `select public.request_seo_audit('${other}', 'full')`, /paused/);
  await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`);
  const pausedRow = (await db.query(`select status, error from public.seo_audits where audit_id = ${page.audit_id}`)).rows[0];
  pausedRow.status === 'failed' && /paused/.test(pausedRow.error) ? ok('a queued audit of a paused client fails, and stays visible') : bad('paused queued', JSON.stringify(pausedRow));
  await as('service_role', '', `update public.clients set status = 'active' where client_id = '${other}'`);

  // A run left for 90 minutes is closed; one queued for 6 hours too; a restart frees its own.
  const stuck = await run(MANAGER, 'schema');
  await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`);
  await as('service_role', '', `update public.seo_audits set started_at = now() - interval '2 hours' where audit_id = ${stuck.audit_id}`);
  await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`);
  const st = (await db.query(`select status, error from public.seo_audits where audit_id = ${stuck.audit_id}`)).rows[0];
  st.status === 'failed' && /stopped before it finished/.test(st.error) ? ok('an audit stuck running is closed as failed') : bad('stuck', JSON.stringify(st));
  const old = await run(MANAGER, 'local');
  await as('service_role', '', `update public.seo_audits set created_at = now() - interval '7 hours' where audit_id = ${old.audit_id}`);
  // GitHub #43: the worker started an audit within the last 6 hours, so a long queue is no reason to fail.
  await as('service_role', '', `update public.seo_audits set started_at = now() - interval '1 hour' where audit_id = ${stuck.audit_id}`);
  const waits = (await as('service_role', '', `select * from public.claim_seo_audit('vps-1', null)`)).rows;
  waits.length === 1 && waits[0].audit_id === old.audit_id ? ok('a 7-hour-old audit behind a working worker is still taken (GitHub #43)') : bad('long queue', JSON.stringify(waits));
  await as('service_role', '', `update public.seo_audits set status = 'queued', started_at = null, worker = '' where audit_id = ${old.audit_id}`);
  await as('service_role', '', `update public.seo_audits set started_at = started_at - interval '7 hours' where started_at is not null`);
  const none = (await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`)).rows;
  const oq = (await db.query(`select status, error from public.seo_audits where audit_id = ${old.audit_id}`)).rows[0];
  none.length === 0 && oq.status === 'failed' && /No SEO worker/.test(oq.error) ? ok('an audit nobody took in 6 hours, with no worker activity either, fails with the reason') : bad('old queued', JSON.stringify(oq));

  // GitHub #41: a busy worker gives the audit busyOne; it keeps its place in the queue.
  const busyOne = await run(MANAGER, 'geo');
  await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`);
  await expectError('the panel cannot requeue an audit', 'authenticated', MEMBER, `select public.requeue_seo_audit(${busyOne.audit_id}, 'vps-1')`, /permission denied/);
  const notOurs = (await as('service_role', '', `select public.requeue_seo_audit(${busyOne.audit_id}, 'laptop') as r`)).rows[0].r;
  const requeued = (await as('service_role', '', `select public.requeue_seo_audit(${busyOne.audit_id}, 'vps-1') as r`)).rows[0].r;
  const bq = (await db.query(`select status, started_at, worker, created_at = '${new Date(busyOne.created_at).toISOString()}'::timestamptz as same_place, message from public.seo_audits where audit_id = ${busyOne.audit_id}`)).rows[0];
  notOurs === false && requeued === true && bq.status === 'queued' && bq.started_at === null && bq.worker === '' && bq.same_place && /finishing an earlier audit/.test(bq.message)
    ? ok('a busy worker puts the audit back in the queue, same place, only its own (GitHub #41)') : bad('requeue', JSON.stringify({ notOurs, requeued, bq }));

  // GitHub #43: the panel learns the audit's place in line and what is running.
  const ahead = await run(MANAGER, 'schema', '', other);
  await as('service_role', '', `update public.seo_audits set created_at = now() - interval '1 minute' where audit_id = ${busyOne.audit_id}`);
  const head = (await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`)).rows[0];
  const third = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Third Co', 'https://third.example') returning client_id`)).rows[0].client_id;
  const behind = await run(MANAGER, 'geo', '', third);
  const qinfo = (await as('authenticated', VIEWER, `select public.seo_audit_queue(${behind.audit_id}) as r`)).rows[0].r;
  head.audit_id === busyOne.audit_id && qinfo.position === 2 && qinfo.ahead === 1 && qinfo.running && qinfo.running.audit_id === busyOne.audit_id && qinfo.running.client_name === 'Audit Co' && qinfo.running.type === 'geo'
    ? ok('a queued audit knows its place in line and what is running') : bad('queue info', JSON.stringify({ head, qinfo, ahead }));
  await expectDenied('someone not on the team cannot read the queue', '00000000-0000-0000-0000-00000000dead', `select public.seo_audit_queue(${behind.audit_id})`);

  // GitHub #40: the daily budget. Today's audits cost $1.20; with a $1 budget nothing more starts.
  await as('service_role', '', `update public.seo_audits set status = 'failed', cost = 1.2, finished_at = now() where audit_id = ${busyOne.audit_id}`);
  const capped = (await as('service_role', '', `select * from public.claim_seo_audit('vps-1', 1)`)).rows;
  const msgs = (await db.query(`select message from public.seo_audits where status = 'queued'`)).rows.map((r) => r.message);
  capped.length === 0 && msgs.length === 2 && msgs.every((m) => /today's SEO audit budget \(\$1\.00\) is spent/.test(m))
    ? ok('once today\'s audits cost the daily budget, nothing more starts and the queue says why (GitHub #40)') : bad('budget', JSON.stringify({ capped, msgs }));
  const under = (await as('service_role', '', `select * from public.claim_seo_audit('vps-1', 5)`)).rows;
  under.length === 1 && under[0].audit_id === ahead.audit_id ? ok('under the budget the queue moves again') : bad('under budget', JSON.stringify(under));
  await as('service_role', '', `delete from public.seo_audits where audit_id in (${busyOne.audit_id}, ${ahead.audit_id}, ${behind.audit_id})`);
  await as('service_role', '', `delete from public.clients where client_id = '${third}'`);
  const live = await run(MANAGER, 'local');
  await as('service_role', '', `select * from public.claim_seo_audit('vps-1')`);
  const notMine = (await as('service_role', '', `select public.release_seo_audits('laptop') as n`)).rows[0].n;
  const mine = (await as('service_role', '', `select public.release_seo_audits('vps-1') as n`)).rows[0].n;
  const rel = (await db.query(`select status, error from public.seo_audits where audit_id = ${live.audit_id}`)).rows[0];
  notMine === 0 && mine === 1 && rel.status === 'failed' && /restarted/.test(rel.error) ? ok('a restarted pipeline frees only its own audits') : bad('release', JSON.stringify({ notMine, mine, rel }));

  console.log('  history list');
  const list = (sub, args) => as('authenticated', sub, `select public.list_seo_audits(${args}) as r`).then((x) => x.rows[0].r);
  const all = await list(VIEWER, `p_client_id => '${cid}'`);
  all.total === 5 && all.rows.length === 5 && all.rows[0].client_name === 'Audit Co' && !('findings' in all.rows[0]) && !('report' in all.rows[0])
    ? ok('a viewer lists every audit of a client, newest first, without the big columns') : bad('list', JSON.stringify(all).slice(0, 300));
  const newest = all.rows.map((r) => new Date(r.created_at).getTime());
  newest.every((t, i) => i === 0 || newest[i - 1] >= t) ? ok('sorted by date, newest first') : bad('order', JSON.stringify(all.rows.map((r) => r.created_at)));
  const byScore = await list(VIEWER, `p_sort => 'health_score', p_desc => true, p_client_id => '${cid}'`);
  byScore.rows[0].health_score === 72 ? ok('sorted by score (no score last)') : bad('score sort', JSON.stringify(byScore.rows.map((r) => r.health_score)));
  const done = await list(VIEWER, `p_status => 'completed'`);
  done.total === 1 && done.rows[0].audit_id === full.audit_id ? ok('filtered by status') : bad('status filter', JSON.stringify(done));
  const types = await list(VIEWER, `p_type => 'page'`);
  types.total === 1 ? ok('filtered by type') : bad('type filter', JSON.stringify(types));
  const q = await list(VIEWER, `p_q => 'zeta'`);
  q.total === 1 && q.rows[0].client_id === other ? ok('searched by client name') : bad('search', JSON.stringify(q));
  const pct = await list(VIEWER, `p_q => '%'`);
  pct.total === 0 ? ok('a % in the search is a literal, not a wildcard') : bad('like escape', JSON.stringify(pct));
  const paged = await list(VIEWER, `p_limit => 2, p_offset => 2`);
  paged.rows.length === 2 && paged.total === 6 ? ok('a page at a time, with the total') : bad('paging', JSON.stringify(paged).slice(0, 200));
  const future = await list(VIEWER, `p_from => now() + interval '1 day'`);
  future.total === 0 ? ok('filtered by date') : bad('date filter', JSON.stringify(future));
  const outsiderList = await as('authenticated', '00000000-0000-0000-0000-00000000dead', `select public.list_seo_audits() as r`).then((x) => x.rows[0].r);
  outsiderList && outsiderList.code === '42501' ? ok('someone not on the team gets 403') : bad('outsider list', JSON.stringify(outsiderList));
  await expectRows('someone not on the team reads no audits', 'authenticated', '00000000-0000-0000-0000-00000000dead', `select * from public.seo_audits`, 0);

  console.log('  PDF report');
  await expectError('no PDF before the audit completed', 'authenticated', VIEWER, `select public.request_seo_audit_pdf(${geo.audit_id})`, /completed/);
  const pdf = (await as('authenticated', VIEWER, `select public.request_seo_audit_pdf(${full.audit_id}) as r`)).rows[0].r;
  pdf.pdf_status === 'queued' ? ok('anyone with audits.view asks for the PDF') : bad('pdf request', JSON.stringify(pdf));
  const take = (await as('service_role', '', `select * from public.claim_seo_audit_pdf('vps-1')`)).rows;
  take.length === 1 && take[0].pdf_status === 'rendering' ? ok('the pipeline takes the PDF request') : bad('pdf claim', JSON.stringify(take));
  const twice = (await as('authenticated', VIEWER, `select public.request_seo_audit_pdf(${full.audit_id}) as r`)).rows[0].r;
  twice.pdf_status === 'rendering' ? ok('asking again while it renders does not queue it twice') : bad('pdf twice', JSON.stringify(twice));
  await as('service_role', '', `select public.release_seo_audits('vps-1')`);
  const back = (await db.query(`select pdf_status from public.seo_audits where audit_id = ${full.audit_id}`)).rows[0].pdf_status;
  back === 'queued' ? ok('a restart puts an unfinished PDF back in the queue') : bad('pdf release', back);
  const bucket = (await db.query(`select public from storage.buckets where id = 'seo-reports'`)).rows[0];
  bucket && bucket.public === false ? ok('the PDF bucket is private') : bad('bucket', JSON.stringify(bucket));
  await db.exec(`insert into storage.objects (bucket_id, name) values ('seo-reports', '${cid}/1.pdf')`);
  await expectRows('a viewer can read a PDF report', 'authenticated', VIEWER, `select * from storage.objects where bucket_id = 'seo-reports'`, 1);
  await expectError('the panel cannot upload a PDF report', 'authenticated', MEMBER,
    `insert into storage.objects (bucket_id, name) values ('seo-reports', '${cid}/2.pdf')`, /row-level security/);

  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
  const gone = (await db.query(`select count(*)::int as n from public.seo_audits where client_id = '${cid}'`)).rows[0].n;
  gone === 0 ? ok('deleting a client deletes its audits') : bad('cascade', String(gone));
  await as('service_role', '', `delete from public.clients where client_id = '${other}'`);
}

console.log('an approval covers only the text that was read');
{
  // MEMBER is the admin, OUTSIDER a manager.
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url, platform) values ('Approve Co', 'https://approve.example', 'wordpress') returning client_id`)).rows[0].client_id;
  const make = async (plan, { flag = '', checked = true } = {}) => {
    const id = `${cid}-${plan}`;
    await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title, request_id) values ('${id}', '${cid}', '${plan}', 'T', 'req_${plan.slice(3)}')`);
    await as('service_role', '', `update public.blogs set content_html = '<p>first text</p>'${checked ? `, fact_check = '{"checked": true}'` : ''} where blog_id = '${id}'`);
    await as('service_role', '', `select public.move_blog_status('${id}', 'in_review', p_flag => '${flag}')`);
    return id;
  };
  const read = async (id) => (await as('authenticated', MEMBER, `select text_version, status, review_flag, checks_failed, public.approval_needs_reason(b) as needs from public.blogs b where blog_id = '${id}'`)).rows[0];
  const call = (id, to, extra) => `select public.move_blog_status('${id}', '${to}'${extra}) as r`;
  const edit = (id, text) => as('authenticated', OUTSIDER, `select public.save_blog_text('${id}', 'T', '', '<p>${text}</p>') as r`).then((x) => x.rows[0].r);
  const last = async (id, n = 1) => (await db.query(`select * from public.blog_status_history where blog_id = '${id}' order by id desc limit ${n}`)).rows;

  // The version.
  const A = await make('tp_a000000001');
  const v1 = (await read(A)).text_version;
  await expectError('an approval that names no version is refused', 'authenticated', MEMBER, call(A, 'approved', ''), /Approval: .*version/);
  await edit(A, 'a colleague changed this');
  (await read(A)).text_version === v1 + 1 ? ok('an edit makes a new version') : bad('version', JSON.stringify(await read(A)));
  await expectError('approving the text from before a colleague\'s edit is refused', 'authenticated', MEMBER, call(A, 'approved', `, p_version => ${v1}`), /Approval: the article changed/);
  await expectError('so is marking it published', 'authenticated', MEMBER, call(A, 'published', `, p_live_url => 'https://approve.example/p', p_version => ${v1}`), /Approval: the article changed/);
  (await read(A)).status === 'in_review' ? ok('... and it stays in review') : bad('after refusal', JSON.stringify(await read(A)));
  await as('service_role', '', `update public.blogs set wp_post_id = 7, word_count = 9 where blog_id = '${A}'`);
  (await read(A)).text_version === v1 + 1 ? ok('bookkeeping makes no new version') : bad('bookkeeping', JSON.stringify(await read(A)));
  await as('service_role', '', `update public.blogs set text_version = 1 where blog_id = '${A}'`);
  (await read(A)).text_version === v1 + 1 ? ok('the version cannot be set back') : bad('set back', JSON.stringify(await read(A)));
  await as('authenticated', MEMBER, call(A, 'approved', `, p_version => ${v1 + 1}`));
  const [h] = await last(A);
  h.to_status === 'approved' && h.text_version === v1 + 1 && h.override_reason === '' && (await read(A)).status === 'approved'
    ? ok('the version that was read is approved, and the history says which') : bad('approved', JSON.stringify(h));

  // Editing an approved blog.
  const saved = await edit(A, 'changed after the approval');
  const two = await last(A, 2);
  saved.blog.status === 'in_review' && (await read(A)).status === 'in_review' && two[1].from_status === 'approved' && two[1].to_status === 'in_review'
    && two[1].changed_by === 'panel:outsider@gmail.test' ? ok('editing an approved blog sends it back to review, with who did it') : bad('back to review', JSON.stringify([saved.blog.status, two]));
  await as('authenticated', MEMBER, call(A, 'approved', `, p_version => ${(await read(A)).text_version}`));
  await as('service_role', '', `update public.blogs set featured_image_url = 'https://cdn.example/new.png' where blog_id = '${A}'`);
  (await read(A)).status === 'in_review' ? ok('a new image does too') : bad('image', JSON.stringify(await read(A)));
  await as('authenticated', MEMBER, call(A, 'approved', `, p_version => ${(await read(A)).text_version}`));
  await as('service_role', '', `insert into public.wordpress_deliveries (blog_id, client_id, state) values ('${A}', '${cid}', 'pending') on conflict (blog_id) do update set state = 'pending'`);
  await as('service_role', '', `update public.blogs set content_html = '<p>changed by the pipeline</p>' where blog_id = '${A}'`);
  const del = (await db.query(`select state from public.wordpress_deliveries where blog_id = '${A}'`)).rows[0];
  del.state === 'cancelled' && (await read(A)).status === 'in_review' ? ok('text changed after the approval is never sent to the site') : bad('delivery', JSON.stringify(del));

  // Failed checks.
  const F = await make('tp_a000000002', { flag: 'needs_review' });
  const f = await read(F);
  f.needs && f.checks_failed ? ok('an article that failed its checks needs a reason') : bad('needs', JSON.stringify(f));
  const ver = `, p_version => ${f.text_version}`;
  await expectError('approving it without a reason is refused', 'authenticated', MEMBER, call(F, 'approved', ver), /Approval: .*reason|Approval: .*Write why/);
  await expectError('a few letters are no reason', 'authenticated', MEMBER, call(F, 'approved', `${ver}, p_reason => '  ok  '`), /Write why/);
  await as('service_role', '', `select public.move_blog_status('${F}', 'in_review', p_flag => 'expired', p_by => 'discord:SYSTEM_TIMEOUT')`);
  (await read(F)).needs ? ok('an expired card does not hide that the checks failed') : bad('expired hides', JSON.stringify(await read(F)));
  await as('authenticated', MEMBER, call(F, 'approved', `${ver}, p_reason => 'Checked every section against the Act'`));
  const [fh] = await last(F);
  fh.override_reason === 'Checked every section against the Act' ? ok('the reason is kept in the history') : bad('reason', JSON.stringify(fh));
  await as('authenticated', MEMBER, call(F, 'in_review', ''));
  const again = await read(F);
  again.needs && again.review_flag === 'needs_review' ? ok('back in review it is flagged again') : bad('flag back', JSON.stringify(again));
  await as('service_role', '', `select public.move_blog_status('${F}', 'generating')`);
  await as('service_role', '', `select public.move_blog_status('${F}', 'in_review', p_flag => '')`);
  (await read(F)).needs === false ? ok('written again and passed: no reason needed') : bad('rewritten', JSON.stringify(await read(F)));
  const N = await make('tp_a000000003', { checked: false });
  (await read(N)).needs ? ok('an article that was never fact-checked needs a reason too') : bad('never checked', JSON.stringify(await read(N)));

  // Who approves.
  const P = await make('tp_a000000004');
  const pv = `, p_version => ${(await read(P)).text_version}`;
  await expectError('the pipeline cannot approve', 'service_role', '', call(P, 'approved', pv), /Approval: .*named person/);
  await expectError('nor publish', 'service_role', '', call(P, 'published', `${pv}, p_live_url => 'https://approve.example/x', p_by => 'pipeline'`), /Approval: .*named person/);
  await expectError('nor can the approval timer', 'service_role', '', call(P, 'approved', `${pv}, p_by => 'discord:SYSTEM_TIMEOUT'`), /Approval: .*named person/);
  await as('service_role', '', call(P, 'approved', `${pv}, p_by => 'discord:asha (42)'`));
  (await read(P)).status === 'approved' ? ok('a person in Discord can') : bad('discord', JSON.stringify(await read(P)));
  await as('service_role', '', call(P, 'scheduled', `, p_scheduled_for => now() + interval '2 days', p_by => 'wordpress:approve.example'`));
  await as('service_role', '', call(P, 'approved', `, p_by => 'wordpress:approve.example'`));
  (await read(P)).status === 'approved' ? ok('a post unscheduled in WordPress goes back to approved: no new approval') : bad('unscheduled', JSON.stringify(await read(P)));
  await as('service_role', '', `delete from public.blogs where client_id = '${cid}'`);
  await as('service_role', '', `delete from public.clients where client_id = '${cid}'`);
}

console.log('the approval-version migration can be undone, and applied again');
{
  const file = '20270113000000_approval_version.sql';
  const sql = (path) => readFileSync(fileURLToPath(new URL(`../supabase/${path}/${file}`, import.meta.url)), 'utf8');
  const cid = (await as('service_role', '', `insert into public.clients (name, website_url) values ('Undo Co', 'https://undo.example') returning client_id`)).rows[0].client_id;
  const U = `${cid}-tp_f000000001`;
  await as('service_role', '', `insert into public.blogs (blog_id, client_id, plan_id, title) values ('${U}', '${cid}', 'tp_f000000001', 'U')`);
  await as('service_role', '', `select public.move_blog_status('${U}', 'in_review', p_flag => 'expired')`);
  const before = (await db.query(`select updated_at, revision, sheet_dirty from public.blogs where blog_id = '${U}'`)).rows[0];
  await db.exec(sql('undo'));
  await as('authenticated', MEMBER, `select public.move_blog_status('${U}', 'approved')`);
  await as('authenticated', MEMBER, `select public.move_blog_status('${U}', 'in_review')`);
  await as('service_role', '', `select public.move_blog_status('${U}', 'in_review', p_flag => 'expired')`);
  const cols = (await db.query(`select count(*)::int as n from information_schema.columns where table_name = 'blogs' and column_name in ('text_version', 'checks_failed')`)).rows[0].n;
  cols === 0 ? ok('undone: approvals work as before') : bad('undo', String(cols));
  await expectError('... and anon still cannot approve', 'anon', '', `select public.move_blog_status('${U}', 'approved')`, /permission denied/);
  const mid = (await db.query(`select updated_at, revision, sheet_dirty from public.blogs where blog_id = '${U}'`)).rows[0];
  await db.exec(sql('migrations'));
  const now = (await db.query(`select updated_at, revision, sheet_dirty, checks_failed from public.blogs where blog_id = '${U}'`)).rows[0];
  now.checks_failed && now.revision === mid.revision && String(now.updated_at) === String(mid.updated_at) && before.revision > 0
    ? ok('applied again: an expired blog needs a reason, and no blog is marked changed') : bad('reapply', JSON.stringify([mid, now]));
  await expectError('... and an approval names its version again', 'authenticated', MEMBER, `select public.move_blog_status('${U}', 'approved')`, /Approval: /);
}

console.log(failures ? `\n${failures} FAILED` : '\nall checks passed');
process.exit(failures ? 1 : 0);
