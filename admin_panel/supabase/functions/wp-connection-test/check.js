// The "Test connection" checks for a client's WordPress login (TK-1527), shared by the
// Edge Function (index.ts) and its Node tests. Same checks and messages as the
// pipeline's wp_publisher.check_login(). Never puts the password in a message.

export const REQUIRED = { edit_posts: 'write posts', publish_posts: 'schedule posts', upload_files: 'upload images' };

const HOST_RE = /^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$/;

// Addresses a login must never be sent to (#33): private, loopback, link-local, carrier-grade
// NAT, multicast and reserved ranges, IPv4 and IPv6 (IPv4-mapped IPv6 is checked as IPv4).
function v4Blocked(ip) {
  const p = ip.split('.').map(Number);
  if (p.length !== 4 || p.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return true;
  const [a, b] = p;
  return a === 0 || a === 10 || a === 127 || a >= 224
    || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31)
    || (a === 192 && b === 168) || (a === 192 && b === 0 && p[2] === 0) || (a === 198 && (b === 18 || b === 19));
}

export function isBlockedAddress(address) {
  const ip = String(address || '').trim().toLowerCase().replace(/^\[|\]$/g, '').split('%')[0];
  if (/^\d+\.\d+\.\d+\.\d+$/.test(ip)) return v4Blocked(ip);
  if (!ip.includes(':')) return true;                       // not an IP address at all
  const mapped = /^(?:0*:)*:?ffff:(\d+\.\d+\.\d+\.\d+)$/.exec(ip) || /^::(\d+\.\d+\.\d+\.\d+)$/.exec(ip);
  if (mapped) return v4Blocked(mapped[1]);
  const mappedHex = /^(?:0*:)*:?ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})$/.exec(ip);
  if (mappedHex) {
    const hi = parseInt(mappedHex[1], 16); const lo = parseInt(mappedHex[2], 16);
    return v4Blocked(`${hi >> 8}.${hi & 255}.${lo >> 8}.${lo & 255}`);
  }
  if (ip === '::' || ip === '::1') return true;
  const first = parseInt(ip.split(':')[0] || '0', 16);
  return (first & 0xfe00) === 0xfc00     // fc00::/7 unique local
    || (first & 0xffc0) === 0xfe80       // fe80::/10 link-local
    || (first & 0xffc0) === 0xfec0       // fec0::/10 site-local (deprecated)
    || (first & 0xff00) === 0xff00       // ff00::/8 multicast
    || first === 0x64 && /^64:ff9b:/.test(ip)   // NAT64 can reach IPv4 private space
    || first === 0x2001 && /^2001:0?db8:/.test(ip);
}

// The host's addresses: Deno's resolver in the Edge Function, Node's in tests and tools.
export async function resolveHost(hostname) {
  if (globalThis.Deno && typeof globalThis.Deno.resolveDns === 'function') {
    const out = [];
    for (const type of ['A', 'AAAA']) {
      try { out.push(...await globalThis.Deno.resolveDns(hostname, type)); } catch { /* no records of this type */ }
    }
    if (out.length) return out;
    // Nothing from Deno's resolver (none, or not allowed here): Node's, which the Edge
    // runtime also provides. Still nothing = refused.
  }
  const dns = await import('node:dns');
  return (await dns.promises.lookup(hostname, { all: true })).map((r) => r.address);
}

export function redact(message, password) {
  let text = String(message);
  for (const v of new Set([password || '', (password || '').replace(/\s/g, '')])) {
    if (v.length >= 8) text = text.split(v).join('[password removed]');
  }
  return text;
}

export async function checkLogin({ siteUrl, username, appPassword }, fetchImpl = fetch, timeoutMs = 20000, resolveImpl = resolveHost) {
  const site = String(siteUrl || '').trim().replace(/\/+$/, '');
  let url;
  try { url = new URL(site); } catch { return { ok: false, message: 'The saved site URL is not a valid address' }; }
  if (url.protocol !== 'https:') return { ok: false, message: 'The site URL must start with https:// (the password is never sent over plain http)' };
  if (!HOST_RE.test(url.hostname)) return { ok: false, message: 'The site URL must be a public host name (no IP address or localhost)' };
  // A public-looking name can still point inside a network (#33): every address it resolves
  // to must be public, or the password is not sent. (fetch resolves again; WordPress hosts
  // do not rebind, and the pipeline's own sends pin the checked address.)
  let addresses;
  try { addresses = await resolveImpl(url.hostname); } catch { addresses = []; }
  if (!Array.isArray(addresses) || addresses.length === 0) return { ok: false, message: `Could not find ${url.hostname} in DNS: check the site URL` };
  if (addresses.some(isBlockedAddress)) return { ok: false, message: `${url.hostname} points to a private or local address: the login is only sent to a public site` };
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
  // The agent only writes its own posts: a leaked administrator password would hand over the whole site.
  const admin = caps.manage_options ? '. This is an administrator account, which can do far more than needed: an Author account is safer' : '';
  return { ok: true, message: `Connected as ${name} (${roles}): can write, schedule and upload images${admin}` };
}
