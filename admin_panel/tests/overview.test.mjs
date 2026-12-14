// npm run test:overview : the Overview page's helpers (overview.js, TK-1529).
import test from 'node:test';
import assert from 'node:assert/strict';
import { ALERT_KIND, COUNT_COLUMNS, frequency, libraryLink, sortAlerts, total, track } from '../overview.js';

test('every status the ticket asks for is counted, in flow order', () => {
  assert.deepEqual(COUNT_COLUMNS.map(([k]) => k),
    ['planned', 'drafted', 'in_review', 'approved', 'scheduled', 'published', 'rejected', 'failed']);
});

test('on track labels, and an unknown value is shown as it is', () => {
  assert.equal(track({ on_track: 'behind' }).label, 'Behind');
  assert.equal(track({ on_track: 'on_track' }).cls, 'ok');
  assert.equal(track({ on_track: 'later' }).label, 'later');
  assert.equal(track(null).label, 'Unknown');
});

test('frequency names the schedule and what is done this period', () => {
  assert.equal(frequency({ schedule_enabled: true, schedule_period: 'month', blogs_per_period: 4, period_done: 1 }), '4 a month · 1 done this month');
  assert.equal(frequency({ schedule_enabled: true, schedule_period: 'week', blogs_per_period: 2 }), '2 a week · 0 done this week');
  assert.equal(frequency({ schedule_enabled: false, blogs_per_period: 2 }), 'No schedule');
});

test('totals add up a column', () => {
  assert.equal(total([{ drafted: 2 }, { drafted: 3 }, {}], 'drafted'), 5);
  assert.equal(total(null, 'drafted'), 0);
});

test('alerts: unread first, then newest', () => {
  const list = [
    { id: 1, created_at: '2026-12-10T00:00:00Z', read_at: null },
    { id: 2, created_at: '2026-12-12T00:00:00Z', read_at: '2026-12-12T01:00:00Z' },
    { id: 3, created_at: '2026-12-11T00:00:00Z', sent_at: '2026-12-13T00:00:00Z', read_at: null },
  ];
  assert.deepEqual(sortAlerts(list).map((a) => a.id), [3, 1, 2]);
  assert.equal(Object.keys(ALERT_KIND).length, 6);
});

test('only Google Sheets links become library row links', () => {
  assert.equal(libraryLink('https://docs.google.com/spreadsheets/d/x/edit#gid=1&range=A2'), 'https://docs.google.com/spreadsheets/d/x/edit#gid=1&range=A2');
  assert.equal(libraryLink('javascript:alert(1)'), '');
  assert.equal(libraryLink('https://evil.example/spreadsheets/'), '');
  assert.equal(libraryLink(null), '');
});
