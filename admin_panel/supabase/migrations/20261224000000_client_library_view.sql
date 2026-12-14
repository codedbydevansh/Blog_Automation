-- Each client's own view of the Blog_Library tab (admin panel: Blogs page and blog pages).
--
-- The library sync already adds a saved filter view per client to the Blog_Library tab
-- (blog_library.ensure_client_views). It now records that view's link here, so the panel can
-- open "this client's blogs in Google Sheets" in one click, next to each blog's own row link
-- (blogs.library_row_url).
--
-- Like last_planned_at and last_result, it is the pipeline's field: only the service role
-- (no auth.uid()) sets it; a panel insert starts it empty and a panel update keeps it.

alter table public.clients
  add column library_view_url text not null default ''
    check (library_view_url = '' or (char_length(library_view_url) <= 500
      and library_view_url ~ '^https://docs\.google\.com/spreadsheets/d/[A-Za-z0-9_-]+/[^\s#]*#gid=[0-9]+&fvid=[0-9]+$'));

create or replace function public.clients_before_write() returns trigger
language plpgsql set search_path = ''
as $$
declare
  v text := btrim(coalesce(new.website_url, ''));
  m text[];
begin
  if v !~* '^[a-z][a-z0-9+.-]*://' then
    v := 'https://' || v;
  end if;
  m := regexp_match(v, '^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)([^?#]*)', '');
  if m is not null then
    v := lower(m[1]) || '://' || lower(m[2]) || m[3];
  end if;
  v := regexp_replace(v, '/+$', '');          -- no trailing slash
  new.website_url := v;
  new.name := btrim(new.name);
  new.niche := btrim(new.niche);
  new.target_audience := btrim(new.target_audience);
  new.tone_of_voice := btrim(new.tone_of_voice);
  new.logo_url := btrim(new.logo_url);
  new.notes := btrim(new.notes);
  -- trimmed, no blanks, no repeats (first spelling wins)
  new.keywords := coalesce((
    select array_agg(k order by first_pos) from (
      select (array_agg(btrim(k) order by pos))[1] as k, min(pos) as first_pos
      from unnest(new.keywords) with ordinality as t(k, pos)
      where btrim(k) <> '' group by lower(btrim(k))) s), '{}');
  new.content_pillars := coalesce((
    select array_agg(k order by first_pos) from (
      select (array_agg(btrim(k) order by pos))[1] as k, min(pos) as first_pos
      from unnest(new.content_pillars) with ordinality as t(k, pos)
      where btrim(k) <> '' group by lower(btrim(k))) s), '{}');
  if tg_op = 'INSERT' then
    if auth.uid() is not null then
      -- A signed-in user's new client is theirs, and has no pipeline results yet.
      new.created_at := now();
      new.created_by := auth.uid();
      new.updated_at := now();
      new.updated_by := auth.uid();
      new.last_planned_at := null;
      new.last_result := '';
      new.library_view_url := '';
    end if;
  else
    new.client_id := old.client_id;
    new.created_at := old.created_at;
    new.created_by := old.created_by;
    new.updated_at := now();
    new.updated_by := coalesce(auth.uid(), old.updated_by);
    if auth.uid() is not null then      -- the panel never writes the pipeline's fields
      new.last_planned_at := old.last_planned_at;
      new.last_result := old.last_result;
      new.library_view_url := old.library_view_url;
    end if;
  end if;
  return new;
end;
$$;
