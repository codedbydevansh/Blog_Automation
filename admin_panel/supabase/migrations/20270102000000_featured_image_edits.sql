-- Editing a blog's featured image on its page in the admin panel (admins and managers,
-- blogs.review). No AI is called: the image is never generated again.
--
--   Replace     the team uploads its own PNG, JPEG or WebP to blog-images/uploads/<uuid>.<ext>
--   Remove      the blog has no featured image (remove_featured_image)
--   Logo        on or off, its corner (top-left, top-right, bottom-left, bottom-right) and size
--               (small, medium, large)
--   Headline    the blog title set on the image, on or off
--   Alt text    save_image_alt
--   Preview     request_image_preview leaves an 'image_preview' request in blog_actions; the
--               pipeline (BlogActionWatch) draws the logo and headline with the same code that
--               makes the images and stores the result. apply_image_preview makes it the blog's
--               featured image.
--
-- The logo and headline are drawn on a clean copy of the picture (image_base_url): the
-- generated image before its logo and headline, kept for blogs written from now on, or the
-- team's upload. An image made before this has its logo in the picture: its logo and headline
-- change only after a replacement is uploaded.

-- ---------------------------------------------------------------------------
-- The image's clean copy and settings
-- ---------------------------------------------------------------------------
alter table public.blogs
  add column image_base_url  text not null default ''
    check (image_base_url = '' or image_base_url ~ '^https://[^\s]+$'),
  add column image_settings  jsonb not null default '{}'::jsonb
    check (jsonb_typeof(image_settings) = 'object' and pg_column_size(image_settings) <= 2000),
  add column image_edited_at timestamptz,
  add column image_edited_by text not null default '' check (char_length(image_edited_by) <= 320);

-- The settings the panel may send: {"logo": bool, "position": corner, "size": small|medium|large,
-- "headline": bool}. Returns them clean, or raises.
create function public.clean_image_settings(p jsonb) returns jsonb
language plpgsql immutable set search_path = ''
as $$
begin
  if p is null or jsonb_typeof(p) <> 'object' then
    raise exception 'The image settings are missing.' using errcode = '22023';
  end if;
  if jsonb_typeof(p -> 'logo') is distinct from 'boolean' or jsonb_typeof(p -> 'headline') is distinct from 'boolean' then
    raise exception 'Logo and headline must be on or off.' using errcode = '22023';
  end if;
  if coalesce(p ->> 'position', '') not in ('top-left', 'top-right', 'bottom-left', 'bottom-right') then
    raise exception 'The logo position must be a corner of the image.' using errcode = '22023';
  end if;
  if coalesce(p ->> 'size', '') not in ('small', 'medium', 'large') then
    raise exception 'The logo size must be small, medium or large.' using errcode = '22023';
  end if;
  return jsonb_build_object('logo', (p ->> 'logo')::boolean, 'position', p ->> 'position',
                            'size', p ->> 'size', 'headline', (p ->> 'headline')::boolean);
end
$$;
revoke execute on function public.clean_image_settings(jsonb) from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- The team's uploads
-- ---------------------------------------------------------------------------
-- Only under uploads/, only a random name: an upload never replaces an image a blog uses.
create policy "blogs.review uploads blog images" on storage.objects
  for insert to authenticated with check (
    bucket_id = 'blog-images'
    and name ~ '^uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(png|jpg|webp)$'
    and (select public.my_permission('blogs.review'))
  );

-- ---------------------------------------------------------------------------
-- Preview requests (blog_actions kind image_preview)
-- ---------------------------------------------------------------------------
alter table public.blog_actions drop constraint blog_actions_kind_check;
alter table public.blog_actions
  add constraint blog_actions_kind_check check (kind in ('wordpress_draft', 'sheet_sync', 'image_preview')),
  -- What was asked: {"settings": {...}, "upload": "uploads/<uuid>.png" | ""}.
  add column payload jsonb not null default '{}'::jsonb
    check (jsonb_typeof(payload) = 'object' and pg_column_size(payload) <= 6000),
  -- What the pipeline made: {"base_url": clean copy, "settings": {...} as drawn}.
  add column result jsonb not null default '{}'::jsonb
    check (jsonb_typeof(result) = 'object' and pg_column_size(result) <= 4000);

