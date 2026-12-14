// npm run test:wp : the WordPress "Test connection" checks of the Edge Function (TK-1527).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { checkLogin, redact } from '../supabase/functions/wp-connection-test/check.js';

const PW = 'abcd EFGH 1234 ijkl MNOP 5678';
const login = { siteUrl: 'https://bakshiandassociates.com/', username: 'agent', appPassword: PW };
const reply = (status, body, headers = {}) => async (url, opts) => {
  reply.last = { url, opts };
  return { status, type: 'basic', headers: new Map(Object.entries(headers)), json: async () => body };
};

test('a working Author login passes', async () => {
  const r = await checkLogin(login, reply(200, { username: 'agent', roles: ['author'],
    capabilities: { edit_posts: true, publish_posts: true, upload_files: true } }));
  assert.deepEqual(r, { ok: true, message: 'Connected as agent (author): can write, schedule and upload images' });
  assert.equal(reply.last.url, 'https://bakshiandassociates.com/wp-json/wp/v2/users/me?context=edit');
  assert.equal(reply.last.opts.redirect, 'manual');
  assert.equal(reply.last.opts.headers.Authorization, 'Basic ' + btoa('agent:abcdEFGH1234ijklMNOP5678'));
});

test('missing permissions are named', async () => {
  const r = await checkLogin(login, reply(200, { username: 'agent', roles: ['contributor'], capabilities: { edit_posts: true } }));
  assert.equal(r.ok, false);
  assert.match(r.message, /cannot schedule posts, upload images: use an Author or Editor account/);
});

test('each failure has a clear message', async () => {
  assert.match((await checkLogin(login, reply(401, {}))).message, /refused the user name or application password/);
  assert.match((await checkLogin(login, reply(403, {}))).message, /security plugin/);
  assert.match((await checkLogin(login, reply(404, {}))).message, /No WordPress REST API/);
  assert.match((await checkLogin(login, reply(301, {}, { Location: 'https://www.bakshiandassociates.com/wp-json/' }))).message,
    /redirects to https:\/\/www\.bakshiandassociates\.com/);
  assert.match((await checkLogin(login, async () => { throw Object.assign(new Error('x'), { name: 'TimeoutError' }); })).message, /no answer within 20 seconds/);
});

test('http:// and IP addresses are refused before any request', async () => {
  let called = false;
  const spy = async () => { called = true; };
  assert.match((await checkLogin({ ...login, siteUrl: 'http://bakshiandassociates.com' }, spy)).message, /https:\/\//);
  assert.match((await checkLogin({ ...login, siteUrl: 'https://10.0.0.5' }, spy)).message, /public host name/);
  assert.equal(called, false);
});

test('the password is scrubbed from any message', () => {
  assert.equal(redact(`oops abcdEFGH1234ijklMNOP5678 and ${PW}`, PW), 'oops [password removed] and [password removed]');
});
