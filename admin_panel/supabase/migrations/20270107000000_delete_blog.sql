-- Delete one blog from the database, from the panel's Delete button.
--
-- Only our copy goes: a draft or post already on a WordPress site is never touched, nor is a
-- featured image file (a WordPress post may still show it). Admins only.
--
-- Refused while something is still writing the blog: a run generating it, a WordPress send
-- in progress, or an edit / image / draft action that is queued or working. Otherwise, in one
-- transaction: open alerts about the blog are resolved, a calendar slot stops pointing at it,
-- and the blog is deleted (status history, WordPress delivery record and finished actions
-- cascade). Its topic plan stays marked used, so the same topic is not written a second time.
--
-- The delete is written to rbac_audit_log as 'blog_deleted'.

alter table public.rbac_audit_log drop constraint rbac_audit_log_action_check;
alter table public.rbac_audit_log add constraint rbac_audit_log_action_check
  check (action in ('member_added', 'role_changed', 'deactivated', 'reactivated', 'removed', 'access_denied',
                    'client_deleted', 'blog_deleted'));

create function public.delete_blog(p_blog_id text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_wp boolean;
  v_uid uuid := auth.uid();
begin
  if not public.rbac_allowed('users.manage', 'delete_blog', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins can delete a blog');
  end if;
  -- Locked: the pipeline cannot change this blog until we are done.
  select * into v_blog from public.blogs where blog_id = p_blog_id for update;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  if v_blog.status in ('created', 'generating') then
    raise exception 'This blog is still being written. Delete it once the run has finished.' using errcode = '55000';
  end if;
  if exists (select 1 from public.wordpress_deliveries where blog_id = p_blog_id and state = 'sending') then
    raise exception 'This blog is being sent to WordPress right now. Try again in a minute.' using errcode = '55000';
  end if;
  if exists (select 1 from public.blog_actions where blog_id = p_blog_id and status in ('queued', 'working')) then
    raise exception 'A change to this blog is still running. Try again once it has finished.' using errcode = '55000';
  end if;

  v_wp := coalesce(v_blog.wp_post_id, 0) > 0
          or exists (select 1 from public.wordpress_deliveries where blog_id = p_blog_id and coalesce(post_id, 0) > 0);

  update public.notifications set resolved_at = now() where blog_id = p_blog_id and resolved_at is null;
  update public.schedule_slots set blog_id = '' where blog_id = p_blog_id;
  delete from public.blogs where blog_id = p_blog_id;

  insert into public.rbac_audit_log (actor_id, actor_email, action, attempted, target_ref)
    values (v_uid, public.audit_actor_email(v_uid), 'blog_deleted',
            format('status %s%s', v_blog.status, case when v_wp then ', WordPress post kept' else '' end),
            left(v_blog.blog_id || ' ' || coalesce(v_blog.title, ''), 300));

  return jsonb_build_object('blog_id', v_blog.blog_id, 'client_id', v_blog.client_id,
                            'title', v_blog.title, 'wordpress_kept', v_wp);
end;
$$;

revoke execute on function public.delete_blog(text) from public, anon;
grant execute on function public.delete_blog(text) to authenticated;
