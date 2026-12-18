// Roles and permissions in the panel (TK-1530). The database decides: has_permission() in
// supabase/migrations/20261221000000_rbac.sql, asked by every policy and panel function.
// The panel only uses the signed-in user's permissions (my_access()) to hide what they
// cannot do; this file names the roles and works out which status moves to offer.

export const ROLES = ['admin', 'manager', 'contributor', 'viewer'];

export const ROLE_LABEL = { admin: 'Admin', manager: 'Manager', contributor: 'Contributor', viewer: 'Viewer' };

export const ROLE_HELP = {
  admin: 'Everything, including team members, roles and WordPress logins, and deleting clients.',
  manager: 'Add and edit clients, schedules and the calendar; review, approve, reject and publish blogs; see and clear alerts; run SEO audits.',
  contributor: 'Read clients, blogs and SEO audits, and send a finished draft for review.',
  viewer: 'Read only: overview, calendar, clients, blog statuses, SEO audits and alerts.',
};

export const AUDIT_LABEL = {
  member_added: 'Added', role_changed: 'Role changed', deactivated: 'Deactivated', reactivated: 'Reactivated',
  removed: 'Removed', access_denied: 'Refused', client_deleted: 'Client deleted',
};

// What a refused call was trying to do, in words.
export const ATTEMPT_LABEL = {
  add_team_member: 'add a team member', set_team_member_role: 'change a role', set_team_member_active: 'deactivate or reactivate someone',
  remove_team_member: 'remove a team member', move_blog_status: 'change a blog status', calendar_move_slot: 'move a calendar slot',
  calendar_set_topic: 'change a calendar topic', calendar_swap_topics: 'swap calendar topics',
  set_client_wordpress: 'set a WordPress login', remove_client_wordpress: 'remove a WordPress login',
  mark_notifications_read: 'mark alerts read', 'wp-connection-test': 'test a WordPress login', 'team-invite': 'invite someone',
  delete_client_fully: 'delete a client',
  request_blog_generation: 'generate a blog', cancel_blog_generation: 'cancel a blog generation',
  request_seo_audit: 'run an SEO audit', cancel_seo_audit: 'cancel an SEO audit', request_seo_audit_pdf: 'download an SEO report',
};

export const can = (perms, key) => Boolean(perms && perms.has(key));

// The moves the signed-in user can make from `status`: one step of the flow, plus "mark
// published" straight from review (a blog posted by hand; recorded as approved, then
// published) and the corrections of a published or scheduled blog. Only moves whose
// permission they hold.
export function teamMoves(status, transitions, perms) {
  const team = transitions.filter((t) => t.by_team && (!t.permission || can(perms, t.permission)));
  const next = team.filter((t) => t.from_status === status).map((t) => t.to_status);
  if (next.includes('approved') && team.some((t) => t.from_status === 'approved' && t.to_status === 'published')) next.push('published');
  if ((status === 'published' || status === 'scheduled') && can(perms, 'blogs.publish')) next.unshift(status);
  return [...new Set(next)];
}
