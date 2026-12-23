// npm run test:wp : the WordPress "Test connection" checks of the Edge Function (TK-1527).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { checkLogin, isBlockedAddress, redact } from '../supabase/functions/wp-connection-test/check.js';

// Tests never touch real DNS: the site resolves to a public address unless a test says otherwise.
const PUBLIC = async () => ['93.184.216.34', '2606:2800:220:1:248:1893:25c8:1946'];
const check = (l, f, t = 20000, r = PUBLIC) => checkLogin(l, f, t, r);
const PW = 'abcd EFGH 1234 ijkl MNOP 5678';
const login = { siteUrl: 'https://bakshiandassociates.com/', username: 'agent', appPassword: PW };
const reply = (status, body, headers = {}) => async (url, opts) => {
  reply.last = { url, opts };
  return { status, type: 'basic', headers: new Map(Object.entries(headers)), json: async () => body };
};

test('a working Author login passes', async () => {
  const r = await check(login, reply(200, { username: 'agent', roles: ['author'],
    capabilities: { edit_posts: true, publish_posts: true, upload_files: true } }));
  assert.deepEqual(r, { ok: true, message: 'Connected as agent (author): can write, schedule and upload images' });
  assert.equal(reply.last.url, 'https://bakshiandassociates.com/wp-json/wp/v2/users/me?context=edit');
  assert.equal(reply.last.opts.redirect, 'manual');
  assert.equal(reply.last.opts.headers.Authorization, 'Basic ' + btoa('agent:abcdEFGH1234ijklMNOP5678'));
});

test('an administrator login works but is warned about', async () => {
  const r = await check(login, reply(200, { username: 'agent', roles: ['administrator'],
    capabilities: { edit_posts: true, publish_posts: true, upload_files: true, manage_options: true } }));
  assert.equal(r.ok, true);
  assert.match(r.message, /administrator account.*Author account is safer/);
});

test('missing permissions are named', async () => {
  const r = await check(login, reply(200, { username: 'agent', roles: ['contributor'], capabilities: { edit_posts: true } }));
  assert.equal(r.ok, false);
  assert.match(r.message, /cannot schedule posts, upload images: use an Author or Editor account/);
});

test('each failure has a clear message', async () => {
  assert.match((await check(login, reply(401, {}))).message, /refused the user name or application password/);
  assert.match((await check(login, reply(403, {}))).message, /security plugin/);
  assert.match((await check(login, reply(404, {}))).message, /No WordPress REST API/);
  assert.match((await check(login, reply(301, {}, { Location: 'https://www.bakshiandassociates.com/wp-json/' }))).message,
    /redirects to https:\/\/www\.bakshiandassociates\.com/);
  assert.match((await check(login, async () => { throw Object.assign(new Error('x'), { name: 'TimeoutError' }); })).message, /no answer within 20 seconds/);
});

test('http:// and IP addresses are refused before any request', async () => {
  let called = false;
  const spy = async () => { called = true; };
  assert.match((await check({ ...login, siteUrl: 'http://bakshiandassociates.com' }, spy)).message, /https:\/\//);
  assert.match((await check({ ...login, siteUrl: 'https://10.0.0.5' }, spy)).message, /public host name/);
  assert.equal(called, false);
});

test('the password is scrubbed from any message', () => {
  assert.equal(redact(`oops abcdEFGH1234ijklMNOP5678 and ${PW}`, PW), 'oops [password removed] and [password removed]');
});

test('a host name that resolves to a private or local address is refused before the password is sent (#33)', async () => {
  for (const addrs of [['10.0.0.5'], ['127.0.0.1'], ['169.254.169.254'], ['192.168.1.10'], ['172.20.0.3'], ['100.64.0.1'],
    ['93.184.216.34', '10.1.2.3'], ['::1'], ['fe80::1'], ['fd00::5'], ['::ffff:127.0.0.1'], ['::ffff:a9fe:a9fe'], ['0.0.0.0']]) {
    let called = false;
    const r = await check(login, async () => { called = true; }, 20000, async () => addrs);
    assert.equal(called, false, `nothing sent for ${addrs}`);
    assert.match(r.message, /points to a private or local address/, String(addrs));
  }
});

test('a host name that does not resolve is refused', async () => {
  let called = false;
  for (const resolve of [async () => [], async () => { throw new Error('ENOTFOUND'); }]) {
    const r = await check(login, async () => { called = true; }, 20000, resolve);
    assert.match(r.message, /Could not find bakshiandassociates\.com in DNS/);
  }
  assert.equal(called, false);
});

test('public addresses pass the address check', () => {
  for (const a of ['93.184.216.34', '8.8.8.8', '2606:2800:220:1:248:1893:25c8:1946', '172.32.0.1', '100.128.0.1'])
    assert.equal(isBlockedAddress(a), false, a);
  for (const a of ['10.0.0.1', '172.31.255.255', '224.0.0.1', '255.255.255.255', 'fc00::1', 'ff02::1', 'not-an-ip'])
    assert.equal(isBlockedAddress(a), true, a);
});
