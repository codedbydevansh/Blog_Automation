-- An approval covers the text that was read (audit S1, S2, S10). Nothing here publishes anything.
--
--   text_version     goes up when the title, description, article, link name, SEO title or featured image
--                    changes. An approval sends the version it read; another one is refused.
--   back to review   an approved blog whose text or image changes is In Review again, and its waiting
--                    WordPress delivery is cancelled.
--   a reason         an article that failed its checks, or was never fact-checked, is approved only with a
--                    written reason, kept in the history (override_reason).
--   a person         the pipeline's key cannot approve: only a signed-in team member, or a named person in
--                    Discord ("discord:<user>").
--
-- "Mark published" straight from review records an approval too, so the same rules hold there.
-- Undo: supabase/undo/20270113000000_approval_version.sql

alter table public.blogs
  add column text_version integer not null default 1 check (text_version >= 1),
  add column checks_failed boolean not null default false;
-- "if not exists": the undo script keeps these two, so written reasons are not lost.
alter table public.blog_status_history
  add column if not exists text_version integer,
  add column if not exists override_reason text not null default '' check (char_length(override_reason) <= 500);

-- "expired" replaced the flag of a blog that had failed its checks, so its result is unknown: ask for a reason.
-- (Straight to the table, without the sync triggers: this is no change to the blogs themselves.)
alter table public.blogs disable trigger user;
update public.blogs set checks_failed = true where review_flag in ('needs_review', 'expired');
alter table public.blogs enable trigger user;

-- PostgREST can select this like a column: select=blog_id,approval_needs_reason
create function public.approval_needs_reason(p_blog public.blogs) returns boolean
language sql stable set search_path = ''
as $$ select p_blog.checks_failed or p_blog.fact_check = '{}'::jsonb $$;
revoke execute on function public.approval_needs_reason(public.blogs) from public, anon;
grant execute on function public.approval_needs_reason(public.blogs) to authenticated, service_role;

-- Runs after blogs_before_update and blogs_status_guard (triggers fire by name), so the status set here
-- is not a direct status change by the caller.
create function public.blogs_text_version() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_who text;
begin
  if (new.title, new.meta_description, new.content_html, new.slug, new.seo_title, new.featured_image_url, new.featured_image_alt)
     is not distinct from
     (old.title, old.meta_description, old.content_html, old.slug, old.seo_title, old.featured_image_url, old.featured_image_alt) then
    new.text_version := old.text_version;
    return new;
  end if;
  new.text_version := old.text_version + 1;
  if old.status = 'approved' and new.status = 'approved' then
    v_who := case when auth.uid() is null then 'pipeline'
                  else 'panel:' || coalesce(nullif(public.audit_actor_email(auth.uid()), ''), 'unknown') end;
    new.status := 'in_review';
    new.review_flag := case when new.checks_failed then 'needs_review' else '' end;
    new.status_changed_at := now();
    new.status_changed_by := v_who;
    insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
      values (new.blog_id, 'approved', 'in_review', v_who, 'Changed after it was approved: it needs approval again');
    update public.wordpress_deliveries
      set state = 'cancelled', last_error = 'the blog changed after it was approved', updated_at = now()
      where blog_id = new.blog_id and state in ('pending', 'failed');
  end if;
  return new;
end
$$;
revoke execute on function public.blogs_text_version() from public, anon, authenticated;
create trigger blogs_text_version before update on public.blogs
  for each row execute function public.blogs_text_version();

-- move_blog_status as before (20261221000000_rbac.sql), plus p_version, p_reason and the approval rules.
drop function public.move_blog_status(text, text, text, text, timestamptz, text, text, text);
create function public.move_blog_status(
  p_blog_id text,
  p_status text,
  p_note text default '',
  p_live_url text default null,
  p_scheduled_for timestamptz default null,
  p_flag text default null,
  p_error text default null,
  p_by text default null,
  p_version integer default null,
  p_reason text default null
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
  v_approves boolean;
  v_reason text := left(btrim(regexp_replace(coalesce(p_reason, ''), '\s+', ' ', 'g')), 500);
  v_failed boolean;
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

  -- A person approves the text they read, and says why when its checks do not back it.
  v_approves := v_blog.status = 'in_review' and 'approved' = any (v_path);
  if v_approves then
    if not v_team and (v_by !~ '^discord:\s*\S' or v_by ~* '^discord:\s*system') then
      raise exception 'Approval: a blog is approved by a named person, not by %', v_by using errcode = 'check_violation';
    end if;
    if p_version is null then
      raise exception 'Approval: it does not say which version of the article was read. Reload the page, read the article and approve it again'
        using errcode = 'check_violation';
    end if;
    if p_version <> v_blog.text_version then
      raise exception 'Approval: the article changed after you opened it. Reload the page and read it again before approving'
        using errcode = 'check_violation';
    end if;
    if public.approval_needs_reason(v_blog) then
      if char_length(v_reason) < 10 then
        raise exception 'Approval: this article failed its checks or was never fact-checked. Write why it may be approved anyway (at least 10 characters)'
          using errcode = 'check_violation';
      end if;
    else
      v_reason := '';
    end if;
  end if;
  -- Kept apart from review_flag, which "expired" and every later status overwrite. Only the pipeline
  -- clears it: by writing the article again, or by saying that it passed.
  v_failed := case when p_status = 'in_review' and p_flag = 'needs_review' then true
                   when p_status = 'in_review' and p_flag = '' and not v_team then false
                   when 'generating' = any (v_path) then false
                   else v_blog.checks_failed end;

  perform set_config('app.blog_status_move', 'on', true);
  foreach v_step in array v_path loop
    insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note, text_version, override_reason)
      values (p_blog_id, v_from, v_step, v_by, left(coalesce(p_note, ''), 1000),
              case when v_approves and v_step = 'approved' then v_blog.text_version end,
              case when v_approves and v_step = 'approved' then v_reason else '' end);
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
    review_flag   = case when p_status = 'in_review' then coalesce(p_flag, case when cardinality(v_path) = 0 then review_flag
                                                                                     when v_failed then 'needs_review' else '' end)
                         else '' end,
    checks_failed = v_failed,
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

revoke execute on function public.move_blog_status(text, text, text, text, timestamptz, text, text, text, integer, text) from public, anon;
grant execute on function public.move_blog_status(text, text, text, text, timestamptz, text, text, text, integer, text) to authenticated, service_role;
