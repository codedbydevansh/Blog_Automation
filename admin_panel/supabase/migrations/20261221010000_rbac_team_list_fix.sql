-- Roles and permissions, follow-up (TK-1530): team_member_list() failed on Supabase with
-- "structure of query does not match function result type", because auth.users.email is
-- varchar there and the function returns text. The email it joins in is now cast to text.
-- Nothing else changes; the function keeps its signature and grants.

create or replace function public.team_member_list()
returns table (user_id uuid, email text, role text, active boolean, created_at timestamptz,
               added_by_email text, deactivated_at timestamptz, last_sign_in_at timestamptz)
language plpgsql stable security definer set search_path = ''
as $$
begin
  if not public.my_permission('users.manage') then
    raise exception 'Only admins can see the team list' using errcode = 'insufficient_privilege';
  end if;
  return query
    select m.user_id, m.email, m.role, m.active, m.created_at,
           coalesce(a.email::text, ''), m.deactivated_at, u.last_sign_in_at
    from public.team_members m
    left join auth.users u on u.id = m.user_id
    left join auth.users a on a.id = m.added_by
    order by m.created_at, m.email;
end;
$$;

revoke execute on function public.team_member_list() from public, anon;
grant execute on function public.team_member_list() to authenticated;
