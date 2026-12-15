-- "Generate blog" requests left open by a pipeline that was stopped or restarted.
--
-- Before this, a request the pipeline had taken (planning / writing) stayed open when the
-- process was stopped: the 45-minute sweep only ran when someone clicked again, and the
-- button is hidden while a request is open, so it never cleared by itself.
--
--   worker   which pipeline took it: PIPELINE_WORKER_NAME, else the machine's host name.
--   release_generate_requests(worker)  called by a pipeline when it starts (holding its
--            run lock): whatever that worker had open was cut off, so it is closed as
--            failed and the client can click again at once.
--   cancel_blog_generation  can now also stop a taken request that has not moved for
--            10 minutes (the pipeline that took it is gone, or another machine's).

alter table public.generate_requests
  add column worker text not null default '' check (char_length(worker) <= 200);

drop function public.claim_generate_request();
create function public.claim_generate_request(p_worker text default '') returns setof public.generate_requests
language plpgsql security definer set search_path = ''
as $$
declare
  v_id bigint;
begin
  update public.generate_requests
    set status = 'failed', message = 'The pipeline stopped before it finished. Click Generate blog to try again.',
        finished_at = now(), updated_at = now()
    where status in ('planning', 'writing') and updated_at < now() - interval '45 minutes';
  select r.id into v_id from public.generate_requests r
    join public.clients c using (client_id)
    where r.status = 'queued'
    order by r.created_at
    limit 1
    for update of r skip locked;
  if v_id is null then
    return;
  end if;
  return query
    update public.generate_requests
      set status = 'planning', message = 'Researching the site and planning a new topic', started_at = now(),
          updated_at = now(), worker = left(coalesce(p_worker, ''), 200)
      where id = v_id
      returning *;
end;
$$;

create function public.release_generate_requests(p_worker text) returns integer
language plpgsql security definer set search_path = ''
as $$
declare
  v_count integer;
begin
  if coalesce(p_worker, '') = '' then
    return 0;
  end if;
  update public.generate_requests
    set status = 'failed', message = 'The pipeline was restarted before it finished. Click Generate blog to try again.',
        finished_at = now(), updated_at = now()
    where status in ('planning', 'writing') and worker = p_worker;
  get diagnostics v_count = row_count;
  return v_count;
end;
$$;

create or replace function public.cancel_blog_generation(p_id bigint) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_row public.generate_requests;
begin
  select * into v_row from public.generate_requests where id = p_id;
  if not found then
    raise exception 'That request no longer exists.' using errcode = 'P0002';
  end if;
  if not public.rbac_allowed('clients.write', 'cancel_blog_generation', v_row.client_id) then
    return public.rbac_denial('Only admins and managers can cancel a blog generation');
  end if;
  if v_row.status = 'queued' then
    update public.generate_requests
      set status = 'cancelled', message = 'Cancelled in the admin panel', finished_at = now(), updated_at = now()
      where id = p_id returning * into v_row;
  elsif v_row.status in ('planning', 'writing') and v_row.updated_at < now() - interval '10 minutes' then
    update public.generate_requests
      set status = 'failed', message = 'Stopped in the admin panel: it had not moved for over 10 minutes.',
          finished_at = now(), updated_at = now()
      where id = p_id returning * into v_row;
  elsif v_row.status in ('planning', 'writing') then
    raise exception 'The pipeline is working on it; it can be stopped if it has not moved for 10 minutes.' using errcode = '55000';
  else
    raise exception 'It has already finished.' using errcode = '55000';
  end if;
  return to_jsonb(v_row);
end;
$$;

revoke execute on function public.claim_generate_request(text), public.release_generate_requests(text) from public, anon, authenticated;
grant execute on function public.claim_generate_request(text), public.release_generate_requests(text) to service_role;
revoke execute on function public.cancel_blog_generation(bigint) from public, anon;
grant execute on function public.cancel_blog_generation(bigint) to authenticated;
