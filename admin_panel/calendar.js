// Content calendar (TK-1528): dates and times in a client's time zone.
// Pure functions (no DOM, no Supabase), tested in tests/calendar.test.mjs.

export const DEFAULT_ZONE = 'Asia/Kolkata';

function zoneParts(ms, tz) {
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', weekday: 'short',
  });
  const out = {};
  for (const p of fmt.formatToParts(new Date(ms))) out[p.type] = p.value;
  return out;
}

// How far the zone's wall clock is ahead of UTC at this instant, in ms.
function offsetMs(ms, tz) {
  const p = zoneParts(ms, tz);
  const wall = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second);
  return wall - Math.floor(ms / 1000) * 1000;
}

// { date: 'YYYY-MM-DD', time: 'HH:MM', weekday: 'Tue' } of an instant, in the zone.
export function localParts(iso, tz = DEFAULT_ZONE) {
  const p = zoneParts(new Date(iso).getTime(), tz);
  return { date: `${p.year}-${p.month}-${p.day}`, time: `${p.hour}:${p.minute}`, weekday: p.weekday };
}

// The instant (ISO, UTC) when the zone's clock shows this date and time, or null when that
// time does not exist there (skipped by a clock change) or the input is malformed.
export function zonedToUtc(date, time, tz = DEFAULT_ZONE) {
  const d = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date || '');
  const t = /^(\d{2}):(\d{2})$/.exec(time || '');
  if (!d || !t) return null;
  const wall = Date.UTC(+d[1], +d[2] - 1, +d[3], +t[1], +t[2]);
  let utc = wall - offsetMs(wall, tz);
  const again = offsetMs(utc, tz);
  if (wall - again !== utc) utc = wall - again;   // the offset differs on the other side of a clock change
  const back = localParts(new Date(utc).toISOString(), tz);
  if (back.date !== date || back.time !== time) return null;
  return new Date(utc).toISOString();
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

// 'Tue 15 Dec 2026' in the zone.
export function dayLabel(iso, tz = DEFAULT_ZONE) {
  const p = localParts(iso, tz);
  const [y, m, d] = p.date.split('-');
  return `${p.weekday} ${+d} ${MONTHS[+m - 1]} ${y}`;
}

// 'Tue 15 Dec, 10:00' in the zone.
export function slotLabel(iso, tz = DEFAULT_ZONE) {
  const p = localParts(iso, tz);
  const [, m, d] = p.date.split('-');
  return `${p.weekday} ${+d} ${MONTHS[+m - 1]}, ${p.time}`;
}

// The calendar's window: from a day ago (so today's finished slots stay visible) to `weeks` ahead.
export function calendarWindow(nowMs, weeks) {
  const w = [2, 3, 4].includes(weeks) ? weeks : 4;
  return { from: new Date(nowMs - 24 * 3600e3).toISOString(), to: new Date(nowMs + w * 7 * 24 * 3600e3).toISOString() };
}

// Slots grouped by their day in their own client's zone, in time order: [[label, [slot...]], ...].
export function groupByDay(slots, zoneOf) {
  const groups = new Map();
  for (const s of [...slots].sort((a, b) => new Date(a.planned_at) - new Date(b.planned_at))) {
    const tz = zoneOf(s.client_id);
    const key = localParts(s.planned_at, tz).date;
    if (!groups.has(key)) groups.set(key, { label: dayLabel(s.planned_at, tz), slots: [] });
    groups.get(key).slots.push(s);
  }
  return [...groups.entries()].sort(([a], [b]) => (a < b ? -1 : 1)).map(([, g]) => [g.label, g.slots]);
}

// A planned slot the team may still change: not started, and not due in the next few minutes.
export function editable(slot, nowMs) {
  return slot.status === 'planned' && new Date(slot.planned_at).getTime() > nowMs + 5 * 60e3;
}
