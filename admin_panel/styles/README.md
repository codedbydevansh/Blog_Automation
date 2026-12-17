# Styles

The panel's design system. Plain CSS, no build step. `index.html` loads five files once, and every page is made of their classes. There are no inline styles: the Content-Security-Policy blocks them.

| File | What is in it |
|---|---|
| `tokens.css` | Colours, type, space, radius, shadows, motion. The only place raw values live |
| `base.css` | Reset, typography, focus ring, selection, scrollbars |
| `components.css` | Every reusable component |
| `layout.css` | App shell, page header, page grids, page transitions |
| `utilities.css` | A handful of helpers |

Each file is a cascade layer, declared in that order at the top of `tokens.css`, so a later file wins whatever the selector.

## Rules

1. Use a class that exists. If none fits, add a variant to `components.css` and a snippet here, not a style for one page.
2. Use tokens, never raw values: `var(--text-muted)`, `var(--sp-4)`.
3. Colour never carries meaning alone. A pill has its label, an alert its icon.
4. An icon-only button needs an `aria-label`, and a `data-tip` for its tooltip.

## Tokens

**Colour.** The palette is the brand's (synapsetechsolution.com) in OKLCH, with each hex beside it. Components use the roles, which know both themes through `light-dark()`:

| Role | Use |
|---|---|
| `--bg`, `--surface`, `--surface-2`, `--surface-3` | Page, card, inset, hover on an inset |
| `--text`, `--text-muted` | Text. Both meet AA on all four surfaces |
| `--border`, `--border-strong`, `--border-field` | Hairlines, secondary buttons, inputs (3:1) |
| `--link`, `--ring`, `--primary`, `--selected-bg` | Links, focus, selected states |
| `--gradient` | The signature. Primary buttons, logo, active marker, empty-state glow, and nothing else |
| `--success-*`, `--warning-*`, `--danger-*`, `--info-*` | Each has `-bg`, `-fg`, `-border` and `-dot` |

Never set text in `--green` or `--blue` on white: use `--success-fg` or `--link`.

**Theme.** Dark is the default. `prefers-color-scheme: light` switches to light, and `data-theme="light"` or `"dark"` on `<html>` overrides both. `boot.js` sets it from localStorage before the first paint.

**Scales.**

| Scale | Tokens |
|---|---|
| Space (4px base) | `--sp-1` 4, `--sp-2` 8, `--sp-3` 12, `--sp-4` 16, `--sp-5` 20, `--sp-6` 24, `--sp-8` 32, `--sp-10` 40, `--sp-12` 48, `--sp-16` 64 |
| Radius | `--r-sm` 6, `--r-md` 10, `--r-lg` 14, `--r-xl` 20, `--r-full` |
| Type | `--fs-xs`, `--fs-sm`, `--fs-md` (body), `--fs-lg`, `--fs-xl`, `--fs-2xl`. `--font` is Urbanist; `--mono` is for IDs and code only |
| Elevation | `--shadow-1` cards, `--shadow-2` hover and summary, `--shadow-3` dialogs, menus, toasts |
| Motion | `--dur-1` 120ms, `--dur-2` 200ms, `--dur-3` 320ms, `--ease-out`, `--ease-spring`. All durations are 0 under reduced motion |

## Add a new page

1. Write a function in `app.js` that returns `render(shell(active, title, content, options))`:

   ```js
   function renderReports() {
     return render(shell('reports', 'Reports', [
       pageHeader('Reports', {
         subtitle: 'What was published, and where.',
         actions: button('Export', { icon: 'upload', kind: 'btn-primary' }),
       }),
       card('h-week', 'This week', { desc: 'Every client, newest first.' },
         kv([['Published', '12'], ['Scheduled', '4']])),
     ]));
   }
   ```

2. Add its route in `route()`: `if (path === '/reports') return renderReports();`
3. Add it to the sidebar in `buildFrame()`: `item('/reports', 'Reports', 'overview')`. Icons are in `icons.js`.

