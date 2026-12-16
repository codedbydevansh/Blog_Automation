-- TK-1572 and manual WordPress drafts.
--
-- 1. Blog text edited on the blog's page (title, meta description, article): save_blog_text().
--    Admins and managers (blogs.review). Each save is in the blog's history.
-- 2. No WordPress draft is made when a blog is written. On the blog's page, admins and
--    managers click "Send to WordPress as draft" (and "Update Google Sheet"). The panel
--    cannot reach WordPress or the sheet itself, so a click leaves a request in
--    blog_actions and the pipeline (runner.py --mode scheduler, BlogActionWatch) does it
--    within seconds:
--      queued   waiting for the pipeline
--      working  the pipeline took it
--      done     message says what happened, result_url links to the draft
--      failed   message says why
--    One open request per blog and kind. Only the pipeline (service role) moves it.
-- 3. Images of a blog written without a WordPress draft are kept in the public
--    blog-images bucket (only the pipeline uploads). Sending the draft copies them to WordPress.
-- 4. clients.discord_notifications: the client's Discord messages (approval cards and
--    failure alerts) on or off. On by default. Who changed it last, and when, is kept.

-- ---------------------------------------------------------------------------
-- Discord notifications per client
-- ---------------------------------------------------------------------------
alter table public.clients
  add column discord_notifications boolean not null default true,
  add column discord_changed_at    timestamptz,
  add column discord_changed_by    text not null default '' check (char_length(discord_changed_by) <= 320);

create function public.clients_discord_stamp() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if new.discord_notifications is distinct from old.discord_notifications then
    new.discord_changed_at := now();
    new.discord_changed_by := coalesce(nullif(public.audit_actor_email(auth.uid()), ''), 'pipeline');
  else
    new.discord_changed_at := old.discord_changed_at;
    new.discord_changed_by := old.discord_changed_by;
  end if;
  return new;
end
$$;
create trigger clients_discord_stamp
  before update on public.clients
  for each row execute function public.clients_discord_stamp();
revoke execute on function public.clients_discord_stamp() from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- Edited text
-- ---------------------------------------------------------------------------
alter table public.blogs
  add column edited_at timestamptz,
  add column edited_by text not null default '' check (char_length(edited_by) <= 320);

-- Is this blog's text the team's to change (and to send as a draft) now? '' = yes, else why not.
-- After approval, a blog sent to the client's own site belongs to WordPress.
create function public.blog_text_locked(p_blog public.blogs, p_for_draft boolean default false) returns text
language sql stable security definer set search_path = ''
as $$
  select case
    when p_blog.status in ('created', 'generating') then 'The blog is not written yet.'
    when p_blog.status = 'failed' then 'Writing the blog failed. Retry it first.'
    when p_blog.status = 'published' then 'The blog is published. Change it in WordPress.'
    when p_blog.status = 'scheduled' then 'The blog is scheduled on the client''s site. Change it in WordPress.'
    when p_for_draft and p_blog.status = 'rejected' then 'The blog was rejected. Send it back to review first.'
    when p_blog.content_html = '' then 'The blog has no article yet.'
    when p_blog.status = 'approved' and exists (
      select 1 from public.wordpress_deliveries d
      where d.blog_id = p_blog.blog_id and d.state in ('pending', 'sending', 'sent', 'failed'))
      then 'It was sent to the client''s site when it was approved. Change it in WordPress.'
    else ''
  end;
$$;
revoke execute on function public.blog_text_locked(public.blogs, boolean) from public, anon, authenticated;

