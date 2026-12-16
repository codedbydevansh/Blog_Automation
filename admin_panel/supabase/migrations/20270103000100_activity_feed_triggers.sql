-- Activity feed, part 2: the triggers that write a message for each operation.
-- Tables, read state and helpers: 20270103000000_activity_feed.sql.

-- ---------------------------------------------------------------------------
-- Blogs: every status a blog reaches (pipeline, panel or Discord)
-- ---------------------------------------------------------------------------
create function public.activity_on_blog_status() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_title text := public.activity_blog_title(new.blog_id);
  v_note text := coalesce(nullif(new.note, ''), '');
begin
  case new.to_status
    when 'generating' then
      perform public.log_activity('blog_writing', 'info', 'Blog being written', '“' || v_title || '” is being written.',
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    when 'in_review' then
      perform public.log_activity('blog_in_review', 'success', 'Blog ready for review', '“' || v_title || '” is In Review.',
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    when 'failed' then
      perform public.log_activity('blog_failed', 'danger', 'Blog failed',
                                  '“' || v_title || '” failed' || case when v_note <> '' then ': ' || v_note else '.' end,
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    when 'approved' then
      perform public.log_activity('blog_approved', 'success', 'Blog approved', '“' || v_title || '” was approved.',
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    when 'rejected' then
      perform public.log_activity('blog_rejected', 'warning', 'Blog rejected',
                                  '“' || v_title || '” was rejected' || case when v_note <> '' then ': ' || v_note else '.' end,
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    when 'scheduled' then
      perform public.log_activity('blog_scheduled', 'info', 'Blog scheduled to go live', '“' || v_title || '” is scheduled.',
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    when 'published' then
      perform public.log_activity('blog_published', 'success', 'Blog published', '“' || v_title || '” is live.',
                                  'blogs.read', '', new.blog_id, public.activity_who(new.changed_by));
    else
      null;   -- created, draft: steps of writing, not operations
  end case;
  return null;
end;
$$;
create trigger activity_on_blog_status after insert on public.blog_status_history
  for each row execute function public.activity_on_blog_status();

-- ---------------------------------------------------------------------------
-- Generate blog
-- ---------------------------------------------------------------------------
create function public.activity_on_generate() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    perform public.log_activity('generate_clicked', 'info', 'Generate blog clicked', 'One new blog is being planned and written now.',
                                'blogs.read', new.client_id, '', coalesce(nullif(new.requested_by_email, ''), public.activity_actor()));
  elsif new.status is distinct from old.status and new.status = 'failed' then
    perform public.log_activity('generate_failed', 'danger', 'Generate blog failed', coalesce(nullif(new.message, ''), 'Unknown error.'),
                                'blogs.read', new.client_id, coalesce(new.blog_id, ''), 'pipeline');
  elsif new.status is distinct from old.status and new.status = 'cancelled' then
    perform public.log_activity('generate_cancelled', 'info', 'Generate blog cancelled', coalesce(nullif(new.message, ''), ''),
                                'blogs.read', new.client_id, '', public.activity_actor());
  end if;
  return null;
end;
$$;
create trigger activity_on_generate after insert or update of status on public.generate_requests
  for each row execute function public.activity_on_generate();

-- ---------------------------------------------------------------------------
-- Scheduled blogs: a slot started or missed
-- ---------------------------------------------------------------------------
create function public.activity_on_slot() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_when text := to_char(coalesce(new.planned_at, new.slot_at) at time zone coalesce(
                   (select s.timezone from public.client_schedules s where s.client_id = new.client_id), 'Asia/Kolkata'),
                   'DD Mon HH24:MI');
begin
  if new.status = 'claimed' and (tg_op = 'INSERT' or old.status is distinct from 'claimed') then
    perform public.log_activity('slot_started', 'info', 'Scheduled blog started',
                                'The blog planned for ' || v_when || ' is being written: “'
                                || public.activity_blog_title(coalesce(nullif(new.blog_id, ''), new.client_id || '-' || coalesce(new.plan_id, ''))) || '”.',
                                'blogs.read', new.client_id, coalesce(new.blog_id, ''), 'pipeline');
  elsif new.status = 'missed' and (tg_op = 'INSERT' or old.status is distinct from 'missed') then
    perform public.log_activity('slot_missed', 'warning', 'Scheduled blog missed',
                                'The blog planned for ' || v_when || ' was not written'
                                || case when coalesce(new.note, '') <> '' then ': ' || new.note else '.' end,
                                'blogs.read', new.client_id, '', 'pipeline');
  end if;
  return null;
end;
$$;
create trigger activity_on_slot after insert or update of status on public.schedule_slots
  for each row execute function public.activity_on_slot();

-- ---------------------------------------------------------------------------
-- WordPress draft and Google Sheet buttons on a blog's page (admin, manager)
-- ---------------------------------------------------------------------------
create function public.activity_on_blog_action() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_title text := public.activity_blog_title(new.blog_id);
  v_who text := coalesce(nullif(new.requested_by_email, ''), 'pipeline');
begin
  if new.status is not distinct from old.status or new.status not in ('done', 'failed') then
    return null;
  end if;
  if new.kind = 'wordpress_draft' then
    if new.status = 'done' then
      perform public.log_activity('wordpress_draft_done', 'success', 'WordPress draft sent',
                                  '“' || v_title || '” is a draft' || case when coalesce(new.site_host, '') <> '' then ' on ' || new.site_host else '' end || '.',
                                  'blogs.review', '', new.blog_id, v_who, coalesce(new.result_url, ''));
    else
      perform public.log_activity('wordpress_draft_failed', 'danger', 'WordPress draft failed',
                                  '“' || v_title || '”: ' || coalesce(nullif(new.message, ''), 'unknown error'),
                                  'blogs.review', '', new.blog_id, v_who);
    end if;
  elsif new.kind = 'sheet_sync' then
    if new.status = 'done' then
      perform public.log_activity('sheet_sync_done', 'success', 'Google Sheet updated', '“' || v_title || '” was written to the Blog_Library tab.',
                                  'blogs.review', '', new.blog_id, v_who, coalesce(new.result_url, ''));
    else
      perform public.log_activity('sheet_sync_failed', 'danger', 'Google Sheet update failed',
                                  '“' || v_title || '”: ' || coalesce(nullif(new.message, ''), 'unknown error'),
                                  'blogs.review', '', new.blog_id, v_who);
    end if;
  end if;
  return null;
end;
$$;
create trigger activity_on_blog_action after update of status on public.blog_actions
  for each row execute function public.activity_on_blog_action();

-- ---------------------------------------------------------------------------
-- Publishing schedules (admin, manager)
-- ---------------------------------------------------------------------------
create function public.activity_on_schedule() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_rules text := new.blogs_per_period || ' a ' || new.period || ' at ' || to_char(new.time_of_day, 'HH24:MI') || ' ' || new.timezone;
begin
  if tg_op = 'UPDATE' and new.effective_from is not distinct from old.effective_from then
    return null;   -- the pipeline's own bookkeeping (next slot, last checked): not an operation
  end if;
  if new.enabled then
    perform public.log_activity('schedule_saved', 'info', 'Publishing schedule saved', 'Blogs ' || v_rules || '.',
                                'schedule.write', new.client_id);
  elsif tg_op = 'UPDATE' and old.enabled then
    perform public.log_activity('schedule_off', 'warning', 'Publishing schedule turned off',
                                'Planned blogs not written yet were taken off the content calendar.', 'schedule.write', new.client_id);
  end if;
  return null;
end;
$$;
create trigger activity_on_schedule after insert or update on public.client_schedules
  for each row execute function public.activity_on_schedule();

-- ---------------------------------------------------------------------------
-- Clients (admin, manager); deleting one (admin)
-- ---------------------------------------------------------------------------
create function public.activity_on_client() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    perform public.log_activity('client_added', 'success', 'Client added', new.name || ' (' || new.website_url || ').',
                                'clients.write', new.client_id);
  elsif tg_op = 'DELETE' then
    perform public.log_activity('client_deleted', 'warning', 'Client deleted',
                                old.name || ' (' || old.client_id || ') and all its blogs were deleted.', 'users.manage', '');
  elsif new.status is distinct from old.status then
    perform public.log_activity(case when new.status::text = 'paused' then 'client_paused' else 'client_reactivated' end,
                                case when new.status::text = 'paused' then 'warning' else 'success' end,
                                case when new.status::text = 'paused' then 'Client paused' else 'Client reactivated' end,
                                case when new.status::text = 'paused' then 'Research, planning and writing skip it until it is reactivated.'
                                     else 'Research, planning and writing include it again.' end,
                                'clients.write', new.client_id);
  elsif auth.uid() is not null and
        (new.name, new.website_url, new.platform, new.niche, new.target_audience, new.tone_of_voice, new.keywords,
         new.content_pillars, new.logo_url, new.logo_path, new.notes, new.min_queue, new.max_per_day, new.image_style,
         new.image_text, new.show_toc, new.hidden_graphics, new.discord_notifications)
        is distinct from
        (old.name, old.website_url, old.platform, old.niche, old.target_audience, old.tone_of_voice, old.keywords,
         old.content_pillars, old.logo_url, old.logo_path, old.notes, old.min_queue, old.max_per_day, old.image_style,
         old.image_text, old.show_toc, old.hidden_graphics, old.discord_notifications) then
    -- Only changes made in the panel: the pipeline's own updates (last planned, sheet links) are not operations.
    perform public.log_activity('client_edited', 'info', 'Client settings changed', new.name || '.', 'clients.write', new.client_id);
  end if;
  return null;
end;
$$;
create trigger activity_on_client after insert or update or delete on public.clients
  for each row execute function public.activity_on_client();

-- ---------------------------------------------------------------------------
-- WordPress logins (admin)
-- ---------------------------------------------------------------------------
create function public.activity_on_wordpress_login() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' then
    perform public.log_activity('wordpress_login_removed', 'warning', 'WordPress login removed', old.site_url || '.',
                                'credentials.manage', old.client_id);
  elsif tg_op = 'INSERT' or new.set_at is distinct from old.set_at then
    perform public.log_activity('wordpress_login_saved', 'info', 'WordPress login saved', new.site_url || ' (user ' || new.username || ').',
                                'credentials.manage', new.client_id);
  elsif new.tested_at is distinct from old.tested_at and new.tested_at is not null then
    perform public.log_activity(case when new.test_ok then 'wordpress_test_ok' else 'wordpress_test_failed' end,
                                case when new.test_ok then 'success' else 'danger' end,
                                case when new.test_ok then 'WordPress connection works' else 'WordPress connection failed' end,
                                coalesce(nullif(new.test_message, ''), new.site_url), 'credentials.manage', new.client_id);
  end if;
  return null;
end;
$$;
create trigger activity_on_wordpress_login after insert or update or delete on public.client_wordpress
  for each row execute function public.activity_on_wordpress_login();

-- ---------------------------------------------------------------------------
-- Team members (admin)
-- ---------------------------------------------------------------------------
create function public.activity_on_team() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    perform public.log_activity('member_added', 'success', 'Team member added', new.email || ' as ' || new.role || '.', 'users.manage');
  elsif tg_op = 'DELETE' then
    perform public.log_activity('member_removed', 'warning', 'Team member removed', old.email || '.', 'users.manage');
  elsif new.role is distinct from old.role then
    perform public.log_activity('member_role', 'info', 'Team member role changed',
                                new.email || ': ' || old.role || ' → ' || new.role || '.', 'users.manage');
  elsif new.active is distinct from old.active then
    perform public.log_activity(case when new.active then 'member_reactivated' else 'member_deactivated' end, 'warning',
                                case when new.active then 'Team member reactivated' else 'Team member deactivated' end,
                                new.email || '.', 'users.manage');
  end if;
  return null;
end;
$$;
create trigger activity_on_team after insert or update or delete on public.team_members
  for each row execute function public.activity_on_team();

-- Trigger and helper functions are never called through the API.
revoke execute on function
  public.activity_actor(), public.activity_who(text), public.activity_blog_title(text),
  public.log_activity(text, text, text, text, text, text, text, text, text),
  public.activity_on_blog_status(), public.activity_on_generate(), public.activity_on_slot(),
  public.activity_on_blog_action(), public.activity_on_schedule(), public.activity_on_client(),
  public.activity_on_wordpress_login(), public.activity_on_team()
  from public, anon, authenticated;