If the page waits for data, call `renderLoading(…)` first, `renderProblem(…)` if it fails, and check `stillHere()` after each wait. The client list is a short example. To redraw a page with new data, call it with `inPlace`: it keeps the scroll position and the focus (give buttons an `id` for that).

This is the markup such a page makes. It needs no new CSS:

<!-- page-template -->
```html
<main class="page">
  <header class="page-header">
    <div class="page-heading"><div>
      <div class="page-title"><h1>Reports</h1><span class="pill is-success">Up to date</span></div>
      <p class="page-subtitle">What was published, and where.</p>
    </div></div>
    <div class="page-actions">
      <button type="button" class="btn">Refresh</button>
      <button type="button" class="btn btn-primary">Export</button>
    </div>
  </header>
  <div class="detail">
    <div class="detail-main">
      <div class="card table-wrap">
        <table class="table">
          <thead><tr><th scope="col">Blog</th><th scope="col">Status</th><th scope="col">Client</th></tr></thead>
          <tbody>
            <tr>
              <th scope="row"><div class="cell-title"><a href="#">GST return filing</a><span class="mono text-muted">CL-0001-tp_0123456789</span></div></th>
              <td data-label="Status"><span class="pill is-success">Published</span></td>
              <td class="text-muted" data-label="Client">Example Ltd</td>
            </tr>
            <tr>
              <th scope="row"><div class="cell-title"><a href="#">TDS on rent</a><span class="mono text-muted">CL-0001-tp_aaaaaaaaaa</span></div></th>
              <td data-label="Status"><span class="pill is-info is-live">Scheduled</span></td>
              <td class="text-muted" data-label="Client">Example Ltd</td>
            </tr>
          </tbody>
        </table>
        <div class="card-footer">Showing 2 of 2 blogs</div>
      </div>
    </div>
    <aside class="detail-side" aria-label="Summary">
      <section class="card is-compact"><div class="card-body">
        <h2 class="card-title">This week</h2>
        <dl class="kv"><div><dt>Published</dt><dd>12</dd></div><div><dt>Scheduled</dt><dd>4</dd></div></dl>
      </div></section>
    </aside>
  </div>
</main>
```

## Components

The helper that builds each one in `app.js` is in brackets.

### Buttons (`button`, `linkButton`)

```html
<button type="button" class="btn">Secondary</button>
<button type="button" class="btn btn-primary">Primary</button>
<button type="button" class="btn btn-ghost">Ghost</button>
<button type="button" class="btn btn-danger">Danger</button>
<button type="button" class="btn btn-danger-ghost">Quiet danger</button>
<button type="button" class="btn btn-ghost btn-sm is-warning">Pause</button>
<button type="button" class="btn btn-ghost btn-icon" aria-label="Close" data-tip="Close">×</button>
<button type="button" class="btn btn-primary is-loading" disabled><span class="spinner" aria-hidden="true"></span>Working…</button>
```

One primary button per page or dialog. Add `is-info`, `is-success`, `is-warning` or `is-danger` to colour an action by what it leads to. `busy(button, fn)` does the loading state.

### Card (`card`)

```html
<section class="card" aria-labelledby="h-x">
  <div class="card-body">
    <div><h2 class="card-title" id="h-x">Title</h2><p class="card-desc">What this is for.</p></div>
    <p>Content</p>
  </div>
  <div class="card-footer">Showing 8 of 8 clients</div>
</section>
```

To put a button or badge opposite the title, wrap both in `<div class="card-header">`. `is-compact` for a side column. `is-interactive` if the whole card is a link.

### Table

See the page template. The wrapper is the container: below 660px each row becomes a record, and `data-label` names its values. `is-top` on the table aligns tall rows to the top. Row actions go in `<div class="table-actions">`.

