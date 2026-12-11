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
create table auth.users (id uuid primary key default gen_random_uuid(), email text unique);
create function auth.uid() returns uuid language sql stable as
  $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
grant usage on schema auth to anon, authenticated, service_role;
grant execute on function auth.uid() to anon, authenticated, service_role;
create schema storage;
create table storage.buckets (id text primary key, name text, public boolean, file_size_limit bigint, allowed_mime_types text[]);
create table storage.objects (id uuid primary key default gen_random_uuid(), bucket_id text, name text);
alter table storage.objects enable row level security;
grant usage on schema storage to anon, authenticated, service_role;
grant all on storage.objects to anon, authenticated, service_role;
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
async function expectAffected(name, role, sub, sql, n) {
  try { const r = await as(role, sub, sql); r.affectedRows === n ? ok(name) : bad(name, `affected=${r.affectedRows}`); }
  catch (e) { bad(name, e.message); }
}

console.log('admin adds the member');
await expectRows('admin add_team_member', 'authenticated', ADMIN, `select * from public.add_team_member('Member@Team.test', 'member')`, 1);
await expectError('member cannot add team members', 'authenticated', MEMBER, `select public.add_team_member('outsider@gmail.test', 'admin')`, /Only admins/);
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

console.log('team management');
await expectError('the last admin cannot be demoted', 'authenticated', ADMIN, `select public.set_team_member_role('${ADMIN}', 'member')`, /at least one admin/);
await expectError('the last admin cannot be removed', 'authenticated', ADMIN, `select public.remove_team_member('${ADMIN}')`, /at least one admin/);
await expectError('member cannot change roles', 'authenticated', MEMBER, `select public.set_team_member_role('${MEMBER}', 'admin')`, /Only admins/);
await as('authenticated', ADMIN, `select public.set_team_member_role('${MEMBER}', 'admin')`);
await as('authenticated', ADMIN, `select public.set_team_member_role('${ADMIN}', 'member')`);
await expectRows('with two admins, one can step down', 'authenticated', ADMIN, `select 1 from (select public.my_team_role() r) s where r = 'member'`, 1);
await expectRows('new admin removes the old one', 'authenticated', MEMBER, `select public.remove_team_member('${ADMIN}')`, 1);
await expectRows('... and then sees nothing', 'authenticated', ADMIN, `select * from public.clients`, 0);

console.log('logo storage');
await expectAffected('member uploads a logo', 'authenticated', MEMBER, `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/logo.png')`, 1);
await expectError('outsider cannot upload a logo', 'authenticated', OUTSIDER, `insert into storage.objects (bucket_id, name) values ('client-logos', 'CL-0001/x.png')`, /row-level security/);
await expectRows('outsider cannot list logos', 'authenticated', OUTSIDER, `select * from storage.objects`, 0);
await expectRows('anon cannot list logos', 'anon', '', `select * from storage.objects`, 0);
const bucket = (await db.query(`select public from storage.buckets where id = 'client-logos'`)).rows[0];
bucket && bucket.public === false ? ok('logo bucket is private') : bad('bucket', JSON.stringify(bucket));

console.log(failures ? `\n${failures} FAILED` : '\nall checks passed');
process.exit(failures ? 1 : 0);
