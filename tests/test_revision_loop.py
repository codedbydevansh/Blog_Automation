"""The revision loop stops as soon as a revision fails to improve on the best version."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import content_reviser  # noqa: E402
from content_evaluator import QualityReport, QualitySettings, SectionResult  # noqa: E402


def _report(score, seo_fails=()):
    return QualityReport(
        overall_score=score, threshold=85, criterion_floor=60, passed=score >= 85 and not seo_fails,
        status="PASSED" if score >= 85 and not seo_fails else "NEEDS_REVIEW",
        blog=SectionResult(name="blog", score=score), social=SectionResult(name="social", score=90),
        social_platforms={}, seo_checklist=[f"FAIL · {f} · detail" for f in seo_fails],
    )


def _run(monkeypatch, scores, max_revisions=3):
    monkeypatch.setattr(content_reviser, "_autofixed", lambda pkg, request, attempt, humanize=True, changed_from="": pkg)
    reports = iter(scores)
    revised = []

    def evaluate(pkg, request, settings):
        return next(reports)

    def blog_reviser(pkg, report, request):
        revised.append(pkg)
        return f"rev{len(revised)}"

    settings = QualitySettings(max_revisions=max_revisions)
    out = content_reviser.run_quality_gate("v0", None, settings, evaluate=evaluate, blog_reviser=blog_reviser)
    return out, revised


def test_stops_after_a_discarded_revision(monkeypatch):
    out, revised = _run(monkeypatch, [_report(83, ["Trusted sources"]), _report(82, ["Trusted sources"])])
    assert len(revised) == 1                      # no second rewrite after one that did not help
    assert out.package == "v0" and out.report.revision_count == 1


def test_keeps_revising_while_it_improves(monkeypatch):
    out, revised = _run(monkeypatch, [_report(80, ["AI patterns"]), _report(83, ["AI patterns"]), _report(88)])
    assert len(revised) == 2
    assert out.package == "rev2" and out.report.passed
