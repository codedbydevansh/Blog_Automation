// node --test admin_panel/tests/*.mjs : the panel's URL rules (no browser needed).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { normalizeLogoUrl, normalizeSiteUrl, splitList } from '../urls.js';

test('site URLs are normalised like the database does', () => {
  assert.equal(normalizeSiteUrl('HTTPS://WWW.BakshiAndAssociates.com/').url, 'https://www.bakshiandassociates.com');
  assert.equal(normalizeSiteUrl('letmecheck.ai').url, 'https://letmecheck.ai');
  assert.equal(normalizeSiteUrl(' https://poshworkplace.com/blog/?utm=x#top ').url, 'https://poshworkplace.com/blog');
  assert.equal(normalizeSiteUrl('http://example.com:8443/').url, 'http://example.com:8443');
});

test('unsafe or unusable site URLs are refused', () => {
  for (const bad of ['', 'http://127.0.0.1', 'http://localhost:3000', 'https://user:pw@example.com',
    'ftp://example.com', 'http://169.254.169.254/latest', 'https://[::1]/', 'javascript:alert(1)', 'https://exa mple.com']) {
    assert.ok(normalizeSiteUrl(bad).error, `should refuse ${bad}`);
  }
});

test('logo URLs must be https', () => {
  assert.equal(normalizeLogoUrl('').url, '');
  assert.equal(normalizeLogoUrl('https://cdn.example.com/logo.png').url, 'https://cdn.example.com/logo.png');
  assert.ok(normalizeLogoUrl('http://cdn.example.com/logo.png').error);
  assert.ok(normalizeLogoUrl('data:image/png;base64,xx').error);
});

test('keyword lists split on commas and new lines', () => {
  assert.deepEqual(splitList('payroll, gst \n tds,, '), ['payroll', 'gst', 'tds']);
});
