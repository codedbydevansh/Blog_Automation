-- Site research is saved once per client (topic_planner.research_profile): the profile
-- (niche, audience, tone, pillars, ...) and now also the logo the website declares.
-- The admin panel shows both on the client page. Only the pipeline (service role) writes.
--
--   logo_url         the website's own logo (schema.org logo, header logo image or
--                    apple-touch-icon), '' when none was found
--   logo_checked_at  when the website was last searched for a logo, so a site with
--                    no logo is not searched again on every run

alter table public.site_profiles
  add column logo_url text not null default ''
    constraint site_profiles_logo_url_check
    check (logo_url = '' or (char_length(logo_url) <= 1000 and logo_url ~ '^https://[^\s"''<>]+$')),
  add column logo_checked_at timestamptz;
