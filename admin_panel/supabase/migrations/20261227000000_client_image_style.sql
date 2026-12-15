-- Each client's featured image style (src/image_style.py).
--
-- Site research now also looks at the featured images already on the client's blog and
-- saves a written description of their shared look. New featured images are generated in
-- that style: new pictures every time, never copies of the client's own.
--
-- site_profiles (written by the pipeline only, as before):
--   image_style             {style, mode, text_on_image, layout, samples, found_on, model};
--                           {} when the blog showed no featured images
--   image_style_checked_at  when the blog was last looked at, so a blog without images is
--                           not looked at again on every run
--
-- clients (edited in the admin panel, like the other settings):
--   image_style  a style typed by the team; wins over the researched one ('' = researched)
--   image_text   whether the blog title is drawn on the image as a headline:
--                auto (as the client's own blog images do), on or off

alter table public.site_profiles
  add column image_style jsonb
    constraint site_profiles_image_style_check
    check (image_style is null or (jsonb_typeof(image_style) = 'object' and pg_column_size(image_style) <= 20000)),
  add column image_style_checked_at timestamptz;

alter table public.clients
  add column image_style text not null default ''
    constraint clients_image_style_check check (char_length(image_style) <= 700),
  add column image_text text not null default 'auto'
    constraint clients_image_text_check check (image_text in ('auto', 'on', 'off'));
