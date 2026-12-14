// npm run test:blogs : the Blogs page's rules (blogs.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { STAGES, firstRows, groupByClient, inStage, matches, needsAttention, safeUrl, sortBlogs, stageCounts } from '../blogs.js';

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

test('sheet view links: Google Sheets filter views only', async () => {
  const { sheetViewUrl } = await import('../blogs.js');
  const good = 'https://docs.google.com/spreadsheets/d/abc_DEF-1/edit#gid=99&fvid=41';
  assert.equal(sheetViewUrl(good), good);
  const plain = 'https://docs.google.com/spreadsheets/d/abc_DEF-1#gid=99&fvid=41';   // as the sync writes it
  assert.equal(sheetViewUrl(plain), plain);
  for (const bad of ['javascript:alert(1)', 'https://evil.example/spreadsheets/d/a/edit#gid=1&fvid=1', `${good} x`, '', null]) assert.equal(sheetViewUrl(bad), '');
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
