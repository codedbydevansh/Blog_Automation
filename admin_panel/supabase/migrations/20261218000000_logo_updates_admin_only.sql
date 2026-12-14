-- Issue #27 follow-up: members could still overwrite or move a client's live logo.
--
-- "team replaces client logos" let any team member UPDATE any object in the
-- client-logos bucket. Through the Storage API that means uploading over a
-- client's current logo (upsert: true) or moving it to another name, which
-- breaks the logo just as a delete did. The panel never needs it: it uploads
-- each logo to a new path with upsert: false and never moves files. Updates
-- are now admin-only; inserts (new uploads) are unchanged.

drop policy if exists "team replaces client logos" on storage.objects;

create policy "admins replace client logos" on storage.objects
  for update to authenticated
  using (bucket_id = 'client-logos' and (select public.is_team_admin()))
  with check (bucket_id = 'client-logos' and (select public.is_team_admin()));
