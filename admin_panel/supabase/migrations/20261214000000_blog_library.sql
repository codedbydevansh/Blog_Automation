-- Blog library (TK-1524): every generated blog, with everything needed to copy it into
-- a client's CMS. Supabase is the single source of truth. The "Blog_Library" tab of the
-- Google Sheet is a one-way mirror, written by the pipeline from this table by blog_id
-- (a sheet edit is overwritten by the next sync; there is no two-way merge).
--
-- Who can do what (unchanged)
--   anon, outsiders           nothing
--   member, admin             read
--   service role (pipeline)   everything
--
-- Blog IDs
--   planned article   client_id + '-' + plan_id      CL-0001-tp_3f9a1c2b7d   (as before)
--   row typed in      client_id + '-' + request_id   CL-0001-req_8Kd2mQ4xYz  (new: plan_id is null;
--                     the row's Website matched the client in the registry)

alter table public.blogs alter column plan_id drop not null;

alter table public.blogs drop constraint blogs_id_is_client_plus_plan;
alter table public.blogs add constraint blogs_id_is_client_plus_plan_or_request check (
  (plan_id is not null and blog_id = client_id || '-' || plan_id)
  or (plan_id is null and request_id ~ '^req_[A-Za-z0-9]{6,40}$' and blog_id = client_id || '-' || request_id)
);

alter table public.blogs
  add column slug               text not null default '' check (char_length(slug) <= 200),
  add column seo_title          text not null default '' check (char_length(seo_title) <= 300),
  add column meta_description   text not null default '' check (char_length(meta_description) <= 500),
  add column secondary_keywords text[] not null default '{}' check (cardinality(secondary_keywords) <= 30),
  add column content_html       text not null default '' check (char_length(content_html) <= 1000000),
  add column word_count         integer check (word_count is null or word_count >= 0),
  add column featured_image_url text not null default '' check (featured_image_url = '' or featured_image_url ~ '^https?://[^\s]+$'),
  add column internal_links     jsonb not null default '[]' check (jsonb_typeof(internal_links) = 'array'),
  add column wp_post_id         integer check (wp_post_id is null or wp_post_id > 0),
  add column draft_url          text not null default '' check (char_length(draft_url) <= 1000),
  add column generated_at       timestamptz,
  -- Mirror bookkeeping: revision goes up on every real change; sheet_dirty says the
  -- sheet row is behind. The sync clears sheet_dirty only for the revision it wrote, so
  -- a change made while it was writing is mirrored by the next sync.
  add column revision           integer not null default 1,
  add column sheet_dirty        boolean not null default true;

create index blogs_sheet_dirty_idx on public.blogs (updated_at) where sheet_dirty;

create function public.blogs_before_update() returns trigger
language plpgsql set search_path = ''
as $$
begin
  -- A write that changes only the mirror bookkeeping is not a change to the blog.
  if (to_jsonb(new) - 'sheet_dirty' - 'updated_at' - 'revision')
     is distinct from (to_jsonb(old) - 'sheet_dirty' - 'updated_at' - 'revision') then
    new.updated_at := now();
    new.revision := old.revision + 1;
    new.sheet_dirty := true;
  else
    new.updated_at := old.updated_at;
    new.revision := old.revision;
  end if;
  return new;
end
$$;

create trigger blogs_before_update
  before update on public.blogs
  for each row execute function public.blogs_before_update();

revoke execute on function public.blogs_before_update() from public, anon, authenticated;
