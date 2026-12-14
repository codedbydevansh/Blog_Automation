-- Optional WordPress publishing for WordPress clients (TK-1527).
--
-- client_wordpress: one WordPress login per client, entered by the team in the admin
-- panel. The application password is kept in Supabase Vault (encrypted at rest); this
-- table holds only its Vault id. Nobody reads the password back through the API: the
-- panel can set, replace or remove it and see THAT one is set; only the pipeline
-- (service role) can read it, through client_wordpress_login().
--
-- wordpress_deliveries: one row per blog sent (or to send) to its client's WordPress
-- site. A blog moving from In Review to Approved queues it, when its client is on
-- WordPress and has a login (Discord approval or the panel, same rule). The pipeline
-- sends it as a draft, or as a scheduled post (status=future) when the blog is
-- Scheduled, never as published. Then it keeps the blog's status in step with the post:
-- published, rescheduled, unscheduled or deleted in WordPress.
--
-- Who can do what
--   anon, outsiders           nothing
--   member, admin             read both tables (never the password), set / remove a login
--   service role (pipeline)   everything, and read the password

-- ---------------------------------------------------------------------------
-- Logins
-- ---------------------------------------------------------------------------
create table public.client_wordpress (
  client_id     text primary key references public.clients (client_id) on update restrict on delete cascade,
  -- https only (TK-1488: the application password is never sent in cleartext), a real
  -- host name (no IP literal, no localhost), no user:password@, no query or fragment.
  site_url      text not null check (
    char_length(site_url) <= 300
    and site_url ~ '^https://[a-z0-9.-]+(:[0-9]{1,5})?(/[^\s?#]*)?$'
    and substring(site_url from '^https://([^/:]+)') ~ '^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$'),
  username      text not null check (char_length(username) between 1 and 200),
  secret_id     uuid not null,                       -- vault.secrets.id of the application password
  set_at        timestamptz not null default now(),  -- when the password was last set
  set_by        text not null default '',
  tested_at     timestamptz,                         -- last connection test
  test_ok       boolean,
  test_message  text not null default '' check (char_length(test_message) <= 500),
  updated_at    timestamptz not null default now()
);

alter table public.client_wordpress enable row level security;
revoke all on table public.client_wordpress from anon, authenticated, public;
-- Every column but secret_id: the team sees whether a login is set, never its secret.
grant select (client_id, site_url, username, set_at, set_by, tested_at, test_ok, test_message, updated_at)
  on table public.client_wordpress to authenticated;
grant all on table public.client_wordpress to service_role;
create policy "team reads wordpress logins" on public.client_wordpress
  for select to authenticated using ((select public.is_team_member()));

-- The site URL as people type it: trimmed, https:// added when no scheme, scheme and
-- host lower-case, no trailing slash. An http:// URL stays http:// and is refused.
create function public.normalize_wordpress_url(p_url text) returns text
language plpgsql immutable set search_path = ''
as $$
declare
  v text := btrim(coalesce(p_url, ''));
  m text[];
begin
  if v = '' then
    return '';
  end if;
  if v !~* '^[a-z][a-z0-9+.-]*://' then
    v := 'https://' || v;
  end if;
  m := regexp_match(v, '^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)([^?#]*)', '');
  if m is not null then
    v := lower(m[1]) || '://' || lower(m[2]) || m[3];
  end if;
  return regexp_replace(v, '/+$', '');
end;
$$;

