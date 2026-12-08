import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from wp_blocks import to_blocks  # noqa: E402

IMG = "https://blog.example.com/wp-content/uploads/a.png"


def test_core_elements_become_blocks():
    html = (
        "<p>Intro with <strong>bold</strong>.</p>\n<h2>Section</h2><h3>Sub</h3>"
        "<ul><li>one</li><li>two</li></ul><ol><li>first</li></ol>"
        "<table>\n <thead>\n  <tr><th scope=\"col\">A</th></tr>\n </thead>\n <tbody><tr><td>x y</td></tr></tbody></table>"
        f'<figure><img src="{IMG}" alt="Four steps" width="1200" height="840" loading="lazy" />'
        "<figcaption>Cap</figcaption></figure>"
    )
    out = to_blocks(html)
    assert "<!-- wp:paragraph -->\n<p>Intro with <strong>bold</strong>.</p>\n<!-- /wp:paragraph -->" in out
    assert '<!-- wp:heading -->\n<h2 class="wp-block-heading">Section</h2>' in out
    assert '<!-- wp:heading {"level":3} -->\n<h3 class="wp-block-heading">Sub</h3>' in out
    assert '<ul class="wp-block-list"><!-- wp:list-item -->\n<li>one</li>' in out
    assert '<!-- wp:list {"ordered":true} -->\n<ol class="wp-block-list">' in out
    assert (
        '<figure class="wp-block-table"><table class="has-fixed-layout"><thead><tr><th scope="col">A</th></tr>'
        "</thead><tbody><tr><td>x y</td></tr></tbody></table></figure>"
    ) in out
    assert (
        f'<figure class="wp-block-image size-full"><img src="{IMG}" alt="Four steps"/>'
        '<figcaption class="wp-element-caption">Cap</figcaption></figure>'
    ) in out


def test_unsupported_markup_is_kept_as_classic_content():
    nested = "<ul><li>a<ul><li>b</li></ul></li></ul>"
    quote = "<blockquote><p>q</p></blockquote>"
    out = to_blocks(f"<p>x</p>{nested}{quote}")
    assert nested in out and quote in out and out.count("<!-- wp:") == 1


def test_already_block_markup_and_empty_input_are_untouched():
    done = "<!-- wp:paragraph -->\n<p>x</p>\n<!-- /wp:paragraph -->"
    assert to_blocks(done) == done
    assert to_blocks("  ") == "  "
    assert "<p>" not in to_blocks("<p></p>")


def test_blog_structure_needs_takeaways_and_lists():
    from content_evaluator import ArticleView, blog_structure

    lists = "<ul><li>a</li></ul>" * 3
    good = f"<p>Problem.</p><p><strong>Key takeaways</strong></p>{lists}<h2>One</h2><p>x</p><h2>Two</h2>"
    story = "<p>Once upon a deploy.</p><h2>One</h2><p>x</p><h2>Two</h2><p>y</p>"
    late = f"<p>Intro.</p><h2>One</h2><h2>Two</h2><p>Key takeaways</p>{lists}"
    assert blog_structure(ArticleView.from_html(good))[0]
    assert not blog_structure(ArticleView.from_html(story))[0]
    assert not blog_structure(ArticleView.from_html(late))[0]
