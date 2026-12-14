-- Content calendar (TK-1528): the next weeks of each scheduled client's blogs, made from
-- its publishing schedule (TK-1523), and the team's changes to them.
--
-- The calendar is schedule_slots itself. The pipeline (scheduler.py) now writes each
-- upcoming slot ahead of time as 'planned', with a topic from the client's queue, and
-- generates a planned slot's topic once its planned_at has come. The team moves a slot,
-- swaps topics between two slots or picks another topic for a slot through the
-- calendar_* functions below; the scheduler follows those changes on its next run.
--
--   slot_at     the time the schedule rules gave the slot. With client_id it is the slot's
--               key, so a moved slot is never made again by the rules.
--   planned_at  when the blog is generated: slot_at, or the time the team moved it to.
--   pinned      changed by the team: kept when the schedule rules change.
--
-- Who can do what
--   anon, outsiders           nothing
--   member, admin             read; move a planned slot, set or swap its topic (functions only)
--   service role (pipeline)   everything
--
-- Rules changed in the panel: future planned slots the team did not touch are removed, and
-- the next scheduler run plans the coming weeks again under the new rules. A schedule switched
-- off or deleted removes every future planned slot (the client is then unscheduled).

-- 'planned' is a new slot status. The column becomes text with a check: an enum value
-- added in a migration cannot be used in the same transaction.
alter table public.schedule_slots alter column status type text using status::text;
drop type public.slot_status;
alter table public.schedule_slots
  add constraint schedule_slots_status_valid check (status in ('planned', 'claimed', 'filled', 'failed', 'missed', 'skipped')),
  add column planned_at timestamptz,
  add column pinned     boolean not null default false,
  add column changed_by text not null default '' check (char_length(changed_by) <= 200),
  add column changed_at timestamptz;

update public.schedule_slots set planned_at = slot_at;
alter table public.schedule_slots alter column planned_at set not null;

create index schedule_slots_planned_idx on public.schedule_slots (client_id, planned_at);

create function public.schedule_slots_before_write() returns trigger
language plpgsql set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    new.planned_at := coalesce(new.planned_at, new.slot_at);
  else
    new.client_id := old.client_id;        -- a slot never changes client or rule time
    new.slot_at := old.slot_at;
    new.planned_at := coalesce(new.planned_at, old.planned_at);
    new.updated_at := now();
  end if;
  return new;
end
$$;

create trigger schedule_slots_before_write
  before insert or update on public.schedule_slots
  for each row execute function public.schedule_slots_before_write();

-- ---------------------------------------------------------------------------
-- A schedule rule change re-plans the client's untouched future slots
-- ---------------------------------------------------------------------------
create function public.client_schedules_after_write() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' or not new.enabled then
    delete from public.schedule_slots
     where client_id = old.client_id and status in ('planned', 'skipped') and planned_at > now();
  elsif new.effective_from is distinct from old.effective_from then
    delete from public.schedule_slots
     where client_id = new.client_id and status in ('planned', 'skipped') and planned_at > now() and not pinned;
  end if;
  return null;
end
$$;

create trigger client_schedules_after_write
  after update or delete on public.client_schedules
  for each row execute function public.client_schedules_after_write();

-- ---------------------------------------------------------------------------
-- The team's changes. Each one: a team member only, a planned slot that has not
-- started, and a message the panel can show as it is (prefix "Calendar: ").
-- ---------------------------------------------------------------------------
create function public.calendar_actor() returns text
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_by text;
begin
  if v_uid is null or not public.is_team_member() then
    raise exception 'only team members can change the content calendar' using errcode = 'insufficient_privilege';
  end if;
  select 'panel:' || coalesce(email, v_uid::text) into v_by from auth.users where id = v_uid;
  return left(coalesce(v_by, 'panel:' || v_uid::text), 200);
end
$$;

-- The slot, locked, if the team may still change it.
create function public.calendar_open_slot(p_slot_id bigint) returns public.schedule_slots
language plpgsql security definer set search_path = ''
as $$
declare
  v_slot public.schedule_slots%rowtype;
begin
  select * into v_slot from public.schedule_slots where slot_id = p_slot_id for update;
  if not found then
    raise exception 'Calendar: that slot no longer exists (the schedule may have changed). Reload the calendar.'
      using errcode = 'check_violation';
  end if;
  if v_slot.status <> 'planned' then
    raise exception 'Calendar: that slot is already %, so it can no longer be changed.',
      case v_slot.status when 'claimed' then 'being generated' else v_slot.status end
      using errcode = 'check_violation';
  end if;
  if v_slot.planned_at <= now() then
    raise exception 'Calendar: that slot is due now and is being picked up by the scheduler.' using errcode = 'check_violation';
  end if;
  return v_slot;
