"""SEO audits from the admin panel (TK-1563): the pipeline's side.

"Run SEO audit" on a client's page leaves a queued row in Supabase (seo_audits, migration
20270110000000_seo_audits.sql). This watch, in its own thread of `runner.py --mode scheduler`,
takes the oldest one, hands it to the SEO worker and writes the result back:

  * completed: health score, category scores, findings and the whole normalised report
    (src/seo_audit.py, docs/seo-audit/report.schema.json), the CLI's raw answer and the cost;
  * failed: the reason, and the cost when the run spent anything.

Then it makes the branded PDF report (src/seo_report.py) and puts it in the private
seo-reports bucket; "Export PDF" in the panel downloads it, or asks for it again.

Where audits run (one at a time):
  SEO_WORKER_URL + SEO_WORKER_TOKEN   the SEO container (docker-compose.yml, service seo), which
                                      holds the Anthropic key. The normal setup.
  SEO_AUDIT_LOCAL=true                in this process, with the Claude Code CLI and the skill
                                      installed here and ANTHROPIC_API_KEY set. For a developer
                                      machine only: the Claude process then runs next to our
                                      other secrets (it gets only the API key in its environment).
Neither set: the watch does not start. Audits wait queued, the panel says so, and the
database closes any not taken within 6 hours.

Settings: SEO_AUDIT_POLL_SECONDS (default 5, 0 = off); SEO_AUDIT_DAILY_BUDGET_USD (default 5,
0 = no limit): once the audits started today (UTC) have cost that much, no more start until
midnight UTC, and the queued ones say so in the panel (GitHub #40).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import UTC, datetime
from typing import Any

import requests

import seo_audit
import seo_report
from reliability import redact

logger = logging.getLogger("seo-audits")

RAW_CAP = 200_000


def poll_seconds() -> int:
    raw = os.environ.get("SEO_AUDIT_POLL_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 5
    except ValueError:
        return 5
    return max(0, value)


DEFAULT_DAILY_BUDGET_USD = 5.0


def daily_budget_usd() -> float | None:
    """The spend limit for all audits in a UTC day; None = no limit."""
    raw = os.environ.get("SEO_AUDIT_DAILY_BUDGET_USD", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_DAILY_BUDGET_USD
    except ValueError:
        logger.warning("SEO_AUDIT_DAILY_BUDGET_USD=%r is not a number; using $%.2f", raw, DEFAULT_DAILY_BUDGET_USD)
        value = DEFAULT_DAILY_BUDGET_USD
    return value if value > 0 else None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class ExecutorError(RuntimeError):
    """The worker could not be reached or did not answer; the audit fails with this message."""


class WorkerBusy(ExecutorError):
    """The worker is still running an earlier audit (e.g. one cut off by a scheduler restart):
    the audit goes back in the queue, it does not fail (GitHub #41)."""


# -- where audits run ---------------------------------------------------------------------

class WorkerClient:
    """The SEO container's HTTP service (src/seo_worker_server.py)."""

    def __init__(self, url: str, token: str, session: Any = None) -> None:
        self.url = url.rstrip("/")
        self._token = token
        self._session = session or requests.Session()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    def audit(self, kind: str, url: str, client_id: str) -> dict:
        wait = seo_audit.timeout_s(kind) + 300    # the worker stops the CLI at its own timeout first
        try:
            resp = self._session.post(f"{self.url}/audit", json={"kind": kind, "url": url, "client_id": client_id},
                                      headers=self._headers(), timeout=(10, wait))
        except requests.RequestException as exc:
            raise ExecutorError(f"Could not reach the SEO worker ({type(exc).__name__}). Check that it is running.") from None
        if resp.status_code == 401:
            raise ExecutorError("The SEO worker refused the pipeline: SEO_WORKER_TOKEN differs between the two.")
        if resp.status_code == 409:
            raise WorkerBusy("The SEO worker was busy with another audit.")
        try:
            body = resp.json()
        except ValueError:
            raise ExecutorError(f"The SEO worker answered {resp.status_code} without JSON.") from None
        if not isinstance(body, dict):
            raise ExecutorError("The SEO worker gave an unexpected answer.")
        return body

    def busy(self) -> bool:
        """Whether the worker is running an audit now (GET /health). Unreachable: False, so the
        audit is tried and fails with the real reason."""
        try:
            resp = self._session.get(f"{self.url}/health", timeout=5)
            return bool(resp.json().get("busy")) if resp.status_code == 200 else False
        except (requests.RequestException, ValueError, AttributeError):
            return False

    def pdf(self, html: str, footer: str, header: str = "") -> bytes:
        try:
            resp = self._session.post(f"{self.url}/pdf", json={"html": html, "footer": footer, "header": header},
                                      headers=self._headers(),
                                      timeout=(10, 240))
        except requests.RequestException as exc:
            raise ExecutorError(f"Could not reach the SEO worker to print the PDF ({type(exc).__name__}).") from None
        if resp.status_code != 200 or not resp.content.startswith(b"%PDF-"):
            try:
                why = resp.json().get("error")
            except ValueError:
                why = ""
            raise ExecutorError(f"The PDF could not be printed ({resp.status_code}){': ' + str(why)[:300] if why else ''}.")
        return resp.content


class LocalExecutor:
    """SEO_AUDIT_LOCAL=true: the CLI in this process (developer machine only)."""

    def audit(self, kind: str, url: str, client_id: str) -> dict:
        import seo_worker_server

        if not seo_worker_server._audit_lock.acquire(blocking=False):
            raise WorkerBusy("The SEO worker was busy with another audit.")
        try:
            return seo_worker_server.run_audit({"kind": kind, "url": url, "client_id": client_id})
        finally:
            seo_worker_server._audit_lock.release()

    def busy(self) -> bool:
        import seo_worker_server

        return seo_worker_server._audit_lock.locked()

    def pdf(self, html: str, footer: str, header: str = "") -> bytes:
        import seo_worker_server

        try:
            return seo_worker_server.render_pdf(html, footer, header)
        except Exception as exc:  # noqa: BLE001
            raise ExecutorError(f"The PDF could not be printed here: {str(exc)[:300]}") from None


def executor_from_env() -> Any | None:
    url = os.environ.get("SEO_WORKER_URL", "").strip()
    if url:
        return WorkerClient(url, os.environ.get("SEO_WORKER_TOKEN", "").strip())
    if os.environ.get("SEO_AUDIT_LOCAL", "").strip().lower() == "true":
        return LocalExecutor()
    return None


# -- the watch ------------------------------------------------------------------------------

def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def completed_fields(report: dict, answer: dict) -> dict:
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    cost = _num(answer.get("cost_usd"))
    return {
        "status": "completed", "message": "Audit complete", "error": "",
        "health_score": report.get("overall_score"),
        "score_label": report.get("score_label") or "",
        "category_scores": report.get("category_scores") or [],
        "findings": findings,
        "findings_count": len(findings),
        "critical_count": sum(1 for f in findings if f.get("severity") == "Critical"),
        "report": report,
        "raw_output": str(answer.get("raw") or "")[:RAW_CAP],
        "cost": round(cost, 4) if cost is not None else None,
        "finished_at": _now(),
        # The PDF is made right after, by the same watch.
        "pdf_status": "queued", "pdf_requested_at": _now(), "pdf_error": "",
    }


def failed_fields(error: str, answer: dict | None = None) -> dict:
    answer = answer or {}
    cost = _num(answer.get("cost_usd"))
    body = {"status": "failed", "message": "Audit failed", "error": redact(str(error or "unknown error"))[:1000],
            "finished_at": _now()}
    if cost is not None:
        body["cost"] = round(cost, 4)
    if answer.get("raw"):
        body["raw_output"] = str(answer["raw"])[:RAW_CAP]
    return body


class SeoAuditWatch:
    """One poll: free what a previous run of this pipeline left, run one queued audit, make
    one queued PDF. A failure to reach Supabase is logged once and tried on the next poll."""

    def __init__(self, worker: str, executor: Any, registry_factory: Any = None) -> None:
        self.worker = worker
        self.executor = executor
        self._factory = registry_factory
        self._registry: Any = None
        self._released = False
        self._failing = False

    def _reg(self) -> Any:
        if self._registry is None:
            if self._factory is None:
                from client_registry import ClientRegistry

                self._factory = ClientRegistry
            self._registry = self._factory()
        return self._registry

    def poll(self) -> None:
        try:
            reg = self._reg()
            if not self._released:
                closed = reg.release_seo_audits(self.worker)
                self._released = True
                if closed:
                    logger.warning("Closed %d SEO audit(s) left running when this pipeline last stopped.", closed)
            busy = getattr(self.executor, "busy", None)
            audit = None if busy is not None and busy() else reg.claim_seo_audit(self.worker, daily_budget_usd())
            if audit:
                self.run_audit(reg, audit)
            job = reg.claim_seo_audit_pdf(self.worker)
            if job:
                self.make_pdf(reg, job)
            self._failing = False
        except Exception as exc:  # noqa: BLE001 - never let the thread die
            if not self._failing:
                logger.warning("SEO audit check failed (tried again shortly): %s", redact(str(exc))[:300])
            self._failing = True

    def run_audit(self, reg: Any, audit: dict) -> None:
        audit_id = int(audit["audit_id"])
        kind = seo_audit.TYPE_TO_KIND.get(str(audit.get("type") or ""), "")
        logger.info("SEO audit %s (%s) of %s for %s: started", audit_id, audit.get("type"), audit.get("target_url"),
                    audit.get("client_id"))
        if not kind:
            self._finish(reg, audit_id, failed_fields(f"Unknown audit type {audit.get('type')!r}."))
            return
        try:
            answer = self.executor.audit(kind, str(audit.get("target_url") or ""), str(audit.get("client_id") or ""))
        except WorkerBusy:
            if reg.requeue_seo_audit(audit_id, self.worker):
                logger.info("SEO audit %s back in the queue: the SEO worker is finishing an earlier audit", audit_id)
            return
        except ExecutorError as exc:
            logger.warning("SEO audit %s failed: %s", audit_id, exc)
            self._finish(reg, audit_id, failed_fields(str(exc)))
            return
        report = answer.get("report")
        if answer.get("ok") and isinstance(report, dict):
            report["client_id"] = audit.get("client_id")
            if self._finish(reg, audit_id, completed_fields(report, answer)):
                logger.info("SEO audit %s completed: score %s, %d findings, $%s", audit_id, report.get("overall_score"),
                            len(report.get("findings") or []), answer.get("cost_usd"))
        else:
            if self._finish(reg, audit_id, failed_fields(str(answer.get("error") or "The audit ended without a report."), answer)):
                logger.warning("SEO audit %s failed: %s", audit_id, str(answer.get("error"))[:300])

    def _finish(self, reg: Any, audit_id: int, fields: dict) -> bool:
        """Write an audit's result only while it is still running under this worker (GitHub
        #42). If it was closed meanwhile (cancelled, timed out, released on a restart), the
        late result is dropped and logged; only its cost is recorded."""
        if reg.update_seo_audit(audit_id, fields, while_running_by=self.worker):
            return True
        logger.warning("SEO audit %s was closed before its result came back; the late result (%s) was not saved",
                       audit_id, fields.get("status"))
        if fields.get("cost") is not None:   # what the run spent is still recorded (GitHub #40)
            reg.update_seo_audit(audit_id, {"cost": fields["cost"]})
        return False

    def _client(self, reg: Any, client_id: str) -> tuple[dict, str]:
        """The client's name and website, and its logo as a data: URI ('' when there is none)."""
        client = None
        try:
            client = reg.get_client(client_id)
        except Exception as exc:  # noqa: BLE001 - the report still prints without it
            logger.warning("SEO report: could not read client %s: %s", client_id, redact(str(exc))[:200])
        info = {"name": getattr(client, "name", "") or client_id, "website_url": getattr(client, "website_url", "")}
        logo = b""
        try:
            if client is not None and client.logo_path:
                logo = reg.download_logo(client.logo_path)
            else:
                url = getattr(client, "logo_url", "") if client is not None else ""
                if not url:
                    site = reg.get_site_profile(client_id) or {}
                    url = str(site.get("logo_url") or "")
                if url.startswith("https://"):
                    import safe_http

                    resp = safe_http.get(url, timeout=15, stream=True, allow_redirects=False)
                    if resp.status_code == 200:
                        data = bytearray()
                        for chunk in resp.iter_content(64 * 1024):
                            data.extend(chunk)
                            if len(data) > 3 * 1024 * 1024:
                                data = bytearray()
                                break
                        logo = bytes(data)
        except Exception as exc:  # noqa: BLE001
            logger.info("SEO report: no logo for %s (%s)", client_id, redact(str(exc))[:200])
        return info, seo_report.logo_data_uri(logo)

    def make_pdf(self, reg: Any, audit: dict) -> None:
        audit_id = int(audit["audit_id"])
        client_id = str(audit.get("client_id") or "")
        try:
            client, logo = self._client(reg, client_id)
            html = seo_report.report_html(audit, client, client_logo=logo)
            header = seo_report.header_html(audit, client["name"], client_logo=logo)
            data = self.executor.pdf(html, seo_report.footer_html(client["name"]), header)
            path = seo_report.storage_path(client_id, audit_id)
            reg.upload_seo_report(path, data)
        except Exception as exc:  # noqa: BLE001 - recorded on the audit, the panel offers "try again"
            logger.warning("SEO report PDF for audit %s failed: %s", audit_id, redact(str(exc))[:300])
            reg.update_seo_audit(audit_id, {"pdf_status": "failed", "pdf_error": redact(str(exc))[:500]})
            return
        reg.update_seo_audit(audit_id, {"pdf_status": "ready", "pdf_path": path, "pdf_error": "", "pdf_made_at": _now()})
        logger.info("SEO report PDF for audit %s saved (%d KB)", audit_id, len(data) // 1024)


def start_thread(worker: str, seconds: int | None = None) -> threading.Thread | None:
    """Poll in a background thread (--mode scheduler): an audit takes minutes, and must not
    hold up the batches or the other buttons."""
    every = poll_seconds() if seconds is None else seconds
    executor = executor_from_env()
    if not every:
        return None
    if executor is None:
        logger.info("SEO audits: no SEO worker set (SEO_WORKER_URL), so audits started in the admin panel wait queued.")
        return None
    watch = SeoAuditWatch(worker, executor)

    def loop() -> None:
        while True:
            watch.poll()
            time.sleep(every)

    thread = threading.Thread(target=loop, name="seo-audits", daemon=True)
    thread.start()
    logger.info("SEO audits: a click in the admin panel starts within %d seconds (%s).", every,
                "SEO worker " + os.environ.get("SEO_WORKER_URL", "") if isinstance(executor, WorkerClient) else "local CLI")
    return thread
