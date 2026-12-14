// npm run test:calendar : the content calendar's time-zone helpers (calendar.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { calendarWindow, dayLabel, editable, groupByDay, localParts, slotLabel, zonedToUtc } from '../calendar.js';

test('a time in IST becomes the right UTC instant and back', () => {
  assert.equal(zonedToUtc('2026-12-15', '10:00', 'Asia/Kolkata'), '2026-12-15T04:30:00.000Z');
  assert.deepEqual(localParts('2026-12-15T04:30:00Z', 'Asia/Kolkata'), { date: '2026-12-15', time: '10:00', weekday: 'Tue' });
  assert.equal(zonedToUtc('2026-12-15', '23:45', 'UTC'), '2026-12-15T23:45:00.000Z');
});

test('clock changes: both sides, and a time that does not exist', () => {
  assert.equal(zonedToUtc('2026-01-15', '09:00', 'America/New_York'), '2026-01-15T14:00:00.000Z');   // EST
  assert.equal(zonedToUtc('2026-07-15', '09:00', 'America/New_York'), '2026-07-15T13:00:00.000Z');   // EDT
  assert.equal(zonedToUtc('2026-03-29', '01:30', 'Europe/London'), null);                            // skipped hour (01:00-02:00)
  assert.equal(zonedToUtc('2026-03-29', '03:30', 'Europe/London'), '2026-03-29T02:30:00.000Z');
});

test('malformed input is refused', () => {
  assert.equal(zonedToUtc('15/12/2026', '10:00'), null);
  assert.equal(zonedToUtc('2026-12-15', '10am'), null);
  assert.equal(zonedToUtc('2026-02-30', '10:00'), null);
});

test('labels are in the client zone', () => {
  assert.equal(dayLabel('2026-12-14T20:00:00Z', 'Asia/Kolkata'), 'Tue 15 Dec 2026');   // 01:30 IST next day
  assert.equal(slotLabel('2026-12-15T04:30:00Z', 'Asia/Kolkata'), 'Tue 15 Dec, 10:00');
});

test('grouping by day uses each client\'s own zone', () => {
  const slots = [
    { client_id: 'A', planned_at: '2026-12-15T04:30:00Z' },
    { client_id: 'B', planned_at: '2026-12-15T02:00:00Z' },   // still the 14th in New York
    { client_id: 'A', planned_at: '2026-12-14T04:30:00Z' },
  ];
  const zones = { A: 'Asia/Kolkata', B: 'America/New_York' };
  const groups = groupByDay(slots, (c) => zones[c]);
  assert.deepEqual(groups.map(([label, s]) => [label, s.length]), [['Mon 14 Dec 2026', 2], ['Tue 15 Dec 2026', 1]]);
});

test('window and what can be edited', () => {
  const now = Date.parse('2026-12-14T00:00:00Z');
  assert.deepEqual(calendarWindow(now, 2), { from: '2026-12-13T00:00:00.000Z', to: '2026-12-28T00:00:00.000Z' });
  assert.equal(calendarWindow(now, 9).to, '2027-01-11T00:00:00.000Z');   // anything else: 4 weeks
  assert.equal(editable({ status: 'planned', planned_at: '2026-12-14T01:00:00Z' }, now), true);
  assert.equal(editable({ status: 'planned', planned_at: '2026-12-14T00:03:00Z' }, now), false);   // due in minutes
  assert.equal(editable({ status: 'claimed', planned_at: '2026-12-15T00:00:00Z' }, now), false);
});
