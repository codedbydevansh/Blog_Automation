// Supabase Edge Function: "Test connection" for a client's WordPress login (TK-1527).
//
// Called by the admin panel with the signed-in user's token. Only a team member may run
// it. It reads the login (password included) with the service role, checks the site's
// REST API, the login and its permissions (check.js), records the result for the panel
// (client_wordpress.tested_at / test_ok / test_message) and returns { ok, message }.
// The password never leaves this function: not in the answer, not in a log line.
//
// Deploy: supabase functions deploy wp-connection-test   (JWT verification on)
import { createClient } from 'jsr:@supabase/supabase-js@2';
import { checkLogin, redact } from './check.js';

const cors = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
};
const answer = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...cors, 'Content-Type': 'application/json' } });

Deno.serve(async (req: Request) => {
  if (req.method === 'OPTIONS') return new Response('ok', { headers: cors });
  if (req.method !== 'POST') return answer({ ok: false, message: 'POST only' }, 405);

  const url = Deno.env.get('SUPABASE_URL')!;
  const asUser = createClient(url, Deno.env.get('SUPABASE_ANON_KEY')!, {
    global: { headers: { Authorization: req.headers.get('Authorization') ?? '' } },
    auth: { persistSession: false },
  });
  const { data: member, error: memberError } = await asUser.rpc('is_team_member');
  if (memberError || member !== true) return answer({ ok: false, message: 'Only team members can test a WordPress login' }, 403);

  let clientId = '';
  try { clientId = String((await req.json()).client_id ?? ''); } catch { /* empty body */ }
  if (!/^CL-[0-9]{4,}$/.test(clientId)) return answer({ ok: false, message: 'client_id is missing or malformed' }, 400);

  const admin = createClient(url, Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!, { auth: { persistSession: false } });
  const { data: rows, error } = await admin.rpc('client_wordpress_login', { p_client_id: clientId });
  if (error) return answer({ ok: false, message: 'Could not read the saved login' }, 500);
  const login = Array.isArray(rows) ? rows[0] : null;
  if (!login) return answer({ ok: false, message: 'No WordPress login is saved for this client' });

  const result = await checkLogin({ siteUrl: login.site_url, username: login.username, appPassword: login.app_password });
  const message = redact(result.message, login.app_password).slice(0, 500);
  await admin.rpc('record_client_wordpress_test', { p_client_id: clientId, p_ok: result.ok, p_message: message });
  return answer({ ok: result.ok, message });
});
