-- Per-client article layout, edited in the admin panel (Edit settings > Article layout).
--
--   show_toc         the "In this article" contents box of jump links at the top of long
--                    posts (wp_blocks.py). true = as WP_TOC says (on by default); false =
--                    never for this client, also when an approved post is sent again.
--   hidden_graphics  in-article graphic kinds never used for this client (visuals.py): the
--                    writer is told not to plan them, and any that still come back are
--                    dropped before drawing. Empty = every kind may be used.

alter table public.clients
  add column show_toc boolean not null default true,
  add column hidden_graphics text[] not null default '{}'
    constraint clients_hidden_graphics_check check (
      hidden_graphics <@ array['flow', 'rating', 'checklist', 'timeline', 'comparison', 'cards', 'bar', 'donut', 'stats']::text[]
      and cardinality(hidden_graphics) <= 9);
