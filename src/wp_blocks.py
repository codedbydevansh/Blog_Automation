"""Turn sanitised article HTML into WordPress block markup.

Plain HTML lands in WordPress as one "Classic" blob that block themes style
poorly: images are not held to the text column, tables get no styling and
headings miss the theme's heading rules. Wrapping each top-level element in
its core block (paragraph, heading, list, table, image) gives the post the
same look as one written in the block editor.

Anything without a safe block equivalent (nested lists, blockquotes, code
blocks) is passed through unchanged and shows as a Classic block, so no
content is ever lost.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

_VOID = {"img", "br", "hr", "wbr", "input", "source", "col", "area", "base", "embed", "link", "meta", "param", "track"}
_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b([^>]*?)(/?)>")
_ATTR_RE = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*"([^"]*)"')
_LIST_ITEM_RE = re.compile(r"<li\b[^>]*>(.*?)</li>", re.DOTALL | re.IGNORECASE)
_FIGCAPTION_RE = re.compile(r"<figcaption\b[^>]*>(.*?)</figcaption>", re.DOTALL | re.IGNORECASE)
_IMG_RE = re.compile(r"<img\b([^>]*?)/?>", re.IGNORECASE)


def _top_level(html: str) -> list[tuple[str, str]]:
    """Split HTML into (tag, outer_html) top-level chunks; loose text gets tag ''."""
    chunks: list[tuple[str, str]] = []
    depth = 0
    start = 0
    top_tag = ""
    pos = 0
    for m in _TAG_RE.finditer(html):
        closing, tag, _, self_close = m.group(1), m.group(2).lower(), m.group(3), m.group(4)
        if depth == 0:
            text = html[pos:m.start()]
            if text.strip():
                chunks.append(("", text.strip()))
            if closing:  # stray closing tag at top level: keep it as text
                chunks.append(("", m.group(0)))
                pos = m.end()
                continue
            if tag in _VOID or self_close:
                chunks.append((tag, m.group(0)))
                pos = m.end()
                continue
            start, top_tag, depth = m.start(), tag, 1
            continue
        if tag in _VOID or self_close:
            continue
        depth += -1 if closing else 1
        if depth == 0:
            chunks.append((top_tag, html[start:m.end()]))
            pos = m.end()
    tail = html[pos:] if depth == 0 else html[start:]
    if tail.strip():
        chunks.append((top_tag if depth else "", tail.strip()))
    return chunks


def _inner(outer: str) -> str:
    return outer[outer.index(">") + 1: outer.rindex("<")].strip()


def _has_attrs(outer: str) -> bool:
    return bool(re.match(r"<[a-zA-Z0-9]+\s+\S", outer))


def _block(name: str, body: str, attrs: dict | None = None) -> str:
    a = f" {json.dumps(attrs, separators=(',', ':'))}" if attrs else ""
    return f"<!-- wp:{name}{a} -->\n{body}\n<!-- /wp:{name} -->"


def _heading(tag: str, outer: str, anchor: str = "") -> str:
    level = int(tag[1])
    attrs = {"level": level} if level != 2 else None
    # The heading block reads its anchor from the id attribute, so id alone round-trips in the editor.
    ident = f' id="{anchor}"' if anchor else ""
    return _block("heading", f'<{tag} class="wp-block-heading"{ident}>{_inner(outer)}</{tag}>', attrs)


TOC_MIN_H2 = 4
TOC_TITLE = "In this article"


# Per client (clients.show_toc): False = no contents box for this client's posts.
_toc_off: ContextVar[bool] = ContextVar("toc_off", default=False)


@contextmanager
def toc_for(show: bool):
    """Inside it, show=False turns the contents box off; show=True follows WP_TOC."""
    token = _toc_off.set(not show)
    try:
        yield
    finally:
        _toc_off.reset(token)


def toc_enabled() -> bool:
    from reliability import env_flag

    return not _toc_off.get() and env_flag("WP_TOC", True)


def _anchor(text: str, used: set[str]) -> str:
    """A readable, unique id for a heading: "How does RLS work?" -> "how-does-rls-work"."""
    plain = re.sub(r"<[^>]+>", "", text)
    plain = re.sub(r"&[a-z]+;|&#\d+;", " ", plain.lower())
    base = "-".join(re.findall(r"[a-z0-9]+", plain))[:60].strip("-") or "section"
    slug, n = base, 2
    while slug in used:
        slug, n = f"{base}-{n}", n + 1
    used.add(slug)
    return slug


def _toc(entries: list[tuple[str, str]]) -> str:
    """A jump-link contents list, as the in-depth guides that rank use (title + list block)."""
    items = "".join(
        _block("list-item", f'<li><a href="#{anchor}">{re.sub(r"<[^>]+>", "", text).strip()}</a></li>')
        for anchor, text in entries
    )
    title = _block("paragraph", f'<p class="blog-toc-title"><strong>{TOC_TITLE}</strong></p>', {"className": "blog-toc-title"})
    return title + "\n\n" + _block("list", f'<ul class="wp-block-list blog-toc">{items}</ul>', {"className": "blog-toc"})


def _list(tag: str, outer: str) -> str | None:
    inner = _inner(outer)
    if re.search(r"<(ul|ol)\b", inner, re.IGNORECASE):  # nested lists: keep as Classic
        return None
    items = _LIST_ITEM_RE.findall(inner)
    if not items:
        return None
    body = "".join(_block("list-item", f"<li>{item.strip()}</li>") for item in items)
    attrs = {"ordered": True} if tag == "ol" else None
    return _block("list", f'<{tag} class="wp-block-list">{body}</{tag}>', attrs)


def _table(outer: str, style: str = "") -> str | None:
    inner = _inner(outer)
    if re.search(r"<caption\b", inner, re.IGNORECASE):
        return None
    # The block editor compares markup exactly: drop formatting whitespace between table parts.
    inner = re.sub(r"\s+(?=</?(?:thead|tbody|tfoot|tr|th|td)\b)", "", inner)
    inner = re.sub(r"(</?(?:thead|tbody|tfoot|tr)\b[^>]*>|</t[hd]>)\s+", r"\1", inner)
    extra = f" is-style-{style}" if style in {"stripes"} else ""
    body = f'<figure class="wp-block-table{extra}"><table class="has-fixed-layout">{inner}</table></figure>'
    return _block("table", body, {"className": f"is-style-{style}"} if extra else None)


def _image(outer: str) -> str | None:
    img = _IMG_RE.search(outer)
    if not img:
        return None
    attrs = dict(_ATTR_RE.findall(img.group(1)))
    src = attrs.get("src", "")
    if not src:
        return None
    alt = attrs.get("alt", "")
    cap = _FIGCAPTION_RE.search(outer)
    caption = f'<figcaption class="wp-element-caption">{cap.group(1).strip()}</figcaption>' if cap else ""
    # The media id, as the editor saves it: WordPress adds srcset, width and height from it.
    media = re.fullmatch(r"wp-image-(\d+)", attrs.get("class", ""))
    known = f' class="{media.group(0)}"' if media else ""
    img_tag = f'<img src="{src}" alt="{alt}"{known}/>'
    body = f'<figure class="wp-block-image size-full">{img_tag}{caption}</figure>'
    return _block("image", body, {**({"id": int(media.group(1))} if media else {}), "sizeSlug": "full", "linkDestination": "none"})


def to_blocks(html: str, table_style: str = "") -> str:
    """Block markup for sanitised article HTML (see module docstring).

    table_style: "stripes" for striped tables; anything else is the theme default.
    """
    if not html.strip() or "<!-- wp:" in html:
        return html
    chunks = _top_level(html)
    h2_at = [i for i, (tag, outer) in enumerate(chunks) if tag == "h2" and not _has_attrs(outer)]
    # Long posts get a contents list of jump links before the first section (WP_TOC=false turns it off).
    anchors: dict[int, str] = {}
    if toc_enabled() and len(h2_at) >= TOC_MIN_H2:
        used: set[str] = set()
        anchors = {i: _anchor(_inner(chunks[i][1]), used) for i in h2_at}
    out: list[str] = []
    for i, (tag, outer) in enumerate(chunks):
        block: str | None = None
        if anchors and i == h2_at[0]:
            out.append(_toc([(anchors[j], _inner(chunks[j][1])) for j in h2_at]))
        if tag == "p" and not _has_attrs(outer):
            text = _inner(outer)
            block = _block("paragraph", f"<p>{text}</p>") if text else ""
        elif tag in {"h2", "h3", "h4", "h5", "h6"} and not _has_attrs(outer):
            block = _heading(tag, outer, anchors.get(i, ""))
        elif tag in {"ul", "ol"} and not _has_attrs(outer):
            block = _list(tag, outer)
        elif tag == "table":
            block = _table(outer, table_style)
        elif tag == "figure":
            block = _image(outer)
        if block is None:
            block = outer  # no block equivalent: passed through as Classic content
        if block:
            out.append(block)
    return "\n\n".join(out)

