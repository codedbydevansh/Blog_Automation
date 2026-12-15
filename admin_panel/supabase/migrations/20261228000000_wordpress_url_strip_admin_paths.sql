-- A WordPress login saved with the login or dashboard address as its site URL.
--
-- People paste what is in their browser: https://example.com/wp-login.php or
-- https://example.com/wp-admin/. Every call then went to .../wp-login.php/wp-json/...,
-- which answers with the login page, and the connection test said "The site answered,
-- but not with WordPress REST API data". normalize_wordpress_url() now cuts WordPress's
-- own paths off (wp-login.php, wp-admin, wp-json, xmlrpc.php) and keeps a sub-folder
-- install (https://example.com/blog/wp-admin -> https://example.com/blog).
--
-- Saved logins are corrected in place. The host does not change, so the saved
-- application password stays bound to the same site (see 20261222000000).

create or replace function public.normalize_wordpress_url(p_url text) returns text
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
  v := regexp_replace(v, '/(wp-login\.php|wp-admin|wp-json|xmlrpc\.php)(/.*)?$', '', 'i');
  return regexp_replace(v, '/+$', '');
end;
$$;

update public.client_wordpress
   set site_url = public.normalize_wordpress_url(site_url),
       tested_at = null, test_ok = null, test_message = ''
 where site_url <> public.normalize_wordpress_url(site_url);