- Numbers: `is-num` on the cell and its heading, and `is-zero` to quieten a zero (hidden when stacked).
- A heading between rows, such as a day: `<tr class="table-group"><th colspan="5" scope="colgroup">Wed 16 Dec 2026</th></tr>`.
- Many columns: `is-wide` on the table, inside `<div class="table-scroll" tabindex="0" role="group" aria-labelledby="…">`. It scrolls sideways under its first column until it is narrow enough to stack.

### Pills, badges, chips (`pill`, `source`)

```html
<span class="pill">Created</span>
<span class="pill is-success is-live">Active</span>
<span class="pill is-warning">Paused</span>
<span class="pill is-info">In Review</span>
<span class="pill is-danger">Failed</span>
<span class="badge">WordPress</span> <span class="badge is-accent">You</span>
<span class="source is-set">Registry</span> <span class="source">Auto-detected</span>
<span class="eyebrow">Coming soon</span>
<div class="chips"><span class="chip">gst return filing</span><span class="chip">Tax<button type="button" aria-label="Remove pillar Tax">×</button></span></div>
```

A pill is a status and nothing else. `STATUS_TONE` in `app.js` maps each status to its tone; `is-live` pulses the dot for Active and Scheduled.

### Forms (`field`, `grid2`)

```html
<form class="form-stack">
  <div class="grid-2"><div>
    <div class="field">
      <label for="a">Client name<span class="req" aria-hidden="true"> *</span></label>
      <input class="input" id="a" required aria-describedby="a-hint a-err">
      <span class="field-hint" id="a-hint">Shown in the list.</span>
      <span class="field-error" id="a-err"></span>
    </div>
    <div class="field"><label for="b">Platform</label><select class="input" id="b"><option>WordPress</option></select></div>
  </div></div>
  <fieldset class="field">
    <legend>Status</legend>
    <div class="choices">
      <label class="choice"><input type="radio" name="s" checked>Active</label>
      <label class="choice"><input type="radio" name="s">Paused <small>skipped by research</small></label>
    </div>
  </fieldset>
  <div class="field"><label for="c">Content pillars</label>
    <div class="chip-input"><div class="chips"><span class="chip">Tax</span></div><input id="c" type="text" placeholder="Add a pillar and press Enter"></div></div>
</form>
```

Set `aria-invalid="true"` on the input and write into its `field-error`; the label and border follow. `is-all-required` on the form hides the asterisks. Short forms in one line use `form-row` with `field is-wide`.

### Form with a summary

`detail is-form` holds the sections in `detail-main` and a `summary` beside them, which carries the buttons. When narrow, the buttons become a bar along the bottom.

```html
<form class="detail is-form">
  <div class="detail-main"><section class="card"><div class="card-body"><h2 class="card-title">Basics</h2></div></section></div>
  <aside class="summary" aria-label="Summary">
    <div class="summary-card">
      <h2 class="card-title">What you have added</h2>
      <div class="summary-body">
        <div class="summary-client"><div class="avatar is-tile">EX</div><div class="cell-title"><span>Example Ltd</span><span class="text-muted text-sm">https://example.com</span></div></div>
        <progress class="meter" max="9" value="1" aria-label="Details filled in"></progress>
        <dl class="summary-list"><div class="is-set"><dt>Niche</dt><dd>Accounting</dd></div><div><dt>Tone of voice</dt><dd>Auto-detected</dd></div></dl>
      </div>
    </div>
    <div class="form-actions"><div class="form-error" role="alert"></div><a class="btn" href="#">Cancel</a><button class="btn btn-primary">Save</button></div>
  </aside>
</form>
```

### Filter bar, search, segmented control (`segmented`)

```html
<div class="filter-bar">
  <div class="search"><input class="input" type="search" aria-label="Search" placeholder="Name or ID"><button type="button" class="btn btn-ghost btn-icon btn-sm" aria-label="Clear search">×</button></div>
  <div class="seg" role="group" aria-label="Status">
    <button type="button" aria-pressed="true">All</button><button type="button" aria-pressed="false">Active</button><button type="button" aria-pressed="false">Paused</button>
  </div>
  <select class="input" aria-label="Platform"><option>All platforms</option></select>
</div>
```

