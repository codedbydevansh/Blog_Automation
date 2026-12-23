// npm run test:blogs : the Blogs page's rules (blogs.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { STAGES, factCheckView, firstRows, groupByClient, inStage, longDate, matches, needsAttention, safeUrl, sortBlogs, stageCounts } from '../blogs.js';

const blog = (blog_id, status, extra = {}) => ({ blog_id, client_id: blog_id.slice(0, 7), title: '', status, review_flag: '',
  created_at: '2026-12-01T00:00:00Z', status_changed_at: null, ...extra });

test('every status of the flow is in exactly one stage', () => {
  const statuses = ['created', 'generating', 'draft', 'in_review', 'approved', 'scheduled', 'published', 'rejected', 'failed'];
  for (const s of statuses) {
    const homes = STAGES.filter((st) => st.statuses && st.statuses.includes(s)).map((st) => st.key);
    assert.equal(homes.length, 1, `${s} is in ${homes.join(', ') || 'no stage'}`);
  }
  assert.ok(STAGES.every((s) => s.help && s.label));
});

test('needs attention: review, failed, and flagged blogs that are not finished', () => {
  assert.ok(needsAttention(blog('CL-0001-a', 'in_review')));
  assert.ok(needsAttention(blog('CL-0001-a', 'failed')));
  assert.ok(needsAttention(blog('CL-0001-a', 'draft', { review_flag: 'expired' })));
  assert.ok(!needsAttention(blog('CL-0001-a', 'published', { review_flag: 'needs_review' })));
  assert.ok(!needsAttention(blog('CL-0001-a', 'rejected', { review_flag: 'expired' })));
  assert.ok(!needsAttention(blog('CL-0001-a', 'created')));
});

test('stage counts', () => {
  const list = [blog('CL-0001-a', 'created'), blog('CL-0001-b', 'in_review'), blog('CL-0002-c', 'scheduled'), blog('CL-0002-d', 'failed')];
  const c = stageCounts(list);
  assert.deepEqual([c.all, c.attention, c.queued, c.review, c.approved, c.stopped, c.published], [4, 2, 1, 1, 1, 1, 0]);
  assert.ok(!inStage(blog('CL-0001-a', 'created'), 'nonsense'));
});

test('search: title, keywords, IDs and client name, any case', () => {
  const b = blog('CL-0001-tp_0123456789', 'draft', { title: 'GST guide', focus_keyword: 'gst return', secondary_keywords: ['late fee'] });
  for (const q of ['vat', 'GUIDE', 'return', 'late', 'tp_0123', 'cl-0001', 'bakshi', '  ']) {
    assert.equal(matches(b, q, 'Bakshi & Associates'), q !== 'vat', q);
  }
  assert.ok(matches({ blog_id: 'x', client_id: 'y' }, 'x'));
});

test('sorting: newest change first by default, ties by blog ID; titles A to Z', () => {
  const a = blog('CL-0001-a', 'draft', { title: 'beta', status_changed_at: '2026-12-03T00:00:00Z' });
  const b = blog('CL-0001-b', 'draft', { title: 'Alpha', created_at: '2026-12-05T00:00:00Z' });
  const c = blog('CL-0001-c', 'draft', { title: 'gamma', status_changed_at: '2026-12-03T00:00:00Z' });
  assert.deepEqual(sortBlogs([c, b, a]).map((x) => x.blog_id), ['CL-0001-b', 'CL-0001-a', 'CL-0001-c']);
  assert.deepEqual(sortBlogs([a, b, c], 'created').map((x) => x.blog_id), ['CL-0001-b', 'CL-0001-a', 'CL-0001-c']);
  assert.deepEqual(sortBlogs([c, a, b], 'title').map((x) => x.title), ['Alpha', 'beta', 'gamma']);
});

test('grouped by client in client ID order; an unknown client still gets a group', () => {
  const list = [blog('CL-0002-a', 'draft'), blog('CL-0001-b', 'draft'), blog('CL-0009-c', 'draft'), blog('CL-0001-d', 'draft')];
  const groups = groupByClient(list, [{ client_id: 'CL-0001', name: 'One' }, { client_id: 'CL-0002', name: 'Two' }]);
  assert.deepEqual(groups.map(([c, b]) => [c.name, b.length]), [['One', 2], ['Two', 1], ['CL-0009', 1]]);
  assert.deepEqual(groups[0][1].map((b) => b.blog_id), ['CL-0001-b', 'CL-0001-d'], 'keeps the sorted order inside a group');
});

