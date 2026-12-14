-- The Google Sheets library gives a tab's link without a path after the spreadsheet ID
-- (https://docs.google.com/spreadsheets/d/<id>#gid=…), so a client's view link has that form too.
-- Accept it, as well as the …/<id>/edit#gid=… form a browser shows.

alter table public.clients drop constraint clients_library_view_url_check;
alter table public.clients add constraint clients_library_view_url_check
  check (library_view_url = '' or (char_length(library_view_url) <= 500
    and library_view_url ~ '^https://docs\.google\.com/spreadsheets/d/[A-Za-z0-9_-]+(/[^\s#]*)?#gid=[0-9]+&fvid=[0-9]+$'));
