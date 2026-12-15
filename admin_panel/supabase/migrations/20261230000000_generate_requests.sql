-- "Generate blog" on a client page: one new blog for the client, now.
--
-- The panel cannot run the pipeline itself, so a click leaves a request here and the
-- pipeline (runner.py --mode scheduler, GenerateWatch) picks it up within seconds. The
-- pipeline plans one new topic for the client and writes it: the planner's queue limits
-- (TOPIC_PLANNER_MIN_QUEUE / _MAX_PER_DAY) and the client's publishing schedule do not
-- apply to a click. The blog ends In Review as usual; nothing is published.
--
--   queued    waiting for the pipeline (another run may be busy)
--   planning  the pipeline took it: researching and planning the topic
--   writing   the topic is planned (blog_id, title set): the article is being written
--   done      the blog is In Review
--   failed    message says why
--   cancelled withdrawn from the panel before the pipeline took it
--
-- One open request per client at a time. clients.write (admins and managers) may ask;
-- everyone who reads clients sees the progress. Only the pipeline (service role) moves it.

create table public.generate_requests (
  id                 bigint generated always as identity primary key,
  client_id          text not null references public.clients (client_id) on update restrict on delete cascade,
  status             text not null default 'queued'
                       check (status in ('queued', 'planning', 'writing', 'done', 'failed', 'cancelled')),
  message            text not null default '' check (char_length(message) <= 500),
  blog_id            text not null default '' check (char_length(blog_id) <= 100),
  title              text not null default '' check (char_length(title) <= 300),
  requested_by       uuid,
  requested_by_email text not null default '' check (char_length(requested_by_email) <= 320),
  created_at         timestamptz not null default now(),
  started_at         timestamptz,
  finished_at        timestamptz,
  updated_at         timestamptz not null default now()
);
create unique index generate_requests_one_open on public.generate_requests (client_id)
  where status in ('queued', 'planning', 'writing');
create index generate_requests_client_idx on public.generate_requests (client_id, created_at desc);
create index generate_requests_queued_idx on public.generate_requests (created_at) where status = 'queued';

alter table public.generate_requests enable row level security;
revoke all on table public.generate_requests from anon, authenticated, public;
grant select on table public.generate_requests to authenticated;
grant all on table public.generate_requests to service_role;
create policy "clients.read reads generate requests" on public.generate_requests
  for select to authenticated using ((select public.my_permission('clients.read')));
-- No write policy: the panel goes through the functions below, the pipeline is the service role.

-- The panel's button. Returns the client's open request (a second click does not ask twice).
create function public.request_blog_generation(p_client_id text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_client public.clients;
  v_row public.generate_requests;
  v_uid uuid := auth.uid();
begin
  if not public.rbac_allowed('clients.write', 'request_blog_generation', left(coalesce(p_client_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can generate a blog');
  end if;
  select * into v_client from public.clients where client_id = p_client_id;
  if not found then
    raise exception 'That client no longer exists.' using errcode = 'P0002';
  end if;
  if v_client.status <> 'active' then
    raise exception '% is paused. Reactivate it to generate a blog.', v_client.name using errcode = '55000';
  end if;
  select * into v_row from public.generate_requests
    where client_id = p_client_id and status in ('queued', 'planning', 'writing');
  if not found then
    insert into public.generate_requests (client_id, requested_by, requested_by_email)
      values (p_client_id, v_uid, public.audit_actor_email(v_uid))
      returning * into v_row;
  end if;
  return to_jsonb(v_row);
end;
$$;

-- Withdraw a click the pipeline has not taken yet.
create function public.cancel_blog_generation(p_id bigint) returns jsonb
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
  if v_row.status <> 'queued' then
    raise exception 'The pipeline has already started on it; it cannot be cancelled now.' using errcode = '55000';
  end if;
  update public.generate_requests
    set status = 'cancelled', message = 'Cancelled in the admin panel', finished_at = now(), updated_at = now()
    where id = p_id returning * into v_row;
  return to_jsonb(v_row);
end;
$$;

-- The pipeline: take the oldest queued request (queued -> planning), atomically, so two
-- pipeline processes never take the same one. A request left planning/writing for over
-- 45 minutes (the process died) is closed as failed first, so its client can ask again.
create function public.claim_generate_request() returns setof public.generate_requests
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
          updated_at = now()
      where id = v_id
      returning *;
end;
$$;

revoke execute on function public.request_blog_generation(text), public.cancel_blog_generation(bigint),
  public.claim_generate_request() from public, anon;
revoke execute on function public.claim_generate_request() from authenticated;
grant execute on function public.request_blog_generation(text), public.cancel_blog_generation(bigint) to authenticated;
grant execute on function public.claim_generate_request() to service_role;
