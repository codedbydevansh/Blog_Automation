import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import visuals as vis  # noqa: E402
from content_generator import ContentPackage, settle_visuals  # noqa: E402
from validation import ValidationSettings, parse_row, validate_request  # noqa: E402
from wp_publisher import sanitize_post_html  # noqa: E402

SITE = "https://blog.example.com"

FLOW = {
    "id": "Review Flow", "kind": "flow", "title": "How to review AI code", "alt_text": "Four review steps",
    "caption": "Review in four steps", "filename": "ai code review process",
    "items": [{"label": "Read"}, {"label": "Test"}, {"label": "Verify deps"}, {"label": "Ship small"}],
}
RATING = {
    "id": "risk", "kind": "rating", "title": "Risk by area", "alt_text": "Risk ratings by code area",
    "scale_label": "Risk (1 = low, 5 = high)",
    "items": [{"label": "Auth", "value": 5}, {"label": "Boilerplate", "value": 1}],
}


def test_usable_specs_keeps_drawable_and_drops_dishonest_or_malformed():
    bad_rating = {**RATING, "id": "made-up-data", "items": [{"label": "A", "value": 87}, {"label": "B", "value": 3}]}
    too_short = {**FLOW, "id": "short", "items": [{"label": "one"}]}
    no_alt = {**FLOW, "id": "noalt", "alt_text": ""}
    unknown = {**FLOW, "id": "pie", "kind": "pie"}
    specs = vis.usable_specs([FLOW, RATING, bad_rating, too_short, no_alt, unknown])
    assert [s.id for s in specs] == ["review-flow", "risk"]


def test_both_kinds_render_to_png():
    for raw in (FLOW, RATING):
        data, mime, w, h = vis.render(vis.usable_specs([raw])[0])
        assert mime == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n" and w == 1200 and h > 200


def test_graphic_file_name_is_keyword_first_and_hyphenated():
    spec = vis.usable_specs([FLOW])[0]
    assert vis.file_slug(spec, "AI code review") == "ai-code-review-process-diagram"


def test_settle_visuals_keeps_placed_specs_and_drops_orphans():
    html = "<p>Intro</p><p>[[visual:review-flow]]</p><p>See [[ visual : ghost ]] here</p>"
    out, specs = settle_visuals(html, [FLOW, {**RATING, "id": "unplaced"}])
    assert [s["id"] for s in specs] == ["review-flow"]
    assert "[[visual:review-flow]]" in out and "ghost" not in out


def test_insert_figures_places_images_and_removes_unresolved():
    html = "<p>a</p><p>[[visual:review-flow]]</p><p>[[visual:other]]</p>"
    fig = vis.figure_html(f"{SITE}/wp-content/uploads/x.png", 'Steps "quoted"', "Cap", 1200, 800)
    out = vis.insert_figures(html, {"review-flow": fig})
    assert out.count("<figure>") == 1 and "other" not in out and "&quot;quoted&quot;" in out


