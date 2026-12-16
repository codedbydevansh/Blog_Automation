// npm run test:article : what the blog page's editor saves and Copy puts on the clipboard (article.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { cleanArticle, plainText, textLock, wordCount } from '../article.js';

const body = (html) => new JSDOM(`<body>${html}</body>`).window.document.body;
const clean = (html, host = 'client.example') => cleanArticle(body(html), host);

test('the article tags survive, formatting kept', () => {
  const html = '<h2>Intro</h2><p>Some <strong>bold</strong> and <em>italic</em> text.</p><ul><li>one</li><li>two</li></ul><ol><li>first</li></ol>';
  assert.equal(clean(html), html.replace(/<\/h2>/, '</h2>\n').replace(/<\/p>/, '</p>\n').replace(/<\/ul>/, '</ul>\n'));
});

test('b and i become strong and em; h1 becomes h2', () => {
  assert.equal(clean('<h1>T</h1><p><b>x</b><i>y</i></p>'), '<h2>T</h2>\n<p><strong>x</strong><em>y</em></p>');
});

test('scripts, handlers and unsafe links are dropped', () => {
  const out = clean('<p onclick="x()">a<script>alert(1)</script><a href="javascript:alert(1)">b</a><img src="http://x/i.png" onerror="y"></p>'
    + '<iframe src="https://e.example"></iframe><style>p{}</style>');
  assert.equal(out, '<p>ab</p>');
});

test('links elsewhere get nofollow, links to the client stay followed', () => {
  const out = clean('<p><a href="https://www.client.example/a" target="_blank">ours</a> <a href="https://other.example/">theirs</a></p>');
  assert.equal(out, '<p><a href="https://www.client.example/a">ours</a> <a href="https://other.example/" rel="noopener noreferrer nofollow">theirs</a></p>');
});

test('a browser\'s div lines become paragraphs; loose text is wrapped; empty lines go', () => {
  assert.equal(clean('Loose <strong>text</strong><div>Line two</div><div><br></div><p> </p>'),
    '<p>Loose <strong>text</strong></p>\n<p>Line two</p>');
});

test('the table frame of the page is unwrapped, figures and images kept', () => {
  const out = clean('<div class="article-table"><table><thead><tr><th scope="col" style="x">A</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table></div>'
    + '<figure><img src="https://store.example/i.png" alt="Chart" loading="lazy"><figcaption>Cap</figcaption></figure>');
  assert.equal(out, '<table><thead><tr><th scope="col">A</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>\n'
    + '<figure><img src="https://store.example/i.png" alt="Chart"><figcaption>Cap</figcaption></figure>');
});

test('text is escaped', () => {
  assert.equal(clean('<p>a &lt;b&gt; &amp; "c"</p>'), '<p>a &lt;b&gt; &amp; "c"</p>');
});

test('plain text keeps headings, paragraphs and list items apart', () => {
  assert.equal(plainText(body('<h2>Intro</h2><p>One two.</p><ul><li>a</li><li>b</li></ul>')), 'Intro\n\nOne two.\n\n• a\n• b');
  assert.equal(wordCount(' one  two\nthree '), 3);
});

test('text lock follows the status flow', () => {
  const b = (status, extra = {}) => ({ status, content_html: '<p>x</p>', ...extra });
  assert.equal(textLock(b('in_review')), '');
  assert.equal(textLock(b('draft'), null, true), '');
  assert.equal(textLock(b('rejected')), '');
  assert.match(textLock(b('rejected'), null, true), /rejected/);
  assert.match(textLock(b('published')), /published/);
  assert.match(textLock(b('scheduled')), /scheduled/);
  assert.match(textLock(b('generating')), /not written/);
  assert.match(textLock(b('in_review', { content_html: '' })), /no article/);
  assert.equal(textLock(b('approved')), '');
  assert.match(textLock(b('approved'), { state: 'sent' }), /client's site/);
  assert.equal(textLock(b('approved'), { state: 'cancelled' }), '');
});
