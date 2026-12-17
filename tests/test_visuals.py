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
        assert mime == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n" and w == vis.WIDTH and h > 200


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


def test_sanitizer_keeps_graphics_in_our_storage_bucket(monkeypatch):
    # A blog without a WordPress draft keeps its graphics in Supabase Storage (TK-1572): the
    # saved article must keep their src, or the draft step has nothing to move and they show broken.
    monkeypatch.setenv("WP_SITE_URL", SITE)
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    ok = "https://proj.supabase.co/storage/v1/object/public/blog-images/req_1/chart.png"
    html = (
        f'<figure><img src="{ok}" alt="chart" width="900" height="600"></figure>'
        '<figure><img src="https://proj.supabase.co/storage/v1/object/public/other-bucket/x.png" alt="a"></figure>'
        '<figure><img src="https://proj.supabase.co/storage/v1/object/public/blog-images/../secret/x.png" alt="b"></figure>'
        '<figure><img src="https://evil.supabase.co/storage/v1/object/public/blog-images/x.png" alt="c"></figure>'
    )
    out = sanitize_post_html(html, site_host="client.example.com")
    assert out.count("src=") == 1 and f'src="{ok}"' in out
    monkeypatch.delenv("SUPABASE_URL")
    assert "src=" not in sanitize_post_html(html)


def test_sanitizer_keeps_graphics_on_the_clients_own_site(monkeypatch):
    # A review draft made on the client's WordPress (TK-1527) has its graphics in that Media Library.
    monkeypatch.setenv("WP_SITE_URL", SITE)
    html = '<figure><img src="https://www.client.example.com/wp-content/uploads/a.png" alt="a"></figure>'
    assert 'src="https://www.client.example.com/wp-content/uploads/a.png"' in sanitize_post_html(html, site_host="client.example.com")
    assert "src=" not in sanitize_post_html(html, site_host="other.example.com")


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
    table = "<table><thead><tr><th>A</th></tr></thead></table>"
    flow = [vis.usable_specs([FLOW])[0].model_dump()]
    assert vis.MIN_VISUALS == 2
    assert visuals_line(table, []).startswith("FAIL")  # one visual is no longer enough
    assert visuals_line(table + "<p>[[visual:review-flow]]</p>", flow).startswith("PASS")
    assert visuals_line(table + table, []).startswith("PASS")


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
                assert data[:8] == b"\x89PNG\r\n\x1a\n" and w == vis.WIDTH and h > 200
    assert vis.file_slug(vis.usable_specs([NEW_KINDS[2]])[0], "burnout") == "burnout-myths-facts-comparison"


DATA_KINDS = [
    {"id": "fees", "kind": "bar", "title": "Court fees by case type", "alt_text": "Bar chart of court fees",
     "unit": "₹", "source": "Haryana court fee schedule",
     "items": [{"label": "Maintenance petition", "value": 10}, {"label": "Divorce petition", "value": 100},
               {"label": "Appeal", "value": 250}]},
    {"id": "split", "kind": "donut", "title": "How the time is spent", "alt_text": "Donut chart of time split",
     "unit": "%", "items": [{"label": "Hearings", "value": 50}, {"label": "Evidence", "value": 30},
                            {"label": "Orders", "value": 20}]},
    {"id": "keys", "kind": "stats", "title": "Section 125 at a glance", "alt_text": "Key figures",
     "source": "Section 125 CrPC",
     "items": [{"label": "60 days", "detail": "Target time to decide interim maintenance"},
               {"label": "₹10,000", "detail": "Example monthly award"},
               {"label": "3 groups", "detail": "Wife, children and parents can claim"}]},
]


def test_data_graphics_render_in_every_theme():
    import design

    for raw in DATA_KINDS:
        spec = vis.usable_specs([raw])[0]
        for theme in design.THEMES:
            data, _mime, w, h = vis.render(spec.model_copy(update={"theme": theme}))
            assert data[:8] == b"\x89PNG\r\n\x1a\n" and w == vis.WIDTH and h > 200
    assert vis.file_slug(vis.usable_specs([DATA_KINDS[0]])[0], "court fees") == "court-fees-case-type-bar-chart"