-- Set or replace a client's WordPress login. p_app_password null or blank keeps the
-- saved password (to change only the URL or user name). Returns no secret.
create function public.set_client_wordpress(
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
  if not public.is_team_member() then
    raise exception 'only team members can set a WordPress login' using errcode = 'insufficient_privilege';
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

-- Remove a client's login (and its Vault secret, through the trigger below).
create function public.remove_client_wordpress(p_client_id text) returns boolean
language plpgsql security definer set search_path = ''
as $$
begin
  if not public.is_team_member() then
    raise exception 'only team members can remove a WordPress login' using errcode = 'insufficient_privilege';
  end if;
  delete from public.client_wordpress where client_id = p_client_id;
  return found;
end;
$$;

-- The password goes with its row, however the row goes (removed, or the client deleted),
-- and blogs still waiting to be sent are not sent.
create function public.client_wordpress_after_delete() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  delete from vault.secrets where id = old.secret_id;
  update public.wordpress_deliveries set state = 'cancelled', last_error = 'WordPress login removed', updated_at = now()
    where client_id = old.client_id and state in ('pending', 'failed');
  return old;
end;
$$;

-- For the pipeline only: the login, password included.
create function public.client_wordpress_login(p_client_id text)
returns table (client_id text, site_url text, username text, app_password text)
language sql stable security definer set search_path = ''
as $$
  select w.client_id, w.site_url, w.username, s.decrypted_secret
  from public.client_wordpress w
  join vault.decrypted_secrets s on s.id = w.secret_id
  where w.client_id = p_client_id;
$$;

-- For the pipeline and the connection-test function: the result of a connection test.
create function public.record_client_wordpress_test(p_client_id text, p_ok boolean, p_message text)
returns void
language sql security definer set search_path = ''
as $$
  update public.client_wordpress
    set tested_at = now(), test_ok = p_ok, test_message = left(coalesce(p_message, ''), 500)
  where client_id = p_client_id;
$$;

-- ---------------------------------------------------------------------------
-- Deliveries
-- ---------------------------------------------------------------------------
create table public.wordpress_deliveries (
  blog_id     text primary key references public.blogs (blog_id) on update restrict on delete cascade,
  client_id   text not null references public.clients (client_id) on update restrict on delete cascade,
  -- pending: to send · sent: on the client's site · failed: will be retried
  -- cancelled: not sent (approval withdrawn, login removed, no longer WordPress)
  state       text not null default 'pending' check (state in ('pending', 'sent', 'failed', 'cancelled')),
  site_url    text not null default '' check (char_length(site_url) <= 300),
  post_id     bigint check (post_id > 0),
  -- The post as last seen on the client's site; 'deleted' = gone (404).
  wp_status   text not null default '' check (wp_status in ('', 'draft', 'pending', 'private', 'future', 'publish', 'trash', 'deleted')),
  wp_date     timestamptz,                     -- its publish date (scheduled or published)
  wp_link     text not null default '' check (char_length(wp_link) <= 1000),
  attempts    integer not null default 0 check (attempts >= 0),
  last_error  text not null default '' check (char_length(last_error) <= 1000),
  queued_at   timestamptz not null default now(),
  sent_at     timestamptz,
  synced_at   timestamptz,
  updated_at  timestamptz not null default now()
);
create index wordpress_deliveries_state_idx on public.wordpress_deliveries (state);
create index wordpress_deliveries_client_idx on public.wordpress_deliveries (client_id);

alter table public.wordpress_deliveries enable row level security;
revoke all on table public.wordpress_deliveries from anon, authenticated, public;
grant select on table public.wordpress_deliveries to authenticated;
grant all on table public.wordpress_deliveries to service_role;
create policy "team reads wordpress deliveries" on public.wordpress_deliveries
  for select to authenticated using ((select public.is_team_member()));

-- Approved (from In Review) -> queue the blog for its client's WordPress site, when the
-- client is on WordPress and has a login. Sent back to review or rejected before it was
-- sent -> not sent.
create function public.blogs_queue_wordpress() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if new.status = 'approved' and old.status = 'in_review' then
    if exists (select 1 from public.clients c join public.client_wordpress w using (client_id)
               where c.client_id = new.client_id and c.platform = 'wordpress') then
      insert into public.wordpress_deliveries (blog_id, client_id)
        values (new.blog_id, new.client_id)
      on conflict (blog_id) do update
        -- Approved again: send it again (the pipeline updates the post it sent before, if any).
        set state = 'pending', attempts = 0, last_error = '', queued_at = now(), updated_at = now();
    end if;
  elsif old.status in ('approved', 'scheduled') and new.status in ('in_review', 'rejected') then
    update public.wordpress_deliveries
      set state = 'cancelled', last_error = 'approval withdrawn before it was sent', updated_at = now()
      where blog_id = new.blog_id and state in ('pending', 'failed');
  end if;
  return null;
end;
$$;

create trigger blogs_queue_wordpress
  after update of status on public.blogs
  for each row when (old.status is distinct from new.status)
  execute function public.blogs_queue_wordpress();

create trigger client_wordpress_after_delete
  after delete on public.client_wordpress
  for each row execute function public.client_wordpress_after_delete();

-- The featured image's alt text, so the image keeps it on the client's site.
alter table public.blogs add column featured_image_alt text not null default ''
  check (char_length(featured_image_alt) <= 500);

-- ---------------------------------------------------------------------------
-- Who may call what. Supabase grants new functions to anon and authenticated by
-- default: take that back, then grant only what each needs.
-- ---------------------------------------------------------------------------
revoke execute on function
  public.normalize_wordpress_url(text),
  public.set_client_wordpress(text, text, text, text),
  public.remove_client_wordpress(text),
  public.client_wordpress_after_delete(),
  public.client_wordpress_login(text),
  public.record_client_wordpress_test(text, boolean, text),
  public.blogs_queue_wordpress()
from public, anon, authenticated;
grant execute on function public.set_client_wordpress(text, text, text, text), public.remove_client_wordpress(text)
  to authenticated, service_role;
grant execute on function public.client_wordpress_login(text), public.record_client_wordpress_test(text, boolean, text)
  to service_role;
