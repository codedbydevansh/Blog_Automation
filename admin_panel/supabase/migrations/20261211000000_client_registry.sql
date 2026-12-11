-- Client registry for the admin panel (admin/), read by the blog pipeline.
--
-- Run once: Supabase dashboard > SQL Editor > paste this file > Run, or
-- `supabase db push` with the Supabase CLI. Safe to read top to bottom: it only
-- creates objects, it never drops data.
--
-- Who can do what
--   anon (not signed in)          nothing: no table, function or file is reachable
--   signed in, not in team_members nothing: every policy requires team membership
--   member                         read clients and blogs; add, edit, pause and reactivate clients; upload logos
--   admin                          everything a member can, plus delete clients and manage team members
--   service role (the pipeline)    bypasses RLS; its key lives only in the pipeline's .env, never in the panel
--
-- After running it, make yourself the first admin (see docs/admin-panel.md):
--   insert into public.team_members (user_id, email, role)
--   select id, email, 'admin' from auth.users where lower(email) = lower('you@yourcompany.com');

-- ---------------------------------------------------------------------------
-- Types
-- ---------------------------------------------------------------------------
create type public.client_platform as enum ('wordpress', 'webflow', 'shopify', 'custom', 'other');
create type public.client_status as enum ('active', 'paused');
create type public.team_role as enum ('admin', 'member');

-- ---------------------------------------------------------------------------
-- Team members: the allow-list. A Supabase account that is not here sees nothing.
-- ---------------------------------------------------------------------------
create table public.team_members (
  user_id    uuid primary key references auth.users (id) on delete cascade,
  email      text not null,
  role       public.team_role not null default 'member',
  created_at timestamptz not null default now(),
  added_by   uuid
);

-- security definer: the policies below call these, and they must read
-- team_members without recursing into team_members' own policy.
create function public.is_team_member() returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (select 1 from public.team_members where user_id = (select auth.uid()));
$$;

create function public.is_team_admin() returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (select 1 from public.team_members where user_id = (select auth.uid()) and role = 'admin');
$$;

-- The signed-in user's role ('admin', 'member') or null: the panel uses it to
-- decide what to show. Access itself is enforced by the policies, not by this.
create function public.my_team_role() returns text
language sql stable security definer set search_path = ''
as $$
  select role::text from public.team_members where user_id = (select auth.uid());
$$;

-- An admin adds a teammate who already has a Supabase account (invited from the
-- dashboard: Authentication > Users > Invite user). Accounts are never created here.
create function public.add_team_member(p_email text, p_role public.team_role default 'member')
returns public.team_members
language plpgsql security definer set search_path = ''
as $$
declare
  v_user auth.users%rowtype;
  v_row  public.team_members;
begin
  if not public.is_team_admin() then
    raise exception 'Only admins can add team members' using errcode = '42501';
  end if;
  select * into v_user from auth.users where lower(email) = lower(btrim(p_email)) limit 1;
  if not found then
    raise exception 'No account for % yet. Invite them first in Supabase (Authentication > Users > Invite user), then add them here.', btrim(p_email)
      using errcode = 'P0002';
  end if;
  insert into public.team_members (user_id, email, role, added_by)
  values (v_user.id, lower(v_user.email), p_role, auth.uid())
  on conflict (user_id) do update set role = excluded.role, email = excluded.email
  returning * into v_row;
  return v_row;
end;
$$;

create function public.set_team_member_role(p_user_id uuid, p_role public.team_role)
returns void
language plpgsql security definer set search_path = ''
as $$
begin
  if not public.is_team_admin() then
    raise exception 'Only admins can change roles' using errcode = '42501';
  end if;
  update public.team_members set role = p_role where user_id = p_user_id;
end;
$$;

create function public.remove_team_member(p_user_id uuid)
returns void
language plpgsql security definer set search_path = ''
as $$
begin
  if not public.is_team_admin() then
    raise exception 'Only admins can remove team members' using errcode = '42501';
  end if;
  delete from public.team_members where user_id = p_user_id;
end;
$$;

-- Never leave the team without an admin (no one could manage it from the panel).
create function public.keep_one_admin() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if old.role = 'admin'
     and (tg_op = 'DELETE' or new.role <> 'admin')
     and not exists (select 1 from public.team_members where role = 'admin' and user_id <> old.user_id) then
    raise exception 'The team needs at least one admin' using errcode = '23514';
  end if;
  return coalesce(new, old);
