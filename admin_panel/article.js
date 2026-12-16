// The blog page's article tools (TK-1572): what the editor saves, what Copy puts on the
// clipboard, and when a blog's text may be changed or sent to WordPress. No drawing here, so
// it can be tested on its own (tests/article.test.mjs); app.js draws the page.

// The tags an article may hold: those the pipeline writes (src/wp_publisher.py) and a few
// harmless ones. Anything else is unwrapped (its text kept) or, when it could run, dropped.
const KEEP = new Set(['h2', 'h3', 'h4', 'p', 'ul', 'ol', 'li', 'strong', 'em', 'a', 'code', 'blockquote', 'br',
  'table', 'caption', 'thead', 'tbody', 'tr', 'th', 'td', 'figure', 'figcaption', 'img']);
const RENAME = { b: 'strong', i: 'em', h1: 'h2', h5: 'h4', h6: 'h4' };
const DROP = new Set(['script', 'style', 'iframe', 'object', 'embed', 'template', 'noscript', 'svg', 'math', 'form', 'input',
  'button', 'select', 'textarea', 'link', 'meta', 'title', 'head', 'video', 'audio', 'canvas', 'base']);
const BLOCKS = new Set(['h2', 'h3', 'h4', 'p', 'ul', 'ol', 'blockquote', 'table', 'figure']);
const VOID = new Set(['br', 'img']);
const REL = 'noopener noreferrer nofollow';

const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const attr = (s) => esc(s).replace(/"/g, '&quot;');
const httpUrl = (u) => /^https?:\/\/[^\s"'<>]+$/i.test(u);
const hostOf = (u) => { try { return new URL(u).hostname.toLowerCase().replace(/^www\./, ''); } catch { return ''; } };

// Clean article HTML from an element (the editor, or a parsed document's body). Links to the
// client's own site (ownHost) stay followed; links elsewhere get rel="noopener noreferrer
// nofollow", as the pipeline writes them. Loose text and inline elements at the top level are
// put in paragraphs; a browser's <div> lines become paragraphs.
export function cleanArticle(root, ownHost = '') {
  const own = String(ownHost || '').toLowerCase().replace(/^www\./, '');
  const walk = (node) => {
    if (node.nodeType === 3) return esc(node.textContent);
    if (node.nodeType !== 1) return '';
    let tag = node.tagName.toLowerCase();
    if (DROP.has(tag)) return '';
    if (tag === 'div') {
      // A browser's line in the editor is a paragraph; a wrapper of blocks (the table frame) is unwrapped.
      const holdsBlocks = [...node.children].some((k) => BLOCKS.has(k.tagName.toLowerCase()) || k.tagName.toLowerCase() === 'div');
      tag = holdsBlocks || node.classList.contains('article-table') ? 'div' : 'p';
    }
    tag = RENAME[tag] || tag;
    const inner = [...node.childNodes].map(walk).join('');
    if (!KEEP.has(tag)) return inner;
    if (tag === 'a') {
      const href = (node.getAttribute('href') || '').trim();
      if (!httpUrl(href)) return inner;
      const rel = own && hostOf(href) === own ? '' : ` rel="${REL}"`;
      return `<a href="${attr(href)}"${rel}>${inner}</a>`;
    }
    if (tag === 'img') {
      const src = (node.getAttribute('src') || '').trim();
      return /^https:\/\/[^\s"'<>]+$/i.test(src) ? `<img src="${attr(src)}" alt="${attr(node.getAttribute('alt') || '')}">` : '';
    }
    if (VOID.has(tag)) return `<${tag}>`;
    if (tag === 'th') {
      const scope = node.getAttribute('scope');
      return `<th${scope === 'col' || scope === 'row' ? ` scope="${scope}"` : ''}>${inner}</th>`;
    }
    if (BLOCKS.has(tag) && tag !== 'figure' && tag !== 'table' && !inner.replace(/<br>/g, '').replace(/&nbsp;|\s/g, '')) return '';
    return `<${tag}>${inner}</${tag}>`;
  };
  // Top level: blocks as they are, runs of inline content wrapped in <p>.
  const out = [];
  let run = '';
  const flush = () => { if (run.replace(/<br>/g, '').trim()) out.push(`<p>${run.trim()}</p>`); run = ''; };
  for (const node of root.childNodes) {
    const tag = node.nodeType === 1 ? (RENAME[node.tagName.toLowerCase()] || node.tagName.toLowerCase()) : '';
    const html = walk(node);
    if (BLOCKS.has(tag) || tag === 'div') { flush(); if (html) out.push(html); } else run += html;
  }
  flush();
  return out.join('\n');
}

// The article as plain text, for editors that refuse formatted text.
export function plainText(root) {
  const lines = [];
  const walk = (node) => {
    if (node.nodeType === 3) return node.textContent;
    if (node.nodeType !== 1) return '';
    const tag = node.tagName.toLowerCase();
    if (DROP.has(tag)) return '';
    if (tag === 'br') return '\n';
    const text = [...node.childNodes].map(walk).join('');
    if (tag === 'li') return `• ${text.trim()}\n`;
    if (BLOCKS.has(tag) || ['div', 'tr', 'figcaption', 'caption'].includes(tag)) return `${text.trim()}\n\n`;
    if (tag === 'td' || tag === 'th') return `${text.trim()}\t`;
    return text;
  };
  for (const node of root.childNodes) lines.push(walk(node));
  return lines.join('').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}

export const wordCount = (text) => (String(text || '').trim().match(/\S+/g) || []).length;

// Why a blog's text cannot be edited (or sent as a draft) now; '' = it can. As
// blog_text_locked() in the database, which decides: this only explains it first.
export function textLock(b, delivery, forDraft = false) {
  const s = b && b.status;
  if (s === 'created' || s === 'generating') return 'The blog is not written yet.';
  if (s === 'failed') return 'Writing the blog failed. Retry it first.';
  if (s === 'published') return 'The blog is published. Change it in WordPress.';
  if (s === 'scheduled') return 'The blog is scheduled on the client\'s site. Change it in WordPress.';
  if (forDraft && s === 'rejected') return 'The blog was rejected. Send it back to review first.';
  if (!b || !String(b.content_html || '').trim()) return 'The blog has no article yet.';
  if (s === 'approved' && delivery && ['pending', 'sending', 'sent', 'failed'].includes(delivery.state)) {
    return 'It was sent to the client\'s site when it was approved. Change it in WordPress.';
  }
  return '';
}

export const META_BEST = [120, 160];   // characters Google usually shows
export const TITLE_MAX = 300;
export const META_MAX = 500;
