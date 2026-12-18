-- SEO audits for any registered client (TK-1563 to TK-1568).
--
-- The panel cannot run an audit itself: "Run SEO audit" leaves a queued row here and the
-- pipeline (runner.py --mode scheduler, seo_audits.SeoAuditWatch) takes it within seconds,
-- hands it to the SEO worker (Claude Code + the Claude SEO skill, its own container with
-- only the Anthropic key) and writes the normalised report back. Every audit is a new row:
-- history is never overwritten.
--
--   type      full (/seo audit), page, geo, schema, local
--   status    queued     waiting for the pipeline
--             running    the SEO worker is on it (minutes; a full audit up to 45)
--             completed  health_score, category_scores, findings and report are set
--             failed     error says why
--             cancelled  withdrawn in the panel before the pipeline took it
--
-- One open (queued or running) audit per client at a time. A paused client cannot start
-- one; its past audits stay visible. The target URL must be on the client's own website
-- (its host or a subdomain), public https/http, no port, no user name or password; the
-- pipeline checks again that it resolves to public addresses only (safe_http, TK-1508).
--
-- Permissions (TK-1530): audits.run (admin, manager) starts and cancels audits; audits.view
-- (every role) reads them and downloads the PDF report. Audits spend real API money, which
-- is why contributors and viewers cannot start one.
--
-- PDF report (TK-1566): made by the pipeline after an audit completes (and again on
-- request) from the same report as the detail page, stored in the private seo-reports
-- bucket. pdf_status: '' none yet, queued, rendering, ready, failed.

-- ---------------------------------------------------------------------------
-- 1. Two new permissions
-- ---------------------------------------------------------------------------
create or replace function public.permission_keys() returns text[]
language sql immutable set search_path = ''
as $$
  select array['users.manage', 'credentials.manage', 'clients.read', 'clients.write', 'schedule.write',
               'blogs.read', 'blogs.edit', 'blogs.review', 'blogs.publish', 'alerts.view',
               'audits.run', 'audits.view'];
$$;

create or replace function public.has_permission(p_role text, p_key text) returns boolean
language sql immutable set search_path = ''
as $$
  select coalesce(case p_role
    when 'admin' then p_key = any (public.permission_keys())
    when 'manager' then p_key in ('clients.read', 'clients.write', 'schedule.write', 'blogs.read', 'blogs.edit',
                                  'blogs.review', 'blogs.publish', 'alerts.view', 'audits.run', 'audits.view')
    when 'contributor' then p_key in ('clients.read', 'blogs.read', 'blogs.edit', 'audits.view')
    when 'viewer' then p_key in ('clients.read', 'blogs.read', 'alerts.view', 'audits.view')
    else false
  end, false);
$$;

-- ---------------------------------------------------------------------------
-- 2. The table
-- ---------------------------------------------------------------------------
create table public.seo_audits (
  audit_id          bigint generated always as identity primary key,
  client_id         text not null references public.clients (client_id) on update restrict on delete cascade,
  type              text not null check (type in ('full', 'page', 'geo', 'schema', 'local')),
  target_url        text not null check (char_length(target_url) between 1 and 500),
  status            text not null default 'queued'
                      check (status in ('queued', 'running', 'completed', 'failed', 'cancelled')),
  message           text not null default '' check (char_length(message) <= 500),
  health_score      integer check (health_score between 0 and 100),
  score_label       text not null default '' check (char_length(score_label) <= 100),
  category_scores   jsonb not null default '[]'::jsonb check (jsonb_typeof(category_scores) = 'array'),
  findings          jsonb not null default '[]'::jsonb check (jsonb_typeof(findings) = 'array'),
  findings_count    integer not null default 0,
  critical_count    integer not null default 0,
  -- The whole normalised report (docs/seo-audit/report.schema.json): summary, action plan,
  -- type-specific details, limitations and run facts.
  report            jsonb check (report is null or jsonb_typeof(report) = 'object'),
  raw_output        text not null default '' check (char_length(raw_output) <= 200000),
  cost              numeric(10, 4) check (cost is null or cost >= 0),
  error             text not null default '' check (char_length(error) <= 1000),
  run_by            uuid,
  run_by_email      text not null default '' check (char_length(run_by_email) <= 320),
  worker            text not null default '' check (char_length(worker) <= 200),
  created_at        timestamptz not null default now(),
  started_at        timestamptz,
  finished_at       timestamptz,
  updated_at        timestamptz not null default now(),
  pdf_status        text not null default '' check (pdf_status in ('', 'queued', 'rendering', 'ready', 'failed')),
  pdf_path          text not null default '' check (char_length(pdf_path) <= 300),
  pdf_error         text not null default '' check (char_length(pdf_error) <= 500),
  pdf_requested_at  timestamptz,
  pdf_made_at       timestamptz
);
create unique index seo_audits_one_open on public.seo_audits (client_id) where status in ('queued', 'running');
create index seo_audits_client_idx on public.seo_audits (client_id, created_at desc);
create index seo_audits_created_idx on public.seo_audits (created_at desc);
create index seo_audits_queued_idx on public.seo_audits (created_at) where status = 'queued';
create index seo_audits_pdf_idx on public.seo_audits (pdf_requested_at) where pdf_status = 'queued';

