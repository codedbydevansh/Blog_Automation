"""SEO audits with the Claude SEO skill, run headless (TK-1562).

No test here calls the Claude CLI or the API: `run` gets a fake subprocess runner that
answers the way `claude -p --output-format json` does. The answers are made up for the
tests; they are not output from a real audit.
"""
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import seo_audit as sa
import seo_relay as sa_relay

ROOT = Path(__file__).resolve().parent.parent
URL = "https://example.com"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("SEO_AUDIT_DIR", str(tmp_path / "seo"))
    monkeypatch.setenv("SEO_AUDIT_SKIP_DNS_CHECK", "true")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-123")
    # SEO_AUDIT_PROVIDER too: other modules load the real .env into os.environ on import.
    for name in ("SEO_AUDIT_PROVIDER", "SEO_AUDIT_MODEL", "SEO_CLI_USER", "SEO_CLI_HOME", "SEO_CLI_GROUP",
                 "SEO_SKILL_LAUNCHER", "SEO_AUDIT_MAX_BUDGET_USD", "SEO_AUDIT_MAX_BUDGET_USD_AUDIT",
                 "SEO_AUDIT_TIMEOUT_MINUTES", "CLAUDE_BIN"):
        monkeypatch.delenv(name, raising=False)


def _base(details: dict) -> dict:
    return {
        "overall_score": 64,
        "summary": "Indexable and fast, but key pages lack structured data.",
        "category_scores": [{"name": "Technical SEO", "score": 72, "weight": 22},
                            {"name": "Schema / Structured Data", "score": 30, "weight": 10}],
        "findings": [{
            "severity": "High", "category": "Schema / Structured Data", "title": "No Organization schema",
            "evidence": "0 JSON-LD blocks on /", "affected_url": URL + "/",
            "recommended_fix": "Add Organization JSON-LD with name, url, logo and sameAs.", "effort": "Low",
        }],
        "action_plan": [{"priority": 1, "title": "Add Organization schema", "why": "Entity clarity",
                         "severity": "High", "effort": "Low", "timeframe": "Week 1"}],
        "limitations": ["No Search Console data (no providers enabled)."],
        "details": details,
    }


ANSWERS = {
    "audit": _base({"business_type": "Law firm", "pages_crawled": 42, "crawl_complete": True}),
    "page": _base({"title": "Home | Example", "meta_description": "We help.", "word_count": 812, "h1_count": 1}),
    "schema": _base({"detected_types": ["WebSite"], "generated_jsonld": [{
        "schema_type": "Organization", "purpose": "Site-wide, in the header",
        "jsonld": json.dumps({"@context": "https://schema.org", "@type": "Organization", "name": "Example"}),
        "to_confirm": ["logo URL"]}]}),
    "geo": _base({"ai_readiness_score": 58, "citability_score": 61, "llms_txt": "Missing",
                  "crawlers": [{"name": "GPTBot", "status": "allowed", "note": None}],
                  "platforms": [{"platform": "ChatGPT", "readiness": "Moderate", "measured": False}]}),
    "local": _base({"business_type": "LegalService",
                    "gbp": {"found": True, "url": None, "primary_category": "Law firm", "notes": None},
                    "nap": {"name": "Example", "address": "1 Main St", "phone": "+91 00000 00000",
                            "consistent": False, "issues": ["Footer phone differs from contact page"]},
                    "reviews": {"count": None, "rating": None, "source": None, "notes": "Not measured"}}),
}


class FakeCLI:
    """Stands in for subprocess.run; records what it was given."""

    def __init__(self, payload=None, *, stdout=None, returncode=0, stderr="", raise_exc=None, write=None):
        self.payload, self.stdout, self.returncode = payload, stdout, returncode
        self.stderr, self.raise_exc, self.write = stderr, raise_exc, write
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.raise_exc:
            raise self.raise_exc
        if self.write:
            self.write(Path(kw["cwd"]))
        out = self.stdout if self.stdout is not None else json.dumps(self.payload)
        return subprocess.CompletedProcess(argv, self.returncode, out, self.stderr)


