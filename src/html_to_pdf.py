"""Print an HTML file to PDF with headless Chromium (Playwright). TK-1566.

    python html_to_pdf.py report.html report.pdf [footer.html] [header.html]

Runs in the SEO worker with the Python that has Playwright and Chromium (the Claude SEO
skill's own venv). Offline on purpose: every request the page makes is refused, so a report
can only show what is inside it (its logos are data: URIs, its font is installed in the image).
Exit 0 = the PDF was written.

A report with a cover (<section class="cover">) is printed twice and put together with
pypdf: the cover alone, without header or footer, then the rest with them. So the page
numbers start at 1 after the cover, and "of N" does not count it (GitHub #45).
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

COVER_MARK = '<section class="cover"'
ONLY_COVER = "<style>body > :not(.cover) { display: none !important; }</style>"
NO_COVER = "<style>.cover { display: none !important; }</style>"


def _with_style(html: str, style: str) -> str:
    return html.replace("</head>", style + "</head>", 1) if "</head>" in html else style + html


def _print(browser, html: str, footer: str, header: str) -> bytes:
    context = browser.new_context(java_script_enabled=False, offline=True)
    try:
        page = context.new_page()
        page.route("**/*", lambda route: route.abort() if not route.request.url.startswith(("data:", "about:"))
                   else route.continue_())
        page.set_content(html, wait_until="load", timeout=60_000)
        return page.pdf(
            format="A4", print_background=True, prefer_css_page_size=True,
            display_header_footer=bool(footer or header),
            header_template=header or "<span></span>", footer_template=footer or "<span></span>",
        )
    finally:
        context.close()


def _join(cover: bytes, rest: bytes) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(cover)), pages=(0, 1))
    writer.append(PdfReader(io.BytesIO(rest)))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def html_to_pdf(html: str, footer: str = "", header: str = "") -> bytes:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-gpu", "--no-first-run"])
        try:
            if COVER_MARK not in html:
                return _print(browser, html, footer, header)
            cover = _print(browser, _with_style(html, ONLY_COVER), "", "")
            rest = _print(browser, _with_style(html, NO_COVER), footer, header)
        finally:
            browser.close()
    return _join(cover, rest)


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4, 5):
        print("usage: html_to_pdf.py in.html out.pdf [footer.html] [header.html]", file=sys.stderr)
        return 2
    html = Path(argv[1]).read_text(encoding="utf-8")
    footer = Path(argv[3]).read_text(encoding="utf-8") if len(argv) >= 4 else ""
    header = Path(argv[4]).read_text(encoding="utf-8") if len(argv) == 5 else ""
    Path(argv[2]).write_bytes(html_to_pdf(html, footer, header))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
