-- Delete a client together with everything the panel and pipeline keep for it.
--
-- A plain delete on public.clients stays refused while the client has blogs or topic plans
-- (both reference clients ON DELETE RESTRICT), so one click can never wipe a client's
-- history. delete_client_fully() is the deliberate way: admins only, the client must be
-- paused first (so no run or schedule is working on it), and the caller must type the
-- client's exact name. In one transaction it deletes the blogs (their status history and
-- WordPress deliveries cascade), the topic plans, then the client (site profile, schedule,
-- calendar slots, link pool, WordPress login and alerts cascade). It never touches a post
-- already on a WordPress site or a row in the Google Sheet.
--
-- The delete is written to rbac_audit_log as 'client_deleted': target_ref names the
-- client, attempted says how many blogs and topic plans went with it.

alter table public.rbac_audit_log drop constraint rbac_audit_log_action_check;
alter table public.rbac_audit_log add constraint rbac_audit_log_action_check
  check (action in ('member_added', 'role_changed', 'deactivated', 'reactivated', 'removed', 'access_denied',
                    'client_deleted'));

create function public.delete_client_fully(p_client_id text, p_confirm_name text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_client public.clients;
  v_blogs integer;
  v_plans integer;
  v_uid uuid := auth.uid();
begin
  -- users.manage is the admin-only permission; a refusal is logged and answers 403.
  if not public.rbac_allowed('users.manage', 'delete_client_fully', left(coalesce(p_client_id, ''), 300)) then
    return public.rbac_denial('Only admins can delete a client');
  end if;
  -- Locked: the pipeline cannot add a blog or plan for this client until we are done.
  select * into v_client from public.clients where client_id = p_client_id for update;
  if not found then
    raise exception 'That client no longer exists.' using errcode = 'P0002';
  end if;
  if v_client.status <> 'paused' then
    raise exception 'Pause % first, so nothing is generated for it while it is deleted.', v_client.name
      using errcode = '55000';
  end if;
  if btrim(coalesce(p_confirm_name, '')) <> btrim(v_client.name) then
    raise exception 'The name you typed does not match %. Nothing was deleted.', v_client.name
      using errcode = '22023';
  end if;

  delete from public.blogs where client_id = p_client_id;
  get diagnostics v_blogs = row_count;
  delete from public.topic_plans where client_id = p_client_id;
  get diagnostics v_plans = row_count;
  delete from public.clients where client_id = p_client_id;

  insert into public.rbac_audit_log (actor_id, actor_email, action, attempted, target_ref)
    values (v_uid, public.audit_actor_email(v_uid), 'client_deleted',
            format('%s blog(s), %s topic plan(s)', v_blogs, v_plans),
            left(v_client.client_id || ' ' || v_client.name, 300));

  return jsonb_build_object('client_id', v_client.client_id, 'name', v_client.name, 'blogs', v_blogs,
                            'topic_plans', v_plans, 'logo_path', v_client.logo_path);
end;
$$;

revoke execute on function public.delete_client_fully(text, text) from public, anon;
grant execute on function public.delete_client_fully(text, text) to authenticated;
