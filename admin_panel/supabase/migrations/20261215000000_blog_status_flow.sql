-- Blog status flow (TK-1525): one editorial status per blog, allowed transitions,
-- a timestamped history of who changed what, and a live URL for published blogs.
--
-- Supabase is the source of truth (TK-1524): the Blog_Library tab mirrors the status
-- and a sheet edit is overwritten by the next sync. Every status change goes through
-- public.move_blog_status(), which checks the move against blog_status_transitions,
-- records each step in blog_status_history and sets the timestamps. A direct UPDATE
-- of blogs.status is refused.
--
--   created     planned / queued, nothing written yet
--   generating  the pipeline is writing it
--   draft       article written and saved as a WordPress draft
--   in_review   waiting for approval (review_flag: needs_review = failed the quality
--               gate, expired = nobody decided within the approval window)
--   approved    approved, not yet live
--   scheduled   approved, to go live at scheduled_for
--   published   live at published_url
--   rejected    turned down in review
--   failed      generation failed (last_error says why); a retry moves it to generating
--
-- Who may change what
--   pipeline (service role)   every transition
--   team (member, admin)      the editorial ones (by_team): approve, reject, schedule,
--                             publish (with the live URL), and back a step
--   anon, outsiders           nothing

-- ---------------------------------------------------------------------------
-- Statuses and transitions
-- ---------------------------------------------------------------------------
create table public.blog_status_transitions (
  from_status text not null,
  to_status   text not null,
  by_team     boolean not null default false,   -- the panel may make this move
  primary key (from_status, to_status)
);

insert into public.blog_status_transitions (from_status, to_status, by_team) values
  ('created',    'generating', false),
  ('created',    'failed',     false),
  ('generating', 'draft',      false),
  ('generating', 'failed',     false),
  ('draft',      'in_review',  false),
  ('draft',      'generating', false),
  ('draft',      'failed',     false),
  ('in_review',  'approved',   true),
  ('in_review',  'rejected',   true),
  ('in_review',  'generating', false),   -- rewritten (RETRY on the row)
  ('approved',   'scheduled',  true),
  ('approved',   'published',  true),
  ('approved',   'in_review',  true),    -- approval withdrawn
  ('scheduled',  'published',  true),
  ('scheduled',  'approved',   true),    -- unscheduled
  ('rejected',   'generating', false),   -- rewritten
  ('failed',     'generating', false);   -- retried
-- Published is final: no way back, so a live blog is never regenerated over.

-- ---------------------------------------------------------------------------
-- blogs: the status and its timestamps
-- ---------------------------------------------------------------------------
-- Map the pipeline's lifecycle values. COMPLETED (written and sent for approval) becomes
-- in_review; `python src/runner.py --migrate-statuses` then applies each blog's Approval
-- Status from Sheet1 (published / rejected / expired / needs review).
update public.blogs set status = case upper(status)
    when 'QUEUED' then 'created'
    when 'NEW' then 'created'
    when 'READY' then 'created'
    when 'PROCESSING' then 'generating'
    when 'CONTENT_GENERATED' then 'generating'
    when 'WP_DRAFT_CREATED' then 'draft'
    when 'COMPLETED' then 'in_review'
    when 'FAILED' then 'failed'
    when 'RETRY_REQUIRED' then 'failed'
    else 'created' end;

alter table public.blogs
  alter column status set default 'created',
  add constraint blogs_status_valid check (status in
    ('created', 'generating', 'draft', 'in_review', 'approved', 'scheduled', 'published', 'rejected', 'failed')),
  add column status_changed_at timestamptz,
  add column status_changed_by text not null default '' check (char_length(status_changed_by) <= 200),
  add column scheduled_for     timestamptz,
  add column published_at      timestamptz,
  add column review_flag       text not null default '' check (review_flag in ('', 'needs_review', 'expired')),
  add column last_error        text not null default '' check (char_length(last_error) <= 2000),
  add constraint blogs_published_has_url check (
    status <> 'published' or published_url ~ '^https?://[^\s]+$'),
  add constraint blogs_scheduled_has_time check (status <> 'scheduled' or scheduled_for is not null);

update public.blogs set status_changed_at = updated_at, status_changed_by = 'migration';

