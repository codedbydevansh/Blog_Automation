-- Publishing schedules (TK-1523): how often each client gets a blog, and a record
-- of every scheduled slot so a slot is filled at most once.
--
-- Who can do what
--   anon, outsiders           nothing
--   member                    read schedules and slots; add and change a client's schedule
--   admin                     the same, plus delete a schedule
--   service role (pipeline)   reads schedules, writes next_slot_at / last_checked_at and every slot

create type public.schedule_period as enum ('week', 'month');
create type public.slot_status as enum ('claimed', 'filled', 'failed', 'missed', 'skipped');

-- ---------------------------------------------------------------------------
-- One schedule per client. No row (or enabled = false) = the client is not
-- scheduled: its planned topics are generated as soon as they are queued, as before.
-- ---------------------------------------------------------------------------
create table public.client_schedules (
  client_id        text primary key references public.clients (client_id) on update restrict on delete cascade,
  enabled          boolean not null default true,
  period           public.schedule_period not null default 'week',
  blogs_per_period integer not null default 1,
  -- ISO weekdays, 1 = Monday ... 7 = Sunday. Empty = spread evenly over the week or month.
  days             smallint[] not null default '{}',
  time_of_day      time not null default '10:00',
  timezone         text not null default 'Asia/Kolkata' check (char_length(timezone) between 1 and 64),
  start_date       date,
  -- Set by the database whenever the rules change: slots before it never count as missed.
  effective_from   timestamptz not null default now(),
  -- Written by the pipeline on each run.
  next_slot_at     timestamptz,
  last_checked_at  timestamptz,
  created_at       timestamptz not null default now(),
  created_by       uuid default auth.uid(),
  updated_at       timestamptz not null default now(),
  updated_by       uuid default auth.uid(),
  constraint schedule_count check (
    blogs_per_period >= 1 and blogs_per_period <= case period when 'week' then 7 else 31 end),
  constraint schedule_days_valid check (days <@ array[1, 2, 3, 4, 5, 6, 7]::smallint[]),
  -- Weekly: pick exactly as many days as blogs (or none). Monthly: every weekday occurs
  -- at least 4 times a month, so up to 4 blogs per chosen weekday always fit.
  constraint schedule_days_fit check (
    cardinality(days) = 0
    or (period = 'week' and cardinality(days) = blogs_per_period)
    or (period = 'month' and blogs_per_period <= 4 * cardinality(days)))
);

create function public.client_schedules_before_write() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- An unknown time zone raises here (22023), before anything is saved.
  perform now() at time zone new.timezone;
  new.days := coalesce((select array_agg(distinct d order by d) from unnest(new.days) d), '{}');
  if tg_op = 'INSERT' then
    new.effective_from := now();
    if auth.uid() is not null then
      new.next_slot_at := null;
      new.last_checked_at := null;
    end if;
  else
    new.client_id := old.client_id;
    new.created_at := old.created_at;
    new.created_by := old.created_by;
    new.updated_at := now();
    new.updated_by := coalesce(auth.uid(), old.updated_by);
    if (new.enabled, new.period, new.blogs_per_period, new.days, new.time_of_day, new.timezone, new.start_date)
       is distinct from
       (old.enabled, old.period, old.blogs_per_period, old.days, old.time_of_day, old.timezone, old.start_date) then
      new.effective_from := now();      -- new rules apply from the next run
    else
      new.effective_from := old.effective_from;
    end if;
    if auth.uid() is not null then      -- the panel never writes the pipeline's fields
      new.next_slot_at := old.next_slot_at;
      new.last_checked_at := old.last_checked_at;
    end if;
  end if;
  return new;
end;
$$;

create trigger client_schedules_before_write
  before insert or update on public.client_schedules
  for each row execute function public.client_schedules_before_write();

-- ---------------------------------------------------------------------------
-- Slots: one row per scheduled time the pipeline acted on. The unique keys are
-- what stop a restart, an overlapping run or a retry from writing a blog twice.
-- ---------------------------------------------------------------------------
create table public.schedule_slots (
  slot_id     bigint generated always as identity primary key,
  client_id   text not null references public.clients (client_id) on update restrict on delete cascade,
  slot_at     timestamptz not null,
  status      public.slot_status not null,
  plan_id     text check (plan_id is null or plan_id ~ '^tp_[0-9a-f]{10}$'),
  blog_id     text not null default '' check (char_length(blog_id) <= 80),
  request_id  text not null default '' check (char_length(request_id) <= 40),
  claimed_by  text not null default '' check (char_length(claimed_by) <= 80),
  note        text not null default '' check (char_length(note) <= 500),
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  constraint schedule_slots_once unique (client_id, slot_at)
);

-- A topic fills at most one slot.
create unique index schedule_slots_plan_once on public.schedule_slots (plan_id) where plan_id is not null;
create index schedule_slots_client_idx on public.schedule_slots (client_id, slot_at desc);

-- ---------------------------------------------------------------------------
-- Row Level Security
-- ---------------------------------------------------------------------------
alter table public.client_schedules enable row level security;
alter table public.schedule_slots enable row level security;

revoke all on table public.client_schedules, public.schedule_slots from anon, authenticated, public;
grant select, insert, update, delete on table public.client_schedules to authenticated;
grant select on table public.schedule_slots to authenticated;

create policy "team reads schedules" on public.client_schedules
  for select to authenticated using ((select public.is_team_member()));
create policy "team adds schedules" on public.client_schedules
  for insert to authenticated with check ((select public.is_team_member()));
create policy "team edits schedules" on public.client_schedules
  for update to authenticated
  using ((select public.is_team_member())) with check ((select public.is_team_member()));
create policy "admins delete schedules" on public.client_schedules
  for delete to authenticated using ((select public.is_team_admin()));

create policy "team reads slots" on public.schedule_slots
  for select to authenticated using ((select public.is_team_member()));
-- No write policy: only the pipeline (service role) writes slots.

-- A trigger function is never called through the API.
revoke execute on function public.client_schedules_before_write() from public, anon, authenticated;
