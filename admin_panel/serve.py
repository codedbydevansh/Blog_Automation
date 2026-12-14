"""Serve the admin panel locally: python serve.py (http://127.0.0.1:8788/).

Like `python -m http.server`, but every response says Cache-Control: no-cache, so the
browser checks each file before using its copy. Without it, a browser can keep running
an older app.js after an update (a reload shows the old screens). Unchanged files still
come from the cache (the server answers 304), so loading stays fast.

On a real host, send the same header for the panel's .html, .js and .css files.
"""
from __future__ import annotations

import argparse
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class NoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--bind", default="127.0.0.1", help="address to listen on (default: this computer only)")
    args = parser.parse_args()
    handler = functools.partial(NoCacheHandler, directory=str(Path(__file__).resolve().parent))
    with ThreadingHTTPServer((args.bind, args.port), handler) as server:
        print(f"Admin panel on http://{args.bind}:{args.port}/ (Ctrl+C to stop)")
        server.serve_forever()


if __name__ == "__main__":
    main()