The segmented control slides for two to four buttons.

For five or more choices with a count each, use the stage bar. `is-attention` colours a count that needs someone, `is-empty` quietens a zero:

```html
<div class="stack gap-2">
  <div class="stage-bar" role="group" aria-label="Stage">
    <button type="button" aria-pressed="true" aria-describedby="stage-help"><span>All</span><span class="stage-count">46</span></button>
    <button type="button" class="is-attention" aria-pressed="false" aria-describedby="stage-help"><span>Needs attention</span><span class="stage-count">2</span></button>
    <button type="button" class="is-empty" aria-pressed="false" aria-describedby="stage-help"><span>Published</span><span class="stage-count">0</span></button>
  </div>
  <p class="stage-help" id="stage-help">What the picked stage means.</p>
</div>
```

### Alerts, code, lists, timeline (`alertBox`, `kv`)

```html
<div class="alert is-success"><div>Connection works.</div></div>
<div class="alert is-danger" role="alert"><div>Could not reach the server.</div></div>
<div class="code-block"><code>python src/runner.py --list-sites</code><button type="button" class="btn btn-sm">Copy</button></div>
<dl class="kv"><div><dt>Platform</dt><dd>WordPress</dd></div></dl>
<ul class="list" tabindex="0" aria-label="Alerts"><li>Unread item</li><li class="is-read">Read item</li></ul>
<div class="link-list"><a href="#">Live page</a><a href="#">Open the blog</a></div>
<ol class="timeline"><li>Published<div class="cell-note">12 Dec 2026 · pipeline</div><p class="timeline-note">A note.</p></li></ol>
```

### Blog cover, blog cards, search preview, checks, article (`blogCover`, `parseArticle`)

```html
<img class="blog-cover" src="https://…/image.webp" alt="">                 <!-- 72px thumbnail in a table row -->
<div class="blog-cover is-empty" aria-hidden="true"><span class="blog-cover-mark">LA</span></div>
<ul class="blog-cards">
  <li><a class="blog-card" href="#/blog/CL-0002-tp_0123456789">
    <img class="blog-cover" src="https://…" alt="">
    <div class="blog-card-body"><div class="cluster"><span class="pill is-info">In Review</span></div>
      <span class="blog-card-title">API key leaked in your AI app</span><span class="blog-card-meta">api key leaked</span></div>
  </a></li>
</ul>
<div class="serp">
  <div class="serp-site"><span class="serp-icon" aria-hidden="true">LA</span><div><div class="serp-name">letmecheck.ai</div><div class="serp-url">letmecheck.ai › api-key-leaked</div></div></div>
  <div class="serp-title">API Key Leaked? 5 Steps to Fix It Now</div><p class="serp-desc">Revoke it, check usage, …</p>
</div>
<ul class="check-list" aria-label="SEO checks">
  <li class="is-pass"><svg class="icon">…</svg><span>SEO title length</span><span class="check-detail">47 characters</span></li>
  <li class="is-warn"><svg class="icon">…</svg><span>Focus keyword in the opening paragraph</span><span class="check-detail">No</span></li>
</ul>
<div class="article is-folded">…the article, rebuilt by parseArticle()…</div>
```

