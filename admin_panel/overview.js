// Overview and alerts (TK-1529): the pure parts, kept apart from app.js so they can be tested.
// The numbers themselves come from client_overview() in Supabase (supabase/migrations/
// 20261220000000_overview_alerts.sql), the same function the pipeline's alert pass reads.

// Status counts, in the order of the blog status flow (TK-1525). `planned` is calendar slots.
export const COUNT_COLUMNS = [
  ['planned', 'Planned'], ['drafted', 'Drafted'], ['in_review', 'In review'], ['approved', 'Approved'],
  ['scheduled', 'Scheduled'], ['published', 'Published'], ['rejected', 'Rejected'], ['failed', 'Failed'],
];

export const TRACK = {
  on_track: { label: 'On track', cls: 'ok' },
  behind: { label: 'Behind', cls: 'bad' },
  waiting: { label: 'Not checked yet', cls: 'wait' },
  no_schedule: { label: 'No schedule', cls: 'none' },
  paused: { label: 'Paused', cls: 'none' },
};

export const ALERT_KIND = {
  missed_slot: 'Missed slot',
  generation_failed: 'Failed',
  publish_failed: 'Publishing failed',
  review_waiting: 'Waiting for approval',
  low_queue: 'Low topic queue',
  behind: 'Behind schedule',
};

export function track(row) {
  return TRACK[row && row.on_track] || { label: (row && row.on_track) || 'Unknown', cls: 'none' };
}

// "2 a week · 1 done" for a scheduled client; why there is no frequency otherwise.
export function frequency(row) {
  if (!row || !row.schedule_enabled || !row.blogs_per_period) return 'No schedule';
  const period = row.schedule_period === 'month' ? 'month' : 'week';
  return `${row.blogs_per_period} a ${period} · ${row.period_done || 0} done this ${period}`;
}

// Sum of one count column over the rows (the table's total line).
export function total(rows, key) {
  return (rows || []).reduce((n, r) => n + (Number(r[key]) || 0), 0);
}

// Newest first, unread before read.
export function sortAlerts(list) {
  return [...(list || [])].sort((a, b) => (a.read_at ? 1 : 0) - (b.read_at ? 1 : 0)
    || new Date(b.sent_at || b.created_at) - new Date(a.sent_at || a.created_at));
}

// Only a link into Google Sheets is shown as the Blog_Library row link.
export const libraryLink = (url) => (typeof url === 'string' && /^https:\/\/docs\.google\.com\/spreadsheets\/\S+$/.test(url) ? url : '');