alter table public.seo_audits enable row level security;
revoke all on table public.seo_audits from anon, authenticated, public;
grant select on table public.seo_audits to authenticated;
grant all on table public.seo_audits to service_role;
create policy "audits.view reads seo audits" on public.seo_audits
  for select to authenticated using ((select public.my_permission('audits.view')));
-- No write policy: the panel goes through the functions below, the pipeline is the service role.

-- ---------------------------------------------------------------------------
-- 3. Which URLs may be audited
-- ---------------------------------------------------------------------------
-- The host of an http(s) URL, lower case; null when there is none.
create function public.seo_url_host(p_url text) returns text
language sql immutable set search_path = ''
as $$
  select lower((regexp_match(coalesce(p_url, ''), '^[A-Za-z][A-Za-z0-9+.-]*://([^/?#]*)'))[1]);
$$;

-- '' when p_url may be audited for a client whose website is p_site, else why not (in words).
create function public.seo_audit_url_problem(p_url text, p_site text) returns text
language plpgsql immutable set search_path = ''
as $$
declare
  v_url text := btrim(coalesce(p_url, ''));
  v_auth text;
  v_host text;
  v_site text := regexp_replace(coalesce(public.seo_url_host(p_site), ''), '^www\.', '');
begin
  if v_url = '' then
    return 'Give the address of the page to audit.';
  end if;
  if char_length(v_url) > 500 then
    return 'That address is too long.';
  end if;
  if v_url ~ '[[:space:][:cntrl:]]' then
    return 'The address must not contain spaces.';
  end if;
  if v_url !~* '^https?://' then
    return 'The address must start with https:// (or http://).';
  end if;
  v_auth := public.seo_url_host(v_url);
  if v_auth is null or v_auth = '' then
    return 'The address must name a website.';
  end if;
  if position('@' in v_auth) > 0 then
    return 'The address must not contain a user name or password.';
  end if;
  if position(':' in v_auth) > 0 or position('[' in v_auth) > 0 then
    return 'The address must not name a port or an IP address.';
  end if;
  v_host := regexp_replace(rtrim(v_auth, '.'), '^www\.', '');
  if v_host ~ '^[0-9.]+$' or v_host = 'localhost' or v_host ~ '\.(localhost|local|internal|lan|home|corp)$'
     or position('.' in v_host) = 0 then
    return 'The address must be a public website, not an IP address or a local name.';
  end if;
  if v_site = '' then
    return 'This client has no website address.';
  end if;
  if v_host <> v_site and right(v_host, char_length(v_site) + 1) <> '.' || v_site then
    return 'That page is not on the client''s website (' || v_site || ').';
  end if;
  return '';
end;
$$;

