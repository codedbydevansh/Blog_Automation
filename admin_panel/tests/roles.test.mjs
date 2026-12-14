// npm run test:roles : the panel's role helpers (roles.js, TK-1530). Which moves are offered
// follows the permissions; the database checks them again (database.test.mjs).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { ROLES, ROLE_HELP, ROLE_LABEL, can, teamMoves } from '../roles.js';

const T = [
  ['draft', 'in_review', true, 'blogs.edit'], ['in_review', 'approved', true, 'blogs.review'], ['in_review', 'rejected', true, 'blogs.review'],
  ['approved', 'published', true, 'blogs.publish'], ['approved', 'scheduled', true, 'blogs.publish'], ['approved', 'in_review', true, 'blogs.review'],
  ['scheduled', 'published', true, 'blogs.publish'], ['in_review', 'generating', false, null],
].map(([from_status, to_status, by_team, permission]) => ({ from_status, to_status, by_team, permission }));
const perms = (...keys) => new Set(keys);
const manager = perms('blogs.read', 'blogs.edit', 'blogs.review', 'blogs.publish');

test('the four roles, each named and explained', () => {
  assert.deepEqual(ROLES, ['admin', 'manager', 'contributor', 'viewer']);
  for (const r of ROLES) assert.ok(ROLE_LABEL[r] && ROLE_HELP[r]);
});

test('the roles match the database check constraint', () => {
  const sql = readFileSync(new URL('../supabase/migrations/20261221000000_rbac.sql', import.meta.url), 'utf8');
  assert.match(sql, /check \(role in \('admin', 'manager', 'contributor', 'viewer'\)\)/);
});

test('can() needs the key', () => {
  assert.equal(can(perms('blogs.read'), 'blogs.read'), true);
  assert.equal(can(perms('blogs.read'), 'blogs.review'), false);
  assert.equal(can(undefined, 'blogs.read'), false);
});

test('a manager: approve, reject, or mark published straight from review', () => {
  assert.deepEqual(teamMoves('in_review', T, manager), ['approved', 'rejected', 'published']);
  assert.deepEqual(teamMoves('published', T, manager), ['published']);
});

test('a contributor: only send a draft for review', () => {
  const c = perms('blogs.read', 'blogs.edit');
  assert.deepEqual(teamMoves('draft', T, c), ['in_review']);
  assert.deepEqual(teamMoves('in_review', T, c), []);
  assert.deepEqual(teamMoves('published', T, c), []);
});

test('review without publish: no "mark published" shortcut', () => {
  assert.deepEqual(teamMoves('in_review', T, perms('blogs.review')), ['approved', 'rejected']);
});

test('a viewer: nothing', () => {
  for (const st of ['draft', 'in_review', 'approved', 'scheduled', 'published']) assert.deepEqual(teamMoves(st, T, perms('blogs.read')), []);
});

test('pipeline-only moves are never offered', () => {
  assert.ok(!teamMoves('in_review', T, manager).includes('generating'));
});
