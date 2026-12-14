-- Overview and alerts per client (TK-1529).
--
--   client_overview(period)   one row per client for the admin panel's Overview page, and
--                             the numbers the pipeline's alert pass (src/alerts.py) checks:
--                             blog counts by status for this week or month (from the blog
--                             records, never sheet rows), on track / behind against the
--                             client's publishing schedule, last generated and next planned
--                             blog, queued topics.
--   notifications             every alert the pipeline raised (and posted to Discord), shown
--                             in the panel. One open row per issue (dedupe_key): the pipeline
--                             posts it once and repeats it only after a set interval, a set
--                             number of times; it is resolved when the issue goes away.
--   blogs.library_row_url     the blog's row in the Blog_Library tab, written by the sheet
--                             sync, so the panel links to it.
--
-- Who can do what
--   anon, outsiders           nothing
--   member, admin             read the overview and notifications; mark notifications read
--   service role (pipeline)   everything
--
-- No secrets: messages are written by the pipeline from blog titles, statuses and error
-- text it has already redacted; the overview returns no credentials of any kind.

-- ---------------------------------------------------------------------------
-- Blog_Library row links
-- ---------------------------------------------------------------------------
alter table public.blogs
  add column library_row_url text not null default ''
    check (library_row_url = '' or (library_row_url ~ '^https://docs\.google\.com/spreadsheets/[^\s]+$'
                                    and char_length(library_row_url) <= 500));

-- Recording where the sheet sync wrote a blog is mirror bookkeeping, not a change to the
-- blog: it must not mark the blog changed again (which would sync it forever).
create or replace function public.blogs_before_update() returns trigger
language plpgsql set search_path = ''
as $$
begin
  if (to_jsonb(new) - 'sheet_dirty' - 'updated_at' - 'revision' - 'library_row_url')
     is distinct from (to_jsonb(old) - 'sheet_dirty' - 'updated_at' - 'revision' - 'library_row_url') then
    new.updated_at := now();
    new.revision := old.revision + 1;
    new.sheet_dirty := true;
  else
    new.updated_at := old.updated_at;
    new.revision := old.revision;
  end if;
  return new;
end
$$;
revoke execute on function public.blogs_before_update() from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- Notifications
-- ---------------------------------------------------------------------------
create table public.notifications (
  id           bigint generated always as identity primary key,
  client_id    text references public.clients (client_id) on update restrict on delete cascade,
  blog_id      text not null default '' check (char_length(blog_id) <= 80),
  kind         text not null check (kind in
                 ('missed_slot', 'generation_failed', 'publish_failed', 'review_waiting', 'low_queue', 'behind')),
  -- The issue: one open notification per key (e.g. review_waiting:CL-0001-tp_0123456789).
  dedupe_key   text not null check (char_length(dedupe_key) between 1 and 200),
  title        text not null default '' check (char_length(title) <= 300),
  message      text not null check (char_length(message) between 1 and 1000),
  created_at   timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),   -- the issue was last found then
  sent_at      timestamptz,                          -- last posted to Discord; null = not yet
  times_sent   integer not null default 0 check (times_sent >= 0),
  resolved_at  timestamptz,                          -- the issue went away
  read_at      timestamptz,                          -- the read flag
  read_by      text not null default '' check (char_length(read_by) <= 200)
);
create unique index notifications_open_once on public.notifications (dedupe_key) where resolved_at is null;
create index notifications_client_idx on public.notifications (client_id, created_at desc);
create index notifications_unread_idx on public.notifications (created_at desc) where read_at is null;

alter table public.notifications enable row level security;
revoke all on table public.notifications from anon, authenticated, public;
grant select on table public.notifications to authenticated;
grant all on table public.notifications to service_role;
create policy "team reads notifications" on public.notifications
  for select to authenticated using ((select public.is_team_member()));

-- Mark notifications read: the ones listed, or (p_ids null) every unread one, of one
-- client when p_client_id is given. Returns how many were marked.
create function public.mark_notifications_read(p_ids bigint[] default null, p_client_id text default null)
returns integer
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_by text;
  v_n integer;
