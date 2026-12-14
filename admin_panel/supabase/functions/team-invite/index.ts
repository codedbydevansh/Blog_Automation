// Supabase Edge Function: invite a teammate by email and add them to the team (TK-1530).
//
// Called by the admin panel's Team members page with the signed-in admin's token. Only a
// user with users.manage (admins) may run it; a refused call is written to rbac_audit_log.
// Sending an invite needs the service role (auth.admin.inviteUserByEmail), which is why this
// runs here and not in the browser: the key stays in this function's environment.
// The new member is then added with the admin's own session (add_team_member), so the
// access log shows the admin as the one who added them, and the role checks run as usual.
// Someone who already has an account is not invited again, only added.
//
// Body: { email, role: admin|manager|contributor|viewer, redirect_to? }  ->  { ok, message }
// redirect_to must be in the project's Auth redirect URLs (Authentication > URL Configuration).
//
// Deploy: supabase functions deploy team-invite   (JWT verification on)
import { createClient } from 'jsr:@supabase/supabase-js@2';

const cors = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
};
const answer = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...cors, 'Content-Type': 'application/json' } });
const ROLES = ['admin', 'manager', 'contributor', 'viewer'];
const EMAIL = /^[^\s@]{1,64}@[^\s@]{1,255}\.[^\s@]{2,}$/;

Deno.serve(async (req: Request) => {
  if (req.method === 'OPTIONS') return new Response('ok', { headers: cors });
  if (req.method !== 'POST') return answer({ ok: false, message: 'POST only' }, 405);

  const url = Deno.env.get('SUPABASE_URL')!;
  const asUser = createClient(url, Deno.env.get('SUPABASE_ANON_KEY')!, {
    global: { headers: { Authorization: req.headers.get('Authorization') ?? '' } },
    auth: { persistSession: false },
  });
  const admin = createClient(url, Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!, { auth: { persistSession: false } });

  let body: Record<string, unknown> = {};
  try { body = await req.json(); } catch { /* empty body */ }
  const email = String(body.email ?? '').trim().toLowerCase();
  const role = String(body.role ?? 'viewer');
  const redirectTo = typeof body.redirect_to === 'string' && /^https?:\/\/[^\s]+$/.test(body.redirect_to) ? body.redirect_to : undefined;

  const { data: allowed, error: permError } = await asUser.rpc('my_permission', { p_key: 'users.manage' });
  if (permError || allowed !== true) {
    const { data: who } = await asUser.auth.getUser();
    if (who && who.user) {
      await admin.from('rbac_audit_log').insert({ actor_id: who.user.id, actor_email: (who.user.email ?? '').slice(0, 320),
        action: 'access_denied', permission: 'users.manage', attempted: 'team-invite', target_ref: email.slice(0, 300) });
    }
    return answer({ ok: false, message: 'Only admins can invite team members' }, 403);
  }
  if (!EMAIL.test(email)) return answer({ ok: false, message: 'Enter a valid email address' }, 400);
  if (!ROLES.includes(role)) return answer({ ok: false, message: 'Pick a role: admin, manager, contributor or viewer' }, 400);

  let invited = true;
  const { error: inviteError } = await admin.auth.admin.inviteUserByEmail(email, redirectTo ? { redirectTo } : undefined);
  if (inviteError) {
    // Already has an account: just add them. Anything else: stop, nothing was added.
    if (!/already (been )?registered|already exists/i.test(inviteError.message)) {
      return answer({ ok: false, message: `Supabase did not send the invite: ${inviteError.message.slice(0, 200)}` }, 502);
    }
    invited = false;
  }
  const { error: addError } = await asUser.rpc('add_team_member', { p_email: email, p_role: role });
  if (addError) return answer({ ok: false, message: `Invite ${invited ? 'sent' : 'not needed'}, but adding failed: ${addError.message.slice(0, 200)}` }, 500);
  return answer({ ok: true, invited, message: invited
    ? `Invite sent to ${email}; added as ${role}. They set a password from the email link.`
    : `${email} already has an account; added as ${role}.` });
});