`is-big` on a cover fills its card (a blog's page). Never put stored HTML in the page with `innerHTML`: `parseArticle()` rebuilds it from an allow-list.

### Avatar, empty state, skeleton (`emptyState`, `bone`)

```html
<div class="avatar is-tile">BA</div>
<div class="card"><div class="empty-state">
  <div class="empty-state-icon">★</div><span class="eyebrow">Coming soon</span>
  <h2>Reports</h2><p>One line on what will be here.</p><a class="btn" href="#">Go to Clients</a>
</div></div>
<span class="skeleton is-title"></span> <span class="skeleton is-medium"></span>
```

`is-compact` on the empty state for use inside a table or dialog.

### Dialog, menu, tooltip, toast (`ask`, `subjectDialog`, `toast`)

```html
<dialog class="dialog" aria-labelledby="d">
  <div class="dialog-header"><h2 id="d">Change status</h2><button type="button" class="btn btn-ghost btn-icon btn-sm" aria-label="Close">×</button></div>
  <div class="dialog-subject"><div class="cell-title"><span>GST guide</span><span class="mono text-muted">CL-0001-tp_0123456789</span></div><span class="pill is-info">In Review</span></div>
  <div class="dialog-scroll">Long content scrolls here</div>
  <div class="dialog-actions"><button type="button" class="btn">Cancel</button><button type="button" class="btn btn-primary">Save</button></div>
</dialog>
```

Open with `showModal()`, close with `closeDialog(dlg)` so the exit plays. `await ask(message, action, danger)` is the confirm. A tooltip is just `data-tip="…"` on a control that already has a name. `toast(message, 'error')` for errors.

## Utilities

`stack`, `cluster`, `gap-1`, `gap-2`, `gap-4`, `gap-6`, `flex-1`, `text-muted`, `text-sm`, `text-xs`, `mono`, `break`, `prewrap`, `truncate`, `sr-only`, `hidden`.

### Stat tiles

A row of headline numbers above a list. The tone (`is-success`, `is-warning`, `is-info`) colours the icon, the top edge and the glow; with no tone, the icon sits on the brand gradient.

```html
<div class="stats" role="group" aria-label="Client totals">
  <div class="stat is-success">
    <span class="stat-icon" aria-hidden="true"><svg class="icon">…</svg></span>
    <div class="stat-text"><span class="stat-label">Active</span><span class="stat-value">4</span><span class="stat-hint">100% of clients</span></div>
  </div>
</div>
```

### Alerts bell (`alertsBell`) and alert chip

The top bar's bell, before the theme switch, for anyone with `alerts.view`. The badge counts unread alerts; the dropdown is an auto popover that drops straight down from the bell (CSS anchor positioning, right edges lined up), 400px wide at most, scrolling inside. On a client's pages it lists that client's alerts, elsewhere every client's. Each item has a tone (`data-tone="warning"` or danger) and, for `clients.write`, an icon-only Mark read. Mark read anywhere fires the `alerts-read` event, so the bell, the Overview card and the client page chip drop the alert together.

```html
<button type="button" class="btn btn-ghost btn-icon bell-button has-unread" popovertarget="alerts-menu" aria-label="Alerts, 3 unread" data-tip="Alerts, 3 unread"><svg class="icon">…</svg><span class="bell-badge" aria-hidden="true">3</span></button>
<div class="menu alerts-menu" id="alerts-menu" popover="auto" role="dialog" aria-labelledby="h-bell">
  <div class="bell-head"><span class="bell-head-icon" aria-hidden="true">…</span><div class="bell-head-text"><h2 id="h-bell">Alerts</h2><span>All clients · 3 unread</span></div><button type="button" class="btn btn-ghost btn-icon btn-sm" aria-label="Close alerts">×</button></div>
  <ul class="bell-list">
    <li data-tone="warning"><span class="bell-item-icon" aria-hidden="true">…</span>
      <div class="bell-item-text"><div class="bell-item-head"><strong>Waiting for review</strong><a href="#/clients/CL-0001">Bakshi</a></div><p>Message</p><span class="bell-item-meta">17 Dec 2026, 10:04 · CL-0001-tp_…</span></div>
      <button type="button" class="btn btn-ghost btn-icon btn-sm bell-read" aria-label="Mark read: Waiting for review" data-tip="Mark read">✓</button></li>
  </ul>
  <div class="bell-foot"><button type="button" class="btn btn-ghost btn-sm" aria-pressed="false">Show read</button><button type="button" class="btn btn-sm">Mark all read</button></div>
</div>
<button type="button" class="alert-chip" popovertarget="alerts-menu"><svg class="icon">…</svg>3 unread alerts</button>
```

With nothing unread the list is a `bell-empty` (a `bell-empty-icon`, a `strong` line and a short note).

### Client hero and create grid

The client page opens with a `client-hero`: the page header (logo tile, name, status, meta with the `alert-chip`, actions) on a soft brand gradient. Under it, the main column holds the content profile, then "Create blogs" (a `create-grid` stacking the two `generate-box`es) and the blogs table; the side column starts with Website & platform, WordPress publishing and Publishing schedule, then the other settings. The bell sits before the theme switch in the top bar.

```html
<section class="client-hero" aria-label="Bakshi at a glance"><header class="page-header">…</header></section>
<div class="create-grid"><div class="generate-box" id="generate-box">…</div><div class="generate-box" id="schedule-box">…</div></div>
```

### Run in progress (`tracker()`)

Every loader for a run the pipeline does (site research, Generate blog, the schedule, a scheduled blog, sending a WordPress draft, an image preview) uses `tracker()`. A gradient orb with a turning ring, the status with a hint that changes every few seconds, a clock since the run started, a bar whose filled part carries a moving sheen, and a stepper of small cards (done: green check, current: pulsing gradient dot). `warn` swaps the orb for a warning icon and stops the motion; `compact` makes a smaller orb for a side card. A `generate-box` holding a tracker gets a soft accent border and gradient. Reduced motion stops every animation. One page-wide timer updates all clocks and hints, so a redraw never starts its own.

```html
<div class="tracker">
  <div class="tracker-head">
    <span class="tracker-orb" aria-hidden="true"><span class="spinner"></span></span>
    <div class="tracker-text"><div class="generate-status" role="status">Auto-detecting the content profile</div>
      <span class="tracker-tip" aria-hidden="true" data-tips='["…","…"]'>Reading the home page…</span></div>
    <span class="tracker-clock" data-since="1734450000000">0:42</span>
  </div>
  <div class="tracker-bar"><progress class="meter" max="100" value="20"></progress></div>
  <ol class="generate-steps tracker-steps"><li class="is-current"><span class="step-dot" aria-hidden="true">1</span><span class="sr-only">1. </span>Reading the website</li>…</ol>
</div>
```

### Content profile groups and site pill (`sitePill`)

The client page's content profile is a `profile` of `profile-group`s, each with a `profile-group-title` (icon in `profile-group-icon`). Short facts go in a `kv profile-facts` row: tiles that share the row evenly, so an odd count leaves no gap. Long text and chip lists go full width in a `kv profile-wide`. A website is a `site-pill`: the globe on the brand gradient, the bare domain, and the new-tab arrow.

```html
<section class="profile-group"><h3 class="profile-group-title"><span class="profile-group-icon" aria-hidden="true">…</span>The business</h3>
  <dl class="kv profile-facts"><div><dt>Niche / industry</dt><dd>Accounting</dd></div><div><dt>Tone of voice</dt><dd>Warm</dd></div></dl>
  <dl class="kv profile-wide"><div><dt>Target audience</dt><dd>…</dd></div></dl>
</section>
<a class="site-pill" href="https://bakshiandassociates.com" target="_blank" rel="noopener noreferrer" aria-label="bakshiandassociates.com (opens in a new tab)"><span class="site-pill-icon" aria-hidden="true">…</span><span class="site-pill-text">bakshiandassociates.com</span>…</a>
```

### Client rows

`table is-clients` inside `card table-wrap is-registry`. The first cell is `cell-client`: an `avatar is-row` (logo or initials) beside a `cell-title` with an `id-chip`. Websites are a `site-link` showing the bare domain; long niches use `cell-niche` (two lines, then an ellipsis). A `tr.is-paused` is dimmed.

### Blog meta chips (`blogMeta()`)

Under a blog's title: `.meta-chips` holds a client chip (`.meta-chip.is-client`: the client's logo, else its initials on the gradient, and its name; links to the client's blogs, lifts on hover) and plain `.meta-chip`s with an accent icon for the platform, length and reading time, and the date written (full time in the tooltip).
