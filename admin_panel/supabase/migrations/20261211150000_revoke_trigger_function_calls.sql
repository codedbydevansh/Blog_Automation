-- Trigger functions are never meant to be called through the API.
-- Supabase grants EXECUTE on new functions to anon and authenticated directly,
-- so the earlier "revoke ... from public, anon" left signed-in users able to
-- call these two via /rest/v1/rpc. Triggers do not check EXECUTE when they
-- fire, so saving clients and the last-admin guard work exactly as before.
revoke execute on function public.keep_one_admin(), public.clients_before_write()
  from public, anon, authenticated;

-- rls_auto_enable() is Supabase's own event-trigger helper (it turns RLS on for
-- new tables). It is SECURITY DEFINER and was callable by anyone, signed in or
-- not. The event trigger keeps firing it after this revoke.
do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
  end if;
end $$;