create function public.request_image_preview(p_blog_id text, p_settings jsonb, p_upload text default '')
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_row public.blog_actions;
  v_uid uuid := auth.uid();
  v_why text;
  v_settings jsonb;
  v_upload text := coalesce(p_upload, '');
  v_payload jsonb;
begin
  if not public.rbac_allowed('blogs.review', 'request_image_preview', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can change a blog''s image');
  end if;
  select * into v_blog from public.blogs where blog_id = p_blog_id;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  v_why := public.blog_text_locked(v_blog);
  if v_why <> '' then
    raise exception '%', v_why using errcode = '55000';
  end if;
  if v_blog.request_id !~ '^req_[A-Za-z0-9]{6,40}$' then
    raise exception 'The blog has no request ID to file its image under.' using errcode = '55000';
  end if;
  v_settings := public.clean_image_settings(p_settings);
  if v_upload <> '' then
    if v_upload !~ '^uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(png|jpg|webp)$' then
      raise exception 'That is not an uploaded image.' using errcode = '22023';
    end if;
    if not exists (select 1 from storage.objects o where o.bucket_id = 'blog-images' and o.name = v_upload) then
      raise exception 'The uploaded image was not found. Choose the file again.' using errcode = 'P0002';
    end if;
  elsif v_blog.image_base_url = '' then
    raise exception 'This image was made before image editing, so its logo is part of the picture. Upload a replacement to change the logo or headline.'
      using errcode = '55000';
  end if;
  -- 'from': the image this preview would replace (apply_image_preview refuses it once that changed).
  v_payload := jsonb_build_object('settings', v_settings, 'upload', v_upload, 'from', v_blog.featured_image_url);
  select * into v_row from public.blog_actions
    where blog_id = p_blog_id and kind = 'image_preview' and status in ('queued', 'working')
    for update;
  if found then
    if v_row.status = 'working' then
      raise exception 'A preview is being made. Try again in a few seconds.' using errcode = '55000';
    end if;
    update public.blog_actions set payload = v_payload, requested_by = v_uid,
        requested_by_email = public.audit_actor_email(v_uid), updated_at = now()
      where id = v_row.id returning * into v_row;
  else
    insert into public.blog_actions (blog_id, kind, payload, requested_by, requested_by_email)
      values (p_blog_id, 'image_preview', v_payload, v_uid, public.audit_actor_email(v_uid))
      returning * into v_row;
  end if;
  return to_jsonb(v_row);
end;
$$;

-- "Use this image": the preview becomes the blog's featured image. Only while the blog still
-- has the image the preview was made from (an older preview would undo a later change).
create function public.apply_image_preview(p_action_id bigint) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_action public.blog_actions;
  v_blog public.blogs;
  v_uid uuid := auth.uid();
  v_who text;
  v_why text;
  v_base text;
begin
  if not public.rbac_allowed('blogs.review', 'apply_image_preview', coalesce(p_action_id::text, '')) then
    return public.rbac_denial('Only admins and managers can change a blog''s image');
  end if;
  select * into v_action from public.blog_actions where id = p_action_id;
  if not found or v_action.kind <> 'image_preview' then
    raise exception 'That preview no longer exists.' using errcode = 'P0002';
  end if;
  if v_action.status <> 'done' or v_action.result_url !~ '^https://' then
    raise exception 'That preview is not ready.' using errcode = '55000';
  end if;
  select * into v_blog from public.blogs where blog_id = v_action.blog_id for update;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  v_why := public.blog_text_locked(v_blog);
  if v_why <> '' then
    raise exception '%', v_why using errcode = '55000';
  end if;
  if coalesce(v_action.payload ->> 'from', '') is distinct from v_blog.featured_image_url then
    raise exception 'The image changed after this preview was made. Make a new preview.' using errcode = '55000';
  end if;
  v_base := coalesce(v_action.result ->> 'base_url', '');
  if v_base !~ '^https://[^\s]+$' then
    v_base := v_blog.image_base_url;
  end if;
  v_who := coalesce(nullif(public.audit_actor_email(v_uid), ''), 'unknown');
  update public.blogs
    set featured_image_url = v_action.result_url,
        image_base_url = v_base,
        image_settings = public.clean_image_settings(v_action.result -> 'settings'),
        featured_image_alt = case when featured_image_alt = '' then left(title, 500) else featured_image_alt end,
        image_edited_at = now(), image_edited_by = v_who
    where blog_id = v_blog.blog_id
    returning * into v_blog;
  insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
    values (v_blog.blog_id, v_blog.status, v_blog.status, 'panel:' || v_who,
            case when coalesce(v_action.payload ->> 'upload', '') <> ''
                 then 'Featured image replaced in the admin panel'
                 else 'Featured image logo or headline changed in the admin panel' end);
  return jsonb_build_object('changed', true, 'blog', to_jsonb(v_blog));
end;
$$;

create function public.remove_featured_image(p_blog_id text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_uid uuid := auth.uid();
  v_who text;
  v_why text;
begin
  if not public.rbac_allowed('blogs.review', 'remove_featured_image', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can change a blog''s image');
  end if;
  select * into v_blog from public.blogs where blog_id = p_blog_id for update;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  v_why := public.blog_text_locked(v_blog);
  if v_why <> '' then
    raise exception '%', v_why using errcode = '55000';
  end if;
  if v_blog.featured_image_url = '' then
    return jsonb_build_object('changed', false, 'blog', to_jsonb(v_blog));
  end if;
  v_who := coalesce(nullif(public.audit_actor_email(v_uid), ''), 'unknown');
  -- The clean copy stays: a preview can bring the picture back.
  update public.blogs
    set featured_image_url = '', image_edited_at = now(), image_edited_by = v_who
    where blog_id = p_blog_id
    returning * into v_blog;
  insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
    values (p_blog_id, v_blog.status, v_blog.status, 'panel:' || v_who, 'Featured image removed in the admin panel');
  return jsonb_build_object('changed', true, 'blog', to_jsonb(v_blog));
end;
$$;

create function public.save_image_alt(p_blog_id text, p_alt text) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_blog public.blogs;
  v_uid uuid := auth.uid();
  v_who text;
  v_why text;
  v_alt text := btrim(regexp_replace(regexp_replace(coalesce(p_alt, ''), '<[^>]*>', '', 'g'), '\s+', ' ', 'g'));
begin
  if not public.rbac_allowed('blogs.review', 'save_image_alt', left(coalesce(p_blog_id, ''), 300)) then
    return public.rbac_denial('Only admins and managers can change a blog''s image');
  end if;
  select * into v_blog from public.blogs where blog_id = p_blog_id for update;
  if not found then
    raise exception 'That blog no longer exists.' using errcode = 'P0002';
  end if;
  v_why := public.blog_text_locked(v_blog);
  if v_why <> '' then
    raise exception '%', v_why using errcode = '55000';
  end if;
  if char_length(v_alt) > 500 then
    raise exception 'The alt text is longer than 500 characters.' using errcode = '22023';
  end if;
  if v_alt = v_blog.featured_image_alt then
    return jsonb_build_object('changed', false, 'blog', to_jsonb(v_blog));
  end if;
  v_who := coalesce(nullif(public.audit_actor_email(v_uid), ''), 'unknown');
  update public.blogs
    set featured_image_alt = v_alt, image_edited_at = now(), image_edited_by = v_who
    where blog_id = p_blog_id
    returning * into v_blog;
  insert into public.blog_status_history (blog_id, from_status, to_status, changed_by, note)
    values (p_blog_id, v_blog.status, v_blog.status, 'panel:' || v_who, 'Featured image alt text edited in the admin panel');
  return jsonb_build_object('changed', true, 'blog', to_jsonb(v_blog));
end;
$$;

revoke execute on function public.request_image_preview(text, jsonb, text), public.apply_image_preview(bigint),
  public.remove_featured_image(text), public.save_image_alt(text, text) from public, anon;
grant execute on function public.request_image_preview(text, jsonb, text), public.apply_image_preview(bigint),
  public.remove_featured_image(text), public.save_image_alt(text, text) to authenticated;
