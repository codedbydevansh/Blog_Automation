-- Blog status flow, follow-up (TK-1525): a change that keeps the status but changes what
-- the team needs to see is now in blog_status_history too, as one row with from = to:
-- a review flag set or cleared (needs review, approval expired), a failed blog's error,
-- a scheduled time or a live URL. Before, only a corrected live URL was recorded.
-- Nothing else changes; the function keeps its signature and grants.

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
  v_from text;
  v_step text;
  v_url text;
  v_change text;
begin
  if v_team then
    if not public.is_team_member() then
      raise exception 'only team members can change a blog''s status' using errcode = 'insufficient_privilege';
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
    with recursive walk(status, path) as (
      select v_from, array[]::text[]
      union all
      select t.to_status, w.path || t.to_status
      from walk w
      join public.blog_status_transitions t on t.from_status = w.status
      where cardinality(w.path) < 4
        and t.to_status <> v_from and not (t.to_status = any (w.path))
        and (not v_team or t.by_team)
        -- A chain only passes through the pipeline's own working states, or through
        -- approved on the way to published: never through an editorial decision such
        -- as in_review or rejected (so rejected -> published stays blocked).
        and (cardinality(w.path) = 0 or w.status in ('generating', 'draft')
             or (w.status = 'approved' and p_status = 'published'))
    )
    select path into v_path from walk where status = p_status order by cardinality(path) limit 1;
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


-- Flags set before this fix (e.g. by `runner.py --migrate-statuses`) get their history row now.
insert into public.blog_status_history (blog_id, from_status, to_status, changed_at, changed_by, note)
  select b.blog_id, b.status, b.status, b.status_changed_at, b.status_changed_by,
         case b.review_flag when 'needs_review' then 'flagged: needs review (quality gate)'
                            else 'flagged: approval expired' end || ' (recorded after the fact)'
  from public.blogs b
  where b.review_flag <> ''
    and not exists (select 1 from public.blog_status_history h
                    where h.blog_id = b.blog_id and h.from_status = h.to_status and h.note like 'flagged:%');
