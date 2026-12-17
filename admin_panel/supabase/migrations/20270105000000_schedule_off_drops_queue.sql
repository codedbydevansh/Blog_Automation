-- A schedule switched off (or deleted) also empties the client's topic queue.
--
-- Before, switching a schedule off removed only its calendar slots. The client's queued topics
-- stayed queued, and because the runner holds a row only for a client that HAS a schedule, every
-- waiting row was then generated straight away (2026-12-17: Bakshi's schedule was switched off at
-- 06:30 UTC and its waiting rows started generating two minutes later).
--
-- Now, when a schedule goes from on to off, or an enabled schedule is deleted:
--   * every queued topic plan of the client that has not started is marked dropped: no blog yet,
--     or only its placeholder blog (status 'created');
--   * those placeholder blogs are deleted (nothing was written for them);
--   * the runner marks the topic's waiting sheet row CANCELLED and never generates it.
-- Topics already being written or done, and backlog ideas (not in the queue), are left alone.
-- Dropped topics leave the de-duplication indexes, so the planner may suggest them again later.

create or replace function public.client_schedules_after_write() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' or not new.enabled then
    delete from public.schedule_slots
     where client_id = old.client_id
       and (status = 'planned' or (status = 'skipped' and planned_at > now()));
    if old.enabled then   -- switched off now (or an enabled schedule deleted): empty the queue
      with dropped as (
        update public.topic_plans t
           set status = 'dropped', updated_at = now()
         where t.client_id = old.client_id
           and t.status = 'queued'
           and not exists (select 1 from public.blogs b
                            where b.client_id = t.client_id and b.plan_id = t.plan_id and b.status <> 'created')
        returning t.plan_id
      )
      delete from public.blogs b
       where b.client_id = old.client_id and b.status = 'created'
         and b.plan_id in (select plan_id from dropped);
    end if;
  elsif new.effective_from is distinct from old.effective_from then
    delete from public.schedule_slots
     where client_id = new.client_id and status in ('planned', 'skipped') and planned_at > now() and not pinned;
  end if;
  return null;
end
$$;

revoke execute on function public.client_schedules_after_write() from public, anon, authenticated;
