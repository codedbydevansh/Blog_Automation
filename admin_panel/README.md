# Admin panel: client registry

One place to manage every client we write blogs for. Add a client's website, set its platform and content profile, and pause or reactivate it. The blog pipeline reads these settings for site research, topic planning and generation. Paused clients are skipped.

```
admin_panel/
├── index.html, app.js, icons.js              # the panel: static files, no build step
├── urls.js, calendar.js, overview.js          # its rules and maths, kept apart so they can be tested
├── boot.js                                   # applies the saved theme and sidebar before the first paint
├── styles/                                   # the design system; styles/README.md documents it and how to add a page
├── config.example.js                         # copy to config.js (git-ignored) with your project's URL and anon key
├── supabase/migrations/                      # tables, Row Level Security, logo bucket: run once
├── tests/                                    # URL rules, database access per role, UI flows
└── package.json                              # test tooling only (npm test)
```

The pipeline side is [`src/client_registry.py`](../src/client_registry.py).

## How access is protected

| Who | Can do |
|---|---|
| Not signed in | Nothing. Every table, function and logo is refused |
| Signed in, but not in `team_members` | Nothing. Every policy requires team membership, so queries return no rows and writes are refused |
| **member** | View clients, blogs, the overview and alerts (and mark alerts read); change a blog's editorial status (approve, reject, schedule, mark published); add, edit, pause and reactivate clients; move planned blogs and change or swap their topics in the content calendar; upload new logos (never over an existing file), and delete old logo files no client uses any more |
| **admin** | Everything a member can do, plus delete clients (only ones with no blogs), overwrite, move or delete any logo file, and add, remove or change team members |
| Pipeline (service-role key) | Reads clients; writes planning results and `blogs` records |

