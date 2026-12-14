// node --test deploy/apps-script/Code.test.mjs
// Runs Code.gs against in-memory fakes of the Apps Script services.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('./Code.gs', import.meta.url), 'utf8');

function row({ topic = 'T', audience = 'a', tone = 't', status = '', keywords = 'k', website = 'https://x.example' } = {}) {
  const r = Array(14).fill('');
  [r[0], r[1], r[2], r[3], r[12], r[13]] = [topic, audience, tone, status, keywords, website];
  return r;
}

function load(rows, { code = 202, lastRunMs = null, now = 1_000_000, props: overrides = {} } = {}) {
  const calls = [];
  const errors = [];
  const toasts = [];
  const props = { AUTOMATION_URL: 'https://automation.example/run', AUTOMATION_API_KEY: 'k'.repeat(40), ...overrides };
  for (const k of Object.keys(props)) if (props[k] === undefined) delete props[k];
  if (lastRunMs !== null) props.LAST_AUTO_RUN_MS = String(lastRunMs);
  const triggers = [];
  const sheet = {
    getLastRow: () => rows.length + 1,
    getRange: (r, c, nr, nc) => ({ getValues: () => rows.slice(r - 2, r - 2 + nr).map((x) => x.slice(c - 1, c - 1 + nc)) }),
  };
  const ctx = {
    console: { error: (m) => errors.push(m) },
    Date: { now: () => now },
    PropertiesService: { getScriptProperties: () => ({ getProperty: (k) => props[k] ?? null, setProperty: (k, v) => { props[k] = v; } }) },
    UrlFetchApp: { fetch: (url, opts) => { calls.push({ url, opts }); return { getResponseCode: () => code }; } },
    LockService: { getScriptLock: () => ({ tryLock: () => true, releaseLock: () => {} }) },
    SpreadsheetApp: { getActive: () => ({ getSheetByName: (n) => (n === 'Sheet1' ? sheet : null), toast: (m) => toasts.push(m) }) },
    ScriptApp: {
      getProjectTriggers: () => triggers.slice(),
      deleteTrigger: (t) => triggers.splice(triggers.indexOf(t), 1),
      newTrigger: (fn) => ({ forSpreadsheet: () => ({ onChange: () => ({ create: () => triggers.push({ getHandlerFunction: () => fn }) }) }) }),
    },
  };
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  return { ctx, calls, props, triggers, errors, toasts };
}

test('a complete new row starts a run, with the key in the header only', () => {
  const { ctx, calls, props } = load([row({ status: 'COMPLETED' }), row()]);
  ctx.onSheetChange({});
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://automation.example/run');
  assert.equal(calls[0].opts.method, 'post');
  assert.match(calls[0].opts.headers.Authorization, /^Bearer k{40}$/);
  assert.equal(props.LAST_AUTO_RUN_MS, '1000000');
});

for (const status of ['NEW', 'ready', 'RETRY', 'pending']) {
  test(`status ${status} counts as waiting`, () => {
    const { ctx, calls } = load([row({ status })]);
    ctx.onSheetChange({});
    assert.equal(calls.length, 1);
  });
}

test('incomplete or finished rows do not start a run', () => {
  const { ctx, calls } = load([row({ keywords: '' }), row({ website: '  ' }), row({ status: 'PROCESSING' }),
    row({ status: 'COMPLETED' }), row({ status: 'FAILED' })]);
  ctx.onSheetChange({});
  assert.equal(calls.length, 0);
});

test('runs are at least a minute apart', () => {
  const recent = load([row()], { lastRunMs: 1_000_000 - 30_000 });
  recent.ctx.onSheetChange({});
  assert.equal(recent.calls.length, 0);
  const older = load([row()], { lastRunMs: 1_000_000 - 61_000 });
  older.ctx.onSheetChange({});
  assert.equal(older.calls.length, 1);
});

test('a failed call does not count as a run, so the next change tries again', () => {
  const { ctx, props } = load([row()], { code: 500 });
  ctx.onSheetChange({});
  assert.equal(props.LAST_AUTO_RUN_MS, undefined);
});

test('a run already in progress (409) counts as started', () => {
  const { ctx, props } = load([row()], { code: 409 });
  ctx.onSheetChange({});
  assert.equal(props.LAST_AUTO_RUN_MS, '1000000');
});

test('turning automatic runs on twice leaves one trigger; off removes it', () => {
  const { ctx, triggers } = load([]);
  ctx.installAutoRun();
  ctx.installAutoRun();
  assert.equal(triggers.length, 1);
  assert.equal(triggers[0].getHandlerFunction(), 'onSheetChange');
  ctx.removeAutoRun();
  assert.equal(triggers.length, 0);
});

test('Run now throws on an error so Apps Script reports it', () => {
  const { ctx } = load([], { code: 403 });
  assert.throws(() => ctx.runBlogAutomation(), /HTTP 403/);
});

// -- the key only ever goes to the configured https:// address (issue #26) --------

test('redirects are never followed, so the key cannot be resent elsewhere', () => {
  const { ctx, calls } = load([row()]);
  ctx.onSheetChange({});
  assert.equal(calls[0].opts.followRedirects, false);
});

test('a plain http:// URL is refused before any request', () => {
  const { ctx, calls, props, errors, toasts } = load([row()], { props: { AUTOMATION_URL: 'http://automation.example/run' } });
  ctx.onSheetChange({});
  assert.equal(calls.length, 0);
  assert.equal(props.LAST_AUTO_RUN_MS, undefined);
  assert.match(errors[0], /must start with https:\/\//);
  assert.throws(() => ctx.runBlogAutomation(), /must start with https:\/\//);
  assert.equal(calls.length, 0);
  assert.match(toasts.at(-1), /must start with https:\/\//);
});

for (const missing of ['AUTOMATION_URL', 'AUTOMATION_API_KEY']) {
  test(`a missing ${missing} gives a clear message and sends nothing`, () => {
    const { ctx, calls } = load([row()], { props: { [missing]: undefined } });
    assert.throws(() => ctx.runBlogAutomation(), new RegExp(`Script Property ${missing} is not set`));
    assert.equal(calls.length, 0);
  });
}

test('a redirect answer says to use the final address', () => {
  const { ctx } = load([], { code: 301 });
  assert.throws(() => ctx.runBlogAutomation(), /HTTP 301 \(AUTOMATION_URL redirects/);
});
