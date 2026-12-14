-- Role and permission-based access control for the admin panel (TK-1530).
--
-- Kept light on purpose: one `role` column on team_members, one SQL function
-- has_permission(role, permission_key) that says what each role may do, and an audit log.
-- Every policy and every panel function asks the same question through my_permission(),
-- so the database is the gate for the panel and for direct API calls alike. The pipeline
-- (service role) bypasses RLS and is not affected; its key never reaches the panel.
--
-- Roles (team_members.role)
--   admin        everything: team members and roles, WordPress logins, delete clients
--   manager      add and edit clients (not logins), schedules and the calendar, review,
--                approve, reject and publish blogs, see and clear alerts
--   contributor  read clients and blogs, send a finished draft for review
--   viewer       read only: overview, calendar, clients, blog statuses and alerts
-- An existing 'member' becomes 'manager' (what a member could do before).
--
-- Permission keys          admin  manager  contributor  viewer
--   users.manage             x
--   credentials.manage       x
--   clients.read             x       x         x          x
--   clients.write            x       x
--   schedule.write           x       x
--   blogs.read               x       x         x          x
--   blogs.edit               x       x         x
--   blogs.review             x       x
--   blogs.publish            x       x
--   alerts.view              x       x                    x
--
-- Deactivating someone (team_members.active = false) takes their access away at once:
-- every check reads the row on each request, whatever session they still hold.
--
-- Audit: rbac_audit_log records every change to team_members (added, role changed,
-- deactivated, reactivated, removed; from the panel, the SQL editor or anywhere else)
-- and every refused call of a panel function (access_denied). A refused call answers
-- HTTP 403 without raising, so the log row is kept (PostgREST commits when the function
-- does not fail). Writes refused by Row Level Security on a table are not logged: the
-- statement fails and Postgres rolls it back.

-- ---------------------------------------------------------------------------
-- 1. The role column
-- ---------------------------------------------------------------------------
-- The two functions typed with the old enum go first; they are recreated below.
drop function public.add_team_member(text, public.team_role);
drop function public.set_team_member_role(uuid, public.team_role);

alter table public.team_members alter column role drop default;
alter table public.team_members alter column role type text
  using (case role::text when 'member' then 'manager' else role::text end);
alter table public.team_members
  alter column role set default 'viewer',
  add constraint team_members_role_valid check (role in ('admin', 'manager', 'contributor', 'viewer')),
  add column active boolean not null default true,
  add column deactivated_at timestamptz,
  add column deactivated_by uuid;
drop type public.team_role;

-- ---------------------------------------------------------------------------
-- 2. What each role may do
-- ---------------------------------------------------------------------------
create function public.permission_keys() returns text[]
language sql immutable set search_path = ''
as $$
  select array['users.manage', 'credentials.manage', 'clients.read', 'clients.write', 'schedule.write',
               'blogs.read', 'blogs.edit', 'blogs.review', 'blogs.publish', 'alerts.view'];
$$;

-- The one place the role -> permission mapping lives. Unknown role or key: false.
create function public.has_permission(p_role text, p_key text) returns boolean
language sql immutable set search_path = ''
as $$
  select coalesce(case p_role
    when 'admin' then p_key = any (public.permission_keys())
    when 'manager' then p_key in ('clients.read', 'clients.write', 'schedule.write', 'blogs.read', 'blogs.edit',
                                  'blogs.review', 'blogs.publish', 'alerts.view')
    when 'contributor' then p_key in ('clients.read', 'blogs.read', 'blogs.edit')
    when 'viewer' then p_key in ('clients.read', 'blogs.read', 'alerts.view')
    else false
  end, false);
$$;

