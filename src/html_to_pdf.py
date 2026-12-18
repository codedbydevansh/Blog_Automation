"""Print an HTML file to PDF with headless Chromium (Playwright). TK-1566.

    python html_to_pdf.py report.html report.pdf [footer.html]

Runs in the SEO worker with the Python that has Playwright and Chromium (the Claude SEO
skill's own venv). Offline on purpose: every request the page makes is refused, so a report
can only show what is inside it (its logos are data: URIs). Exit 0 = the PDF was written.
"""
from __future__ import annotations

import sys
from pathlib import Path


def html_to_pdf(html: str, footer: str = "") -> bytes:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-gpu", "--no-first-run"])
        try:
            context = browser.new_context(java_script_enabled=False, offline=True)
            page = context.new_page()
            page.route("**/*", lambda route: route.abort() if not route.request.url.startswith(("data:", "about:"))
                       else route.continue_())
            page.set_content(html, wait_until="load", timeout=60_000)
            return page.pdf(
                format="A4", print_background=True, prefer_css_page_size=True,
                display_header_footer=bool(footer), header_template="<span></span>", footer_template=footer or "<span></span>",
            )
        finally:
            browser.close()


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print("usage: html_to_pdf.py in.html out.pdf [footer.html]", file=sys.stderr)
        return 2
    html = Path(argv[1]).read_text(encoding="utf-8")
    footer = Path(argv[3]).read_text(encoding="utf-8") if len(argv) == 4 else ""
    Path(argv[2]).write_bytes(html_to_pdf(html, footer))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
