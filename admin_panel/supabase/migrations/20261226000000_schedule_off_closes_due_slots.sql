-- A schedule switched off (or deleted) also removes its due planned slots.
--
-- Before, switching off removed only future planned slots. A slot already due but not yet
-- started stayed 'planned' for good: the scheduler no longer looks at an unscheduled
-- client, so nothing filled it or recorded it as missed. The content calendar kept showing
-- it ("No topic yet") and the alerts counted it as a slot without a topic.
--
-- Now every planned slot that has not started is removed, due or not: nothing was made for
-- it. Slots already started (claimed) are left to finish. A rule change (schedule still on)
-- keeps due slots as before: the scheduler fills them on its next run.

create or replace function public.client_schedules_after_write() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' or not new.enabled then
    delete from public.schedule_slots
     where client_id = old.client_id
       and (status = 'planned' or (status = 'skipped' and planned_at > now()));
  elsif new.effective_from is distinct from old.effective_from then
    delete from public.schedule_slots
     where client_id = new.client_id and status in ('planned', 'skipped') and planned_at > now() and not pinned;
  end if;
  return null;
end
$$;

revoke execute on function public.client_schedules_after_write() from public, anon, authenticated;

-- Slots left behind by schedules switched off before this migration.
delete from public.schedule_slots s
 where s.status = 'planned'
   and not exists (select 1 from public.client_schedules cs where cs.client_id = s.client_id and cs.enabled);
