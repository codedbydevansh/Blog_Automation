// The "Test connection" checks for a client's WordPress login (TK-1527), shared by the
// Edge Function (index.ts) and its Node tests. Same checks and messages as the
// pipeline's wp_publisher.check_login(). Never puts the password in a message.

export const REQUIRED = { edit_posts: 'write posts', publish_posts: 'schedule posts', upload_files: 'upload images' };

const HOST_RE = /^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$/;

export function redact(message, password) {
  let text = String(message);
  for (const v of new Set([password || '', (password || '').replace(/\s/g, '')])) {
    if (v.length >= 8) text = text.split(v).join('[password removed]');
  }
  return text;
}

export async function checkLogin({ siteUrl, username, appPassword }, fetchImpl = fetch, timeoutMs = 20000) {
  const site = String(siteUrl || '').trim().replace(/\/+$/, '');
  let url;
  try { url = new URL(site); } catch { return { ok: false, message: 'The saved site URL is not a valid address' }; }
  if (url.protocol !== 'https:') return { ok: false, message: 'The site URL must start with https:// (the password is never sent over plain http)' };
  if (!HOST_RE.test(url.hostname)) return { ok: false, message: 'The site URL must be a public host name (no IP address or localhost)' };
  const auth = 'Basic ' + btoa(`${username}:${String(appPassword || '').replace(/\s/g, '')}`);
  let resp;
  try {
    resp = await fetchImpl(`${site}/wp-json/wp/v2/users/me?context=edit`, {
      headers: { Authorization: auth, Accept: 'application/json', 'User-Agent': 'ContentAgent/1.0' },
      redirect: 'manual',             // never resend the password to another address
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (e) {
    return { ok: false, message: `Could not reach ${site}: ${e && e.name === 'TimeoutError' ? 'no answer within 20 seconds' : 'connection failed'}` };
  }
  const status = resp.status;
  if ([301, 302, 303, 307, 308].includes(status) || resp.type === 'opaqueredirect') {
    const where = (resp.headers.get('Location') || '').slice(0, 120);
    return { ok: false, message: `${site} redirects to ${where || 'another address'}: save the final https:// address instead` };
  }
  if (status === 401) return { ok: false, message: 'WordPress refused the user name or application password (401)' };
  if (status === 403) return { ok: false, message: 'WordPress refused access (403): a security plugin may block the REST API or application passwords' };
  if (status === 404) return { ok: false, message: `No WordPress REST API at ${site}/wp-json (404): check the site URL` };
  if (status !== 200) return { ok: false, message: `WordPress answered HTTP ${status}` };
  let me;
  try { me = await resp.json(); } catch { return { ok: false, message: 'The site answered, but not with WordPress REST API data' }; }
  const caps = me && typeof me.capabilities === 'object' ? me.capabilities : null;
  if (!caps) return { ok: false, message: 'WordPress did not return the user\'s permissions (is this a WordPress site?)' };
  const missing = Object.entries(REQUIRED).filter(([cap]) => !caps[cap]).map(([, what]) => what);
  const name = String(me.username || me.slug || me.name || '?').slice(0, 80);
  const roles = (Array.isArray(me.roles) ? me.roles.join(', ') : '').slice(0, 80) || 'no role';
  if (missing.length) return { ok: false, message: `Connected as ${name} (${roles}), but this user cannot ${missing.join(', ')}: use an Author or Editor account` };
  return { ok: true, message: `Connected as ${name} (${roles}): can write, schedule and upload images` };
}