def test_sanitizer_keeps_tables_and_own_images_only(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    html = (
        "<table><thead><tr><th scope='col'>Area</th></tr></thead><tbody><tr><td>Auth</td></tr></tbody></table>"
        f'<figure><img src="{SITE}/wp-content/uploads/a.png" alt="ok" width="1200" height="800" loading="lazy">'
        "<figcaption>Cap</figcaption></figure>"
        '<figure><img src="https://tracker.example.net/pixel.png" alt="spy" onerror="alert(1)"></figure>'
    )
    out = sanitize_post_html(html)
    assert "<table>" in out and "<th scope=\"col\">" in out and "<figcaption>Cap</figcaption>" in out
    assert f'src="{SITE}/wp-content/uploads/a.png"' in out
    assert "tracker.example.net" not in out and "onerror" not in out


def test_checklist_requires_a_visual_and_table_headers(monkeypatch):
    from content_evaluator import ArticleView, ContentRequest, seo_checklist

    monkeypatch.setenv("WP_SITE_URL", SITE)
    base = dict(blog_title="AI code review guide", seo_title="s", meta_description="m", estimated_ai_cost="",
                linkedin_post="l", x_post="x", instagram_caption="i")
    req = ContentRequest("t", "a", "t", keywords="AI code review")

    def visuals_line(html, visuals):
        pkg = ContentPackage(**base, blog_html=html, visuals=visuals)
        return next(line for line in seo_checklist(ArticleView.from_html(html), pkg, req) if " · Visuals · " in line)

    assert visuals_line("<p>No visuals here.</p>", []).startswith("FAIL")
    assert visuals_line("<table><tr><td>x</td></tr></table>", []).startswith("FAIL")  # no header row
    assert visuals_line("<table><thead><tr><th>A</th></tr></thead></table>", []).startswith("PASS")
    assert visuals_line("<p>[[visual:review-flow]]</p>", [vis.usable_specs([FLOW])[0].model_dump()]).startswith("PASS")


def _row(**cells):
    from sheets_client import COLUMNS

    row = [""] * len(COLUMNS)
    for k, v in cells.items():
        row[COLUMNS[k]] = v
    return row


def test_defaults_mode_accepts_keyword_only_rows_and_blank_audience_tone():
    settings = ValidationSettings(wp_site_host="blog.example.com")
    assert validate_request(parse_row(2, _row(keywords="ai code review")), settings) == []
    assert validate_request(parse_row(2, _row(topic="AI code review")), settings) == []
    assert validate_request(parse_row(2, _row()), settings) == [
        "Give a blog topic (column A) or at least one keyword (column M)."
    ]


def test_failed_graphic_is_skipped_not_fatal():
    from pipeline import RequestProcessor

    saved = []

    def boom(*a, **k):
        raise RuntimeError("upload refused")

    proc = SimpleNamespace(
        s=SimpleNamespace(render_visual=lambda spec: (b"png", "image/png", 10, 10), upload_visual=boom),
        cfg=SimpleNamespace(step_attempts=1),
        store=SimpleNamespace(save=lambda state: saved.append(1)),
    )
    rec = SimpleNamespace(execution_id="exe_1", stages=[], reused_checkpoints=[])
    pkg = ContentPackage(
        blog_title="t", seo_title="t", meta_description="m", estimated_ai_cost="", linkedin_post="l",
        x_post="x", instagram_caption="i", blog_html="<p>a</p><p>[[visual:review-flow]]</p>",
        visuals=[vis.usable_specs([FLOW])[0].model_dump()],
    )
    html = RequestProcessor._visuals(proc, rec, {"request_id": "req_abcdef123456"}, pkg, lambda name: None)
    assert html == "<p>a</p>"
    assert rec.stages[-1]["stage"] == "visual:review-flow" and rec.stages[-1]["result"] == "skipped"


NEW_KINDS = [
    {"id": "t", "kind": "timeline", "title": "First month", "alt_text": "Timeline",
     "items": [{"label": "Week 1", "detail": "Set up"}, {"label": "Week 2", "detail": "Ship"},
               {"label": "Week 4", "detail": "Review"}]},
    {"id": "c", "kind": "checklist", "title": "Before you publish", "alt_text": "Checklist",
     "items": [{"label": "Schema"}, {"label": "Headings"}, {"label": "Alt text"}]},
    {"id": "m", "kind": "comparison", "title": "Myths vs facts", "alt_text": "Comparison", "columns": ["Myth", "Fact"],
     "items": [{"label": "More hours help", "detail": "Output drops"}, {"label": "Rest is a reward", "detail": "Rest is work"}]},
    {"id": "k", "kind": "cards", "title": "Key habits", "alt_text": "Cards",
     "items": [{"label": "Focus", "detail": "One task"}, {"label": "Rest", "detail": "Stop on time"}]},
]


def test_new_graphic_kinds_render_in_every_layout_and_theme():
    import design

    for raw in [FLOW, RATING, *NEW_KINDS]:
        spec = vis.usable_specs([raw])[0]
        for theme in design.THEMES:
            for layout in ("", "horizontal", "dots", "list"):
                data, _mime, w, h = vis.render(spec.model_copy(update={"theme": theme, "layout": layout}))
                assert data[:8] == b"\x89PNG\r\n\x1a\n" and w == 1200 and h > 200
    assert vis.file_slug(vis.usable_specs([NEW_KINDS[2]])[0], "burnout") == "burnout-myths-facts-comparison"


def test_comparison_needs_two_headings_and_both_cells():
    no_cols = {**NEW_KINDS[2], "columns": ["Myth"]}
    empty_cell = {**NEW_KINDS[2], "items": [{"label": "a", "detail": ""}, {"label": "b", "detail": "c"}]}
    assert vis.usable_specs([no_cols, empty_cell]) == []


def test_design_avoids_what_recent_articles_used(tmp_path):
    import design

    path = tmp_path / "history.json"
    seen_themes = []
    for _ in range(len(design.THEMES)):
        history = design.load_history(path)
        d = design.pick_design(history)
        if history:
            last = history[-1]
            assert d["theme"] != last["theme"] and d["table_format"] != last["table_format"]
            assert d["flow_layout"] != last["flow_layout"] and d["table_style"] != last["table_style"]
        seen_themes.append(d["theme"])
        design.record(d, ["flow", "rating"], path)
    assert sorted(seen_themes) == sorted(design.THEMES)  # every theme used once before any repeats
    block = design.variety_block(design.pick_design(design.load_history(path)), design.load_history(path))
    assert "flow, rating" in block and "timeline" in block


def test_styled_spec_and_striped_table_blocks():
    from wp_blocks import to_blocks

    spec = vis.styled(vis.usable_specs([FLOW])[0], {"theme": "forest", "flow_layout": "horizontal"})
    assert spec.theme == "forest" and spec.layout == "horizontal"
    out = to_blocks("<table><thead><tr><th>A</th></tr></thead></table>", "stripes")
    assert '<!-- wp:table {"className":"is-style-stripes"} -->' in out
    assert '<figure class="wp-block-table is-style-stripes">' in out
