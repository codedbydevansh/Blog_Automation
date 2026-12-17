-- A new client starts with its Discord notifications OFF (approval cards and failure alerts).
-- Someone with clients.write turns them on from the client page when the client should
-- post to Discord. Existing clients keep the setting they have.
alter table public.clients alter column discord_notifications set default false;

comment on column public.clients.discord_notifications is
  'The client''s Discord messages (approval cards and failure alerts) on or off. Off for a new client.';
