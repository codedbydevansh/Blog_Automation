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