begin
  if v_uid is null or not public.is_team_member() then
    raise exception 'only team members can mark notifications read' using errcode = 'insufficient_privilege';
  end if;
  select 'panel:' || coalesce(email, v_uid::text) into v_by from auth.users where id = v_uid;
  update public.notifications
     set read_at = now(), read_by = left(coalesce(v_by, 'panel:' || v_uid::text), 200)
   where read_at is null
     and (p_ids is null or id = any (p_ids))
     and (p_client_id is null or client_id = p_client_id);
  get diagnostics v_n = row_count;
  return v_n;
end
$$;

-- ---------------------------------------------------------------------------
-- Overview
-- ---------------------------------------------------------------------------
-- p_period         'week' or 'month': the window the status counts cover, in each client's
--                  time zone (its schedule's, or IST). Weeks start on Monday.
-- p_grace_hours    a planned slot later than this and not started counts as behind
--                  (the pipeline passes SCHEDULER_GRACE_HOURS).
-- p_queue_days     how far ahead "upcoming slots without a topic" looks.
--
-- Counts: each blog is counted once, under its current status, when that status was set
-- inside the window (the Status and Status Changed columns of the Blog_Library tab).
-- Planned = calendar slots planned inside the window and not started yet.
--
-- On track: against the client's own schedule period (this week or this month).
--   paused        the client is paused
--   no_schedule   no publishing schedule, or it is switched off
--   waiting       the scheduler has not checked the client yet
--   behind        a slot this period was missed or failed, a planned slot is overdue, or the
--                 scheduler has not checked the client within the grace time
--   on_track      otherwise
create function public.client_overview(p_period text default 'week', p_grace_hours integer default 6,
                                       p_queue_days integer default 7)
returns table (
  client_id text, name text, client_status text,
  schedule_enabled boolean, schedule_period text, blogs_per_period integer, timezone text,
  window_start timestamptz, window_end timestamptz,
  planned integer, drafted integer, in_review integer, approved integer, scheduled integer,
  published integer, rejected integer, failed integer, generating integer,
  period_start timestamptz, period_done integer, period_missed integer, period_failed integer, period_overdue integer,
  on_track text, behind_reason text,
  last_checked_at timestamptz,
  last_generated_at timestamptz, last_generated_blog_id text, last_generated_title text,
  next_planned_at timestamptz, next_planned_title text,
  queued_topics integer, slots_soon integer, slots_soon_without_topic integer,
  unread_alerts integer
)
language plpgsql stable security invoker set search_path = ''
as $$
#variable_conflict use_column
declare
  v_grace interval := make_interval(hours => greatest(0, least(coalesce(p_grace_hours, 6), 72)));
  v_soon interval := make_interval(days => greatest(1, least(coalesce(p_queue_days, 7), 62)));
begin
  if auth.uid() is not null and not public.is_team_member() then
    raise exception 'only team members can see the overview' using errcode = 'insufficient_privilege';
  end if;
  if p_period is null or p_period not in ('week', 'month') then
    raise exception 'the overview period is week or month' using errcode = 'check_violation';
  end if;
  return query
  with c as (
    select cl.client_id, cl.name, cl.status::text as client_status,
           coalesce(s.enabled, false) as sched_on, s.period::text as sched_period, s.blogs_per_period,
           s.last_checked_at,
           case when exists (select 1 from pg_catalog.pg_timezone_names z where z.name = s.timezone)
                then s.timezone else 'Asia/Kolkata' end as tz
      from public.clients cl
      left join public.client_schedules s on s.client_id = cl.client_id
  ), w as (
    select c.*,
           date_trunc(p_period, now() at time zone c.tz) at time zone c.tz as win_start,
           (date_trunc(p_period, now() at time zone c.tz) + ('1 ' || p_period)::interval) at time zone c.tz as win_end,
           date_trunc(coalesce(c.sched_period, p_period), now() at time zone c.tz) at time zone c.tz as per_start,
           (date_trunc(coalesce(c.sched_period, p_period), now() at time zone c.tz)
             + ('1 ' || coalesce(c.sched_period, p_period))::interval) at time zone c.tz as per_end
      from c
  )
  select w.client_id, w.name, w.client_status,
         w.sched_on, w.sched_period, w.blogs_per_period, w.tz,
         w.win_start, w.win_end,
         sl.planned, k.drafted, k.in_review, k.approved, k.scheduled, k.published, k.rejected, k.failed, k.generating,
         w.per_start, p.done, p.missed, p.failed, p.overdue,
         case
           when w.client_status <> 'active' then 'paused'
           when not w.sched_on then 'no_schedule'
           when w.last_checked_at is null then 'waiting'
           when p.missed + p.failed + p.overdue > 0 or w.last_checked_at < now() - v_grace - interval '1 hour' then 'behind'
           else 'on_track' end,
         case when w.client_status = 'active' and w.sched_on and w.last_checked_at is not null then nullif(concat_ws('; ',
           case when p.missed > 0 then p.missed || ' slot(s) missed this ' || w.sched_period end,
           case when p.failed > 0 then p.failed || ' slot(s) failed this ' || w.sched_period end,
           case when p.overdue > 0 then p.overdue || ' planned slot(s) overdue' end,
           case when w.last_checked_at < now() - v_grace - interval '1 hour'
                then 'the scheduler has not checked this client since '
                     || to_char(w.last_checked_at at time zone w.tz, 'DD Mon HH24:MI') end), '') end,
         w.last_checked_at,
         lg.generated_at, lg.blog_id, lg.title,
         nx.planned_at, nx.title,
         q.queued, so.slots, so.empty,
         n.unread
    from w
    cross join lateral (
      select count(*) filter (where b.status = 'draft')::int as drafted,
             count(*) filter (where b.status = 'in_review')::int as in_review,
             count(*) filter (where b.status = 'approved')::int as approved,
             count(*) filter (where b.status = 'scheduled')::int as scheduled,
             count(*) filter (where b.status = 'published')::int as published,
             count(*) filter (where b.status = 'rejected')::int as rejected,
             count(*) filter (where b.status = 'failed')::int as failed,
             count(*) filter (where b.status = 'generating')::int as generating
        from public.blogs b
       where b.client_id = w.client_id
         and coalesce(b.status_changed_at, b.created_at) >= w.win_start
         and coalesce(b.status_changed_at, b.created_at) < w.win_end) k
    cross join lateral (
      select count(*)::int as planned from public.schedule_slots s
       where s.client_id = w.client_id and s.status = 'planned'
         and s.planned_at >= w.win_start and s.planned_at < w.win_end) sl
    cross join lateral (
      select count(*) filter (where s.status in ('claimed', 'filled'))::int as done,
             count(*) filter (where s.status = 'missed' and s.planned_at <= now())::int as missed,
             count(*) filter (where s.status = 'failed' and s.planned_at <= now())::int as failed,
             count(*) filter (where s.status = 'planned' and s.planned_at < now() - v_grace)::int as overdue
        from public.schedule_slots s
       where s.client_id = w.client_id and s.planned_at >= w.per_start and s.planned_at < w.per_end) p
    left join lateral (
      select b.generated_at, b.blog_id, b.title from public.blogs b
       where b.client_id = w.client_id and b.generated_at is not null
       order by b.generated_at desc limit 1) lg on true
    left join lateral (
      select s.planned_at, coalesce(tp.title, '') as title from public.schedule_slots s
        left join public.topic_plans tp on tp.plan_id = s.plan_id
       where s.client_id = w.client_id and s.status = 'planned' and s.planned_at >= now() - v_grace
       order by s.planned_at limit 1) nx on true
    cross join lateral (
      select count(*)::int as queued from public.topic_plans tp
       where tp.client_id = w.client_id and tp.status = 'queued') q
    cross join lateral (
      select count(*)::int as slots, count(*) filter (where s.plan_id is null)::int as empty
        from public.schedule_slots s
       where s.client_id = w.client_id and s.status = 'planned'
         and s.planned_at >= now() - v_grace and s.planned_at < now() + v_soon) so
    cross join lateral (
      select count(*)::int as unread from public.notifications nt
       where nt.client_id = w.client_id and nt.read_at is null and nt.resolved_at is null) n
   order by w.name, w.client_id;
end
$$;

revoke execute on function public.mark_notifications_read(bigint[], text),
  public.client_overview(text, integer, integer) from public, anon;
grant execute on function public.mark_notifications_read(bigint[], text) to authenticated;
grant execute on function public.client_overview(text, integer, integer) to authenticated, service_role;
