-- Internal linking on any platform (TK-1526).
--
-- client_link_pools: per client, the pages and posts of the client's OWN website a new
-- blog may link to, found from its sitemap (or WordPress REST API, or a crawl of its key
-- pages and blog listing; robots.txt and the private-address guard apply). Refreshed by
-- the pipeline when older than LINK_POOL_HOURS (default 24) and by
-- `python src/runner.py --refresh-link-pools`. Blogs the team marks Published with a
-- live URL on the client's site are added to the pool when it is used, so they need no
-- refresh.
--
-- blogs.backlink_suggestions: older posts on the client's site that should link to the
-- new blog, with suggested anchor text. The pipeline cannot edit a client's site, so the
-- team adds these by hand (they are listed in the Blog_Library tab).
--
-- Who can do what
--   anon, outsiders           nothing
--   member, admin             read
--   service role (pipeline)   everything

create table public.client_link_pools (
  client_id     text primary key references public.clients (client_id) on update restrict on delete cascade,
  website_host  text not null default '' check (char_length(website_host) <= 253),
  targets       jsonb not null default '[]' check (jsonb_typeof(targets) = 'array' and jsonb_array_length(targets) <= 2000),
  sources       text[] not null default '{}' check (cardinality(sources) <= 20),
  notes         text[] not null default '{}' check (cardinality(notes) <= 20),
  last_error    text not null default '' check (char_length(last_error) <= 1000),
  refreshed_at  timestamptz,          -- last successful build
  attempted_at  timestamptz,          -- last try, successful or not
  updated_at    timestamptz not null default now()
);

alter table public.client_link_pools enable row level security;
revoke all on table public.client_link_pools from anon, authenticated, public;
grant select on table public.client_link_pools to authenticated;
grant all on table public.client_link_pools to service_role;
create policy "team reads link pools" on public.client_link_pools
  for select to authenticated using ((select public.is_team_member()));

alter table public.blogs
  add column backlink_suggestions jsonb not null default '[]'
    check (jsonb_typeof(backlink_suggestions) = 'array' and jsonb_array_length(backlink_suggestions) <= 20);