def test_data_graphics_need_real_values():
    no_value = {**DATA_KINDS[0], "items": [{"label": "A"}, {"label": "B", "value": 3}]}
    negative = {**DATA_KINDS[1], "items": [{"label": "A", "value": -5}, {"label": "B", "value": 3}]}
    no_figure = {**DATA_KINDS[2], "items": [{"label": "Fast", "detail": "x"}, {"label": "Cheap", "detail": "y"}]}
    assert vis.usable_specs([no_value, negative, no_figure]) == []


def test_a_chart_only_shows_numbers_the_article_states():
    bar = vis.usable_specs([DATA_KINDS[0]])[0]
    stats = vis.usable_specs([DATA_KINDS[2]])[0]
    text = "<p>A maintenance petition costs ₹10, a divorce petition ₹100 and an appeal ₹250.</p>"
    assert vis.data_backed(bar, text)
    assert not vis.data_backed(bar, "<p>Fees are ₹10 and ₹100.</p>")          # 250 never stated
    assert vis.data_backed(stats, "<p>Decide in 60 days; awards like ₹10,000; 3 groups.</p>")
    assert not vis.data_backed(stats, "<p>Decide in 60 days.</p>")
    assert vis.data_backed(vis.usable_specs([FLOW])[0], "")                      # text graphics always pass
    # settle_visuals drops the unbacked chart and its placeholder.
    html = "<p>Fees are ₹10 and ₹100.</p><p>[[visual:fees]]</p>"
    out, specs = settle_visuals(html, [DATA_KINDS[0]])
    assert specs == [] and "[[visual" not in out


def test_graphic_text_is_large_enough_to_read():
    """Drawn 900 px wide for a ~730 px column: the smallest body text must show at 18 px or more."""
    shown = 730 / vis.WIDTH
    assert vis.WIDTH <= 960 and 22 * shown >= 17.5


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


def test_a_revision_that_changes_a_figure_keeps_a_corrected_chart():
    # TK-1580: the revision changed a number and the chart built on the old one was dropped.
    html = ("<p>A maintenance petition costs ₹10 and a divorce petition ₹100.</p>"
            "<p>An appeal now costs ₹300 under the revised schedule.</p><p>[[visual:fees]]</p>")
    out, specs = settle_visuals(html, [DATA_KINDS[0]])
    assert [i["value"] for i in specs[0]["items"]] == [10, 100, 300]
    assert "[[visual:fees]]" in out


def test_a_stats_figure_is_taken_from_the_sentence_that_explains_it():
    html = ("<p>Courts aim to decide interim maintenance within 90 days.</p>"
            "<p>An example monthly award is ₹10,000. Wife, children and parents form 3 groups who can claim.</p>")
    fixed = vis.rederive(vis.usable_specs([DATA_KINDS[2]])[0], html)
    assert fixed is not None and fixed.items[0].label == "90 days"


def test_an_unclear_figure_still_drops_the_chart():
    two = "<p>A maintenance petition costs ₹10, a divorce petition ₹100; an appeal costs ₹270 or ₹300.</p>"
    assert vis.rederive(vis.usable_specs([DATA_KINDS[0]])[0], two) is None          # two candidates for appeal
    none = "<p>A maintenance petition costs ₹10 and a divorce petition ₹100.</p>"
    assert vis.rederive(vis.usable_specs([DATA_KINDS[0]])[0], none) is None         # appeal not mentioned
    wrong_unit = ("<p>A maintenance petition costs ₹10, a divorce petition ₹100.</p>"
                  "<p>An appeal takes 30 days.</p>")
    assert vis.rederive(vis.usable_specs([DATA_KINDS[0]])[0], wrong_unit) is None   # not a rupee amount
