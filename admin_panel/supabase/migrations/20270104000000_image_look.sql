-- Featured image looks (image_style.Look): each image records how it was drawn, the client's
-- brand look or a fresh one (2 of every 5 images), in blogs.image_settings.look:
--   {"mode": "brand"|"fresh", "layout": "left"|"right"|"bottom",
--    "tone": "dark"|"light"|"highlight", "art": "" | a fresh art direction id}
-- The pipeline writes it when it makes the image. An edit in the admin panel draws the image
-- again with the same look and saves it back through clean_image_settings(), which until now
-- kept only logo/position/size/headline and so dropped it. A missing or invalid look is left
-- out (the image is then drawn in the original look), as before.
create or replace function public.clean_image_settings(p jsonb) returns jsonb
language plpgsql immutable set search_path = ''
as $$
declare
  v jsonb;
  l jsonb;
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
  v := jsonb_build_object('logo', (p ->> 'logo')::boolean, 'position', p ->> 'position',
                          'size', p ->> 'size', 'headline', (p ->> 'headline')::boolean);
  l := p -> 'look';
  if jsonb_typeof(l) = 'object'
     and coalesce(l ->> 'mode', '') in ('brand', 'fresh')
     and coalesce(l ->> 'layout', '') in ('left', 'right', 'bottom')
     and coalesce(l ->> 'tone', '') in ('dark', 'light', 'highlight')
     and coalesce(l ->> 'art', '') ~ '^[a-z0-9-]{0,24}$' then
    v := v || jsonb_build_object('look', jsonb_build_object(
      'mode', l ->> 'mode', 'layout', l ->> 'layout', 'tone', l ->> 'tone', 'art', coalesce(l ->> 'art', '')));
  end if;
  return v;
end
$$;
revoke execute on function public.clean_image_settings(jsonb) from public, anon, authenticated;