-- Does the signed-in user (an active team member) have this permission?
create function public.my_permission(p_key text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select coalesce((select public.has_permission(m.role, p_key) from public.team_members m
                   where m.user_id = (select auth.uid()) and m.active), false);
$$;

-- The existing helpers now mean "active".
create or replace function public.is_team_member() returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (select 1 from public.team_members where user_id = (select auth.uid()) and active);
$$;

create or replace function public.is_team_admin() returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (select 1 from public.team_members where user_id = (select auth.uid()) and role = 'admin' and active);
$$;

create or replace function public.my_team_role() returns text
language sql stable security definer set search_path = ''
as $$
  select role from public.team_members where user_id = (select auth.uid()) and active;
$$;

-- For the panel: the signed-in user's role and permissions, to decide what to show.
-- (The checks themselves are in the policies and functions.) deactivated = on the
-- team list but switched off.
create function public.my_access() returns jsonb
language sql stable security definer set search_path = ''
as $$
  select coalesce(
    (select jsonb_build_object(
       'role', case when m.active then m.role end,
       'deactivated', not m.active,
       'permissions', case when m.active then
         (select coalesce(jsonb_agg(k order by k), '[]'::jsonb) from unnest(public.permission_keys()) k
          where public.has_permission(m.role, k)) else '[]'::jsonb end)
     from public.team_members m where m.user_id = (select auth.uid())),
    jsonb_build_object('role', null, 'deactivated', false, 'permissions', '[]'::jsonb));
$$;

-- ---------------------------------------------------------------------------
-- 3. Audit log
-- ---------------------------------------------------------------------------
create table public.rbac_audit_log (
  id             bigint generated always as identity primary key,
  at             timestamptz not null default now(),
  actor_id       uuid,                                  -- null: SQL editor, dashboard or pipeline
  actor_email    text not null default '' check (char_length(actor_email) <= 320),
  action         text not null check (action in ('member_added', 'role_changed', 'deactivated', 'reactivated',
                                                 'removed', 'access_denied')),
  target_user_id uuid,
  target_email   text not null default '' check (char_length(target_email) <= 320),
  old_role       text,
  new_role       text,
  permission     text,                                  -- access_denied: the permission that was missing
  attempted      text not null default '' check (char_length(attempted) <= 200),   -- access_denied: what was tried
  target_ref     text not null default '' check (char_length(target_ref) <= 300)   -- access_denied: on what
);
create index rbac_audit_log_at_idx on public.rbac_audit_log (at desc, id desc);
create index rbac_audit_log_denied_idx on public.rbac_audit_log (actor_id, at desc) where action = 'access_denied';

alter table public.rbac_audit_log enable row level security;
revoke all on table public.rbac_audit_log from anon, authenticated, public;
grant select on table public.rbac_audit_log to authenticated;
grant all on table public.rbac_audit_log to service_role;
create policy "admins read the access log" on public.rbac_audit_log
  for select to authenticated using ((select public.my_permission('users.manage')));
-- No write policy: rows come from the trigger and functions below (and the service role).

create function public.audit_actor_email(p_uid uuid) returns text
language sql stable security definer set search_path = ''
as $$
  select coalesce((select left(email, 320) from auth.users where id = p_uid), '');
$$;

-- Every change to the team list, however it was made.
create function public.team_members_audit() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_email text := public.audit_actor_email(auth.uid());
begin
  if tg_op = 'INSERT' then
    insert into public.rbac_audit_log (actor_id, actor_email, action, target_user_id, target_email, new_role)
      values (v_uid, v_email, 'member_added', new.user_id, new.email, new.role);
    if not new.active then
      insert into public.rbac_audit_log (actor_id, actor_email, action, target_user_id, target_email, old_role, new_role)
        values (v_uid, v_email, 'deactivated', new.user_id, new.email, new.role, new.role);
    end if;
  elsif tg_op = 'DELETE' then
    insert into public.rbac_audit_log (actor_id, actor_email, action, target_user_id, target_email, old_role)
      values (v_uid, v_email, 'removed', old.user_id, old.email, old.role);
  else
    if new.role is distinct from old.role then
      insert into public.rbac_audit_log (actor_id, actor_email, action, target_user_id, target_email, old_role, new_role)
        values (v_uid, v_email, 'role_changed', new.user_id, new.email, old.role, new.role);
    end if;
    if new.active is distinct from old.active then
      insert into public.rbac_audit_log (actor_id, actor_email, action, target_user_id, target_email, old_role, new_role)
        values (v_uid, v_email, case when new.active then 'reactivated' else 'deactivated' end,
                new.user_id, new.email, new.role, new.role);
    end if;
  end if;
  return null;
end;
$$;

create trigger team_members_audit
  after insert or update or delete on public.team_members
  for each row execute function public.team_members_audit();

-- For the panel functions: true when the signed-in user has the permission. Otherwise the
-- attempt is logged (once a minute per user, action and target, so retries do not flood
-- the log), the HTTP answer becomes 403, and false comes back: the caller then returns
-- rbac_denial() instead of raising, so the log row is committed.
create function public.rbac_allowed(p_key text, p_action text, p_target text default '') returns boolean
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_target text := left(coalesce(p_target, ''), 300);
begin
  if public.my_permission(p_key) then
    return true;
  end if;
  if not exists (select 1 from public.rbac_audit_log
                 where action = 'access_denied' and actor_id is not distinct from v_uid and permission = p_key
                   and attempted = left(p_action, 200) and target_ref = v_target and at > now() - interval '1 minute') then
    insert into public.rbac_audit_log (actor_id, actor_email, action, permission, attempted, target_ref)
      values (v_uid, public.audit_actor_email(v_uid), 'access_denied', p_key, left(p_action, 200), v_target);
  end if;
  perform set_config('response.status', '403', true);
  return false;
end;
$$;

-- The body of a refused call, shaped like a PostgREST error (supabase-js reads it as one).
create function public.rbac_denial(p_message text) returns jsonb
language sql immutable set search_path = ''
as $$
  select jsonb_build_object('code', '42501', 'message', p_message, 'details', null,
                            'hint', 'Ask an admin to change your role.');
$$;

-- ---------------------------------------------------------------------------
-- 4. Team management (users.manage). The last active admin cannot be demoted,
--    deactivated or removed, by themselves or anyone.
-- ---------------------------------------------------------------------------
create or replace function public.keep_one_admin() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if old.role = 'admin' and old.active
     and (tg_op = 'DELETE' or new.role <> 'admin' or not new.active) then
    -- Serialise changes that take an admin away (issue #27): see registry_hardening.
    perform pg_advisory_xact_lock(hashtext('public.team_members:admins'));
    if not exists (select 1 from public.team_members
                   where role = 'admin' and active and user_id <> old.user_id) then
      raise exception 'The team needs at least one active admin' using errcode = '23514';
    end if;
  end if;
  return coalesce(new, old);
end;
$$;

create function public.check_team_role(p_role text) returns void
language plpgsql immutable set search_path = ''
as $$
begin
  if p_role is null or p_role not in ('admin', 'manager', 'contributor', 'viewer') then
    raise exception 'Unknown role %: use admin, manager, contributor or viewer', coalesce(p_role, '(none)')
      using errcode = '22023';
  end if;
end;
$$;

-- An admin adds a teammate who already has a Supabase account (invited from the dashboard
-- or by the team-invite Edge Function). Adding someone already listed changes their role
-- and switches them back on.
create function public.add_team_member(p_email text, p_role text default 'viewer') returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user auth.users%rowtype;
  v_row public.team_members;
begin
  if not public.rbac_allowed('users.manage', 'add_team_member', lower(btrim(coalesce(p_email, '')))) then
    return public.rbac_denial('Only admins can add team members');
  end if;
  perform public.check_team_role(p_role);
  select * into v_user from auth.users where lower(email) = lower(btrim(p_email)) limit 1;
  if not found then
    raise exception 'No account for % yet. Invite them first, then add them here.', btrim(p_email)
      using errcode = 'P0002';
  end if;
  insert into public.team_members (user_id, email, role, added_by)
  values (v_user.id, lower(v_user.email), p_role, auth.uid())
  on conflict (user_id) do update
    set role = excluded.role, email = excluded.email, active = true, deactivated_at = null, deactivated_by = null
  returning * into v_row;
  return jsonb_build_object('user_id', v_row.user_id, 'email', v_row.email, 'role', v_row.role, 'active', v_row.active);
end;
$$;

create function public.set_team_member_role(p_user_id uuid, p_role text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_row public.team_members;
begin
  if not public.rbac_allowed('users.manage', 'set_team_member_role', coalesce(p_user_id::text, '')) then
    return public.rbac_denial('Only admins can change roles');
  end if;
  perform public.check_team_role(p_role);
  update public.team_members set role = p_role where user_id = p_user_id returning * into v_row;
  if not found then
    raise exception 'That person is not on the team' using errcode = 'P0002';
  end if;
  return jsonb_build_object('user_id', v_row.user_id, 'email', v_row.email, 'role', v_row.role, 'active', v_row.active);
end;
$$;

-- Switch someone off (or back on) without removing them: they keep their row and history.
create function public.set_team_member_active(p_user_id uuid, p_active boolean) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_row public.team_members;
begin
  if not public.rbac_allowed('users.manage', 'set_team_member_active', coalesce(p_user_id::text, '')) then
    return public.rbac_denial('Only admins can deactivate or reactivate team members');
  end if;
  if p_active is null then
    raise exception 'Say whether the member is active' using errcode = '22023';
  end if;
  update public.team_members
     set active = p_active,
         deactivated_at = case when p_active then null when active then now() else deactivated_at end,
         deactivated_by = case when p_active then null when active then auth.uid() else deactivated_by end
   where user_id = p_user_id
  returning * into v_row;
  if not found then
    raise exception 'That person is not on the team' using errcode = 'P0002';
  end if;
  return jsonb_build_object('user_id', v_row.user_id, 'email', v_row.email, 'role', v_row.role, 'active', v_row.active);
end;
$$;

-- The old signature returned void; the new one says whether a row went.
drop function public.remove_team_member(uuid);
create function public.remove_team_member(p_user_id uuid) returns jsonb
language plpgsql security definer set search_path = ''
as $$
begin
  if not public.rbac_allowed('users.manage', 'remove_team_member', coalesce(p_user_id::text, '')) then
    return public.rbac_denial('Only admins can remove team members');
  end if;
  delete from public.team_members where user_id = p_user_id;
  return jsonb_build_object('removed', found);
end;
$$;

-- The team page: everyone on the list, with their last sign-in. Admins only.
create function public.team_member_list()
returns table (user_id uuid, email text, role text, active boolean, created_at timestamptz,
               added_by_email text, deactivated_at timestamptz, last_sign_in_at timestamptz)
language plpgsql stable security definer set search_path = ''
as $$
begin
  if not public.my_permission('users.manage') then
    raise exception 'Only admins can see the team list' using errcode = 'insufficient_privilege';
  end if;
  return query
    select m.user_id, m.email, m.role, m.active, m.created_at,
           coalesce(a.email, ''), m.deactivated_at, u.last_sign_in_at
    from public.team_members m
    left join auth.users u on u.id = m.user_id
    left join auth.users a on a.id = m.added_by
    order by m.created_at, m.email;
end;
$$;

-- ---------------------------------------------------------------------------
-- 5. Policies: each asks for the permission it needs
-- ---------------------------------------------------------------------------
drop policy "team reads team" on public.team_members;
create policy "members read themselves, admins everyone" on public.team_members
  for select to authenticated
  using (user_id = (select auth.uid()) or (select public.my_permission('users.manage')));

drop policy "team reads clients" on public.clients;
drop policy "team adds clients" on public.clients;
drop policy "team edits clients" on public.clients;
create policy "clients.read reads clients" on public.clients
  for select to authenticated using ((select public.my_permission('clients.read')));
create policy "clients.write adds clients" on public.clients
  for insert to authenticated with check ((select public.my_permission('clients.write')));
create policy "clients.write edits clients" on public.clients
  for update to authenticated
  using ((select public.my_permission('clients.write'))) with check ((select public.my_permission('clients.write')));
-- "admins delete clients" stays: is_team_admin() now means an active admin.

drop policy "team reads blogs" on public.blogs;
create policy "blogs.read reads blogs" on public.blogs
  for select to authenticated using ((select public.my_permission('blogs.read')));

drop policy "team reads client logos" on storage.objects;
drop policy "team uploads client logos" on storage.objects;
drop policy "team deletes unused client logos, admins any" on storage.objects;
create policy "clients.read reads client logos" on storage.objects
  for select to authenticated using (bucket_id = 'client-logos' and (select public.my_permission('clients.read')));
create policy "clients.write uploads client logos" on storage.objects
  for insert to authenticated with check (bucket_id = 'client-logos' and (select public.my_permission('clients.write')));
create policy "clients.write deletes unused client logos, admins any" on storage.objects
  for delete to authenticated using (
    bucket_id = 'client-logos'
    and (select public.my_permission('clients.write'))
    and ((select public.is_team_admin())
         or not exists (select 1 from public.clients c where c.logo_path = storage.objects.name))
  );
-- "admins replace client logos" stays.

drop policy "team reads schedules" on public.client_schedules;
drop policy "team adds schedules" on public.client_schedules;
drop policy "team edits schedules" on public.client_schedules;
create policy "clients.read reads schedules" on public.client_schedules
  for select to authenticated using ((select public.my_permission('clients.read')));
create policy "schedule.write adds schedules" on public.client_schedules
  for insert to authenticated with check ((select public.my_permission('schedule.write')));
create policy "schedule.write edits schedules" on public.client_schedules
  for update to authenticated
  using ((select public.my_permission('schedule.write'))) with check ((select public.my_permission('schedule.write')));
-- "admins delete schedules" stays.

drop policy "team reads slots" on public.schedule_slots;
create policy "clients.read reads slots" on public.schedule_slots
  for select to authenticated using ((select public.my_permission('clients.read')));

drop policy "team reads site profiles" on public.site_profiles;
drop policy "team reads topic plans" on public.topic_plans;
create policy "clients.read reads site profiles" on public.site_profiles
  for select to authenticated using ((select public.my_permission('clients.read')));
create policy "clients.read reads topic plans" on public.topic_plans
  for select to authenticated using ((select public.my_permission('clients.read')));

drop policy "team reads the status flow" on public.blog_status_transitions;
drop policy "team reads status history" on public.blog_status_history;
create policy "blogs.read reads the status flow" on public.blog_status_transitions
  for select to authenticated using ((select public.my_permission('blogs.read')));
create policy "blogs.read reads status history" on public.blog_status_history
  for select to authenticated using ((select public.my_permission('blogs.read')));

drop policy "team reads link pools" on public.client_link_pools;
create policy "clients.read reads link pools" on public.client_link_pools
  for select to authenticated using ((select public.my_permission('clients.read')));

-- WordPress logins: admins only (the secret itself was never readable).
drop policy "team reads wordpress logins" on public.client_wordpress;
create policy "credentials.manage reads wordpress logins" on public.client_wordpress
  for select to authenticated using ((select public.my_permission('credentials.manage')));

drop policy "team reads wordpress deliveries" on public.wordpress_deliveries;
create policy "blogs.read reads wordpress deliveries" on public.wordpress_deliveries
  for select to authenticated using ((select public.my_permission('blogs.read')));

drop policy "team reads notifications" on public.notifications;
create policy "alerts.view reads notifications" on public.notifications
  for select to authenticated using ((select public.my_permission('alerts.view')));

-- Whether a client has a WordPress login, for everyone who reads clients (where approved
-- blogs go), without the login itself.
create function public.client_has_wordpress_login(p_client_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select public.my_permission('clients.read')
     and exists (select 1 from public.client_wordpress where client_id = p_client_id);
$$;

-- ---------------------------------------------------------------------------
-- 6. Blog status: each editorial move needs its permission
-- ---------------------------------------------------------------------------
alter table public.blog_status_transitions
  add column permission text check (permission is null or permission in ('blogs.edit', 'blogs.review', 'blogs.publish'));
-- A finished draft can now be sent for review from the panel (contributors and up).
update public.blog_status_transitions set by_team = true where from_status = 'draft' and to_status = 'in_review';
update public.blog_status_transitions set permission = case
    when from_status = 'draft' and to_status = 'in_review' then 'blogs.edit'
    when from_status = 'in_review' and to_status in ('approved', 'rejected') then 'blogs.review'
    when from_status = 'approved' and to_status = 'in_review' then 'blogs.review'
    when to_status in ('scheduled', 'published') or (from_status = 'scheduled' and to_status = 'approved') then 'blogs.publish'
  end
  where by_team;

-- The shortest allowed chain of steps from one status to another (see move_blog_status).
-- p_team: only the panel's moves; p_perms: only the moves the signed-in user may make.
create function public.blog_status_path(p_from text, p_to text, p_team boolean, p_perms boolean) returns text[]
language sql stable security definer set search_path = ''
as $$
  with recursive walk(status, path) as (
    select p_from, array[]::text[]
    union all
    select t.to_status, w.path || t.to_status
    from walk w
    join public.blog_status_transitions t on t.from_status = w.status
    where cardinality(w.path) < 4
      and t.to_status <> p_from and not (t.to_status = any (w.path))
      and (not p_team or (t.by_team and (not p_perms or public.my_permission(t.permission))))
      -- A chain only passes through the pipeline's own working states, or through
      -- approved on the way to published: never through an editorial decision such
      -- as in_review or rejected (so rejected -> published stays blocked).
      and (cardinality(w.path) = 0 or w.status in ('generating', 'draft')
           or (w.status = 'approved' and p_to = 'published'))
  )
  select path from walk where status = p_to order by cardinality(path) limit 1;
$$;

create or replace function public.move_blog_status(
  p_blog_id text,
  p_status text,
  p_note text default '',
  p_live_url text default null,
  p_scheduled_for timestamptz default null,
  p_flag text default null,
  p_error text default null,
  p_by text default null
) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_team boolean := v_uid is not null;
  v_by text;
  v_blog public.blogs%rowtype;
  v_path text[];
  v_any text[];
  v_from text;
  v_prev text;
  v_step text;
  v_perm text;
  v_url text;
  v_change text;
begin
  if v_team then
    if not public.rbac_allowed('blogs.read', 'move_blog_status', p_blog_id) then
      return public.rbac_denial('only team members can change a blog''s status');
    end if;
    select 'panel:' || coalesce(email, v_uid::text) into v_by from auth.users where id = v_uid;
    v_by := coalesce(v_by, 'panel:' || v_uid::text);
  else
    v_by := left(coalesce(nullif(trim(p_by), ''), 'pipeline'), 200);
  end if;

  if p_status not in ('created', 'generating', 'draft', 'in_review', 'approved', 'scheduled', 'published', 'rejected', 'failed') then
    raise exception 'not a blog status: %', p_status using errcode = 'check_violation';
  end if;
  if p_flag is not null and p_flag not in ('', 'needs_review', 'expired') then
    raise exception 'not a review flag: %', p_flag using errcode = 'check_violation';
  end if;

  select * into v_blog from public.blogs where blog_id = p_blog_id for update;
  if not found then
    raise exception 'blog % not found', p_blog_id using errcode = 'no_data_found';
  end if;
  v_from := v_blog.status;

  if v_from = p_status then
    v_path := array[]::text[];
  else
    v_path := public.blog_status_path(v_from, p_status, v_team, v_team);
    if v_path is null and v_team then
      -- A move the panel can make, but not with this role: log it and answer 403.
      v_any := public.blog_status_path(v_from, p_status, true, false);
      if v_any is not null then
        v_prev := v_from;
        foreach v_step in array v_any loop
          select permission into v_perm from public.blog_status_transitions
           where from_status = v_prev and to_status = v_step;
          if not public.rbac_allowed(v_perm, 'move_blog_status', p_blog_id || ': ' || v_from || ' -> ' || p_status) then
            return public.rbac_denial(format('your role cannot move a blog from %s to %s', v_from, p_status));
          end if;
          v_prev := v_step;
        end loop;
      end if;
    end if;
    if v_path is null then
      raise exception 'blog status cannot go from % to %', v_from, p_status using errcode = 'check_violation';
    end if;
  end if;

  v_url := coalesce(nullif(trim(p_live_url), ''), v_blog.published_url);
  if p_status = 'published' and (v_url is null or v_url !~ '^https?://[^\s]+$' or char_length(v_url) > 1000) then
    raise exception 'a published blog needs its live URL (http or https)' using errcode = 'check_violation';
  end if;
  if p_status = 'scheduled' and p_scheduled_for is null and (v_from <> 'scheduled' or v_blog.scheduled_for is null) then
    raise exception 'a scheduled blog needs the date and time it goes live' using errcode = 'check_violation';
  end if;
  if v_from = p_status and not (
      (p_status = 'published' and p_live_url is not null)
      or (p_status = 'scheduled' and p_scheduled_for is not null)
      or (p_status = 'in_review' and p_flag is not null)
      or (p_status = 'failed' and p_error is not null)) then
    -- nothing to change
    return jsonb_build_object('blog_id', p_blog_id, 'from', v_from, 'to', p_status, 'steps', '[]'::jsonb);
  end if;
  if v_team and v_from = p_status and p_status in ('published', 'scheduled')
     and not public.rbac_allowed('blogs.publish', 'move_blog_status', p_blog_id || ': correct ' || p_status) then
    return public.rbac_denial('your role cannot change the live URL or the scheduled time');
  end if;
  if v_team and v_from = p_status and p_status not in ('published', 'scheduled') then
    raise exception 'the team can only correct the live URL or the scheduled time without a status change'
      using errcode = 'insufficient_privilege';
  end if;

  perform set_config('app.blog_status_move', 'on', true);
  foreach v_step in array v_path loop
    insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
      values (p_blog_id, v_from, v_step, v_by, left(coalesce(p_note, ''), 1000));
    v_from := v_step;
  end loop;

  update public.blogs set
    status = p_status,
    status_changed_at = case when cardinality(v_path) > 0 then now() else status_changed_at end,
    status_changed_by = case when cardinality(v_path) > 0 then v_by else status_changed_by end,
    published_url = case when p_status = 'published' then v_url else published_url end,
    published_at  = case when p_status = 'published' and cardinality(v_path) > 0 then now() else published_at end,
    scheduled_for = case when p_status = 'scheduled' then coalesce(p_scheduled_for, scheduled_for)
                         when p_status = 'approved' then null else scheduled_for end,
    review_flag   = case when p_status = 'in_review' then coalesce(p_flag, case when cardinality(v_path) > 0 then '' else review_flag end)
                         else '' end,
    last_error    = case when p_status = 'failed' then left(coalesce(p_error, last_error), 2000)
                         when 'generating' = any (v_path) then '' else last_error end
  where blog_id = p_blog_id;
  perform set_config('app.blog_status_move', 'off', true);

  -- Same status, but a field the history should show changed: one row, from = to.
  if cardinality(v_path) = 0 then
    v_change := case
      when p_status = 'published' and v_url is distinct from v_blog.published_url then 'live URL changed to ' || v_url
      when p_status = 'scheduled' and p_scheduled_for is distinct from v_blog.scheduled_for
        then 'scheduled time changed to ' || to_char(p_scheduled_for at time zone 'UTC', 'YYYY-MM-DD HH24:MI') || ' UTC'
      when p_status = 'in_review' and p_flag is distinct from v_blog.review_flag
        then case p_flag when 'needs_review' then 'flagged: needs review (quality gate)'
                         when 'expired' then 'flagged: approval expired'
                         else 'review flag cleared' end
      when p_status = 'failed' and left(p_error, 2000) is distinct from v_blog.last_error then 'error: ' || p_error
    end;
    if v_change is not null then
      insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
        values (p_blog_id, p_status, p_status, v_by,
                left(case when coalesce(p_note, '') = '' then v_change else v_change || ' (' || p_note || ')' end, 1000));
    end if;
  end if;

  return jsonb_build_object('blog_id', p_blog_id, 'from', v_blog.status, 'to', p_status, 'steps', to_jsonb(v_path));
end
$$;

-- ---------------------------------------------------------------------------
-- 7. Content calendar: schedule.write
-- ---------------------------------------------------------------------------
create or replace function public.calendar_actor() returns text
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_by text;
begin
  if v_uid is null or not public.my_permission('schedule.write') then
    raise exception 'only team members who manage schedules can change the content calendar' using errcode = 'insufficient_privilege';
  end if;
  select 'panel:' || coalesce(email, v_uid::text) into v_by from auth.users where id = v_uid;
  return left(coalesce(v_by, 'panel:' || v_uid::text), 200);
end
$$;

create or replace function public.calendar_move_slot(p_slot_id bigint, p_planned_at timestamptz) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text;
  v_slot public.schedule_slots%rowtype;
begin
  if not public.rbac_allowed('schedule.write', 'calendar_move_slot', coalesce(p_slot_id::text, '')) then
    return public.rbac_denial('Calendar: your role cannot change the content calendar.');
  end if;
  v_by := public.calendar_actor();
  v_slot := public.calendar_open_slot(p_slot_id);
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

create or replace function public.calendar_set_topic(p_slot_id bigint, p_plan_id text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text;
  v_slot public.schedule_slots%rowtype;
  v_plan public.topic_plans%rowtype;
  v_other timestamptz;
begin
  if not public.rbac_allowed('schedule.write', 'calendar_set_topic', coalesce(p_slot_id::text, '')) then
    return public.rbac_denial('Calendar: your role cannot change the content calendar.');
  end if;
  v_by := public.calendar_actor();
  v_slot := public.calendar_open_slot(p_slot_id);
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

create or replace function public.calendar_swap_topics(p_slot_a bigint, p_slot_b bigint) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text;
  v_a public.schedule_slots%rowtype;
  v_b public.schedule_slots%rowtype;
begin
  if not public.rbac_allowed('schedule.write', 'calendar_swap_topics',
                             coalesce(p_slot_a::text, '') || ', ' || coalesce(p_slot_b::text, '')) then
    return public.rbac_denial('Calendar: your role cannot change the content calendar.');
  end if;
  v_by := public.calendar_actor();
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

-- ---------------------------------------------------------------------------
-- 8. WordPress logins: credentials.manage (admins)
-- ---------------------------------------------------------------------------
create or replace function public.set_client_wordpress(
  p_client_id text, p_site_url text, p_username text, p_app_password text default null
) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_by text;
  v_row public.client_wordpress%rowtype;
  v_platform text;
  v_url text := public.normalize_wordpress_url(p_site_url);
  v_user text := btrim(coalesce(p_username, ''));
  v_pw text := regexp_replace(coalesce(p_app_password, ''), '\s', '', 'g');
  v_secret uuid;
  v_changed boolean;
  v_exists boolean;
begin
  if not public.rbac_allowed('credentials.manage', 'set_client_wordpress', coalesce(p_client_id, '')) then
    return public.rbac_denial('only admins can set a WordPress login');
  end if;
  select platform::text into v_platform from public.clients where client_id = p_client_id;
  if not found then
    raise exception 'client % not found', p_client_id using errcode = 'no_data_found';
  end if;
  if v_platform <> 'wordpress' then
    raise exception 'WordPress login: only a client whose platform is WordPress can have one' using errcode = 'check_violation';
  end if;
  if v_url !~ '^https://' then
    raise exception 'WordPress login: the site URL must start with https:// (the password is never sent over plain http)'
      using errcode = 'check_violation';
  end if;
  if v_user = '' or char_length(v_user) > 200 then
    raise exception 'WordPress login: enter the WordPress user name' using errcode = 'check_violation';
  end if;
  select * into v_row from public.client_wordpress where client_id = p_client_id for update;
  v_exists := found;   -- FOUND is reset by the next SELECT
  if v_pw = '' and not v_exists then
    raise exception 'WordPress login: enter the application password' using errcode = 'check_violation';
  end if;
  if v_pw <> '' and v_pw !~ '^[A-Za-z0-9]{16,128}$' then
    raise exception 'WordPress login: that is not an application password (Users > Profile > Application Passwords in WordPress: 24 letters and digits)'
      using errcode = 'check_violation';
  end if;
  select 'panel:' || coalesce(email, auth.uid()::text) into v_by from auth.users where id = auth.uid();
  v_by := left(coalesce(v_by, 'panel:' || auth.uid()::text), 200);

  if v_exists then
    v_changed := v_pw <> '' or v_url <> v_row.site_url or v_user <> v_row.username;
    if v_pw <> '' then
      perform vault.update_secret(v_row.secret_id, v_pw);
    end if;
    update public.client_wordpress set
      site_url = v_url, username = v_user,
      set_at = case when v_pw <> '' then now() else set_at end,
      set_by = case when v_changed then v_by else set_by end,
      -- A changed login has not been tested yet.
      tested_at = case when v_changed then null else tested_at end,
      test_ok = case when v_changed then null else test_ok end,
      test_message = case when v_changed then '' else test_message end,
      updated_at = now()
    where client_id = p_client_id;
  else
    v_secret := vault.create_secret(v_pw, 'wordpress_app_password:' || p_client_id,
                                    'WordPress application password of client ' || p_client_id || ' (TK-1527)');
    insert into public.client_wordpress (client_id, site_url, username, secret_id, set_by)
      values (p_client_id, v_url, v_user, v_secret, v_by);
  end if;
  return jsonb_build_object('client_id', p_client_id, 'site_url', v_url, 'username', v_user);
end;
$$;

drop function public.remove_client_wordpress(text);
create function public.remove_client_wordpress(p_client_id text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
begin
  if not public.rbac_allowed('credentials.manage', 'remove_client_wordpress', coalesce(p_client_id, '')) then
    return public.rbac_denial('only admins can remove a WordPress login');
  end if;
  delete from public.client_wordpress where client_id = p_client_id;
  return jsonb_build_object('removed', found);
end;
$$;

-- ---------------------------------------------------------------------------
-- 9. Alerts: reading needs alerts.view, clearing (mark read) clients.write
-- ---------------------------------------------------------------------------
drop function public.mark_notifications_read(bigint[], text);
create function public.mark_notifications_read(p_ids bigint[] default null, p_client_id text default null)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_by text;
  v_n integer;
begin
  if not public.rbac_allowed('clients.write', 'mark_notifications_read', coalesce(p_client_id, '')) then
    return public.rbac_denial('your role cannot mark alerts read');
  end if;
  select 'panel:' || coalesce(email, v_uid::text) into v_by from auth.users where id = v_uid;
  update public.notifications
     set read_at = now(), read_by = left(coalesce(v_by, 'panel:' || v_uid::text), 200)
   where read_at is null
     and (p_ids is null or id = any (p_ids))
     and (p_client_id is null or client_id = p_client_id);
  get diagnostics v_n = row_count;
  return jsonb_build_object('marked', v_n);
end
$$;

-- ---------------------------------------------------------------------------
-- 10. Who may call what
-- ---------------------------------------------------------------------------
-- Supabase grants new functions to anon and authenticated; CREATE OR REPLACE keeps the
-- old grants. Restate everything this migration touched.
revoke execute on function
  public.permission_keys(), public.has_permission(text, text), public.my_permission(text), public.my_access(),
  public.is_team_member(), public.is_team_admin(), public.my_team_role(),
  public.audit_actor_email(uuid), public.team_members_audit(), public.rbac_allowed(text, text, text),
  public.rbac_denial(text), public.keep_one_admin(), public.check_team_role(text),
  public.add_team_member(text, text), public.set_team_member_role(uuid, text),
  public.set_team_member_active(uuid, boolean), public.remove_team_member(uuid), public.team_member_list(),
  public.client_has_wordpress_login(text), public.blog_status_path(text, text, boolean, boolean),
  public.move_blog_status(text, text, text, text, timestamptz, text, text, text),
  public.calendar_actor(), public.calendar_move_slot(bigint, timestamptz), public.calendar_set_topic(bigint, text),
  public.calendar_swap_topics(bigint, bigint),
  public.set_client_wordpress(text, text, text, text), public.remove_client_wordpress(text),
  public.mark_notifications_read(bigint[], text)
from public, anon;
-- Internal helpers: never called through the API.
revoke execute on function
  public.audit_actor_email(uuid), public.team_members_audit(), public.rbac_allowed(text, text, text),
  public.rbac_denial(text), public.keep_one_admin(), public.check_team_role(text),
  public.blog_status_path(text, text, boolean, boolean), public.calendar_actor()
from authenticated;
grant execute on function
  public.permission_keys(), public.has_permission(text, text), public.my_permission(text), public.my_access(),
  public.is_team_member(), public.is_team_admin(), public.my_team_role(),
  public.add_team_member(text, text), public.set_team_member_role(uuid, text),
  public.set_team_member_active(uuid, boolean), public.remove_team_member(uuid), public.team_member_list(),
  public.client_has_wordpress_login(text),
  public.move_blog_status(text, text, text, text, timestamptz, text, text, text),
  public.calendar_move_slot(bigint, timestamptz), public.calendar_set_topic(bigint, text),
  public.calendar_swap_topics(bigint, bigint),
  public.set_client_wordpress(text, text, text, text), public.remove_client_wordpress(text),
  public.mark_notifications_read(bigint[], text)
to authenticated;
grant execute on function public.move_blog_status(text, text, text, text, timestamptz, text, text, text),
  public.has_permission(text, text) to service_role;
