-- Editing a client's content profile researches it again with the changes.
--
-- Before, site research ran once per client. A niche, tone, audience, content pillar or keyword
-- changed in the panel later only replaced that one field: the rest of the saved profile (what
-- the business does, its offerings, the reader's next step) stayed as first researched, and the
-- topic ideas saved before the edit (backlog) were still used by Generate blog.
--
-- Now, when one of those settings or the website changes:
--   * clients.profile_changed_at is stamped. The pipeline sees it within seconds and rebuilds the
--     site profile with the team's settings as fixed facts (the rest made consistent with them),
--     then sets site_profiles.profile_updated_at; until then the client page says it is updating;
--   * the client's backlog ideas are dropped: they were chosen for the old profile, and the next
--     planning run makes new ones. Queued topics are kept; they are written with the client's
--     current tone and audience.

alter table public.clients add column profile_changed_at timestamptz;

create function public.clients_profile_stamp() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if new.niche is distinct from old.niche
     or new.tone_of_voice is distinct from old.tone_of_voice
     or new.target_audience is distinct from old.target_audience
     or new.content_pillars is distinct from old.content_pillars
     or new.keywords is distinct from old.keywords
     or new.website_url is distinct from old.website_url then
    new.profile_changed_at := now();
  else
    new.profile_changed_at := old.profile_changed_at;   -- only this trigger sets it
  end if;
  return new;
end
$$;
-- Named to run after clients_before_write (triggers fire in name order), so the fields are compared trimmed.
create trigger clients_profile_stamp
  before update on public.clients
  for each row execute function public.clients_profile_stamp();
revoke execute on function public.clients_profile_stamp() from public, anon, authenticated;

create function public.clients_profile_drop_backlog() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if new.profile_changed_at is distinct from old.profile_changed_at then
    update public.topic_plans
       set status = 'dropped', updated_at = now()
     where client_id = new.client_id and status = 'backlog';
  end if;
  return null;
end
$$;
create trigger clients_profile_drop_backlog
  after update on public.clients
  for each row execute function public.clients_profile_drop_backlog();
revoke execute on function public.clients_profile_drop_backlog() from public, anon, authenticated;
