-- WordPress categories for a client's drafts (src/wp_categories.py).
--
-- Before, no category was ever set: WordPress filed every draft under its default category
-- ("Uncategorized"). Now the pipeline chooses 1-3 of the client's own categories, the way the
-- client files similar posts, and sets them on the draft. It never creates a category and never
-- uses the site's default one. Setting categories never publishes: a draft stays a draft.
--
--   blogs.wp_categories        the categories for the post: [{"id": 14, "name": "Legal Procedures"}]
--   blogs.wp_category_options  the site's categories when they were last read, for the panel to offer
--   blogs.wp_categories_set_by 'auto' (chosen by the pipeline), 'team' (changed in the panel) or ''
--
-- set_blog_wp_categories() is the panel's way to change them (admins and managers, as editing the
-- text). The team's choice is used as it is on every later send; the next "Send to WordPress as
-- draft" puts it on the draft.

alter table public.blogs
  add column wp_categories jsonb not null default '[]'::jsonb
    check (jsonb_typeof(wp_categories) = 'array' and jsonb_array_length(wp_categories) <= 10),
  add column wp_category_options jsonb not null default '[]'::jsonb
    check (jsonb_typeof(wp_category_options) = 'array' and jsonb_array_length(wp_category_options) <= 300),
  add column wp_categories_set_by text not null default ''
    check (wp_categories_set_by in ('', 'auto', 'team'));

create function public.set_blog_wp_categories(p_blog_id text, p_ids integer[])
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_who text;
  v_ids integer[] := coalesce(p_ids, '{}');
  v_chosen jsonb;
  v_why text;
begin
  if not public.rbac_allowed('blogs.review', 'set_blog_wp_categories', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can change a blog''s categories');
  end if;
  select * into v_blog from public.blogs where blog_id = p_blog_id for update;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  v_why := public.blog_text_locked(v_blog);
  if v_why <> '' then
    raise exception '%', v_why using errcode = '55000';
  end if;
  if cardinality(v_ids) = 0 then
    raise exception 'Choose at least one category.' using errcode = '22023';
  end if;
  if cardinality(v_ids) > 10 then
    raise exception 'Choose at most 10 categories.' using errcode = '22023';
  end if;
  -- Only categories the client's site has (as last read by the pipeline), in the order given.
  select coalesce(jsonb_agg(o order by array_position(v_ids, (o ->> 'id')::integer)), '[]'::jsonb)
    into v_chosen
    from jsonb_array_elements(v_blog.wp_category_options) o
   where (o ->> 'id') ~ '^[0-9]{1,10}$' and (o ->> 'id')::bigint = any (v_ids);
  if jsonb_array_length(v_chosen) <> cardinality(array(select distinct unnest(v_ids))) then
    raise exception 'A chosen category is not one of the client''s WordPress categories.' using errcode = '22023';
  end if;
  v_who := coalesce(nullif(public.audit_actor_email(auth.uid()), ''), 'unknown');
  update public.blogs
     set wp_categories = v_chosen, wp_categories_set_by = 'team'
   where blog_id = p_blog_id
  returning * into v_blog;
  insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
    values (p_blog_id, v_blog.status, v_blog.status, 'panel:' || v_who,
            'WordPress categories set in the admin panel: '
            || (select string_agg(c ->> 'name', ', ') from jsonb_array_elements(v_chosen) c));
  return jsonb_build_object('changed', true, 'blog', to_jsonb(v_blog));
end;
$$;
revoke execute on function public.set_blog_wp_categories(text, integer[]) from public, anon;
grant execute on function public.set_blog_wp_categories(text, integer[]) to authenticated;
