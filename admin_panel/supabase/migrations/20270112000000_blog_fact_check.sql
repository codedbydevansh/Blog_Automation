-- Grounded research, step 8: the fact check on the blog's page.
--
-- The pipeline writes one summary per article it wrote from a research pack
-- (fact_check.FactCheckReport.panel_summary()): the research sources with their dates
-- (official / trusted, cited or not), the counts of supported, unsupported and contradicted
-- claims, and the flagged claims with what the source says. Supported claims are counted,
-- not listed. '{}' for blogs written before this, or without research.
--
-- Only the pipeline (service role) writes it; the team reads it with the blog, under the
-- blogs table's existing row rules.

alter table public.blogs
  add column fact_check jsonb not null default '{}'::jsonb
    check (jsonb_typeof(fact_check) = 'object' and pg_column_size(fact_check) <= 100000);

comment on column public.blogs.fact_check is
  'Research sources with dates and the fact-check result of the article as the pipeline wrote it (grounded research, step 8).';
