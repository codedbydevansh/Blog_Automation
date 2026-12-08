import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import reliability_harness as h  # noqa: E402  (also sets a no-op backoff sleep)
from notifier import Alert, build_alert_embed  # noqa: E402
from reliability import (  # noqa: E402
    ErrorInfo,
    RequestValidationError,
    Trigger,
    approval_id_for,
    classify_error,
    redact,
    retry_call,
    trigger_for_status,
)
from validation import ValidationSettings, parse_row, split_keywords, validate_request  # noqa: E402


# --- end-to-end scenarios ----------------------------------------------------
@pytest.mark.parametrize("name,fn", [(s[0], s[3]) for s in h.SCENARIOS], ids=[s[0] for s in h.SCENARIOS])
def test_scenario(name, fn, tmp_path):
    result = h.run_scenario(name, fn, tmp_path)
    assert result["passed"], result["checks_failed"] + ([result["error"]] if result["error"] else [])


def test_suite_meets_execution_target():
    assert len(h.SCENARIOS) >= 20


# --- lifecycle ---------------------------------------------------------------
@pytest.mark.parametrize(
    "status,expected",
    [
        ("", Trigger.NEW), ("NEW", Trigger.NEW), ("pending", Trigger.NEW),
        ("RETRY_REQUIRED", Trigger.AUTO_RETRY), ("ERROR", Trigger.AUTO_RETRY),
        ("RETRY", Trigger.MANUAL_RETRY),
        ("PROCESSING", Trigger.RESUME), ("CONTENT_GENERATED", Trigger.RESUME), ("WP_DRAFT_CREATED", Trigger.RESUME),
        ("COMPLETED", None), ("FAILED", None), ("PUBLISHED", None), ("PENDING_APPROVAL", None),
    ],
)
def test_trigger_for_status(status, expected):
    assert trigger_for_status(status) == expected


def test_approval_id_is_deterministic():
    assert approval_id_for("req_abc123def456") == approval_id_for("req_abc123def456")
    assert approval_id_for("req_abc123def456") != approval_id_for("req_abc123def457")


# --- error classification ----------------------------------------------------
@pytest.mark.parametrize(
    "exc,kind,retryable",
    [
        (requests.Timeout("read timed out"), "timeout", True),
        (requests.ConnectionError("refused"), "network", True),
        (TimeoutError(), "timeout", True),
        (RuntimeError("OpenRouter HTTP 401: bad key"), "auth", False),
        (RuntimeError("OpenRouter HTTP 402: insufficient credit"), "billing", False),
        (RuntimeError("OpenRouter call failed after retries (HTTP 503: down)"), "server", True),
        (RuntimeError("HTTP 429 rate limit"), "rate_limit", True),
        (RuntimeError("Missing required environment variable: WP_USERNAME"), "config", False),
        (ValueError("Ollama returned empty output on both schema and JSON retry for blog."), "llm_output", True),
        (RequestValidationError("bad"), "validation", False),
        (KeyError("surprise"), "internal", True),
    ],
)
def test_classify_error(exc, kind, retryable):
    info = classify_error(exc)
    assert (info.kind, info.retryable) == (kind, retryable)


def test_wordpress_error_classification():
    from wp_publisher import WordPressError

    assert classify_error(WordPressError("x", 503)).retryable
    assert classify_error(WordPressError("x", 429)).retryable
    assert not classify_error(WordPressError("x", 400)).retryable
    info = classify_error(WordPressError("x", 401))
    assert (info.kind, info.retryable) == ("auth", False)


def test_redact_hides_secrets():
    text = redact("key sk-or-v1-0123456789abcdef Bearer abc.defghi password=hunter2")
    assert "0123456789abcdef" not in text and "abc.defghi" not in text and "hunter2" not in text


@pytest.mark.parametrize(
    "secret",
    [
        "MTIzNDU2Nzg5MDEyMzQ1Njc4.GabcDe.abcdefghijklmnopqrstuvwxyz0123456",  # Discord bot token shape
        "abcd ef12 ghij kl34 mnop qr56",  # WordPress application password
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END PRIVATE KEY-----",
        "https://admin:s3cretpw@blog.example.com/wp-json",
        "Basic YWRtaW46czNjcmV0",
    ],
)
def test_redact_covers_credential_formats(secret):
    out = redact(f"error while calling: {secret} (end)")
    for fragment in ("GabcDe", "kl34", "MIIEvQ", "s3cretpw", "YWRtaW46"):
        assert fragment not in out


def test_redact_leaves_ordinary_text_alone():
    text = "WordPress HTTP 503 while creating draft for row 7"
    assert redact(text) == text