def _result(answer=None, **extra):
    r = {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 183_000,
         "num_turns": 37, "result": "Done.", "total_cost_usd": 2.4512}
    if answer is not None:
        r["structured_output"] = answer
    r.update(extra)
    return r


def _now():
    return datetime(2026, 12, 17, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize("kind", sa.KINDS)
def test_each_command_answer_becomes_one_report_shape(kind):
    fake = FakeCLI(_result(ANSWERS[kind]))
    report = sa.run(kind, URL, client_id="CL-0016", runner=fake, now=_now)

    assert sa.validate(report, sa.report_schema()) == []
    assert report["type"] == kind and report["url"] == URL and report["client_id"] == "CL-0016"
    assert report["score_label"] == sa.SCORE_LABELS[kind]
    assert report["overall_score"] == 64
    assert report["findings"][0]["severity"] == "High"
    assert report["run"]["cost_usd"] == 2.4512 and report["run"]["num_turns"] == 37
    assert report["run"]["source"] == "structured_output" and report["run"]["providers"] == []

    out = Path(fake.calls[0][1]["cwd"]).parent
    assert json.loads((out / "report.json").read_text(encoding="utf-8")) == report
    assert out.name == f"{kind}-20261217T093000Z" and out.parent.name == "example.com"


def test_the_command_is_headless_capped_and_carries_no_secret():
    fake = FakeCLI(_result(ANSWERS["audit"]))
    sa.run("audit", URL, runner=fake, now=_now)
    argv, kw = fake.calls[0]

    assert argv[1:3] == ["-p", f"/seo audit {URL}"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert json.loads(argv[argv.index("--json-schema") + 1]) == sa.answer_schema("audit")
    assert argv[argv.index("--max-budget-usd") + 1] == "2.00"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert "--dangerously-skip-permissions" not in argv
    assert "sk-ant-test-key-123" not in " ".join(argv)
    assert kw["timeout"] == 20 * 60


def test_the_claude_process_gets_no_api_key_and_no_other_secret(monkeypatch):
    for name in ("SUPABASE_SERVICE_ROLE_KEY", "WP_APP_PASSWORD", "DISCORD_BOT_TOKEN", "OPENROUTER_API_KEY",
                 "SEO_WORKER_TOKEN"):
        monkeypatch.setenv(name, "secret-" + name)
    fake = FakeCLI(_result(ANSWERS["page"]))
    sa.run("page", URL, runner=fake, now=_now)
    env = fake.calls[0][1]["env"]

    assert "sk-ant-test-key-123" not in env.values()      # the relay holds the key (GitHub #37)
    assert env["ANTHROPIC_API_KEY"] == ""
    assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["ANTHROPIC_AUTH_TOKEN"].startswith("relay-")
    assert not any(v.startswith("secret-") for v in env.values())
    assert set(env) <= set(sa._PASS_ENV) | set(sa._CLI_ENV_NAMES)


def test_the_shell_is_limited_to_the_skill_launcher_and_edits_to_the_work_folder():
    argv = sa.build_command("audit", URL)
    tools = argv[argv.index("--allowedTools") + 1:argv.index("--strict-mcp-config")]
    assert "Bash" not in tools and "Write" not in tools and "Edit" not in tools
    bash = [t for t in tools if t.startswith("Bash")]
    assert bash and all(t.startswith("Bash(") and f"{sa.SKILL_LAUNCHER} run " in t for t in bash)
    assert "Edit(./**)" in tools and "Write(./**)" in tools
    assert sa.SKILL_LAUNCHER in argv[argv.index("--append-system-prompt") + 1]


def test_in_the_worker_image_the_cli_runs_as_its_own_user(monkeypatch):
    monkeypatch.setenv("SEO_CLI_USER", "seo")
    monkeypatch.setenv("SEO_CLI_HOME", "/home/seo")
    fake = FakeCLI(_result(ANSWERS["page"]))
    sa.run("page", URL, runner=fake, now=_now)
    argv, kw = fake.calls[0]
    assert argv[:4] == ["sudo", "-n", "-u", "seo"]
    kept = argv[4].removeprefix("--preserve-env=").split(",")
    assert argv[5] == "--" and argv[6].endswith("claude")
    assert "ANTHROPIC_AUTH_TOKEN" in kept and "SEO_WORKER_TOKEN" not in kept
    assert kw["env"]["HOME"] == "/home/seo"


def test_no_api_key_stops_before_anything_runs(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    fake = FakeCLI(_result(ANSWERS["page"]))
    with pytest.raises(sa.SeoAuditError, match="ANTHROPIC_API_KEY"):
        sa.run("page", URL, runner=fake)
    assert fake.calls == []


def test_openrouter_runs_every_agent_on_the_chosen_model_with_its_own_key(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_PROVIDER", "openrouter")
    monkeypatch.setenv("SEO_AUDIT_MODEL", "anthropic/claude-haiku-5.5")
    monkeypatch.setenv("SEO_OPENROUTER_API_KEY", "sk-or-seo-key-456")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-blog-key-789")
    for name in ("SUPABASE_SERVICE_ROLE_KEY", "DISCORD_BOT_TOKEN"):
        monkeypatch.setenv(name, "secret-" + name)
    made = []

    def relay(provider, key, **kw):
        made.append((provider, key))
        return sa_relay.ModelRelay(provider, key, **kw)

    fake = FakeCLI(_result(ANSWERS["page"]))
    sa.run("page", URL, runner=fake, now=_now, relay_factory=relay)
    argv, kw = fake.calls[0]
    env = kw["env"]

    assert made == [("openrouter", "sk-or-seo-key-456")]   # never the blog pipeline's key (GitHub #38)
    assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["ANTHROPIC_API_KEY"] == ""
    for alias in ("OPUS", "SONNET", "HAIKU"):
        assert env[f"ANTHROPIC_DEFAULT_{alias}_MODEL"] == "anthropic/claude-haiku-5.5"
    assert env["CLAUDE_CODE_SUBAGENT_MODEL"] == "anthropic/claude-haiku-5.5"
    assert argv[argv.index("--model") + 1] == "anthropic/claude-haiku-5.5"
    assert not any(v.startswith(("secret-", "sk-or-")) for v in env.values())
    assert "sk-or-" not in " ".join(argv)


def test_openrouter_needs_its_own_key_and_a_full_model_id(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_PROVIDER", "openrouter")
    monkeypatch.setenv("SEO_AUDIT_MODEL", "sonnet")
    monkeypatch.setenv("SEO_OPENROUTER_API_KEY", "sk-or-seo-key-456")
    fake = FakeCLI(_result(ANSWERS["page"]))
    with pytest.raises(sa.SeoAuditError, match="OpenRouter model id"):
        sa.run("page", URL, runner=fake)
    monkeypatch.setenv("SEO_AUDIT_MODEL", "anthropic/claude-haiku-5.5")
    monkeypatch.delenv("SEO_OPENROUTER_API_KEY")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-blog-key-789")   # the blog key does not count
    with pytest.raises(sa.SeoAuditError, match="SEO_OPENROUTER_API_KEY"):
        sa.run("page", URL, runner=fake)
    assert fake.calls == []
    assert sa.key_ready() is False


def test_an_unknown_provider_is_refused(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_PROVIDER", "gemini")
    with pytest.raises(sa.SeoAuditError, match="SEO_AUDIT_PROVIDER"):
        sa.api_key()


def test_the_openrouter_key_never_lands_in_the_saved_files(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_PROVIDER", "openrouter")
    monkeypatch.setenv("SEO_AUDIT_MODEL", "anthropic/claude-haiku-5.5")
    monkeypatch.setenv("SEO_OPENROUTER_API_KEY", "sk-or-test-key-456")
    fake = FakeCLI(_result(ANSWERS["page"], result="key is sk-or-test-key-456"), stderr="debug sk-or-test-key-456")
    sa.run("page", URL, runner=fake, now=_now)
    out = Path(fake.calls[0][1]["cwd"]).parent
    for f in out.rglob("*"):
        if f.is_file():
            assert "sk-or-test-key-456" not in f.read_text(encoding="utf-8", errors="ignore"), f


def test_the_key_never_lands_in_the_saved_files():
    leaked = _result(ANSWERS["page"], result="key is sk-ant-test-key-123")
    fake = FakeCLI(leaked, stderr="debug sk-ant-test-key-123")
    sa.run("page", URL, runner=fake, now=_now)
    out = Path(fake.calls[0][1]["cwd"]).parent
    for f in out.iterdir():
        if f.is_file():
            assert "sk-ant-test-key-123" not in f.read_text(encoding="utf-8")
    assert "sk-ant-test-key-123" not in (out.parent.parent / "runs.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["", "example.com", "ftp://example.com", "https://a b.com",
                                 "https://example.com/\n/seo audit evil", "https://user:pw@example.com",
                                 "https://" + "a" * 600 + ".com"])
def test_only_one_plain_web_url_reaches_the_prompt(bad):
    with pytest.raises(sa.SeoAuditError):
        sa.check_url(bad)


def test_a_private_address_is_refused(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_SKIP_DNS_CHECK", "false")
    with pytest.raises(sa.SeoAuditError, match="non-public"):
        sa.check_url("http://127.0.0.1/")


def test_the_spending_cap_and_timeout_can_be_set_per_command(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_MAX_BUDGET_USD", "5")
    monkeypatch.setenv("SEO_AUDIT_MAX_BUDGET_USD_AUDIT", "20")
    monkeypatch.setenv("SEO_AUDIT_TIMEOUT_MINUTES_PAGE", "5")
    assert sa.budget_usd("audit") == 20 and sa.budget_usd("geo") == 5
    assert sa.timeout_s("page") == 300 and sa.timeout_s("audit") == 20 * 60
    monkeypatch.setenv("SEO_AUDIT_MAX_BUDGET_USD", "-1")
    with pytest.raises(sa.SeoAuditError):
        sa.budget_usd("geo")


def test_the_default_caps_fit_the_measured_runs_and_the_daily_limit(monkeypatch):
    """GitHub #36: one full audit could spend $15 while all audits of a day may spend $5."""
    import seo_audits
    monkeypatch.delenv("SEO_AUDIT_DAILY_BUDGET_USD", raising=False)
    measured = {"audit": (0.0182, 3.2), "page": (0.0119, 0.8), "geo": (0.0994, 1.6), "schema": (0.0240, 1.6), "local": (0.0135, 0.9)}
    for kind, (cost, minutes) in measured.items():
        assert sa.budget_usd(kind) >= 10 * cost and sa.timeout_s(kind) >= 6 * 60 * minutes
    assert sum(sa.budget_usd(k) for k in sa.KINDS) <= seo_audits.daily_budget_usd()


@pytest.mark.parametrize("path", sorted((Path(__file__).resolve().parents[1] / "docs/seo-audit/samples").glob("*.json")), ids=lambda p: p.stem)
def test_the_saved_samples_fit_the_report_schema(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    assert sa.validate(report, sa.report_schema()) == [] and path.stem.endswith("-" + report["type"])


def test_hitting_the_spending_cap_is_reported_and_logged():
    fake = FakeCLI(_result(None, subtype="error_max_budget_usd", is_error=True, total_cost_usd=3.01))
    with pytest.raises(sa.SeoAuditError, match="spending cap"):
        sa.run("page", URL, runner=fake, now=_now)
    entry = json.loads((sa.audit_dir() / "runs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["ok"] is False and entry["cost_usd"] == 3.01 and entry["kind"] == "page"


def test_a_timeout_is_reported():
    fake = FakeCLI(raise_exc=subprocess.TimeoutExpired("claude", 900))
    with pytest.raises(sa.SeoAuditError, match="timed out"):
        sa.run("page", URL, runner=fake, now=_now)


class SpentRelay:
    """A relay that has already seen the run spend $0.42 through OpenRouter."""

    def __init__(self, provider, key, **kw):
        self.token, self.base_url = "relay-x", "http://127.0.0.1:9"
        self.usage = sa_relay.Usage()
        self.usage.add(cost=0.42, input_tokens=1000, output_tokens=200, gen_id="gen-1")
        self.provider = provider

    def start(self):
        pass

    def stop(self):
        pass

    def settle(self):
        pass

    def spent(self):
        return 0.42 if self.provider == "openrouter" else None

    def over_budget(self):
        return False


def test_a_timed_out_run_still_records_what_it_spent(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_PROVIDER", "openrouter")
    monkeypatch.setenv("SEO_AUDIT_MODEL", "anthropic/claude-haiku-5.5")
    monkeypatch.setenv("SEO_OPENROUTER_API_KEY", "sk-or-seo-key-456")
    details = {}
    fake = FakeCLI(raise_exc=subprocess.TimeoutExpired("claude", 900))
    with pytest.raises(sa.SeoAuditError, match="timed out"):
        sa.run("page", URL, runner=fake, now=_now, details=details, relay_factory=SpentRelay)
    assert details["entry"]["cost_usd"] == 0.42 and details["entry"]["relay_calls"] == 1   # GitHub #40
    entry = json.loads((sa.audit_dir() / "runs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["cost_usd"] == 0.42 and entry["ok"] is False


def test_the_relays_real_spend_replaces_the_clis_estimate(monkeypatch):
    monkeypatch.setenv("SEO_AUDIT_PROVIDER", "openrouter")
    monkeypatch.setenv("SEO_AUDIT_MODEL", "anthropic/claude-haiku-5.5")
    monkeypatch.setenv("SEO_OPENROUTER_API_KEY", "sk-or-seo-key-456")
    fake = FakeCLI(_result(ANSWERS["page"], total_cost_usd=0.05))
    details = {}
    report = sa.run("page", URL, runner=fake, now=_now, details=details, relay_factory=SpentRelay)
    assert report["run"]["cost_usd"] == 0.42
    assert details["entry"]["cli_cost_usd"] == 0.05


def test_a_missing_cli_says_where_to_run():
    fake = FakeCLI(raise_exc=FileNotFoundError())
    with pytest.raises(sa.SeoAuditError, match="worker image"):
        sa.run("geo", URL, runner=fake, now=_now)


def test_no_json_from_the_cli_is_an_error():
    fake = FakeCLI(stdout="Error: something broke", returncode=1)
    with pytest.raises(sa.SeoAuditError, match="no JSON"):
        sa.run("schema", URL, runner=fake, now=_now)


def test_an_answer_that_does_not_fit_is_refused():
    bad = dict(ANSWERS["page"])
    del bad["findings"]
    fake = FakeCLI(_result(bad))
    with pytest.raises(sa.SeoAuditError, match="findings: missing"):
        sa.run("page", URL, runner=fake, now=_now)


def test_small_slips_are_tidied_not_refused():
    answer = json.loads(json.dumps(ANSWERS["geo"]))
    answer["overall_score"] = 104.6
    answer["findings"][0]["severity"] = "info"
    answer["findings"][0]["effort"] = "trivial"
    answer["details"]["citability_score"] = -3
    answer["action_plan"] = [
        {"priority": 7, "title": "B", "why": "", "severity": "low", "effort": "Low", "timeframe": None},
        {"priority": 2, "title": "A", "why": "", "severity": "CRITICAL", "effort": None, "timeframe": None},
    ]
    report = sa.run("geo", URL, runner=FakeCLI(_result(answer)), now=_now)
    assert report["overall_score"] == 100
    assert report["findings"][0]["severity"] == "Low" and report["findings"][0]["effort"] is None
    assert report["details"]["citability_score"] == 0
    assert [(p["priority"], p["title"], p["severity"]) for p in report["action_plan"]] == [
        (1, "A", "Critical"), (2, "B", "Low")]


AUDIT_DATA = {
    "meta": {"domain": "example.com", "pages_crawled": 18, "unavailable": ["GSC", "CrUX"]},
    "summary": {"health_score": 58, "business_type": "Agency",
                "top_findings": [{"title": "No schema"}, "Thin service pages"]},
    "categories": [{"name": "Technical SEO", "score": 70, "weight": 22, "findings": [
        {"title": "Mixed canonical", "severity": "Info", "description": "2 pages canonicalise to http://",
         "recommendation": "Point canonicals at https", "effort": "Low"}]}],
    "limitations": ["Crawl capped at 100 pages"],
    "action_plan": {"phases": [
        {"name": "Phase 1: Critical Fixes", "timeframe": "Week 1", "items": ["Fix canonicals"]},
        {"name": "Phase 2: High-Impact Improvements", "timeframe": "Weeks 2-3",
         "items": [{"title": "Add schema", "effort": "Medium", "severity": "High"}]}]},
}


def test_a_full_audit_without_structured_output_falls_back_to_its_audit_data():
    def write(work):
        d = work / "example.com-audit"
        d.mkdir()
        (d / "audit-data.json").write_text(json.dumps(AUDIT_DATA), encoding="utf-8")

    report = sa.run("audit", URL, runner=FakeCLI(_result(None), write=write), now=_now)
    assert report["run"]["source"] == "audit-data.json"
    assert report["overall_score"] == 58
    assert report["category_scores"] == [{"name": "Technical SEO", "score": 70, "weight": 22.0}]
    f = report["findings"][0]
    assert (f["severity"], f["category"], f["evidence"], f["recommended_fix"]) == (
        "Low", "Technical SEO", "2 pages canonicalise to http://", "Point canonicals at https")
    assert [(p["title"], p["severity"], p["timeframe"]) for p in report["action_plan"]] == [
        ("Fix canonicals", "Critical", "Week 1"), ("Add schema", "High", "Weeks 2-3")]
    assert report["details"] == {"business_type": "Agency", "pages_crawled": 18, "crawl_complete": None}
    assert "Not available: GSC" in report["limitations"]


def test_health_score_na_maps_to_no_score():
    data = json.loads(json.dumps(AUDIT_DATA))
    data["summary"]["health_score"] = "N/A"
    assert sa.map_audit_data(data)["overall_score"] is None


def test_summary_gives_time_and_cost_per_command():
    sa.run("page", URL, runner=FakeCLI(_result(ANSWERS["page"])), now=_now)
    sa.run("page", URL, runner=FakeCLI(_result(ANSWERS["page"], total_cost_usd=1.5)), now=_now)
    with pytest.raises(sa.SeoAuditError):
        sa.run("geo", URL, runner=FakeCLI(_result(None, subtype="error_max_budget_usd", total_cost_usd=4)), now=_now)
    rows = {r["kind"]: r for r in sa.summary()}
    assert rows["page"]["runs"] == 2 and rows["page"]["ok"] == 2
    assert rows["page"]["avg_cost_usd"] == 1.9756 and rows["page"]["max_cost_usd"] == 2.4512   # to the cent is too coarse
    assert rows["geo"]["ok"] == 0 and rows["geo"]["avg_cost_usd"] == 4
    assert rows["audit"]["runs"] == 0 and rows["audit"]["avg_minutes"] is None


def test_the_documented_schema_matches_the_code():
    doc = json.loads((ROOT / "docs" / "seo-audit" / "report.schema.json").read_text(encoding="utf-8"))
    assert doc == sa.report_schema()


def test_the_worker_image_pins_the_versions_the_code_reports():
    dockerfile = (ROOT / "seo_worker" / "Dockerfile").read_text(encoding="utf-8")
    assert f"ARG CLAUDE_CODE_VERSION={sa.CLI_VERSION}" in dockerfile
    assert f"ARG CLAUDE_SEO_TAG=v{sa.SKILL_VERSION}" in dockerfile
