"""Per-client article layout: the "In this article" contents box and unwanted graphic kinds."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import design  # noqa: E402
import visuals as vis  # noqa: E402
import wp_blocks  # noqa: E402
from client_registry import Client  # noqa: E402

CHECKLIST = {
    "id": "scope", "kind": "checklist", "title": "What a contract review covers", "alt_text": "Eight review areas",
    "items": [{"label": "Parties", "detail": "who is bound"}, {"label": "Payment", "detail": "amount and due date"},
              {"label": "Scope", "detail": "what is delivered"}],
}
FLOW = {
    "id": "steps", "kind": "flow", "title": "Six review steps", "alt_text": "Six ordered steps",
    "items": [{"label": "Read"}, {"label": "Mark"}, {"label": "Ask"}, {"label": "Sign"}],
}
LONG_POST = "".join(f"<h2>Section {i}</h2><p>Text {i}.</p>" for i in range(1, 6))


def test_a_skipped_kind_is_never_drawn_and_its_placeholder_goes():
    assert [s.kind for s in vis.usable_specs([CHECKLIST, FLOW])] == ["checklist", "flow"]
    with vis.skipping(["checklist"]):
        specs = vis.usable_specs([CHECKLIST, FLOW])
        assert [s.kind for s in specs] == ["flow"]
    html = "<p>[[visual:scope]]</p><p>Body</p><p>[[visual:steps]]</p>"
    out = vis.insert_figures(html, {"steps": "<figure>flow</figure>"})
    assert "[[visual" not in out and "<figure>flow</figure>" in out
    assert vis.skipped_kinds() == frozenset(), "the setting ends with the article"


def test_the_writer_is_told_not_to_plan_skipped_kinds():
    d = {"table_format": "plain"}
    assert "NEVER use" not in design.variety_block(d, [])
    with vis.skipping(["checklist", "donut"]):
        block = design.variety_block(d, [{"graphic_kinds": ["checklist", "flow"]}])
    assert "NEVER use these graphic kinds, the client does not want them: checklist, donut" in block
    used_line = next(line for line in block.splitlines() if line.startswith("- Graphic kinds used"))
    assert "checklist" not in used_line and "donut" not in used_line


def test_the_contents_box_follows_the_client(monkeypatch):
    monkeypatch.delenv("WP_TOC", raising=False)
    assert wp_blocks.TOC_TITLE in wp_blocks.to_blocks(LONG_POST)
    with wp_blocks.toc_for(False):
        assert wp_blocks.TOC_TITLE not in wp_blocks.to_blocks(LONG_POST)
    with wp_blocks.toc_for(True):
        assert wp_blocks.TOC_TITLE in wp_blocks.to_blocks(LONG_POST)
    monkeypatch.setenv("WP_TOC", "false")
    with wp_blocks.toc_for(True):
        assert wp_blocks.TOC_TITLE not in wp_blocks.to_blocks(LONG_POST), "WP_TOC=false still wins"


def test_the_layout_is_read_from_the_registry():
    row = {"client_id": "CL-0001", "name": "Bakshi", "website_url": "https://bakshiandassociates.com"}
    c = Client.from_row(row)
    assert c.show_toc is True and c.hidden_graphics == ()
    c = Client.from_row({**row, "show_toc": False, "hidden_graphics": ["checklist", "pie", "flow"]})
    assert c.show_toc is False and c.hidden_graphics == ("checklist", "flow")
