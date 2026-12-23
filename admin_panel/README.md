# Admin panel: client registry

One place to manage every client we write blogs for. Add a client's website, set its platform and content profile, and pause or reactivate it. The blog pipeline reads these settings for site research, topic planning and generation. Paused clients are skipped.

```
admin_panel/
├── index.html, app.js, icons.js              # the panel: static files, no build step
├── urls.js, calendar.js, overview.js, roles.js, blogs.js, article.js  # its rules: URLs, time zones, overview, roles and status moves, the Blogs page, editing and copying a blog
├── boot.js                                   # applies the saved theme and sidebar before the first paint
├── styles/                                   # the design system; styles/README.md documents it and how to add a page
├── config.example.js                         # copy to config.js (git-ignored) with your project's URL and anon key
├── supabase/migrations/                      # tables, Row Level Security, logo bucket: run once
├── supabase/functions/                       # Edge Functions: wp-connection-test, team-invite
├── tests/                                    # URL rules, database access per role, UI flows
└── package.json                              # test tooling only (npm test)
```

The pipeline side is [`src/client_registry.py`](../src/client_registry.py).

## How access is protected

Every signed-in person on the team has one **role**. What a role may do is decided in one place, the SQL function `has_permission(role, permission)` in [`20261221000000_rbac.sql`](supabase/migrations/20261221000000_rbac.sql). Every Row Level Security policy and every panel function asks it (through `my_permission()`), so a direct API call gets exactly what the panel shows.

| Who | Can do |
|---|---|
| Not signed in | Nothing. Every table, function and logo is refused |
| Signed in, but not on the team, or **deactivated** | Nothing. Queries return no rows and every write or panel function is refused |
| **Viewer** | Read only: the overview, alerts, the content calendar, clients and their settings, blog statuses and history |
| **Contributor** | What a viewer can, except alerts, plus send a finished draft for review (Draft → In Review) |
| **Manager** | Add, edit, pause and reactivate clients (not their WordPress logins); publishing schedules and the content calendar; review, approve, reject, schedule and mark blogs published; see alerts and mark them read; upload new logos and delete old unused logo files |
| **Admin** | Everything: team members, roles and deactivation, the access log, WordPress logins (set, change, test, remove), deleting clients (only ones with no blogs), and overwriting, moving or deleting any logo file |
| Pipeline (service-role key) | Not affected by roles. Reads clients; writes planning results, `blogs` records, statuses and alerts |

| Permission | Admin | Manager | Contributor | Viewer |
|---|:-:|:-:|:-:|:-:|
| `users.manage` (team, roles, access log) | ✓ | | | |
| `credentials.manage` (WordPress logins) | ✓ | | | |
| `clients.read` (clients, schedules, calendar, topics, link pools) | ✓ | ✓ | ✓ | ✓ |
| `clients.write` (add, edit, pause clients; logos; mark alerts read) | ✓ | ✓ | | |
| `schedule.write` (publishing schedules, calendar changes) | ✓ | ✓ | | |
| `blogs.read` (blogs, status history, WordPress deliveries) | ✓ | ✓ | ✓ | ✓ |
| `blogs.edit` (send a draft for review) | ✓ | ✓ | ✓ | |
| `blogs.review` (approve, reject, back to review) | ✓ | ✓ | | |
| `blogs.publish` (schedule, mark published, correct the live URL or time) | ✓ | ✓ | | |
| `alerts.view` (alerts) | ✓ | ✓ | | ✓ |

Deleting a client stays admin-only (an admin check rather than its own key). Earlier `member` accounts became **Manager**, which is what a member could do before.