create function public.save_blog_text(p_blog_id text, p_title text, p_meta_description text, p_content_html text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_uid uuid := auth.uid();
  v_who text;
  v_title text := btrim(regexp_replace(coalesce(p_title, ''), '\s+', ' ', 'g'));
  v_meta text := btrim(regexp_replace(coalesce(p_meta_description, ''), '\s+', ' ', 'g'));
  v_html text := btrim(coalesce(p_content_html, ''));
  v_text text;
  v_words integer;
  v_changed text[] := '{}';
  v_why text;
begin
  if not public.rbac_allowed('blogs.review', 'save_blog_text', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can edit a blog');
  end if;
  select * into v_blog from public.blogs where blog_id = p_blog_id for update;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  v_why := public.blog_text_locked(v_blog);
  if v_why <> '' then
    raise exception '%', v_why using errcode = '55000';
  end if;
  if v_title = '' then
    raise exception 'The title cannot be empty.' using errcode = '22023';
  end if;
  if char_length(v_title) > 300 then
    raise exception 'The title is longer than 300 characters.' using errcode = '22023';
  end if;
  if char_length(v_meta) > 500 then
    raise exception 'The description is longer than 500 characters.' using errcode = '22023';
  end if;
  if char_length(v_html) > 1000000 then
    raise exception 'The article is too long.' using errcode = '22023';
  end if;
  -- The panel sends only the article tags it allows; anything that could run is refused here too.
  if v_html ~* '<\s*(script|style|iframe|object|embed|form|svg|math|link|meta|base)\y'
     or v_html ~* '<[^>]*\son[a-z]+\s*='
     or v_html ~* '<[^>]*\s(href|src)\s*=\s*["'']?\s*(javascript|vbscript|data)\s*:' then
    raise exception 'The article contains code that is not allowed.' using errcode = '22023';
  end if;
  v_text := btrim(regexp_replace(replace(regexp_replace(v_html, '<[^>]*>', ' ', 'g'), '&nbsp;', ' '), '\s+', ' ', 'g'));
  if v_text = '' then
    raise exception 'The article cannot be empty.' using errcode = '22023';
  end if;
  v_words := coalesce(array_length(regexp_split_to_array(v_text, ' '), 1), 0);
  if v_title <> v_blog.title then v_changed := v_changed || 'title'::text; end if;
  if v_meta <> v_blog.meta_description then v_changed := v_changed || 'description'::text; end if;
  if v_html <> v_blog.content_html then v_changed := v_changed || 'article'::text; end if;
  if cardinality(v_changed) = 0 then
    return jsonb_build_object('changed', false, 'blog', to_jsonb(v_blog));
  end if;
  v_who := coalesce(nullif(public.audit_actor_email(v_uid), ''), 'unknown');
  update public.blogs
    set title = v_title, meta_description = v_meta, content_html = v_html, word_count = v_words,
        edited_at = now(), edited_by = v_who
    where blog_id = p_blog_id
    returning * into v_blog;
  insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
    values (p_blog_id, v_blog.status, v_blog.status, 'panel:' || v_who,
            'Edited in the admin panel: ' || array_to_string(v_changed, ', '));
  return jsonb_build_object('changed', true, 'blog', to_jsonb(v_blog));
end;
$$;
revoke execute on function public.save_blog_text(text, text, text, text) from public, anon;
grant execute on function public.save_blog_text(text, text, text, text) to authenticated;

-- ---------------------------------------------------------------------------
-- Images of blogs written without a WordPress draft
-- ---------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('blog-images', 'blog-images', true, 10485760, array['image/png', 'image/jpeg', 'image/webp'])
on conflict (id) do nothing;
-- No policy for the panel: anyone may view a public image by its address, only the
-- pipeline (service role) uploads.

-- ---------------------------------------------------------------------------
-- The buttons: Send to WordPress as draft, Update Google Sheet
-- ---------------------------------------------------------------------------
create table public.blog_actions (
  id                 bigint generated always as identity primary key,
  blog_id            text not null references public.blogs (blog_id) on update restrict on delete cascade,
  kind               text not null check (kind in ('wordpress_draft', 'sheet_sync')),
  status             text not null default 'queued' check (status in ('queued', 'working', 'done', 'failed')),
  message            text not null default '' check (char_length(message) <= 500),
  result_url         text not null default '' check (result_url = '' or result_url ~ '^https?://[^\s]+$'),
  site_host          text not null default '' check (char_length(site_host) <= 255),
  worker             text not null default '' check (char_length(worker) <= 200),
  requested_by       uuid,
  requested_by_email text not null default '' check (char_length(requested_by_email) <= 320),
  created_at         timestamptz not null default now(),
  started_at         timestamptz,
  finished_at        timestamptz,
  updated_at         timestamptz not null default now()
);
create unique index blog_actions_one_open on public.blog_actions (blog_id, kind) where status in ('queued', 'working');
create index blog_actions_blog_idx on public.blog_actions (blog_id, created_at desc);
create index blog_actions_queued_idx on public.blog_actions (created_at) where status = 'queued';

alter table public.blog_actions enable row level security;
revoke all on table public.blog_actions from anon, authenticated, public;
grant select on table public.blog_actions to authenticated;
grant all on table public.blog_actions to service_role;
create policy "blogs.read reads blog actions" on public.blog_actions
  for select to authenticated using ((select public.my_permission('blogs.read')));
-- No write policy: the panel goes through request_blog_action, the pipeline is the service role.

-- The panel's buttons. Returns the open request of that kind (a second click does not ask twice).
create function public.request_blog_action(p_blog_id text, p_kind text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_row public.blog_actions;
  v_uid uuid := auth.uid();
  v_why text;
begin
  if not public.rbac_allowed('blogs.review', 'request_blog_action', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can send a blog to WordPress or the sheet');
  end if;
  if p_kind not in ('wordpress_draft', 'sheet_sync') then
    raise exception 'Unknown action.' using errcode = '22023';
  end if;
  select * into v_blog from public.blogs where blog_id = p_blog_id;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  if p_kind = 'wordpress_draft' then
    v_why := public.blog_text_locked(v_blog, true);
    if v_why <> '' then
      raise exception '%', v_why using errcode = '55000';
    end if;
    if v_blog.request_id !~ '^req_[A-Za-z0-9]{6,40}$' then
      raise exception 'The blog has no request ID to mark its WordPress post with.' using errcode = '55000';
    end if;
  else
    -- Write the row on the next sync even when nothing changed since the last one.
    update public.blogs set sheet_dirty = true where blog_id = p_blog_id;
  end if;
  select * into v_row from public.blog_actions
    where blog_id = p_blog_id and kind = p_kind and status in ('queued', 'working');
  if not found then
    insert into public.blog_actions (blog_id, kind, requested_by, requested_by_email)
      values (p_blog_id, p_kind, v_uid, public.audit_actor_email(v_uid))
      returning * into v_row;
  end if;
  return to_jsonb(v_row);
end;
$$;

-- The pipeline: take the oldest queued request (queued -> working), atomically. A request
-- left working for over 15 minutes (the process died) is closed as failed first.
create function public.claim_blog_action(p_worker text default '') returns setof public.blog_actions
language plpgsql security definer set search_path = ''
as $$
declare
  v_id bigint;
begin
  update public.blog_actions
    set status = 'failed', message = 'The pipeline stopped before it finished. Click the button again.',
        finished_at = now(), updated_at = now()
    where status = 'working' and updated_at < now() - interval '15 minutes';
  select a.id into v_id from public.blog_actions a
    where a.status = 'queued'
    order by a.created_at
    limit 1
    for update skip locked;
  if v_id is null then
    return;
  end if;
  return query
    update public.blog_actions
      set status = 'working', message = '', started_at = now(), updated_at = now(),
          worker = left(coalesce(p_worker, ''), 200)
      where id = v_id
      returning *;
end;
$$;

-- Called by a pipeline when it starts: what it had taken was cut off.
create function public.release_blog_actions(p_worker text) returns integer
language plpgsql security definer set search_path = ''
as $$
declare
  v_count integer;
begin
  if coalesce(p_worker, '') = '' then
    return 0;
  end if;
  update public.blog_actions
    set status = 'failed', message = 'The pipeline was restarted before it finished. Click the button again.',
        finished_at = now(), updated_at = now()
    where status = 'working' and worker = p_worker;
  get diagnostics v_count = row_count;
  return v_count;
end;
$$;

revoke execute on function public.request_blog_action(text, text), public.claim_blog_action(text),
  public.release_blog_actions(text) from public, anon, authenticated;
grant execute on function public.request_blog_action(text, text) to authenticated;
grant execute on function public.claim_blog_action(text), public.release_blog_actions(text) to service_role;