test('first rows across groups, each group keeps its total', () => {
  const groups = [[{ client_id: 'A' }, [1, 2, 3]], [{ client_id: 'B' }, [4, 5]], [{ client_id: 'C' }, [6]]];
  assert.deepEqual(firstRows(groups, 4).map(([c, rows, n]) => [c.client_id, rows.length, n]), [['A', 3, 3], ['B', 1, 2]]);
  assert.equal(firstRows(groups, 100).length, 3);
  assert.equal(firstRows(groups, 0).length, 0);
});

test('only http(s) links are opened', () => {
  assert.equal(safeUrl('https://example.com/a'), 'https://example.com/a');
  for (const bad of ['javascript:alert(1)', 'data:text/html,x', '', null, 'https://a b', '//example.com']) assert.equal(safeUrl(bad), '', String(bad));
});

test('blog page IDs', async () => {
  const { BLOG_ID_RE } = await import('../blogs.js');
  for (const ok of ['CL-0001-tp_0123456789', 'CL-12345-req_abcdef123456']) assert.ok(BLOG_ID_RE.test(ok), ok);
  for (const bad of ['CL-0001-tp_XYZ', 'CL-01-tp_0123456789', 'CL-0001-tp_0123456789/x', 'x']) assert.ok(!BLOG_ID_RE.test(bad), bad);
});

test('reading time', async () => {
  const { readingMinutes } = await import('../blogs.js');
  assert.deepEqual([readingMinutes(0), readingMinutes(null), readingMinutes(90), readingMinutes(1450)], [0, 0, 1, 7]);
});

test('SEO checks: lengths and the focus keyword, nothing before it is written', async () => {
  const { seoChecks } = await import('../blogs.js');
  assert.deepEqual(seoChecks({ title: 'x' }), []);
  const b = { seo_title: 'GST Return Filing: A Complete Guide for Small Firms 2026', focus_keyword: 'GST return filing',
    meta_description: 'Learn GST return filing step by step: due dates, forms, late fees and the mistakes that cost small businesses money every single quarter.',
    slug: 'gst-return-filing-guide' };
  const by = Object.fromEntries(seoChecks(b, 'Every business that files a GST return…').map((c) => [c.key, c]));
  assert.ok(by.title_length.ok && by.meta_length.ok && by.kw_title.ok && by.kw_meta.ok && by.kw_slug.ok);
  assert.equal(by.kw_opening.ok, false);
  const long = seoChecks({ ...b, seo_title: 'x'.repeat(70), meta_description: 'short', slug: 'other' });
  const l = Object.fromEntries(long.map((c) => [c.key, c]));
  assert.ok(!l.title_length.ok && /70 characters: Google cuts/.test(l.title_length.detail));
  assert.ok(!l.meta_length.ok && /short/.test(l.meta_length.detail) && !l.kw_slug.ok && !l.kw_title.ok);
  assert.ok(!('kw_opening' in l), 'no opening paragraph given: not checked');
  assert.equal(seoChecks({ ...b, focus_keyword: '' }).length, 2);
});

// -- grounded research: the fact check on the blog's page --------------------------------
const FC = {
  checked: true, error: '', checked_at: '2026-12-21T10:00:00+00:00', sensitive: true, categories: ['legal'],
  supported: 30, unsupported: 1, contradicted: 1,
  sources: [
    { id: 'S1', title: 'Handbook on POSH', url: 'https://wcd.gov.in/posh.pdf', domain: 'wcd.gov.in', kind: 'official',
      published: '2026-11-02', updated: '', fetched: '2026-12-21', cited: true },
    { id: 'S2', title: '', url: 'javascript:alert(1)', domain: 'example.com', kind: 'odd', published: '', updated: '2026-12-01', fetched: '', cited: false },
  ],
  flagged: [
    { claim: 'Write to posh-grg@gov.in', verdict: 'contradicted', kind: 'authority', legal: true, source_id: 'S3', evidence: 'x', note: 'posh-grg.rev@gov.in' },
    { claim: 'Fine of Rs 50,000', verdict: 'unsupported', kind: 'amount', legal: true, source_id: '', evidence: '', note: '' },
  ],
  rewrite_changes: [],
};

test('long dates', () => {
  assert.equal(longDate('2026-12-01'), '1 December 2026');
  assert.equal(longDate('2026-13-01'), '');
  assert.equal(longDate(''), '');
});

test('no fact check: no card', () => {
  assert.equal(factCheckView({}), null);
  assert.equal(factCheckView(null), null);
  assert.equal(factCheckView('oops'), null);
});