end
$$;

create function public.calendar_move_slot(p_slot_id bigint, p_planned_at timestamptz) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text := public.calendar_actor();
  v_slot public.schedule_slots%rowtype := public.calendar_open_slot(p_slot_id);
begin
  if p_planned_at is null or p_planned_at <= now() + interval '5 minutes' then
    raise exception 'Calendar: pick a date and time in the future.' using errcode = 'check_violation';
  end if;
  if p_planned_at > now() + interval '90 days' then
    raise exception 'Calendar: a slot can be moved at most 90 days ahead.' using errcode = 'check_violation';
  end if;
  update public.schedule_slots
     set planned_at = date_trunc('minute', p_planned_at), pinned = true, changed_by = v_by, changed_at = now()
   where slot_id = v_slot.slot_id;
  return jsonb_build_object('slot_id', v_slot.slot_id, 'planned_at', date_trunc('minute', p_planned_at));
end
$$;

create function public.calendar_set_topic(p_slot_id bigint, p_plan_id text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text := public.calendar_actor();
  v_slot public.schedule_slots%rowtype := public.calendar_open_slot(p_slot_id);
  v_plan public.topic_plans%rowtype;
  v_other timestamptz;
begin
  select * into v_plan from public.topic_plans where plan_id = p_plan_id;
  if not found or v_plan.client_id <> v_slot.client_id then
    raise exception 'Calendar: that topic is not one of this client''s topics.' using errcode = 'check_violation';
  end if;
  if v_plan.status not in ('queued', 'backlog') then
    raise exception 'Calendar: that topic is % and cannot be planned again.', v_plan.status using errcode = 'check_violation';
  end if;
  select planned_at into v_other from public.schedule_slots where plan_id = p_plan_id and slot_id <> v_slot.slot_id;
  if found then
    raise exception 'Calendar: that topic is already planned for % (UTC). Swap the two slots instead.',
      to_char(v_other at time zone 'UTC', 'DD Mon YYYY HH24:MI') using errcode = 'check_violation';
  end if;
  update public.schedule_slots
     set plan_id = p_plan_id, blog_id = '', pinned = true, changed_by = v_by, changed_at = now()
   where slot_id = v_slot.slot_id;
  return jsonb_build_object('slot_id', v_slot.slot_id, 'plan_id', p_plan_id);
end
$$;

create function public.calendar_swap_topics(p_slot_a bigint, p_slot_b bigint) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text := public.calendar_actor();
  v_a public.schedule_slots%rowtype;
  v_b public.schedule_slots%rowtype;
begin
  if p_slot_a = p_slot_b then
    raise exception 'Calendar: pick two different slots.' using errcode = 'check_violation';
  end if;
  -- Lock in a fixed order, so two swaps of the same pair cannot deadlock.
  if p_slot_a < p_slot_b then
    v_a := public.calendar_open_slot(p_slot_a);
    v_b := public.calendar_open_slot(p_slot_b);
  else
    v_b := public.calendar_open_slot(p_slot_b);
    v_a := public.calendar_open_slot(p_slot_a);
  end if;
  if v_a.client_id <> v_b.client_id then
    raise exception 'Calendar: topics can only be swapped between slots of the same client.' using errcode = 'check_violation';
  end if;
  -- A topic is in at most one slot (unique index): free it first.
  update public.schedule_slots set plan_id = null where slot_id = v_a.slot_id;
  update public.schedule_slots set plan_id = v_a.plan_id, blog_id = '', pinned = true, changed_by = v_by, changed_at = now()
   where slot_id = v_b.slot_id;
  update public.schedule_slots set plan_id = v_b.plan_id, blog_id = '', pinned = true, changed_by = v_by, changed_at = now()
   where slot_id = v_a.slot_id;
  return jsonb_build_object('slot_a', v_a.slot_id, 'plan_a', v_b.plan_id, 'slot_b', v_b.slot_id, 'plan_b', v_a.plan_id);
end
$$;

-- Trigger functions and helpers are never called through the API; the three changes are,
-- by signed-in users (each checks for a team member itself).
revoke execute on function public.schedule_slots_before_write(), public.client_schedules_after_write(),
  public.calendar_actor(), public.calendar_open_slot(bigint) from public, anon, authenticated;
revoke execute on function public.calendar_move_slot(bigint, timestamptz), public.calendar_set_topic(bigint, text),
  public.calendar_swap_topics(bigint, bigint) from public, anon;
grant execute on function public.calendar_move_slot(bigint, timestamptz), public.calendar_set_topic(bigint, text),
  public.calendar_swap_topics(bigint, bigint) to authenticated;
