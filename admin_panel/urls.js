// Website and logo URLs: the same rules as the database (supabase/migrations)
// and the pipeline's crawler. Kept apart from app.js so tests can import it.

const HOST_RE = /^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$/;

export function normalizeSiteUrl(raw) {
  let v = String(raw || '').trim();
  if (!v) return { error: 'Enter the website address.' };
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) v = `https://${v}`;
  let u;
  try { u = new URL(v); } catch { return { error: 'That is not a valid web address.' }; }
  if (u.protocol !== 'https:' && u.protocol !== 'http:') return { error: 'Use an http:// or https:// address.' };
  if (u.username || u.password) return { error: 'Remove the user name or password from the address.' };
  const host = u.hostname.toLowerCase();
  if (!HOST_RE.test(host)) return { error: 'Use the public domain name of the site (no IP address or localhost).' };
  const path = u.pathname.replace(/\/+$/, '');
  return { url: `${u.protocol}//${host}${u.port ? `:${u.port}` : ''}${path}` };
}

export function normalizeLogoUrl(raw) {
  const v = String(raw || '').trim();
  if (!v) return { url: '' };
  let u;
  try { u = new URL(v); } catch { return { error: 'That is not a valid image address.' }; }
  if (u.protocol !== 'https:') return { error: 'The logo URL must start with https://' };
  if (u.username || u.password) return { error: 'Remove the user name or password from the address.' };
  return { url: u.href };
}

export const splitList = (text) => String(text || '').split(/[\n,]/).map((s) => s.trim()).filter(Boolean);

