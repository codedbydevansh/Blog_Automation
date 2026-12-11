-- Topic planner state in the database (TK-1531 Part B): the site profile, the last crawl,
-- the backlog and every plan, per client. Replaces logs/topic_plans/<host>.json, which
-- did not survive a deploy and could not be shared between workers.
--
-- Who can do what
--   anon, outsiders           nothing
--   member, admin             read (nothing in the panel writes here)
--   service role (pipeline)   everything
--
-- Repeats are blocked here, not only in Python: a client can hold a normalised title,
-- and a normalised focus keyword, at most once among its live topics (backlog, queued
-- and used). Two planning runs at the same moment cannot both queue the same topic:
-- the second insert fails with 23505 and that run drops the topic.

-- 'How to Choose a CRM?' -> 'how to choose a crm'. Exact match only; the planner's own
-- check (topic_planner.is_near_duplicate) still catches near-repeats before this.
create function public.topic_key(t text) returns text
language sql immutable parallel safe set search_path = ''
as $$ select btrim(regexp_replace(lower(coalesce(t, '')), '[^[:alnum:]]+', ' ', 'g')) $$;

create type public.topic_plan_status as enum ('backlog', 'queued', 'used', 'dropped');

-- ---------------------------------------------------------------------------
-- One row per client: what research found about the site, and the post lists
-- of the last crawl (reused while fresh, so not every top-up crawls).
-- ---------------------------------------------------------------------------
create table public.site_profiles (
  client_id          text primary key references public.clients (client_id) on update restrict on delete cascade,
  profile            jsonb check (profile is null or jsonb_typeof(profile) = 'object'),
  profile_version    integer not null default 1 check (profile_version >= 1),
  profile_updated_at timestamptz,
  crawl_cache        jsonb check (crawl_cache is null or jsonb_typeof(crawl_cache) = 'object'),
  crawl_saved_at     timestamptz,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- Every topic: saved ideas (backlog), plans waiting in the sheet (queued), plans
-- that became a blog (used) and ideas thrown away (dropped). A backlog idea keeps
-- its plan_id when it is queued, so its row changes status instead of being copied.
-- ---------------------------------------------------------------------------
create table public.topic_plans (
  plan_id        text primary key check (plan_id ~ '^tp_[0-9a-f]{10}$'),
  client_id      text not null references public.clients (client_id) on update restrict on delete restrict,
  title          text not null default '' check (char_length(title) <= 300),
  focus_keyword  text not null default '' check (char_length(focus_keyword) <= 120),
  status         public.topic_plan_status not null,
  -- The WordPress site it is published on (host only, e.g. example.com).
  publish_host   text not null default '' check (char_length(publish_host) <= 253),
  -- queued / used: the full plan (topic_planner.TopicPlan). backlog: the saved idea.
  plan           jsonb not null default '{}'::jsonb check (jsonb_typeof(plan) = 'object'),
  blog_id        text not null default '',
  sheet_row      integer,
  title_key      text generated always as (public.topic_key(title)) stored,
  keyword_key    text generated always as (public.topic_key(focus_keyword)) stored,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  constraint topic_plans_blog_id check (blog_id = '' or blog_id = client_id || '-' || plan_id)
);

create unique index topic_plans_one_title on public.topic_plans (client_id, title_key)
  where status <> 'dropped' and title_key <> '';
create unique index topic_plans_one_keyword on public.topic_plans (client_id, keyword_key)
  where status <> 'dropped' and keyword_key <> '';
create index topic_plans_client_idx on public.topic_plans (client_id, status, created_at desc);
create index topic_plans_publish_idx on public.topic_plans (publish_host) where status in ('queued', 'used');

create function public.planner_state_touch() returns trigger
language plpgsql set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end
$$;

create trigger site_profiles_touch before update on public.site_profiles
  for each row execute function public.planner_state_touch();
create trigger topic_plans_touch before update on public.topic_plans
  for each row execute function public.planner_state_touch();

-- ---------------------------------------------------------------------------
-- Row Level Security
-- ---------------------------------------------------------------------------
alter table public.site_profiles enable row level security;
alter table public.topic_plans enable row level security;

revoke all on table public.site_profiles, public.topic_plans from anon, authenticated, public;
grant select on table public.site_profiles, public.topic_plans to authenticated;

create policy "team reads site profiles" on public.site_profiles
  for select to authenticated using ((select public.is_team_member()));
create policy "team reads topic plans" on public.topic_plans
  for select to authenticated using ((select public.is_team_member()));
-- No write policy: only the pipeline (service role) writes planner state.

-- Trigger functions are never called through the API.
revoke execute on function public.planner_state_touch() from public, anon, authenticated;