- **There is no public sign-up.** People are invited from the Supabase dashboard, then an admin adds them to the team in the panel. Magic links never create accounts.
- **Access is enforced in the database** by Postgres Row Level Security, not by hiding buttons. A direct REST call with the anon key gets exactly what the panel would: nothing without a team login. `tests/database.test.mjs` checks this for every role.
- The browser only ever holds the **anon (publishable) key**. The **service-role key** bypasses RLS, so it lives only in the pipeline's `.env`.
- **Logos are in a private bucket.** The panel shows them through 10-minute signed URLs, and uploads are limited to PNG, JPEG or WebP under 5 MB.
- **WordPress logins (TK-1527)** are the only CMS credentials kept, and only for clients on WordPress. The application password is stored in Supabase Vault; the team can set, rotate and remove it but never read it back (the panel sees only site, user, when it was set and the last test). Only the pipeline's service role can read it. The Notes field must still never hold credentials.
- **Website URLs** are normalised (https://, lower-case host, no trailing slash) and validated in the browser *and* in the database. IP addresses, `localhost` and `user:password@` addresses are refused. The crawler still applies its own SSRF checks (TK-1508) on every fetch.

## IDs

- **Client ID:** `CL-0001`, `CL-0002`, … assigned by the database. It never changes and is never reused.
- **Blog ID:** client ID + plan ID, e.g. `CL-0001-tp_3f9a1c2b7d`. The database enforces this shape and one plan per blog, so two clients can never resolve to the same record.

Plans now link to Sheet1 by ID: the **Blog ID** column (V) and the **Topic Plan ID** column (T). The `Topic_Plans - <site>` tabs gain `client_id` and `blog_id` columns and no longer write `sheet_row`, whose numbers clashed between sites. Older rows keep their row number, which the client page shows as "Legacy Sheet1 row" for reference only.

## Setup (once, about 15 minutes)

### 1. Create the database

1. Create a project at [supabase.com](https://supabase.com) (or use an existing one).
2. **SQL Editor → New query**, paste each file in [`supabase/migrations/`](supabase/migrations/) in name order (client registry, function grants, publishing schedules, topic planner state, blog library, registry hardening, blog status flow and its flag-history follow-up, client link pools, client WordPress logins, admin-only logo updates, content calendar, overview and alerts), then **Run**. With the Supabase CLI, `supabase db push` does the same.

### 2. Lock down sign-in

In **Authentication**:

- **Sign In / Providers → Email:** turn **Allow new users to sign up** *off*. Leave email + password on. Magic links keep working for existing accounts.
- **URL Configuration:** set **Site URL** to where the panel is hosted (e.g. `https://admin.yourcompany.com/`), and add the same address under **Redirect URLs**. Invite, magic-link and password-reset emails send people there.
- Optional: in **Sign In / Providers**, set a minimum password length of 12 to match the panel.

### 3. Make yourself the first admin

1. **Authentication → Users → Invite user** with your work email. Open the email and set a password; the panel asks for one on first visit.
2. In the **SQL Editor**:

   ```sql
   insert into public.team_members (user_id, email, role)
   select id, email, 'admin' from auth.users where lower(email) = lower('you@yourcompany.com');
   ```

From then on, add people from the panel: invite them in the dashboard first, then **Team members → Add to team**.

### 4. Point the panel at the project

```bash
cp admin_panel/config.example.js admin_panel/config.js
```

Fill in **Project URL** and the **anon / publishable key** from **Project Settings → API**. Never put the service-role or secret key here.

### 5. Host it

The panel is static files, so any static host works: Cloudflare Pages, Netlify, Vercel, GitHub Pages or an internal web server. Upload the `admin_panel/` folder **with your `config.js`**. The panel can't be opened as a `file://` page, so to try it locally:

```bash
cd admin_panel && python -m http.server 8788 --bind 127.0.0.1
# open http://127.0.0.1:8788/ and add http://127.0.0.1:8788/ to the Redirect URLs in step 2
```

`index.html` sets a strict Content-Security-Policy. supabase-js is pinned to one version with a Subresource Integrity hash, so a changed CDN file is refused. If your host lets you set headers, also send `X-Frame-Options: DENY` (a meta tag can't do that). If you point the panel at a local Supabase stack on another port, add that port to `connect-src`.

### 6. Deploy the connection-test function (WordPress clients only)

The **Test connection** button on a client's WordPress card calls the `wp-connection-test` Edge Function, which checks the caller is on the team, reads the saved login with the service role and signs in to the client's site. Deploy it once:

```bash
supabase functions deploy wp-connection-test --project-ref YOUR-PROJECT
```

It uses the `SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_SERVICE_ROLE_KEY` that Supabase provides to every function; nothing else to set. Without it, use `python src/runner.py --test-wordpress --client CL-0001` instead.

### 7. Connect the pipeline

Add these to the pipeline's `.env`, using the values from **Project Settings → API**:

```env
SUPABASE_URL=https://YOUR-PROJECT.supabase.co
SUPABASE_SERVICE_ROLE_KEY=...   # service_role (or sb_secret_...) key: server only, never in the panel
```

With both set:

- **Research and planning** use the registry's **active** clients instead of the `Sites` tab and `RESEARCH_SITE_URL`. Paused clients are never researched.
- **Each client's settings** feed site research and topic planning (niche, target audience, tone of voice, content pillars, keywords) and generation (the brief's brand voice and the queued row's audience and tone). A blank field keeps what research detected. The decision log for each run lists which settings came from the registry and which were detected.
- **Its logo** (uploaded, else its URL) goes on its featured images. Without one, the logo is found on the website as before.
- **Generation:** rows of a paused client stay untouched in the sheet and run once it is reactivated. If the registry can't be reached, nothing is planned, planned rows wait, and a Discord alert is sent. A planned row whose topic plan can't be loaded (Supabase or the `Topic_Plans` tab did not answer) also waits, so a paused or scheduled client's row is never generated just because its plan was out of reach. The pipeline never falls back to the `Sites` tab, which could research a paused client.
- **Planned articles** get a `blogs` record (status Created). Each generation moves it through the status flow (Generating, then In Review or Failed) and records the request ID.
- **Blog status (TK-1525).** A client's page shows each blog's status, its review flag or error, and who changed it last. **Change status** offers the moves allowed from there: approve, reject, schedule (date and time), mark published with the live URL (for blogs posted by hand on Webflow, Shopify or a custom site), or step back. **History** lists every change. The database (`move_blog_status`) checks each move and records who made it; members and admins can make the same moves.
- **Content calendar (TK-1528).** The next 2-4 weeks of each scheduled client's blogs (date and time in the client's time zone, topic, focus keyword, blog status), for all clients or one. Move a blog, swap two slots' topics, pick another queued topic or backlog idea, or pause and resume the client. The database checks each change (team members only, slots not yet started, one slot per topic); the scheduler follows it on its next run. See the main README's *Content calendar*.
- **Overview and alerts (TK-1529).** One row per client:
  - frequency and Active/Paused;
  - this week's or month's blog counts by status (from the blog records);
  - on track or behind, with the reason;
  - last generated and next planned blog;
  - queued topics.

  Below it are the open alerts the pipeline raised and posted to Discord: missed slots, failures, long waits for approval, low topic queues and clients behind schedule. Team members can mark them read. A client's page links each blog to its `Blog_Library` row and its live page. See the main README's *Overview and alerts per client*.
- **WordPress clients (TK-1527).** With a login saved on a WordPress client's page, approved blogs are sent to that site as drafts or scheduled posts, and their status (scheduled, published, deleted) comes back into the status flow. Each blog shows where its post is. See the main README's *WordPress publishing for WordPress clients*.
- **Planning results** are written to the client (`Last planning run` on its page).

Move your existing sites across once:

```bash
python src/runner.py --import-sites   # copies the Sites tab into the registry (paused rows stay paused)
python src/runner.py --list-sites     # what will be researched, with client IDs
```

Imported clients are named after their domain, with platform **Other**. Open each one in the panel and set its real name, platform and settings.

Day to day, no code or `.env` changes are needed: add a client in the panel, and the next scheduled run researches it. To plan for one client by hand:

```bash
python src/runner.py --plan-topics --client CL-0001 --dry-run   # preview
python src/runner.py --plan-topics --client CL-0001             # queue the topics
```

Without `SUPABASE_URL` and the key, the pipeline works exactly as before (the `Sites` tab).

## Tests

```bash
cd admin_panel
npm install        # PGlite and jsdom, for tests only
npm test
```

| Script | What it checks |
|---|---|
| `test:urls` | The panel's URL rules match the database: normalisation; refusing IPs, `localhost`, credentials and non-https logos |
| `test:calendar` | The calendar's time-zone maths: a client's local date and time to UTC and back, clock changes (and times that do not exist), day grouping per client zone |
| `test:overview` | The Overview's helpers: the status columns, on-track labels, frequency text, totals, alert order, and that only Google Sheets links become library row links |
| `test:db` | Runs the migration on PGlite (real Postgres in-process) with Supabase's auth/storage schemas and default grants stubbed. Checks what anon, a signed-in outsider, a member, an admin and the service role can and cannot do (250 checks). Covered: reads and writes; team changes and last-admin protection; the logo bucket; ID formats and duplicate sites; publishing schedules and slot uniqueness; the content calendar's move, swap and set-topic functions and re-planning on rule changes; and the overview's counts, on-track rule and team-only access, notifications (one open per issue, read-only to the team, mark read) and library row links |
| `test:wp` | The connection test's sign-in check: HTTPS only, redirects refused, 401/403/404 and missing capabilities reported in plain words, and the password never in a message |
| `test:ui` | Drives the panel in jsdom against a fake Supabase client for admin, member and non-member: sign-in, list filters, pause and reactivate, add and edit with validation, publishing schedules, the content calendar (filters, move, swap, change topic, pause), the overview (counts, behind, period switch, alerts, mark read), detail page (alerts, library row and live links), team page, and that client text is never rendered as HTML |

The pipeline side is covered by `python -m pytest tests/test_client_registry.py tests/test_scheduler.py` (Supabase is faked; nothing is sent over the network).

These tests stand in for a live project, so nothing here has run against a real Supabase instance yet. After setup, sign in once as an admin and once as a member, and make a REST call with only the anon key (`curl "$SUPABASE_URL/rest/v1/clients" -H "apikey: <anon key>"` should return `permission denied for table clients`, because anon has no grants at all) to confirm it on the real project.
