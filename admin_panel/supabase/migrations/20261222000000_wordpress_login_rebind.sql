-- A saved WordPress application password is never sent to a new site or used as a new user (#29).
--
-- Before: set_client_wordpress() kept the saved password when p_app_password was blank,
-- even when the site URL or the user name changed. Whoever could set a login could then
-- point it at a host they control and receive the client's password, through the
-- connection test or the pipeline's next delivery or sync, and blogs waiting to be sent
-- would go to that host too. (TK-1530 already limits the function to admins,
-- credentials.manage; this closes the hole for every caller.)
--
-- Now:
--   * Changing the site URL or the user name needs the application password again. A
--     blank password only keeps the saved one for the same site and the same user.
--   * When the site's host changes, blogs not yet sent to the client (pending or failed)
--     are cancelled. Approving one again sends it to the new site.
-- The pipeline also no longer syncs or updates, on the new site, a post it sent to the
-- old one (src/client_wordpress.py).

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
  v_new_host boolean;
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
  -- The saved password belongs to one site and one user: it never follows a change of either.
  if v_pw = '' and (v_url <> v_row.site_url or v_user <> v_row.username) then
    raise exception 'WordPress login: enter the application password again to change the site URL or user name (the saved one is never sent to another site or user)'
      using errcode = 'check_violation';
  end if;
  if v_pw <> '' and v_pw !~ '^[A-Za-z0-9]{16,128}$' then
    raise exception 'WordPress login: that is not an application password (Users > Profile > Application Passwords in WordPress: 24 letters and digits)'
      using errcode = 'check_violation';
  end if;
  select 'panel:' || coalesce(email, auth.uid()::text) into v_by from auth.users where id = auth.uid();
  v_by := left(coalesce(v_by, 'panel:' || auth.uid()::text), 200);

  if v_exists then
    v_changed := v_pw <> '' or v_url <> v_row.site_url or v_user <> v_row.username;
    v_new_host := substring(v_url from '^https://([^/]+)') <> substring(v_row.site_url from '^https://([^/]+)');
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
    -- Blogs approved for the old site are not sent to the new one without a new approval.
    if v_new_host then
      update public.wordpress_deliveries
         set state = 'cancelled',
             last_error = left('WordPress site changed to ' || substring(v_url from '^https://([^/]+)')
                               || ': approve the blog again to send it there', 1000),
             updated_at = now()
       where client_id = p_client_id and state in ('pending', 'failed');
    end if;
  else
    v_secret := vault.create_secret(v_pw, 'wordpress_app_password:' || p_client_id,
                                    'WordPress application password of client ' || p_client_id || ' (TK-1527)');
    insert into public.client_wordpress (client_id, site_url, username, secret_id, set_by)
      values (p_client_id, v_url, v_user, v_secret, v_by);
  end if;
  return jsonb_build_object('client_id', p_client_id, 'site_url', v_url, 'username', v_user);
end;
$$;

-- CREATE OR REPLACE keeps the grants; restated so this file stands on its own.
revoke execute on function public.set_client_wordpress(text, text, text, text) from public, anon;
grant execute on function public.set_client_wordpress(text, text, text, text) to authenticated, service_role;
