# Blog automation: rules for working on this repo

## Facts must come from the run's sources
- Posts are written from a research pack fetched in the same run (`src/research.py`, settings in
  `config/grounding.json`, search key `TAVILY_API_KEY` in `.env`). Never let a stage fill facts from
  model memory.
- Do not remove or weaken: the research step and `NEEDS_RESEARCH`, the grounded prompt
  (`src/grounding.py`), the humanizer fact lock (`fact_check.same_facts`, `_autofixed` undo), the fact
  check and its gate rules (`fact_check.py`, `content_evaluator.apply_fact_check`), the outdated-law
  rules in `src/legal_checks.py`, or the sources and fact check on the Discord card and blog page.
- A contradicted or outdated claim fails a post. On a legal, tax, financial, medical or government topic,
  so does any unsupported legal claim. Only lower these bars when the user asks.
- Only change the article's "Last updated" date when its facts were checked again.

## Nothing is published without a person
- Every post waits for a person to approve it in Discord or the admin panel. Never add auto-publish.
- Before changing an API integration (Tavily, Exa, Jina Reader, OpenRouter, WordPress, Discord, Google
  Sheets, Supabase), read its current official docs; do not rely on memory for endpoints or model IDs.

## Checks before saying a change is done
- `.venv/Scripts/python -m pytest -q` (tests use fakes only: no network, no WordPress or Discord writes).
- `.venv/Scripts/python -m ruff check <changed files>`: no findings beyond what the file had before.
- Admin panel changes: `npm test` in `admin_panel/`; bump the `?v=` of a changed module or stylesheet.
- End-to-end without writing anywhere: `python src/runner.py --dry-run-topic "<topic>" --keywords "a, b"`
  (output in `logs/dry_runs/`). Published legal/tax posts: `python src/runner.py --recheck-published`.

## Working with the user
- Ask before every commit, push, GitHub change, Supabase migration or ticket update.
- No AI attribution lines in commits, PRs or comments.
- Secrets live only in `.env`; never print or commit them.