- **Changes take effect at once.** Every request reads the person's row in `team_members`, so a role change or deactivation applies to their very next click, on every device, whatever session they still hold. The panel also re-reads the role (`my_access()`) on each page.
- **The last active admin** cannot be demoted, deactivated or removed, by themselves or anyone (`keep_one_admin`, serialised so two admins cannot demote each other at the same moment). A deactivated admin does not count.
- **Access log (`rbac_audit_log`).** Every change to the team list is logged with who made it: added, role changed (old and new), deactivated, reactivated, removed, including changes made in the SQL editor. Every refused call of a panel function is logged too (`access_denied`: who, what they tried, on what, and the missing permission). A refused call answers HTTP 403 without raising an error, so its log row is kept; the same refusal is logged once a minute at most. Writes that Row Level Security refuses on a table are not logged, because Postgres rolls the statement back. Only admins can read the log (**Team members → Access log**).
- **Contributors and draft content.** A blog's text lives in its WordPress draft and Google Doc, not in Supabase, so "edit draft content" happens there; in the panel a contributor sends the finished draft for review.
- **There is no public sign-up.** An admin invites people from **Team members** (the `team-invite` Edge Function) or from the Supabase dashboard, and picks their role. Magic links never create accounts.
- **Access is enforced in the database** by Postgres Row Level Security, not by hiding buttons. A direct REST call with the anon key gets exactly what the panel would: nothing without a team login. `tests/database.test.mjs` checks this for every role.
- The browser only ever holds the **anon (publishable) key**, and every panel action runs with the signed-in person's own session. The **service-role key** bypasses RLS, so it lives only in the pipeline's `.env` and in the Edge Functions' environment: never in the panel, the Sheet, logs, decision logs or Discord.
- **Logos are in a private bucket.** The panel shows them through 10-minute signed URLs, and uploads are limited to PNG, JPEG or WebP under 5 MB.
- **WordPress logins (TK-1527)** are the only CMS credentials kept, and only for clients on WordPress. The application password is stored in Supabase Vault; admins can set, rotate, test and remove it but never read it back, and the saved password never follows a change of site URL or user (it must be entered again; a new host cancels blogs not yet sent) (the panel sees only site, user, when it was set and the last test). Other roles only see whether a login is saved. Only the pipeline's service role can read it. The Notes field must still never hold credentials.
- **Website URLs** are normalised (https://, lower-case host, no trailing slash) and validated in the browser *and* in the database. IP addresses, `localhost` and `user:password@` addresses are refused. The crawler still applies its own SSRF checks (TK-1508) on every fetch.

## IDs

- **Client ID:** `CL-0001`, `CL-0002`, … assigned by the database. It never changes and is never reused.
- **Blog ID:** client ID + plan ID, e.g. `CL-0001-tp_3f9a1c2b7d`. The database enforces this shape and one plan per blog, so two clients can never resolve to the same record.

Plans now link to Sheet1 by ID: the **Blog ID** column (V) and the **Topic Plan ID** column (T). The `Topic_Plans - <site>` tabs gain `client_id` and `blog_id` columns and no longer write `sheet_row`, whose numbers clashed between sites. Older rows keep their row number, which the client page shows as "Legacy Sheet1 row" for reference only.

## Setup (once, about 15 minutes)

### 1. Create the database

1. Create a project at [supabase.com](https://supabase.com) (or use an existing one).
2. **SQL Editor → New query**, paste each file in [`supabase/migrations/`](supabase/migrations/) in name order (client registry, function grants, publishing schedules, topic planner state, blog library, registry hardening, blog status flow and its flag-history follow-up, client link pools, client WordPress logins, admin-only logo updates, content calendar, overview and alerts, roles and permissions and its team-list fix, WordPress login rebind, WordPress delivery claim), then **Run**. With the Supabase CLI, `supabase db push` does the same.

### 2. Lock down sign-in

In **Authentication**:

- **Sign In / Providers → Email:** turn **Allow new users to sign up** *off*. Leave email + password on. Magic links keep working for existing accounts.
- **URL Configuration:** set **Site URL** to where the panel is hosted (e.g. `https://admin.yourcompany.com/`), and add the same address under **Redirect URLs**. Invite and password-reset emails send people there.
- Optional: in **Sign In / Providers**, set a minimum password length of 12 to match the panel.

### 3. Make yourself the first admin

1. **Authentication → Users → Invite user** with your work email. Open the email and set a password; the panel asks for one on first visit.
2. In the **SQL Editor**:

   ```sql
   insert into public.team_members (user_id, email, role)
   select id, email, 'admin' from auth.users where lower(email) = lower('you@yourcompany.com');
   ```

From then on, add people from the panel: **Team members → Invite by email and add** (needs the `team-invite` function, step 6), or invite them in the dashboard first, then **Add to team**. Pick the role each time.

### 4. Point the panel at the project

```bash
cp admin_panel/config.example.js admin_panel/config.js
```

Fill in **Project URL** and the **anon / publishable key** from **Project Settings → API**. Never put the service-role or secret key here.

### 5. Host it

The panel is static files, so any static host works: Cloudflare Pages, Netlify, Vercel, GitHub Pages or an internal web server. Upload the `admin_panel/` folder **with your `config.js`**. The panel can't be opened as a `file://` page, so to try it locally:

```bash
cd admin_panel && python serve.py   # like python -m http.server, but the browser always checks for updated files
# open http://127.0.0.1:8788/ and add http://127.0.0.1:8788/ to the Redirect URLs in step 2
```

`index.html` sets a strict Content-Security-Policy. supabase-js is pinned to one version with a Subresource Integrity hash, so a changed CDN file is refused. If your host lets you set headers, also send `X-Frame-Options: DENY` (a meta tag can't do that). If you point the panel at a local Supabase stack on another port, add that port to `connect-src`.

### 6. Deploy the Edge Functions

Two small functions do what needs the service role, after checking the caller's permission with their own session (a refused call is written to the access log):

- `wp-connection-test`: the **Test connection** button on a client's WordPress card (`credentials.manage`). It reads the saved login with the service role and signs in to the client's site. Without it, use `python src/runner.py --test-wordpress --client CL-0001`.
- `team-invite`: **Invite by email and add** on the Team members page (`users.manage`). It sends the Supabase invite email and adds the person with the chosen role. The panel's address must be in the Auth **Redirect URLs** (step 2). Without it, invite from the dashboard and use **Add to team**.

```bash
supabase functions deploy wp-connection-test --project-ref YOUR-PROJECT
supabase functions deploy team-invite --project-ref YOUR-PROJECT
```

They use the `SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_SERVICE_ROLE_KEY` that Supabase provides to every function; nothing else to set.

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
- **Blog status (TK-1525).** A client's page shows each blog's status, its review flag or error, and who changed it last. **Change status** offers the moves allowed from there: approve, reject, schedule (date and time), mark published with the live URL (for blogs posted by hand on Webflow, Shopify or a custom site), or step back. **History** lists every change. The database (`move_blog_status`) checks each move against the person's role (TK-1530: contributors send drafts for review; managers and admins review and publish) and records who made it.
- **Delete a blog.** Admins see **Delete** on every blog (Blogs list, client page and the blog's own page). It removes the blog from the database only (`delete_blog`): a draft or post already on WordPress, and its featured image, stay where they are. It is refused while the blog is still being written, sent to WordPress or edited. Its topic stays marked used, so the same blog is not written again. Each delete is kept in the access log.
- **Approving.** You approve the article as it was when the page loaded: if someone changed it since, reload and read it again. An article that failed its checks or was never fact-checked asks for a written reason. Changing the text or image of an approved blog sends it back to review. Needs the migration `20270113000000_approval_version.sql` (undo: `supabase/undo/`); run it before opening this version of the panel.
- **Blogs page.** Every blog of every client, grouped by client (or one client's, from **Open in Blogs** on its page), as a list or as cards with each blog's featured image. A row of stages with counts (Needs attention, Queued, Writing, Draft & review, Approved & scheduled, Published, Rejected & failed) says what each one means and filters to it. Search by title, keyword, blog ID or client, and sort by last change, created or title. The newest 1000 blogs are loaded (100 drawn at a time), without their article text.
- **A page per blog** (`#/blog/<blog ID>`): its featured image and alt text; a Google search preview with SEO checks (title and description length, focus keyword in the title, description, URL and opening paragraph); the article itself, folded until opened; its internal links and suggested back-links (older posts on the client's site that could link to it), keywords, length, dates, request ID and WordPress post; and its status history. **Change status** works as everywhere else. The article is rebuilt element by element from an allow-list (the tags the pipeline writes), so a script, frame, event handler or `javascript:` link in it can never run.
- **Edit, copy and send a blog (TK-1572).** On a blog's page:
  - **Copy title**, **Copy description** and **Copy article** put it on the clipboard. The article keeps its headings, lists and links, so it pastes cleanly into WordPress, Google Docs and other editors. Each button says "Copied" for a moment.
  - **Edit** (admins and managers) opens the title, the description (meta description) and the article in place, with a toolbar for headings, bold, italic, lists and links. **Save changes** runs `save_blog_text()`: the article is cleaned to the same allow-list before it is sent, and the database refuses anything that could run. Each save goes into the blog's history, with who saved it and when. A run of the pipeline that did not write a new article since then keeps the edited text.
  - **Send to WordPress as draft** (admins and managers). A blog is written without a WordPress draft (`WP_AUTO_DRAFT` off): nothing reaches WordPress until someone clicks this. The click leaves a request in `blog_actions`, and `runner.py --mode scheduler` makes the draft within seconds, on the client's own site once its login passes Test connection. There is no test site: until the login is set up the blog is previewed in the panel, and the WordPress box on the blog's page offers the setup (site URL, user name, application password, Test connection) so the team can send it right after. A client not on WordPress gets no button: the article is copied from the page. It is always a draft and never published. Clicking again updates the same post with the latest text. A post that is already published or scheduled is never touched.
  - **Featured image** (admins and managers): **Edit image** opens a box to replace the image with your own PNG, JPG or WebP (up to 10 MB), remove it, show or hide the logo, put it in any corner, make it small, medium or large, show or hide the blog title on the image, and edit the alt text. No AI is used. **Preview** leaves an `image_preview` request in `blog_actions`, and the pipeline draws the logo and headline again with the same code as a new image, on the image's clean copy or your upload. Nothing changes until **Use this image**. Images made before this have the logo inside the picture: for those, only a replacement can change the logo or headline. After a change, send the WordPress draft again and update the Google Sheet to use it there. A removed image is also taken off the WordPress draft.
  - Editing and sending stop once a blog is scheduled or published, or once it was sent to the client's site on approval. WordPress holds it from then on.
- **Discord notifications per client.** A switch on each client's page. Off means no approval card and no failure alert about that client in Discord. Its blogs are approved in the panel, and its alerts stay under Alerts. Who changed it last, and when, is shown under the switch.
- **Content calendar (TK-1528).** The next 2-4 weeks of each scheduled client's blogs (date and time in the client's time zone, topic, focus keyword, blog status), for all clients or one. Move a blog, swap two slots' topics, pick another queued topic or backlog idea, or pause and resume the client. The database checks each change (managers and admins only, slots not yet started, one slot per topic); the scheduler follows it on its next run. See the main README's *Content calendar*.
- **Overview and alerts (TK-1529).** One row per client:
  - frequency and Active/Paused;
  - this week's or month's blog counts by status (from the blog records);
  - on track or behind, with the reason;
  - last generated and next planned blog;
  - queued topics.

  The open alerts the pipeline raised and posted to Discord are in the bell in the top bar, and the last 30 days of activity in the Activity button beside it: missed slots, failures, long waits for approval, low topic queues and clients behind schedule. Managers and admins can mark them read; viewers see them. A client's page links each blog to its own page and its live page. See the main README's *Overview and alerts per client*.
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
| `test:article` | The blog page's editor and Copy: the allow-list it saves (scripts, event handlers and unsafe links dropped; nofollow on links to other sites), browser line breaks as paragraphs, plain text for Copy, and when a blog's text may be edited or sent |
| `test:roles` | The panel's role helpers: the four roles match the database, and the status moves offered follow the permissions (a contributor only sends drafts for review, a viewer gets none) |
| `test:db` | Runs the migration on PGlite (real Postgres in-process) with Supabase's auth/storage schemas and default grants stubbed. Checks what anon, a signed-in outsider, each role (admin, manager, contributor, viewer, deactivated) and the service role can and cannot do (452 checks). Covered: reads and writes; team changes and last-admin protection; the logo bucket; ID formats and duplicate sites; publishing schedules and slot uniqueness; the content calendar's move, swap and set-topic functions and re-planning on rule changes; and the overview's counts, on-track rule and team-only access, notifications (one open per issue, read-only to the team, mark read) and library row links; roles and permissions: the full role × permission table, adding people with a role, the admin-only team list with last sign-in, client, schedule, logo and login access per role, status moves per role (a contributor sends a draft for review but cannot approve), calendar and alert access, deactivation taking effect at once, the last active admin, and the access log (changes, refused calls with HTTP 403, once a minute, admin-only reading, changes made outside the panel); editing a blog's text (who may, what is refused, history), the blog page's WordPress draft and sheet requests, featured image edits (uploads, settings checked, previews, a stale preview refused, remove, alt text, locks), and the Discord switch per client |
| `test:wp` | The connection test's sign-in check: HTTPS only, redirects refused, 401/403/404 and missing capabilities reported in plain words, and the password never in a message |
| `test:ui` | Drives the panel in jsdom against a fake Supabase client for each role (admin, manager, contributor, viewer), a deactivated member and a non-member: what each role sees and cannot reach (no edit, pause, calendar or status controls for contributors and viewers; WordPress logins for admins only), the team page (roles, last sign-in, invite, role change, deactivation, access log), sign-in, list filters, pause and reactivate, add and edit with validation, publishing schedules, the content calendar (filters, move, swap, change topic, pause), the overview (counts, behind, period switch, alerts, mark read), detail page (alerts, library row and live links), team page, and that client text is never rendered as HTML |

The pipeline side is covered by `python -m pytest tests/test_client_registry.py tests/test_scheduler.py` (Supabase is faked; nothing is sent over the network).

These tests stand in for a live project, so nothing here has run against a real Supabase instance yet. After setup, sign in once as an admin and once with another role, and make a REST call with only the anon key (`curl "$SUPABASE_URL/rest/v1/clients" -H "apikey: <anon key>"` should return `permission denied for table clients`, because anon has no grants at all) to confirm it on the real project.
