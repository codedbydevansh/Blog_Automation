-- Activity feed on the Overview page: one message for every operation, wherever it was done
-- (the panel, the pipeline or the Discord approval buttons), with who did it and when.
--
-- Written by triggers on the tables the operations change, so nothing is missed:
--   blog_status_history   a blog being written, In Review, approved, rejected, scheduled, published, failed
--   generate_requests     Generate blog clicked, failed or cancelled
--   schedule_slots        a scheduled blog started, a slot missed
--   blog_actions          WordPress draft sent / failed, Google Sheet updated / failed
--   client_schedules      a schedule saved or turned off
--   clients               a client added, paused, reactivated, edited in the panel, deleted
--   client_wordpress      a WordPress login saved, tested or removed
--   team_members          a team member added, role changed, deactivated, reactivated, removed
--
-- Who sees a message: `need` is the permission an operation of that kind needs. A team
-- member sees the messages whose permission their role has (Row Level Security), so each
-- role sees the operations it may do:
--   blogs.read      everyone: blogs, Generate blog, scheduled blogs
--   blogs.review    admin, manager: WordPress drafts, Google Sheet updates
--   schedule.write  admin, manager: schedules
--   clients.write   admin, manager: clients added, paused, edited
--   users.manage / credentials.manage   admin: team members, client deleted, WordPress logins
--
-- Read state is per person (activity_reads): marking a message read hides it for you only.
-- Messages older than 30 days are removed.
-- A failure to write a message never stops the operation itself.

create table public.activity (
  id           bigint generated always as identity primary key,
  -- No foreign key: the message about a deleted client or blog stays.
  client_id    text not null default '' check (char_length(client_id) <= 40),
  client_name  text not null default '' check (char_length(client_name) <= 200),
  blog_id      text not null default '' check (char_length(blog_id) <= 80),
  kind         text not null check (char_length(kind) between 1 and 60),
  tone         text not null default 'info' check (tone in ('success', 'danger', 'warning', 'info')),
  title        text not null check (char_length(title) between 1 and 200),
  message      text not null default '' check (char_length(message) <= 1000),
  link         text not null default '' check (char_length(link) <= 500),
  actor        text not null default '' check (char_length(actor) <= 200),
  need         text not null default 'blogs.read' check (need = any (public.permission_keys())),
  created_at   timestamptz not null default now()
);
create index activity_created_idx on public.activity (created_at desc);

create table public.activity_reads (
  user_id      uuid not null references auth.users (id) on delete cascade,
  activity_id  bigint not null references public.activity (id) on delete cascade,
  read_at      timestamptz not null default now(),
  primary key (user_id, activity_id)
);
create index activity_reads_activity_idx on public.activity_reads (activity_id);

alter table public.activity enable row level security;
alter table public.activity_reads enable row level security;
revoke all on table public.activity, public.activity_reads from anon, authenticated, public;
grant select on table public.activity, public.activity_reads to authenticated;
grant all on table public.activity, public.activity_reads to service_role;

create policy "see the activity of what your role may do" on public.activity
  for select to authenticated using ((select public.my_permission(need)));
create policy "see what you marked read" on public.activity_reads
  for select to authenticated using (user_id = (select auth.uid()) and (select public.is_team_member()));

-- Mark messages read for the signed-in person: the ones listed, or (p_ids null) every
-- unread message they can see. Returns how many were marked.
create function public.mark_activity_read(p_ids bigint[] default null) returns integer
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_n integer;
begin
  if v_uid is null or not public.is_team_member() then
    raise exception 'only team members can mark activity read' using errcode = '42501';
  end if;
  insert into public.activity_reads (user_id, activity_id)
  select v_uid, a.id from public.activity a
   where public.my_permission(a.need) and (p_ids is null or a.id = any (p_ids))
  on conflict do nothing;
  get diagnostics v_n = row_count;
  return v_n;
end;
$$;
revoke execute on function public.mark_activity_read(bigint[]) from public, anon;
grant execute on function public.mark_activity_read(bigint[]) to authenticated;

-- ---------------------------------------------------------------------------
-- Writing a message (triggers only)
-- ---------------------------------------------------------------------------
-- Who did it: the signed-in team member, else the pipeline (service role, SQL editor).
create function public.activity_actor() returns text
language sql stable security definer set search_path = ''
as $$
  select coalesce((select m.email from public.team_members m where m.user_id = auth.uid()),
                  case when auth.uid() is null then 'pipeline' else '' end);
$$;

-- 'panel:me@x.com' -> 'me@x.com'; 'discord:...' -> 'Discord: ...'; '' -> 'pipeline'.
create function public.activity_who(p_by text) returns text
language sql immutable set search_path = ''
as $$
  select case
    when coalesce(p_by, '') = '' then 'pipeline'
    when p_by like 'panel:%' then substr(p_by, 7)
    when p_by like 'discord:%' then 'Discord: ' || substr(p_by, 9)
    else p_by end;
$$;

create function public.log_activity(p_kind text, p_tone text, p_title text, p_message text, p_need text,
                                    p_client_id text default '', p_blog_id text default '', p_actor text default null,
                                    p_link text default '')
returns void
language plpgsql security definer set search_path = ''
as $$
declare
  v_client text := coalesce(nullif(p_client_id, ''), nullif(split_part(coalesce(p_blog_id, ''), '-tp_', 1), ''), '');
begin
  begin
    insert into public.activity (client_id, client_name, blog_id, kind, tone, title, message, link, actor, need)
    values (left(v_client, 40),
            left(coalesce((select c.name from public.clients c where c.client_id = v_client), ''), 200),
            left(coalesce(p_blog_id, ''), 80), left(p_kind, 60), p_tone, left(p_title, 200),
            left(coalesce(p_message, ''), 1000),
            case when coalesce(p_link, '') ~ '^https://' then left(p_link, 500) else '' end,
            left(coalesce(p_actor, public.activity_actor()), 200), p_need);
    if random() < 0.02 then
      delete from public.activity where created_at < now() - interval '30 days';
    end if;
  exception when others then
    raise warning 'activity message not written (%): %', p_kind, sqlerrm;   -- never stops the operation
  end;
end;
$$;

create function public.activity_blog_title(p_blog_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select coalesce(nullif((select b.title from public.blogs b where b.blog_id = p_blog_id), ''), p_blog_id);
$$;

-- The triggers that write the messages: 20270103000100_activity_feed_triggers.sql
