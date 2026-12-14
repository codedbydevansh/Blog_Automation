-- Registry hardening (GitHub issue #27).
--
-- 1. The "always one admin" guard could be beaten by two admins demoting or
--    removing each other at the same moment: under READ COMMITTED each still
--    saw the other as admin. Changes to admins now take a transaction-scoped
--    advisory lock first, so they run one after another and the second sees
--    the first.
-- 2. On INSERT, created_by / updated_by (and the timestamps) could be set by
--    the caller. A signed-in user's rows are now always theirs.
-- 3. Members could write the pipeline's clients.last_planned_at and
--    last_result. As on client_schedules, the panel's writes keep the
--    pipeline's values (only the service role, with no auth.uid(), sets them).
-- 4. Any member could delete any client's logo file. A member may now delete
--    only a file that is no longer a client's current logo (what the panel
--    does after replacing or removing a logo); admins may delete any.

-- ---------------------------------------------------------------------------
-- 1. One admin, even with concurrent changes
-- ---------------------------------------------------------------------------
create or replace function public.keep_one_admin() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if old.role = 'admin' and (tg_op = 'DELETE' or new.role <> 'admin') then
    -- Serialise every change that removes an admin. A row lock on all admins
    -- would deadlock (each UPDATE already holds its own row); an advisory lock
    -- does not. The check below runs after the lock, with a fresh snapshot,
    -- so it sees an admin change the other transaction just committed.
    perform pg_advisory_xact_lock(hashtext('public.team_members:admins'));
    if not exists (select 1 from public.team_members where role = 'admin' and user_id <> old.user_id) then
      raise exception 'The team needs at least one admin' using errcode = '23514';
    end if;
  end if;
  return coalesce(new, old);
end;
$$;

-- ---------------------------------------------------------------------------
-- 2 + 3. Clients: authorship and pipeline fields
-- ---------------------------------------------------------------------------
create or replace function public.clients_before_write() returns trigger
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
  if tg_op = 'INSERT' then
    if auth.uid() is not null then
      -- A signed-in user's new client is theirs, and has no pipeline results yet.
      new.created_at := now();
      new.created_by := auth.uid();
      new.updated_at := now();
      new.updated_by := auth.uid();
      new.last_planned_at := null;
      new.last_result := '';
    end if;
  else
    new.client_id := old.client_id;
    new.created_at := old.created_at;
    new.created_by := old.created_by;
    new.updated_at := now();
    new.updated_by := coalesce(auth.uid(), old.updated_by);
    if auth.uid() is not null then      -- the panel never writes the pipeline's fields
      new.last_planned_at := old.last_planned_at;
      new.last_result := old.last_result;
    end if;
  end if;
  return new;
end;
$$;

-- ---------------------------------------------------------------------------
-- 2. Schedules: authorship on insert
-- ---------------------------------------------------------------------------
create or replace function public.client_schedules_before_write() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- An unknown time zone raises here (22023), before anything is saved.
  perform now() at time zone new.timezone;
  new.days := coalesce((select array_agg(distinct d order by d) from unnest(new.days) d), '{}');
  if tg_op = 'INSERT' then
    new.effective_from := now();
    if auth.uid() is not null then
      new.created_at := now();
      new.created_by := auth.uid();
      new.updated_at := now();
      new.updated_by := auth.uid();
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

-- CREATE OR REPLACE keeps existing privileges; restate them so these trigger
-- functions stay uncallable through the API whatever was granted before.
revoke execute on function
  public.keep_one_admin(), public.clients_before_write(), public.client_schedules_before_write()
from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- 4. Logo files: members delete only files no client uses any more
-- ---------------------------------------------------------------------------
drop policy if exists "team deletes client logos" on storage.objects;

create policy "team deletes unused client logos, admins any" on storage.objects
  for delete to authenticated using (
    bucket_id = 'client-logos'
    and (select public.is_team_member())
    and (
      (select public.is_team_admin())
      or not exists (select 1 from public.clients c where c.logo_path = storage.objects.name)
    )
  );
