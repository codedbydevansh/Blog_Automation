-- SEO audits: the queue and the daily budget (GitHub #40, #41, #43).
--
-- #41  A busy SEO worker answers 409 (it is still finishing an audit the scheduler gave up on
--      when it restarted). The audit then goes back in the queue, keeping its place, instead of
--      failing: requeue_seo_audit().
-- #40  A daily spend limit for all audits: claim_seo_audit(p_worker, p_daily_budget). When the
--      audits started today (UTC) have cost that much, nothing more is claimed until midnight
--      UTC, and every queued audit says so (the panel shows it).
-- #43  One worker runs audits one at a time, so a long queue is normal. A queued audit now fails
--      after 6 hours only when the worker has started nothing for 6 hours either. And
--      seo_audit_queue() tells the panel an audit's place in line and what is running now.

-- ---------------------------------------------------------------------------
-- claim_seo_audit, with the daily budget and the new 6-hour rule
-- ---------------------------------------------------------------------------
drop function public.claim_seo_audit(text);

create function public.claim_seo_audit(p_worker text default '', p_daily_budget numeric default null)
returns setof public.seo_audits
language plpgsql security definer set search_path = ''
as $$
declare
  v_id bigint;
  v_spent numeric;
  v_message text;
begin
  update public.seo_audits
    set status = 'failed', message = 'The SEO worker stopped before it finished',
        error = 'The SEO worker stopped before it finished. Run the audit again.', finished_at = now(), updated_at = now()
    where status = 'running' and coalesce(started_at, created_at) < now() - interval '90 minutes';
  update public.seo_audits a
    set status = 'failed', message = 'The client was paused',
        error = 'The client was paused before the audit started.', finished_at = now(), updated_at = now()
    from public.clients c
    where a.client_id = c.client_id and a.status = 'queued' and c.status <> 'active';

  -- The daily budget: what the audits started today (UTC) cost, failed ones included.
  if p_daily_budget is not null and p_daily_budget > 0 then
    select coalesce(sum(cost), 0) into v_spent from public.seo_audits
      where started_at >= date_trunc('day', now(), 'UTC');
    if v_spent >= p_daily_budget then
      v_message := format('Waiting: today''s SEO audit budget ($%s) is spent. It starts after midnight UTC.',
                          trim(to_char(p_daily_budget, 'FM999999990.00')));
      update public.seo_audits set message = v_message, updated_at = now()
        where status = 'queued' and message is distinct from v_message;
      return;
    end if;
  end if;

  -- Nobody took it: queued for 6 hours while the worker started nothing for 6 hours either.
  -- A long queue behind a working worker is not a reason to fail.
  if not exists (select 1 from public.seo_audits where status = 'running')
     and coalesce((select max(started_at) from public.seo_audits), '-infinity'::timestamptz) < now() - interval '6 hours' then
    update public.seo_audits
      set status = 'failed', message = 'No SEO worker took it',
          error = 'No SEO worker took this audit within 6 hours. Check that the SEO worker is running, then run it again.',
          finished_at = now(), updated_at = now()
      where status = 'queued' and created_at < now() - interval '6 hours';
  end if;

  select a.audit_id into v_id from public.seo_audits a
    where a.status = 'queued'
    order by a.created_at
    limit 1
    for update of a skip locked;
  if v_id is null then
    return;
  end if;
  return query
    update public.seo_audits
      set status = 'running', message = 'The SEO worker is auditing the site', started_at = now(), updated_at = now(),
          worker = left(coalesce(p_worker, ''), 200)
      where audit_id = v_id
      returning *;
end;
$$;

-- ---------------------------------------------------------------------------
-- requeue_seo_audit: back in the queue, same place (created_at is kept)
-- ---------------------------------------------------------------------------
create function public.requeue_seo_audit(p_audit_id bigint, p_worker text) returns boolean
language plpgsql security definer set search_path = ''
as $$
begin
  update public.seo_audits
    set status = 'queued', started_at = null, worker = '', updated_at = now(),
        message = 'Waiting: the SEO worker is finishing an earlier audit'
    where audit_id = p_audit_id and status = 'running' and worker = left(coalesce(p_worker, ''), 200);
  return found;
end;
$$;

-- ---------------------------------------------------------------------------
-- seo_audit_queue: an audit's place in line and what the worker is doing (the panel)
-- ---------------------------------------------------------------------------
-- {"position": 2, "ahead": 1, "running": {"audit_id", "client_id", "client_name", "type",
-- "started_at"} or null}. position 1 = next. Not queued: position and ahead are null.
create function public.seo_audit_queue(p_audit_id bigint) returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_row public.seo_audits;
  v_ahead integer;
  v_running jsonb;
begin
  if not public.my_permission('audits.view') then
    perform set_config('response.status', '403', true);
    return public.rbac_denial('You cannot see SEO audits');
  end if;
  select * into v_row from public.seo_audits where audit_id = p_audit_id;
  if not found then
    raise exception 'That audit no longer exists.' using errcode = 'P0002';
  end if;
  if v_row.status = 'queued' then
    select count(*)::integer into v_ahead from public.seo_audits
      where status = 'queued' and (created_at, audit_id) < (v_row.created_at, v_row.audit_id);
  end if;
  select jsonb_build_object('audit_id', a.audit_id, 'client_id', a.client_id, 'client_name', c.name,
                            'type', a.type, 'started_at', a.started_at)
    into v_running
    from public.seo_audits a join public.clients c using (client_id)
    where a.status = 'running'
    order by a.started_at
    limit 1;
  return jsonb_build_object(
    'position', case when v_ahead is null then null else v_ahead + 1 end,
    'ahead', v_ahead,
    'running', v_running);
end;
$$;

revoke execute on function public.claim_seo_audit(text, numeric), public.requeue_seo_audit(bigint, text),
  public.seo_audit_queue(bigint) from public, anon;
revoke execute on function public.claim_seo_audit(text, numeric), public.requeue_seo_audit(bigint, text) from authenticated;
grant execute on function public.claim_seo_audit(text, numeric), public.requeue_seo_audit(bigint, text) to service_role;
grant execute on function public.seo_audit_queue(bigint) to authenticated;