-- ---------------------------------------------------------------------------
-- 4. The panel's functions
-- ---------------------------------------------------------------------------
-- "Run SEO audit". A page audit needs p_target_url (a page on the client's site); the other
-- types audit the client's website. Returns the client's open audit if one is already
-- queued or running for the same type and URL (a second click does not run it twice).
create function public.request_seo_audit(p_client_id text, p_type text, p_target_url text default '')
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_client public.clients;
  v_row public.seo_audits;
  v_url text;
  v_problem text;
  v_uid uuid := auth.uid();
begin
  if not public.rbac_allowed('audits.run', 'request_seo_audit', left(coalesce(p_client_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can run an SEO audit');
  end if;
  if coalesce(p_type, '') not in ('full', 'page', 'geo', 'schema', 'local') then
    raise exception 'Choose one of the five audit types.' using errcode = '22023';
  end if;
  select * into v_client from public.clients where client_id = p_client_id;
  if not found then
    raise exception 'That client no longer exists.' using errcode = 'P0002';
  end if;
  if v_client.status <> 'active' then
    raise exception '% is paused. Reactivate it to run an SEO audit.', v_client.name using errcode = '55000';
  end if;
  v_url := case when p_type = 'page' then btrim(coalesce(p_target_url, '')) else v_client.website_url end;
  v_problem := public.seo_audit_url_problem(v_url, v_client.website_url);
  if v_problem <> '' then
    raise exception '%', v_problem using errcode = '22023';
  end if;
  select * into v_row from public.seo_audits
    where client_id = p_client_id and status in ('queued', 'running');
  if found then
    if v_row.type = p_type and v_row.target_url = v_url then
      return to_jsonb(v_row);
    end if;
    raise exception 'An SEO audit of % is already %. Wait for it to finish (or cancel it) before starting another.',
      v_client.name, v_row.status using errcode = '55000';
  end if;
  insert into public.seo_audits (client_id, type, target_url, run_by, run_by_email, message)
    values (p_client_id, p_type, v_url, v_uid, public.audit_actor_email(v_uid), 'Waiting for the SEO worker')
    returning * into v_row;
  return to_jsonb(v_row);
end;
$$;

-- Withdraw an audit the pipeline has not taken yet, or stop one that has run far longer than
-- any audit may (the worker is gone).
create function public.cancel_seo_audit(p_audit_id bigint) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_row public.seo_audits;
begin
  select * into v_row from public.seo_audits where audit_id = p_audit_id;
  if not found then
    raise exception 'That audit no longer exists.' using errcode = 'P0002';
  end if;
  if not public.rbac_allowed('audits.run', 'cancel_seo_audit', v_row.client_id) then
    return public.rbac_denial('Only admins and managers can cancel an SEO audit');
  end if;
  if v_row.status = 'queued' then
    update public.seo_audits
      set status = 'cancelled', message = 'Cancelled in the admin panel', finished_at = now(), updated_at = now()
      where audit_id = p_audit_id returning * into v_row;
  elsif v_row.status = 'running' and coalesce(v_row.started_at, v_row.created_at) < now() - interval '60 minutes' then
    update public.seo_audits
      set status = 'failed', message = 'Stopped in the admin panel', error = 'Stopped in the admin panel: it ran for over an hour.',
          finished_at = now(), updated_at = now()
      where audit_id = p_audit_id returning * into v_row;
  elsif v_row.status = 'running' then
    raise exception 'The SEO worker is running it; it can be stopped if it runs for over an hour.' using errcode = '55000';
  else
    raise exception 'It has already finished.' using errcode = '55000';
  end if;
  return to_jsonb(v_row);
end;
$$;

-- Ask for the PDF report of a completed audit (again). The pipeline makes it within seconds.
create function public.request_seo_audit_pdf(p_audit_id bigint) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_row public.seo_audits;
begin
  select * into v_row from public.seo_audits where audit_id = p_audit_id;
  if not found then
    raise exception 'That audit no longer exists.' using errcode = 'P0002';
  end if;
  if not public.rbac_allowed('audits.view', 'request_seo_audit_pdf', v_row.client_id) then
    return public.rbac_denial('You cannot see SEO audits');
  end if;
  if v_row.status <> 'completed' then
    raise exception 'A PDF can be made once the audit has completed.' using errcode = '55000';
  end if;
  if v_row.pdf_status not in ('queued', 'rendering') then
    update public.seo_audits
      set pdf_status = 'queued', pdf_error = '', pdf_requested_at = now(), updated_at = now()
      where audit_id = p_audit_id returning * into v_row;
  end if;
  return jsonb_build_object('audit_id', v_row.audit_id, 'pdf_status', v_row.pdf_status, 'pdf_path', v_row.pdf_path,
                            'pdf_error', v_row.pdf_error);
end;
$$;

-- The history list: every audit the user may see, with the client's name, filtered, sorted
-- and a page at a time. Big columns (findings, report, raw output) are left out.
--   p_sort: created_at, health_score, client, type, status, target_url, run_by
create function public.list_seo_audits(
  p_client_id text default '', p_type text default '', p_status text default '',
  p_from timestamptz default null, p_to timestamptz default null, p_q text default '',
  p_sort text default 'created_at', p_desc boolean default true, p_limit integer default 25, p_offset integer default 0)
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_limit integer := greatest(1, least(coalesce(p_limit, 25), 200));
  v_offset integer := greatest(0, coalesce(p_offset, 0));
  v_q text := '%' || replace(replace(replace(lower(btrim(coalesce(p_q, ''))), '\', '\\'), '%', '\%'), '_', '\_') || '%';
  v_total integer;
  v_rows jsonb;
begin
  if not public.my_permission('audits.view') then
    perform set_config('response.status', '403', true);
    return public.rbac_denial('You cannot see SEO audits');
  end if;
  with base as (
    select a.audit_id, a.client_id, c.name as client_name, a.type, a.target_url, a.status, a.message,
           a.health_score, a.score_label, a.findings_count, a.critical_count, a.cost, a.error,
           a.run_by_email, a.created_at, a.started_at, a.finished_at, a.pdf_status
      from public.seo_audits a join public.clients c using (client_id)
     where (coalesce(p_client_id, '') = '' or a.client_id = p_client_id)
       and (coalesce(p_type, '') = '' or a.type = p_type)
       and (coalesce(p_status, '') = '' or a.status = p_status)
       and (p_from is null or a.created_at >= p_from)
       and (p_to is null or a.created_at < p_to)
       and (btrim(coalesce(p_q, '')) = '' or lower(c.name) like v_q or lower(a.target_url) like v_q
            or lower(a.run_by_email) like v_q or a.client_id ilike v_q)
  ), sorted as (
    select base.*, row_number() over (order by
       case when not p_desc and p_sort = 'health_score' then health_score end asc nulls last,
       case when p_desc and p_sort = 'health_score' then health_score end desc nulls last,
       case when not p_desc and p_sort = 'client' then lower(client_name) end asc,
       case when p_desc and p_sort = 'client' then lower(client_name) end desc,
       case when not p_desc and p_sort = 'type' then type end asc,
       case when p_desc and p_sort = 'type' then type end desc,
       case when not p_desc and p_sort = 'status' then status end asc,
       case when p_desc and p_sort = 'status' then status end desc,
       case when not p_desc and p_sort = 'target_url' then lower(target_url) end asc,
       case when p_desc and p_sort = 'target_url' then lower(target_url) end desc,
       case when not p_desc and p_sort = 'run_by' then lower(run_by_email) end asc,
       case when p_desc and p_sort = 'run_by' then lower(run_by_email) end desc,
       case when not p_desc then created_at end asc,
       created_at desc, audit_id desc) as rn
      from base
  )
  select (select count(*) from base),
         coalesce((select jsonb_agg(to_jsonb(s) - 'rn' order by s.rn) from sorted s
                    where s.rn > v_offset and s.rn <= v_offset + v_limit), '[]'::jsonb)
    into v_total, v_rows;
  return jsonb_build_object('total', v_total, 'rows', v_rows, 'limit', v_limit, 'offset', v_offset);
end;
$$;

-- ---------------------------------------------------------------------------
-- 5. The pipeline's functions (service role only)
-- ---------------------------------------------------------------------------
-- Take the oldest queued audit (queued -> running), atomically. First: an audit left running
-- for over 90 minutes (no audit may take that long: the worker died) is closed as failed; an
-- audit queued for over 6 hours (no SEO worker is running) too; and a queued audit of a
-- client paused meanwhile.
create function public.claim_seo_audit(p_worker text default '') returns setof public.seo_audits
language plpgsql security definer set search_path = ''
as $$
declare
  v_id bigint;
begin
  update public.seo_audits
    set status = 'failed', message = 'The SEO worker stopped before it finished',
        error = 'The SEO worker stopped before it finished. Run the audit again.', finished_at = now(), updated_at = now()
    where status = 'running' and coalesce(started_at, created_at) < now() - interval '90 minutes';
  update public.seo_audits
    set status = 'failed', message = 'No SEO worker took it',
        error = 'No SEO worker took this audit within 6 hours. Check that the SEO worker is running, then run it again.',
        finished_at = now(), updated_at = now()
    where status = 'queued' and created_at < now() - interval '6 hours';
  update public.seo_audits a
    set status = 'failed', message = 'The client was paused',
        error = 'The client was paused before the audit started.', finished_at = now(), updated_at = now()
    from public.clients c
    where a.client_id = c.client_id and a.status = 'queued' and c.status <> 'active';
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

-- Take the oldest PDF request (queued -> rendering). A render left for 15 minutes is tried again.
create function public.claim_seo_audit_pdf(p_worker text default '') returns setof public.seo_audits
language plpgsql security definer set search_path = ''
as $$
declare
  v_id bigint;
begin
  update public.seo_audits
    set pdf_status = 'queued', updated_at = now()
    where pdf_status = 'rendering' and pdf_requested_at < now() - interval '15 minutes';
  select a.audit_id into v_id from public.seo_audits a
    where a.pdf_status = 'queued' and a.status = 'completed'
    order by a.pdf_requested_at nulls first
    limit 1
    for update of a skip locked;
  if v_id is null then
    return;
  end if;
  return query
    update public.seo_audits
      set pdf_status = 'rendering', pdf_requested_at = now(), updated_at = now(), worker = left(coalesce(p_worker, ''), 200)
      where audit_id = v_id
      returning *;
end;
$$;

-- Called by a pipeline when it starts: what it had running was cut off by the stop.
create function public.release_seo_audits(p_worker text) returns integer
language plpgsql security definer set search_path = ''
as $$
declare
  v_count integer;
begin
  if coalesce(p_worker, '') = '' then
    return 0;
  end if;
  update public.seo_audits
    set status = 'failed', message = 'The pipeline was restarted',
        error = 'The pipeline was restarted before the audit finished. Run it again.', finished_at = now(), updated_at = now()
    where status = 'running' and worker = p_worker;
  get diagnostics v_count = row_count;
  update public.seo_audits set pdf_status = 'queued', updated_at = now()
    where pdf_status = 'rendering' and worker = p_worker;
  return v_count;
end;
$$;

revoke execute on function public.request_seo_audit(text, text, text), public.cancel_seo_audit(bigint),
  public.request_seo_audit_pdf(bigint),
  public.list_seo_audits(text, text, text, timestamptz, timestamptz, text, text, boolean, integer, integer),
  public.claim_seo_audit(text), public.claim_seo_audit_pdf(text), public.release_seo_audits(text),
  public.seo_audit_url_problem(text, text), public.seo_url_host(text) from public, anon;
revoke execute on function public.claim_seo_audit(text), public.claim_seo_audit_pdf(text), public.release_seo_audits(text)
  from authenticated;
grant execute on function public.request_seo_audit(text, text, text), public.cancel_seo_audit(bigint),
  public.request_seo_audit_pdf(bigint),
  public.list_seo_audits(text, text, text, timestamptz, timestamptz, text, text, boolean, integer, integer),
  public.seo_audit_url_problem(text, text), public.seo_url_host(text) to authenticated;
grant execute on function public.claim_seo_audit(text), public.claim_seo_audit_pdf(text), public.release_seo_audits(text)
  to service_role;

-- ---------------------------------------------------------------------------
-- 6. The PDF reports: a private bucket, read with audits.view, written by the pipeline only
-- ---------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('seo-reports', 'seo-reports', false, 20971520, array['application/pdf'])
on conflict (id) do nothing;

create policy "audits.view reads seo audits" on storage.objects
  for select to authenticated using (bucket_id = 'seo-reports' and (select public.my_permission('audits.view')));