def test_log_records_and_tracebacks_are_redacted():
    import logging

    from reliability import RedactingFilter

    try:
        raise RuntimeError("auth failed for token=supersecret123")
    except RuntimeError:
        import sys as _sys

        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "key %s", ("sk-or-v1-abcdefabcdef",), _sys.exc_info())
    RedactingFilter().filter(record)
    assert "abcdefabcdef" not in record.getMessage()
    assert "supersecret123" not in (record.exc_text or "")


def test_wordpress_lookup_only_trusts_own_drafts(monkeypatch):
    import wp_publisher

    wp = h.FakeWordPress()
    rid = "req_aaaaaaaaaaaa"
    wp.plant(f"x{wp_publisher.request_marker(rid)}", author=99)
    wp.plant(f"x{wp_publisher.request_marker(rid)}", author=wp.AGENT_USER_ID, status="publish")
    monkeypatch.setattr(wp_publisher, "requests", wp)
    monkeypatch.setenv("WP_SITE_URL", h.SITE)
    monkeypatch.setenv("WP_USERNAME", "u")
    monkeypatch.setenv("WP_APP_PASSWORD", "p")
    assert wp_publisher.find_post_by_request_id(rid) is None
    own = wp.plant(f"x{wp_publisher.request_marker(rid)}", author=wp.AGENT_USER_ID)
    found = wp_publisher.find_post_by_request_id(rid)
    assert found is not None and found["post_id"] == own


def test_malformed_urls_are_validation_errors_not_crashes():
    from validation import site_host

    assert site_host("https://[::1") == ""
    assert site_host("https://example.com:99999") == ""
    errors = validate_request(_req(website="https://[::1", source="https://u:p@x.com/a"), SETTINGS)
    assert any("Website" in e for e in errors) and any("Source URL" in e for e in errors)


def test_retry_call_retries_transient_only():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise requests.Timeout("t")
        return "ok"

    assert retry_call(flaky, attempts=3) == "ok" and len(calls) == 3

    perm = []

    def permanent():
        perm.append(1)
        raise RuntimeError("HTTP 401 unauthorized")

    with pytest.raises(RuntimeError):
        retry_call(permanent, attempts=5)
    assert len(perm) == 1


# --- validation --------------------------------------------------------------
SETTINGS = ValidationSettings(require_keywords=True, require_website=True, require_full_brief=True, wp_site_host="blog.example.com")


def _req(**kw):
    return parse_row(2, h.make_row(**kw))


def test_valid_row_has_no_errors():
    assert validate_request(_req(), SETTINGS) == []


def test_www_and_path_match_site():
    assert validate_request(_req(website="https://www.blog.example.com/news"), SETTINGS) == []


def test_all_problems_reported_together():
    errors = validate_request(_req(title="", audience="", tone="", keywords="", website=""), SETTINGS)
    assert len(errors) == 5


def test_keywords_and_website_optional_by_default():
    req = _req(keywords="", website="")
    assert validate_request(req, ValidationSettings(wp_site_host="blog.example.com")) == []
    assert req.keywords_text == req.title  # the title stands in for keywords
    bad = _req(website="https://other-site.org")
    assert validate_request(bad, ValidationSettings(wp_site_host="blog.example.com"))  # still checked when given


def test_keywords_split_and_deduplicated():
    assert split_keywords("SEO, seo; content ops\nAI") == ("SEO", "content ops", "AI")


def test_fingerprint_ignores_case_punctuation_and_keyword_order():
    a = _req(title="Ship Reliable Automations!", keywords="a, b")
    b = _req(title="  ship reliable automations ", keywords="B, A")
    assert a.fingerprint == b.fingerprint
    assert a.fingerprint != _req(title="Ship Reliable Automations", tone="Formal").fingerprint


# --- alerts ------------------------------------------------------------------
def test_alert_embed_contains_error_details():
    alert = Alert(
        kind="manual_intervention",
        request_id="req_0123456789ab",
        execution_id="exe_0123456789ab",
        sheet_row=7,
        blog_title="A title",
        stage="wordpress_draft",
        error=ErrorInfo("auth", False, "WordPressError", "WordPress HTTP 401: invalid password"),
        attempt=1,
        max_attempts=3,
        final_status="FAILED",
        reason="Permanent auth error.",
        sheet_url="https://docs.google.com/spreadsheets/d/x/edit#gid=0&range=A7",
    )
    embed = build_alert_embed(alert)
    fields = {f.name: f.value or "" for f in embed.fields}
    assert "req_0123456789ab" in fields["Request ID"]
    assert "exe_0123456789ab" in fields["Execution ID"]
    assert "HTTP 401" in fields["Error"]
    assert "range=A7" in fields["Sheet Row"]
    assert alert.retry_button
    assert len(embed) < 6000
