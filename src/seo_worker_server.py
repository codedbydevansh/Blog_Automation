"""The SEO worker's own small HTTP service (TK-1563): runs audits and prints PDF reports.

It runs in the SEO container (seo_worker/Dockerfile), which holds the audit API key and no
other secret. The key stays in this process: each audit's Claude process reaches the model
through a relay here (seo_relay.py) and runs as its own user (GitHub #37). The pipeline (seo_audits.SeoAuditWatch, in the scheduler container, which holds
the Supabase key) takes queued audits from the database and sends them here, so the Claude
process, which can run shell commands, never sits next to the Supabase, WordPress, Google or
Discord secrets.

    GET  /health   {"ok": true, "api_key": bool, "busy": bool}  (no token needed)
    POST /audit    {"kind": "audit|page|geo|schema|local", "url": "...", "client_id": "CL-0001"}
                   -> {"ok": true, "report": {...}, "cost_usd": 1.23, "duration_s": 300, "raw": "..."}
                   or {"ok": false, "error": "...", "cost_usd": ..., "raw": "..."}; 409 while busy
    POST /pdf      {"html": "...", "footer": "...", "header": "..."} -> application/pdf

Every POST needs "Authorization: Bearer <SEO_WORKER_TOKEN>". It listens on the private
compose network only (no published port). One audit at a time: audits spend API money and
the pipeline sends them one by one anyway.

Settings: SEO_WORKER_TOKEN (required), SEO_WORKER_PORT (8790), PDF_PYTHON (the Python with
Playwright, default this one).
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seo_audit  # noqa: E402

log = logging.getLogger("seo-worker")
MAX_BODY = 5 * 1024 * 1024
RAW_CAP = 200_000
PDF_TIMEOUT_S = 180
_audit_lock = threading.Lock()


def token() -> str:
    return os.environ.get("SEO_WORKER_TOKEN", "").strip()


PDF_ENV = ("PATH", "HOME", "LANG", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH")


def render_pdf(html: str, footer: str = "", header: str = "") -> bytes:
    """Print with html_to_pdf.py in the Python that has Playwright (PDF_PYTHON).

    In the worker image that Python lives in the audit user's home, so it runs as that user
    (SEO_CLI_USER, through sudo): the worker never runs code the audit user could change."""
    python = os.environ.get("PDF_PYTHON", "").strip() or sys.executable
    script = Path(__file__).resolve().parent / "html_to_pdf.py"
    user = os.environ.get("SEO_CLI_USER", "").strip()
    with tempfile.TemporaryDirectory(prefix="seo-pdf-") as tmp:
        src, out = Path(tmp) / "report.html", Path(tmp) / "report.pdf"
        foot, head = Path(tmp) / "footer.html", Path(tmp) / "header.html"
        src.write_text(html, encoding="utf-8")
        args = [python, str(script), str(src), str(out)]
        if footer or header:
            foot.write_text(footer, encoding="utf-8")
            args.append(str(foot))
        if header:
            head.write_text(header, encoding="utf-8")
            args.append(str(head))
        env = {k: v for k, v in os.environ.items() if k in PDF_ENV}
        if user:
            seo_audit._share_with_cli_user(Path(tmp))
            env.pop("HOME", None)
            keep = ",".join(k for k in env if k != "PATH")
            args = ["sudo", "-n", "-u", user, *([f"--preserve-env={keep}"] if keep else []), "--", *args]
        proc = subprocess.run(args, capture_output=True, text=True, timeout=PDF_TIMEOUT_S, env=env)
        if proc.returncode != 0 or not out.exists():
            raise RuntimeError(f"PDF printing failed (exit {proc.returncode}): {(proc.stderr or '')[-400:]}")
        data = out.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise RuntimeError("the printer did not write a PDF")
    return data


def run_audit(body: dict) -> dict:
    kind = str(body.get("kind") or "")
    url = str(body.get("url") or "")
    client_id = str(body.get("client_id") or "") or None
    details: dict = {}
    try:
        report = seo_audit.run(kind, url, client_id=client_id, details=details)
    except seo_audit.SeoAuditError as e:
        entry = details.get("entry") or {}
        return {"ok": False, "error": str(e)[:1000], "cost_usd": entry.get("cost_usd"),
                "duration_s": entry.get("duration_s"), "raw": str(details.get("raw") or "")[:RAW_CAP]}
    except Exception as e:  # noqa: BLE001 - the pipeline records the failure on the audit
        log.exception("audit crashed")
        return {"ok": False, "error": f"The SEO worker crashed: {type(e).__name__}: {str(e)[:300]}",
                "raw": str(details.get("raw") or "")[:RAW_CAP]}
    return {"ok": True, "report": report, "cost_usd": report["run"].get("cost_usd"),
            "duration_s": report["run"].get("duration_s"), "raw": str(details.get("raw") or "")[:RAW_CAP]}


class Handler(BaseHTTPRequestHandler):
    server_version = "seo-worker"

    def log_message(self, fmt, *args):  # noqa: A003 - quieter than the default, no request bodies
        log.info("%s %s", self.command, self.path)

    def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._json(200, {"ok": True, "api_key": seo_audit.key_ready(),
                                    "busy": _audit_lock.locked()})
        return self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        expected = token()
        given = self.headers.get("Authorization", "")
        if not expected or not hmac.compare_digest(given.encode(), f"Bearer {expected}".encode()):
            return self._json(401, {"ok": False, "error": "SEO_WORKER_TOKEN missing or wrong"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_BODY:
            return self._json(413, {"ok": False, "error": "body missing or too large"})
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            return self._json(400, {"ok": False, "error": "body is not JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"ok": False, "error": "body must be a JSON object"})
        if self.path == "/audit":
            if not _audit_lock.acquire(blocking=False):
                return self._json(409, {"ok": False, "error": "an audit is already running on this worker"})
            try:
                return self._json(200, run_audit(body))
            finally:
                _audit_lock.release()
        if self.path == "/pdf":
            html = body.get("html")
            if not isinstance(html, str) or not html:
                return self._json(400, {"ok": False, "error": "html missing"})
            try:
                return self._send(200, render_pdf(html, str(body.get("footer") or ""), str(body.get("header") or "")),
                                  "application/pdf")
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                return self._json(500, {"ok": False, "error": str(e)[:500]})
        return self._json(404, {"ok": False, "error": "not found"})


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not token():
        log.error("SEO_WORKER_TOKEN is not set: every audit request would be refused")
    if not seo_audit.key_ready():
        log.warning("The API key for SEO_AUDIT_PROVIDER is not set: audits will fail until it is")
    port = int(os.environ.get("SEO_WORKER_PORT", "8790") or 8790)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104 - private compose network only
    log.info("SEO worker listening on port %d (Claude SEO %s, Claude Code %s)", port, seo_audit.SKILL_VERSION,
             seo_audit.CLI_VERSION)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
