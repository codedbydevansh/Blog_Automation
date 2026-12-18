// npm run test:audits : the SEO audit helpers (audits.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { AUDIT_TYPES, DEFAULT_FILTERS, TYPE_FILE, bySeverity, listArgs, pageCount, pageUrlProblem, prettyJson, readFilters,
  reportFilename, scoreTone, severityCounts, sortFindings, writeFilters } from '../audits.js';

test('the five audit types', () => {
  assert.deepEqual(AUDIT_TYPES.map((t) => t.key), ['full', 'page', 'geo', 'schema', 'local']);
  assert.deepEqual(Object.keys(TYPE_FILE), ['full', 'page', 'geo', 'schema', 'local']);
});

test('a page must be on the client\'s own website', () => {
  const site = 'https://www.bakshi.example';
  for (const ok of ['https://bakshi.example/gst/', 'https://www.bakshi.example', 'http://blog.bakshi.example/a?b=1', 'https://BAKSHI.example/X']) {
    assert.equal(pageUrlProblem(ok, site), '', ok);
  }
  const bad = [
    ['', /address of the page/], ['https://evil.example/', /not on the client/], ['https://notbakshi.example/', /not on the client/],
    ['https://bakshi.example.evil.com/', /not on the client/], ['ftp://bakshi.example/', /https/], ['bakshi.example/page', /https/],
    ['https://bakshi.example/a b', /spaces/], ['https://me:pw@bakshi.example/', /user name/], ['https://bakshi.example:8080/', /port/],
    ['http://127.0.0.1/', /IP address|public/], ['http://localhost/', /public/], ['http://printer.local/', /public/],
    [`https://bakshi.example/${'a'.repeat(500)}`, /too long/],
  ];
  for (const [url, re] of bad) assert.match(pageUrlProblem(url, site), re, url);
  assert.match(pageUrlProblem('https://x.example', ''), /no website/);
});

test('score tones', () => {
  assert.deepEqual([90, 80, 79, 60, 59, 40, 39, 0, null, undefined].map(scoreTone),
    ['good', 'good', 'ok', 'ok', 'poor', 'poor', 'bad', 'bad', 'none', 'none']);
});

test('findings and the plan by severity', () => {
  const f = [{ severity: 'Low', t: 1 }, { severity: 'Critical', t: 2 }, { severity: 'High', t: 3 }, { severity: 'Low', t: 4 }, null];
  assert.deepEqual(severityCounts(f), { Critical: 1, High: 1, Medium: 0, Low: 2 });
  assert.deepEqual(sortFindings(f).map((x) => x.t), [2, 3, 1, 4]);
  assert.deepEqual(bySeverity(f).map(([s, list]) => [s, list.length]), [['Critical', 1], ['High', 1], ['Low', 2]]);
});

test('the PDF file name: Client_AuditType_YYYY-MM-DD.pdf', () => {
  assert.equal(reportFilename('Bakshi & Associates', 'full', { finished_at: '2026-12-18T11:00:00Z' }), 'Bakshi_Associates_FullSite_2026-12-18.pdf');
  assert.equal(reportFilename('POSH', 'local', { created_at: '2026-01-02T00:00:00Z' }), 'POSH_LocalSEO_2026-01-02.pdf');
  assert.equal(reportFilename('', 'geo', { finished_at: '2026-03-04T00:00:00Z' }), 'Client_GEO_2026-03-04.pdf');
});

test('JSON-LD is laid out when it parses, kept when it does not', () => {
  assert.equal(prettyJson('{"@type":"Organization"}'), '{\n  "@type": "Organization"\n}');
  assert.equal(prettyJson('{broken'), '{broken');
});

test('history filters round-trip through the address bar, junk dropped', () => {
  const f = readFilters('client=CL-0001&type=geo&status=completed&from=2026-12-01&to=2026-12-18&q=posh&sort=health_score&dir=asc&page=3');
  assert.deepEqual(f, { client: 'CL-0001', type: 'geo', status: 'completed', from: '2026-12-01', to: '2026-12-18', q: 'posh',
    sort: 'health_score', desc: false, page: 3 });
  assert.equal(writeFilters(f), 'client=CL-0001&type=geo&status=completed&from=2026-12-01&to=2026-12-18&q=posh&sort=health_score&dir=asc&page=3');
  assert.deepEqual(readFilters('client=evil&type=speed&status=x&from=yesterday&sort=drop+table&page=-1'), DEFAULT_FILTERS);
  assert.equal(writeFilters(DEFAULT_FILTERS), '');
});

test('list arguments: a page at a time, "to" includes its whole day', () => {
  const a = listArgs({ ...DEFAULT_FILTERS, client: 'CL-0002', from: '2026-12-01', to: '2026-12-01', page: 3 }, 25);
  assert.equal(a.p_client_id, 'CL-0002');
  assert.equal(a.p_offset, 50);
  assert.equal(a.p_limit, 25);
  assert.equal(new Date(a.p_to) - new Date(a.p_from), 24 * 3600 * 1000);
  assert.equal(listArgs(DEFAULT_FILTERS).p_from, null);
  assert.equal(pageCount(0), 1);
  assert.equal(pageCount(26, 25), 2);
});
