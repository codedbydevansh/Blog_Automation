-- One sender per WordPress delivery (#32).
--
-- Before: the Discord approve path (client_wordpress.deliver right after approval), the
-- bot's WordPress loop and `runner.py --sync-wordpress` could all pick up the same pending
-- row and post it, so the client's site could get the same blog twice.
--
-- Now a sender first claims the row: claim_wordpress_delivery() moves it from pending or
-- failed to 'sending' in one UPDATE and returns it. Two claims of the same row are
-- serialised by Postgres: the second sees 'sending' and gets nothing back, so it does not
-- post. The sender then sets sent, failed or cancelled as before. A claim older than 15
-- minutes (a sender that crashed mid-send) can be taken over.
--
-- A blog approved again while it is being sent is not re-queued under the sender: the
-- send in progress carries it.

alter table public.wordpress_deliveries drop constraint wordpress_deliveries_state_check;
alter table public.wordpress_deliveries add constraint wordpress_deliveries_state_check
  check (state in ('pending', 'sending', 'sent', 'failed', 'cancelled'));

-- For the pipeline only (service role): the claimed row, or no row when someone else has it
-- or it is not waiting to be sent.
create function public.claim_wordpress_delivery(p_blog_id text)
returns setof public.wordpress_deliveries
language sql security definer set search_path = ''
as $$
  update public.wordpress_deliveries
     set state = 'sending', updated_at = now()
   where blog_id = p_blog_id
     and (state in ('pending', 'failed')
          or (state = 'sending' and updated_at < now() - interval '15 minutes'))
  returning *;
$$;

create or replace function public.blogs_queue_wordpress() returns trigger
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
        set state = 'pending', attempts = 0, last_error = '', queued_at = now(), updated_at = now()
        -- ... unless it is being sent right now: a second sender must not get it (#32).
        where public.wordpress_deliveries.state <> 'sending';
    end if;
  elsif old.status in ('approved', 'scheduled') and new.status in ('in_review', 'rejected') then
    update public.wordpress_deliveries
      set state = 'cancelled', last_error = 'approval withdrawn before it was sent', updated_at = now()
      where blog_id = new.blog_id and state in ('pending', 'failed');
  end if;
  return null;
end;
$$;

revoke execute on function public.claim_wordpress_delivery(text), public.blogs_queue_wordpress()
  from public, anon, authenticated;
grant execute on function public.claim_wordpress_delivery(text) to service_role;