create table public.blog_status_history (
  id          bigint generated always as identity primary key,
  blog_id     text not null references public.blogs (blog_id) on update restrict on delete cascade,
  from_status text,
  to_status   text not null,
  changed_at  timestamptz not null default now(),
  changed_by  text not null default '',
  note        text not null default '' check (char_length(note) <= 1000)
);
create index blog_status_history_blog_idx on public.blog_status_history (blog_id, changed_at desc, id desc);

insert into public.blog_status_history (blog_id, from_status, to_status, changed_at, changed_by, note)
  select blog_id, null, status, updated_at, 'migration', 'status when the status flow was introduced' from public.blogs;

-- ---------------------------------------------------------------------------
-- The only way to change a status
-- ---------------------------------------------------------------------------
-- A direct UPDATE of the status column is refused; move_blog_status() sets this flag
-- for its own transaction.
create function public.blogs_status_guard() returns trigger
language plpgsql set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    if new.status <> 'created' then
      raise exception 'a new blog starts as created; change its status with move_blog_status()'
        using errcode = 'check_violation';
    end if;
    new.status_changed_at := coalesce(new.status_changed_at, now());
  elsif new.status is distinct from old.status
        and coalesce(current_setting('app.blog_status_move', true), '') <> 'on' then
    raise exception 'change a blog''s status with move_blog_status()' using errcode = 'check_violation';
  end if;
  return new;
end
$$;

create trigger blogs_status_guard
  before insert or update on public.blogs
  for each row execute function public.blogs_status_guard();

create function public.blogs_after_insert_history() returns trigger
language plpgsql set search_path = ''
as $$
begin
  insert into public.blog_status_history (blog_id, from_status, to_status, changed_at, changed_by)
    values (new.blog_id, null, new.status, new.status_changed_at, coalesce(nullif(new.status_changed_by, ''), 'pipeline'));
  return null;
end
$$;

create trigger blogs_after_insert_history
  after insert on public.blogs
  for each row execute function public.blogs_after_insert_history();

revoke execute on function public.blogs_status_guard() from public, anon, authenticated;
revoke execute on function public.blogs_after_insert_history() from public, anon, authenticated;

-- Moves a blog to p_status along the shortest chain of allowed transitions, one history
-- row per step (e.g. the pipeline's failed -> in_review records generating, draft and
-- in_review; the panel's in_review -> published records approved, then published).
-- A chain passes only through generating and draft (and approved on the way to
-- published); any other move is a single allowed step.
-- Same status: only the fields given are updated (a corrected live URL, a review flag).
--
--   p_live_url       published: the live URL (required unless one is on record)
--   p_scheduled_for  scheduled: when it goes live (required)
--   p_flag           in_review: '', 'needs_review' or 'expired' (cleared on leaving in_review)
--   p_error          failed: the error (cleared when it is generated again)
--   p_by             who, for the service role (pipeline, discord:<user>); a signed-in
--                    team member is always recorded as panel:<their email>
create function public.move_blog_status(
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

  if v_from = p_status and cardinality(v_path) = 0 and p_status = 'published' then
    insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
      values (p_blog_id, p_status, p_status, v_by, left(coalesce(nullif(p_note, ''), 'live URL changed to ' || v_url), 1000));
  end if;

  return jsonb_build_object('blog_id', p_blog_id, 'from', v_blog.status, 'to', p_status, 'steps', to_jsonb(v_path));
end
$$;

revoke execute on function public.move_blog_status(text, text, text, text, timestamptz, text, text, text) from public, anon;
grant execute on function public.move_blog_status(text, text, text, text, timestamptz, text, text, text) to authenticated, service_role;

-- ---------------------------------------------------------------------------
-- Access: the team reads the flow and the history; only move_blog_status() writes
-- ---------------------------------------------------------------------------
alter table public.blog_status_transitions enable row level security;
alter table public.blog_status_history enable row level security;
revoke all on table public.blog_status_transitions, public.blog_status_history from anon, authenticated, public;
grant select on table public.blog_status_transitions, public.blog_status_history to authenticated;
grant all on table public.blog_status_transitions, public.blog_status_history to service_role;

create policy "team reads the status flow" on public.blog_status_transitions
  for select to authenticated using ((select public.is_team_member()));
create policy "team reads status history" on public.blog_status_history
  for select to authenticated using ((select public.is_team_member()));