end;
$$;

create trigger team_members_keep_one_admin
  before update or delete on public.team_members
  for each row execute function public.keep_one_admin();

-- ---------------------------------------------------------------------------
-- Clients
-- ---------------------------------------------------------------------------
-- Stable client IDs: CL-0001, CL-0002 ... never reused, never changed.
create sequence public.client_number_seq;

create table public.clients (
  client_id       text primary key
                  default ('CL-' || lpad(nextval('public.client_number_seq')::text, 4, '0')),
  name            text not null check (char_length(btrim(name)) between 1 and 200),
  website_url     text not null check (char_length(website_url) <= 500),
  -- host without www., for duplicate checks and for matching older topic plans
  website_host    text generated always as (
                    lower(substring(website_url from '^https?://(?:www\.)?([^/:?#]+)'))
                  ) stored,
  platform        public.client_platform not null default 'wordpress',
  niche           text not null default '' check (char_length(niche) <= 200),
  target_audience text not null default '' check (char_length(target_audience) <= 1000),
  tone_of_voice   text not null default '' check (char_length(tone_of_voice) <= 300),
  keywords        text[] not null default '{}' check (cardinality(keywords) <= 50),
  content_pillars text[] not null default '{}' check (cardinality(content_pillars) <= 12),
  logo_url        text not null default '' check (logo_url = '' or logo_url ~ '^https://[^\s]+$'),
  logo_path       text not null default '' check (logo_path = '' or logo_path ~ '^CL-[0-9]+/[A-Za-z0-9._-]+$'),
  status          public.client_status not null default 'active',
  notes           text not null default '' check (char_length(notes) <= 5000),
  -- optional planning settings (blank = the pipeline's defaults)
  min_queue       integer check (min_queue between 0 and 50),
  max_per_day     integer check (max_per_day between 0 and 100),
  -- written by the pipeline
  last_planned_at timestamptz,
  last_result     text not null default '' check (char_length(last_result) <= 500),
  created_at      timestamptz not null default now(),
  created_by      uuid default auth.uid(),
  updated_at      timestamptz not null default now(),
  updated_by      uuid default auth.uid(),
  constraint clients_client_id_format check (client_id ~ '^CL-[0-9]{4,}$'),
  -- http(s), a real host name (letters in the last label: no IP literals, no
  -- localhost), no user:password@, no query or fragment
  constraint clients_website_url_format check (
    website_url ~ '^https?://[a-z0-9.-]+(:[0-9]{1,5})?(/[^\s?#]*)?$'
    and website_host ~ '^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$'
  )
);

create unique index clients_website_host_key on public.clients (website_host);
create index clients_status_idx on public.clients (status);

-- Normalise what people type, and keep IDs and authorship immutable.
create function public.clients_before_write() returns trigger
language plpgsql set search_path = ''
as $$
declare
  v text := btrim(coalesce(new.website_url, ''));
  m text[];
begin
  if v !~* '^[a-z][a-z0-9+.-]*://' then
    v := 'https://' || v;
  end if;
  m := regexp_match(v, '^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)([^?#]*)', '');
  if m is not null then
    v := lower(m[1]) || '://' || lower(m[2]) || m[3];
  end if;
  v := regexp_replace(v, '/+$', '');          -- no trailing slash
  new.website_url := v;
  new.name := btrim(new.name);
  new.niche := btrim(new.niche);
  new.target_audience := btrim(new.target_audience);
  new.tone_of_voice := btrim(new.tone_of_voice);
  new.logo_url := btrim(new.logo_url);
  new.notes := btrim(new.notes);
  -- trimmed, no blanks, no repeats (first spelling wins)
  new.keywords := coalesce((
    select array_agg(k order by first_pos) from (
      select (array_agg(btrim(k) order by pos))[1] as k, min(pos) as first_pos
      from unnest(new.keywords) with ordinality as t(k, pos)
      where btrim(k) <> '' group by lower(btrim(k))) s), '{}');
  new.content_pillars := coalesce((
    select array_agg(k order by first_pos) from (
      select (array_agg(btrim(k) order by pos))[1] as k, min(pos) as first_pos
      from unnest(new.content_pillars) with ordinality as t(k, pos)
      where btrim(k) <> '' group by lower(btrim(k))) s), '{}');
  if tg_op = 'UPDATE' then
    new.client_id := old.client_id;
    new.created_at := old.created_at;
    new.created_by := old.created_by;
    new.updated_at := now();
    new.updated_by := coalesce(auth.uid(), old.updated_by);
  end if;
  return new;
end;
$$;

create trigger clients_before_write
  before insert or update on public.clients
  for each row execute function public.clients_before_write();

-- ---------------------------------------------------------------------------
-- Blogs: one row per planned/generated article. Written by the pipeline.
-- blog_id = client_id + '-' + plan_id (e.g. CL-0001-tp_3f9a1c2b7d), so two
-- clients can never resolve to the same record, whatever the sheet rows say.
-- ---------------------------------------------------------------------------
create table public.blogs (
  blog_id          text primary key,
  client_id        text not null references public.clients (client_id) on update restrict on delete restrict,
  plan_id          text not null unique check (plan_id ~ '^tp_[0-9a-f]{10}$'),
  title            text not null default '',
  focus_keyword    text not null default '',
  status           text not null default 'QUEUED',
  request_id       text not null default '',
  published_url    text not null default '',
  legacy_sheet_row integer,          -- Sheet1 row when it was queued; for reference only, never a link
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  constraint blogs_id_is_client_plus_plan check (blog_id = client_id || '-' || plan_id)
);

create index blogs_client_idx on public.blogs (client_id, created_at desc);

-- ---------------------------------------------------------------------------
-- Row Level Security: enforced in the database, for the panel and for direct API calls alike.
-- ---------------------------------------------------------------------------
alter table public.team_members enable row level security;
alter table public.clients enable row level security;
alter table public.blogs enable row level security;

-- Supabase grants every new public table to anon and authenticated by default:
-- start from nothing, then grant exactly what the policies below are written for.
revoke all on table public.team_members, public.clients, public.blogs from anon, authenticated, public;
revoke all on sequence public.client_number_seq from anon, authenticated, public;
grant select on table public.team_members to authenticated;
grant select, insert, update, delete on table public.clients to authenticated;
grant select on table public.blogs to authenticated;
grant usage on sequence public.client_number_seq to authenticated;

create policy "team reads team" on public.team_members
  for select to authenticated using ((select public.is_team_member()));
-- No insert/update/delete policy: team changes go through the admin-only functions above.

create policy "team reads clients" on public.clients
  for select to authenticated using ((select public.is_team_member()));
create policy "team adds clients" on public.clients
  for insert to authenticated with check ((select public.is_team_member()));
create policy "team edits clients" on public.clients
  for update to authenticated
  using ((select public.is_team_member())) with check ((select public.is_team_member()));
create policy "admins delete clients" on public.clients
  for delete to authenticated using ((select public.is_team_admin()));

create policy "team reads blogs" on public.blogs
  for select to authenticated using ((select public.is_team_member()));
-- No write policy: only the pipeline (service role) writes blogs.

-- Functions are executable by PUBLIC by default; close that.
revoke execute on function
  public.is_team_member(), public.is_team_admin(), public.my_team_role(),
  public.add_team_member(text, public.team_role),
  public.set_team_member_role(uuid, public.team_role),
  public.remove_team_member(uuid),
  public.keep_one_admin(), public.clients_before_write()
from public, anon;
grant execute on function
  public.is_team_member(), public.is_team_admin(), public.my_team_role(),
  public.add_team_member(text, public.team_role),
  public.set_team_member_role(uuid, public.team_role),
  public.remove_team_member(uuid)
to authenticated;

-- ---------------------------------------------------------------------------
-- Logos: a private bucket. The panel shows them with short-lived signed URLs;
-- the pipeline downloads them with the service role.
-- ---------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('client-logos', 'client-logos', false, 5242880, array['image/png', 'image/jpeg', 'image/webp'])
on conflict (id) do nothing;

create policy "team reads client logos" on storage.objects
  for select to authenticated using (bucket_id = 'client-logos' and (select public.is_team_member()));
create policy "team uploads client logos" on storage.objects
  for insert to authenticated with check (bucket_id = 'client-logos' and (select public.is_team_member()));
create policy "team replaces client logos" on storage.objects
  for update to authenticated
  using (bucket_id = 'client-logos' and (select public.is_team_member()))
  with check (bucket_id = 'client-logos' and (select public.is_team_member()));
create policy "team deletes client logos" on storage.objects
  for delete to authenticated using (bucket_id = 'client-logos' and (select public.is_team_member()));