test('the fact check: worst first, sources with dates, unsafe links dropped', () => {
  const v = factCheckView(FC);
  assert.equal(v.tone, 'is-danger');
  assert.equal(v.headline, '1 claim contradicts the sources');
  assert.equal(v.summary, '30 supported · 1 unsupported · 1 contradicted');
  assert.deepEqual(v.flagged.map((c) => [c.verdict, c.label, c.says]), [
    ['contradicted', 'Contradicts the source · legal', 'posh-grg.rev@gov.in'],
    ['unsupported', 'No source backs it · legal', ''],
  ]);
  assert.ok(v.notes.some((n) => n.includes('every legal claim needs a source')));
  const [s1, s2] = v.sources;
  assert.deepEqual([s1.name, s1.when, s1.kind, s1.cited, s1.read, s1.url], ['Handbook on POSH', '2 November 2026', 'Official', true, '21 December 2026', 'https://wcd.gov.in/posh.pdf']);
  assert.deepEqual([s2.name, s2.when, s2.kind, s2.url], ['example.com', 'Updated 1 December 2026', 'Web', '']);
});

test('the fact check: clean, not run, and edited after the check', () => {
  const clean = factCheckView({ ...FC, unsupported: 0, contradicted: 0, flagged: [] });
  assert.deepEqual([clean.tone, clean.headline, clean.notes], ['is-success', 'All 30 checked claims match the sources', []]);
  const gaps = factCheckView({ ...FC, contradicted: 0, flagged: FC.flagged.slice(1), sensitive: false });
  assert.deepEqual([gaps.tone, gaps.headline], ['is-warning', '1 claim has no source behind it']);
  const down = factCheckView({ checked: false, error: 'timed out', sources: [] });
  assert.equal(down.headline, 'The fact check did not run');
  assert.deepEqual(down.notes, ['Reason: timed out']);
  const edited = factCheckView(FC, '2026-12-22T09:00:00Z');
  assert.ok(edited.notes.includes('The article was edited after this check; the edits were not checked.'));
  assert.ok(!factCheckView(FC, '2026-12-20T09:00:00Z').notes.some((n) => n.includes('edited after')));
});

test('the fact check: an old-sources warning is shown as a note', () => {
  const v = factCheckView({ ...FC, stale: 'The newest dated source is from 2025-06-01 (18 months old; the limit for this topic is 6).' });
  assert.ok(v.notes.some((n) => n.startsWith('The newest dated source is from 2025-06-01')));
});

test('the fact check: an outdated claim is its own label and fails like a contradiction', () => {
  const v = factCheckView({ ...FC, contradicted: 0, outdated: 1, flagged: [
    { claim: 'Under the Income-tax Act, 1961, file by 31 July', verdict: 'outdated', kind: 'law', legal: true, source_id: 'S2', evidence: 'x', note: 'Income-tax Act, 2025 applies from 1 April 2026' }] });
  assert.equal(v.tone, 'is-danger');
  assert.equal(v.headline, '1 claim states a rule the sources say was replaced');
  assert.deepEqual([v.flagged[0].verdict, v.flagged[0].label], ['outdated', 'A newer rule applies · legal']);
  assert.ok(v.summary.endsWith('· 1 outdated'));
});

test('the fact check: a rule credited to the wrong authority, and one a higher court overrides, both fail', () => {
  const flagged = [
    { claim: 'Section 13B gives an unqualified right to withdraw consent', verdict: 'misattributed', kind: 'law', legal: true, source_id: 'S1', evidence: 'x', note: 'Sureshta Devi v. Om Prakash (1991), not the Act' },
    { claim: 'File the waiver with the first motion', verdict: 'superseded', kind: 'procedure', legal: true, source_id: 'S2', evidence: 'y', note: 'Amardeep Singh: one week after the first motion' },
  ];
  const v = factCheckView({ ...FC, contradicted: 0, misattributed: 1, superseded: 1, flagged });
  assert.equal(v.tone, 'is-danger');
  assert.equal(v.headline, '1 claim follows a source a higher court overrides');
  assert.deepEqual(v.flagged.map((c) => [c.verdict, c.label]), [
    ['misattributed', 'Credited to the wrong authority · legal'],
    ['superseded', 'A higher court says otherwise · legal'],
  ]);
  assert.ok(v.summary.endsWith('· 1 misattributed · 1 superseded'));
  const only = factCheckView({ ...FC, contradicted: 0, misattributed: 1, flagged: flagged.slice(0, 1) });
  assert.equal(only.headline, '1 claim credits a rule to the wrong authority');
});

test('facts the checker never got to are named for the reviewer', () => {
  const v = factCheckView({ ...FC, unchecked: ['The fine is Rs 5,000.', 'x', 'y', 'z', 'w', 'q', 7] });
  const note = v.notes.find((n) => n.startsWith('Not checked'));
  assert.match(note, /“The fine is Rs 5,000\.”/);
  assert.match(note, /and 1 more\.$/);
  assert.equal(factCheckView({ ...FC, unchecked: [] }).notes.some((n) => n.startsWith('Not checked')), false);
});
