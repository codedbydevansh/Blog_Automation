import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import content_generator as cg  # noqa: E402
import seo  # noqa: E402
from content_evaluator import (  # noqa: E402
    ArticleView,
    ContentRequest,
    check_contextual_links,
    check_keyword_placement,
    check_seo_meta,
)
from content_generator import ContentPackage  # noqa: E402
from wp_publisher import media_filename, sanitize_post_html  # noqa: E402

SITE = "https://blog.example.com"


def _pkg(**kw) -> ContentPackage:
    base: dict[str, object] = dict(
        blog_title="AI Code Review Guide: 7 Checks Before You Merge",
        seo_title="AI Code Review Guide: 7 Checks Before You Merge",
        meta_description="Use this AI code review checklist to catch race conditions, weak error handling and "
        "hidden debt before AI-written code reaches production.",
        estimated_ai_cost="$0",
        blog_html="<p>x</p>",
        linkedin_post="l",
        x_post="x",
        instagram_caption="i",
        slug="ai-code-review-guide-7-checks-merge",
    )
    base.update(kw)
    return ContentPackage.model_validate(base)


def test_slug_is_lowercase_hyphenated_without_stop_words_or_repeats():
    assert seo.make_slug("Why You Should NOT Use AI in 2027: The AI Reality Check") == "not-use-ai-reality-check"
    # A year or filler never goes into the URL, and slugs stay at 5 words (Bakshi post 1280).
    assert seo.make_slug("Contested Divorce in India: 2026 Grounds and Court Process Guide") == \
        "contested-divorce-india-grounds-court"
    assert seo.make_slug("Café & Résumé Tips for the Best CV") == "cafe-resume-tips-best-cv"
    slug = seo.make_slug("one two three four five six seven eight nine ten", max_chars=20)
    assert len(slug) <= 20 and not slug.endswith("-")


def test_slug_budget_keeps_full_url_under_115_chars():
    site = "https://" + "a" * 80 + ".com"
    budget = seo.slug_budget(site)
    assert len(site) + 1 + budget + 1 <= seo.URL_MAX_CHARS or budget == 20


def test_media_filename_starts_with_keywords_and_has_no_underscores():
    name = media_filename("req_94b5f9617839", "image/jpeg", "abcdef123456", "AI Code Review Guide")
    # Keywords only (filler such as "guide" dropped); the request marker rides in the upload's description.
    assert name == "ai-code-review.jpg"
    assert "_" not in name


def test_keyword_must_lead_the_title():
    assert seo.keyword_in_first_words("AI code review", "AI Code Review Guide for 2027")
    assert seo.keyword_in_first_words("AI code review", "The Complete AI Code Review Guide")
    assert not seo.keyword_in_first_words("AI code review", "Why Every Team Needs a Better Process for AI Code Review")


def test_seo_meta_passes_a_compliant_package(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    res = check_seo_meta(_pkg(), ContentRequest("t", "a", "t", keywords="AI code review"))
    assert res.score >= 90, res.issues


def test_seo_meta_flags_long_title_missing_keyword_and_long_meta(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    pkg = _pkg(
        blog_title="Why Every Engineering Team Should Rethink How It Handles AI Code Review Today",
        meta_description="x" * 170,
    )
    res = check_seo_meta(pkg, ContentRequest("t", "a", "t", keywords="AI code review"))
    text = " ".join(res.issues)
    assert "max 65" in text and "start with the focus keyword" in text and "Meta description is 170" in text
    assert res.score <= 50


def _article(links_html: str) -> str:
    return (
        f"<p>AI code review starts here. {links_html}</p>"
        "<h2>AI code review basics</h2><p>Some body text about reviewing code.</p>"
        "<h2>Checklist</h2><p>More text and the closing AI code review takeaway.</p>"
    )


def test_links_check_counts_internal_external_and_anchor_quality(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    req = ContentRequest("t", "a", "t", keywords="AI code review",
                         internal_links=(("Post A", f"{SITE}/a/"), ("Post B", f"{SITE}/b/")))
    good = _article(
        f'See <a href="{SITE}/a/">testing legacy services</a>.</p><p>Also <a href="{SITE}/b/">merge request etiquette</a>'
        ' and <a href="https://owasp.org/">OWASP secure coding guidance</a>.'
    )
    res = check_contextual_links(ArticleView.from_html(good), _pkg(blog_html=good), req)
    assert res.score == 100, res.issues

    bad = _article('<a href="https://x.org/1">click here</a> <a href="https://x.org/2">click here</a>')
    res = check_contextual_links(ArticleView.from_html(bad), _pkg(blog_html=bad), req)
    joined = " ".join(res.issues)
    assert "Generic anchor" in joined and "internal link" in joined and "Same anchor text" in joined
    assert res.score < 50


def test_keyword_placement_checks_first_100_and_last_50_words_and_variations():
    filler = " ".join(["word"] * 120)
    html = f"<p>{filler}</p><h2>Section</h2><p>{filler}</p>"
    pkg = _pkg(blog_html=html, lsi_keywords=["code audit", "peer review"])
    res = check_keyword_placement(ArticleView.from_html(html), pkg, ContentRequest("t", "a", "t", keywords="AI code review"))
    joined = " ".join(res.issues)
    assert "first 100 words" in joined and "last 50 words" in joined
    assert "keyword variation" in joined


def test_finalize_links_drops_invented_internal_links_only(monkeypatch):
    monkeypatch.setenv("WP_SITE_URL", SITE)
    html = (
        f'<p><a href="{SITE}/real/">real post</a> <a href="{SITE}/made-up/">made up</a> '
        '<a href="https://owasp.org/">trusted source</a></p>'
    )
    out = cg.finalize_links(html, [{"title": "Real", "url": f"{SITE}/real"}])
    assert f'href="{SITE}/real/"' in out and "https://owasp.org/" in out
    assert "made-up" not in out and "made up" in out  # link gone, words stay


def test_human_voice_flags_stock_phrases_and_flat_rhythm():
    from content_evaluator import check_human_voice

    robotic = "".join(
        "<p>In today's fast-paced world, teams must delve into the code review process carefully. "
        "Furthermore, the team should review the code with great care always. Moreover, the review process "
        "should be followed by every engineer daily. Additionally, it is important to note that review matters.</p>"
        for _ in range(8)
    )
    res = check_human_voice(ArticleView.from_html(robotic))
    joined = " ".join(res.issues)
    assert "Stock AI phrasing" in joined and "stiff transitions" in joined and "directly" in joined
    assert res.score < 50

    human = (
        "<p>You've merged AI code that looked fine. I have too.</p>"
        "<p>Here's the problem: it passed review because nobody really read it, and three weeks later a race "
        "condition in the checkout service corrupted twelve orders before anyone noticed what was going on.</p>"
        "<p>So what do you do?</p>"
        "<p>Start small. Pick the one service you'd hate to debug at 2 a.m. and read every AI-written line in it "
        "before it ships, out loud if you have to. It's slower. It's also the only way you'll keep the skills "
        "that let you fix it when it breaks.</p>"
        "<p>Don't ban the tools.</p>"
    )
    assert check_human_voice(ArticleView.from_html(human)).score >= 90


def test_internal_links_are_followed_external_are_nofollow():
    html = '<p><a href="https://blog.example.com/a/">ours</a> <a href="https://owasp.org/">theirs</a></p>'
    out = sanitize_post_html(html, site_host="blog.example.com")
    assert '<a href="https://blog.example.com/a/">' in out
    assert 'href="https://owasp.org/" rel="noopener noreferrer nofollow"' in out


def test_prompt_rules_list_internal_candidates():
    rules = cg.blog_seo_rules("AI code review, code audit", "topic", [{"title": "Post A", "url": f"{SITE}/a/"}])
    assert '"AI code review"' in rules and f"{SITE}/a/" in rules and "65 characters" in rules


def test_unmet_seo_rule_fails_the_gate_and_drives_revision(monkeypatch):
    from content_evaluator import evaluate_content

    monkeypatch.setenv("WP_SITE_URL", SITE)
    html = "<p>Some intro without the phrase.</p><h2>One</h2><p>Body.</p><h2>Two</h2><p>End.</p>"
    report = evaluate_content(_pkg(blog_html=html), ContentRequest("t", "a", "t", keywords="AI code review"), judge=None)
    assert report.seo_failures() and not report.passed
    assert any("SEO standard not met" in r for r in report.failure_reasons)
    assert report.feedback_for("blog")[0].startswith("[SEO standard] Not met:")


def test_required_links_shrinks_when_site_has_no_related_posts():
    assert seo.required_links(0) == 1
    assert seo.required_links(1) == 2
    assert seo.required_links(5) == 3


def test_related_terms_ignore_generic_words():
    assert seo.topic_terms("Why You Should Not Blindly Trust AI-Generated Code in 2027") == {
        "blindly", "trust", "ai", "generated", "code"
    }
    assert not seo.topic_terms("Email Marketing Tips") & seo.topic_terms("AI-Generated Code Guide")


def test_meta_cut_never_ends_mid_phrase():
    meta = ("AI-generated code can look right and still be wrong. Learn why blind trust fails, with real "
            "examples and fixes for developers and engineering leads in 2027.")
    out = cg._cut(meta, 155)
    assert len(out) <= 155 and not out.endswith(" in")


def test_slug_drops_apostrophes():
    assert seo.make_slug("Why You Shouldn't Trust It") == "shouldnt-trust"


def test_autofix_puts_keyword_in_one_h2_and_title_front():
    from content_evaluator import ContentRequest
    from content_generator import ContentPackage
    import seo_autofix

    html = (
        "<p>Intro.</p><h2>The Starting Point: Four Thousand Monthly Visits and a Problem Nobody Could Name</h2>"
        "<p>a</p><h2>The Audit That Changed Everything: Dead Pages</h2><p>b</p>"
        "<h2>Frequently asked questions</h2><h2>Next steps</h2>"
    )
    pkg = ContentPackage(
        blog_title="How a Local Brand Grew", seo_title="s", meta_description="m", estimated_ai_cost="",
        linkedin_post="l", x_post="x", instagram_caption="i", blog_html=html,
    )
    fixed, changes = seo_autofix.autofix(pkg, ContentRequest("t", "a", "t", keywords="traffic case study"))
    assert "<h2>Traffic Case Study: Dead Pages</h2>" in fixed.blog_html  # shortest fitting content H2
    assert "Frequently asked questions" in fixed.blog_html and "Starting Point" in fixed.blog_html
    assert fixed.blog_title == "Traffic Case Study: How a Local Brand Grew" and len(changes) == 2
    again, more = seo_autofix.autofix(fixed, ContentRequest("t", "a", "t", keywords="traffic case study"))
    assert more == [] and again == fixed  # idempotent


def test_autofix_leaves_titles_it_cannot_fit():
    import seo_autofix

    long_title = "A Very Long Title About Many Different Things That Already Uses Ten Words"
    assert seo_autofix.keyword_title(long_title, "traffic case study") is None
    assert seo_autofix.keyword_title("Traffic Case Study: Local Win", "traffic case study") is None


def test_ai_cadence_patterns_are_caught_and_plain_prose_is_not():
    import style

    machine = [
        "The brand grew by deleting pages, not publishing them. The lesson: less is more.",
        "It's not a signal to change strategy. It's a signal to keep going.",
        "Twelve pages. That's it. Not 120.",
        "Rankings rose. Not because of new content, but because crawl budget was freed.",
        "A brand with 68% branded traffic doesn't have a content problem. It has a discovery problem.",
    ]
    kinds = {k for k, _ in style.ai_patterns(machine)}
    assert len(style.ai_patterns(machine)) >= 6
    assert {"'X, not Y' contrast", "'It's not X. It's Y.' pair", "run of short fragments"} <= kinds
    plain = [
        "After the redirects settled, the surviving pages started ranking higher, mostly because internal links "
        "were no longer spread across 128 thin pages.",
        "If your site is smaller, you'll usually see the change sooner. It depends on how competitive your niche is.",
        "Don't delete pages that still earn backlinks; redirect them to the closest match instead.",
    ]
    assert style.ai_patterns(plain) == []


def test_checklist_fails_on_too_many_ai_patterns():
    from content_evaluator import ArticleView, ContentRequest, seo_checklist
    from content_generator import ContentPackage

    body = "".join(f"<p>Growth came from cutting page {i}, not adding page {i}.</p>" for i in range(5))
    pkg = ContentPackage(blog_title="t", seo_title="s", meta_description="m", estimated_ai_cost="",
                         linkedin_post="l", x_post="x", instagram_caption="i", blog_html=body)
    line = next(l for l in seo_checklist(ArticleView.from_html(body), pkg, ContentRequest("t", "a", "t", keywords="k"))
                if " · AI patterns · " in l)
    assert line.startswith("FAIL") and "Rewrite each one plainly" in line and "not adding page 0" in line


def test_humanizer_rewrites_only_flagged_sentences_and_rejects_bad_rewrites():
    import json
    import humanizer

    html = (
        "<h2>Why headlines fail</h2>"
        "<p>You publish a post, views trickle in, and then nothing. Specificity is what makes a promise believable.</p>"
        "<p>Readers skim on phones, in feeds, in inboxes.</p>"
        "<p>The brand grew by deleting pages, not publishing them, with headline writing for creators.</p>"
    )

    def fake_ask(items_json, keyword):
        items = json.loads(items_json)
        out = []
        for it in items:
            s = it["sentence"]
            if s.startswith("Specificity"):
                new = "When you name the exact result, readers believe you'll deliver it."
            elif s.startswith("Readers skim"):
                new = "Most people read your headline on a phone while scrolling 12 other posts."  # new number
            else:
                new = "Deleting weak pages helped the brand grow more than publishing did."  # drops the keyword
            out.append({"id": it["id"], "rewrite": new})
        return json.dumps({"rewrites": out})

    new_html, changes = humanizer.humanize_html(html, "headline writing for creators", ask=fake_ask)
    assert "When you name the exact result, readers believe you&#x27;ll deliver it." in new_html or \
        "When you name the exact result, readers believe you'll deliver it." in new_html
    assert "You publish a post, views trickle in, and then nothing." in new_html  # untouched
    assert "Readers skim on phones, in feeds, in inboxes." in new_html            # rejected: invented number
    assert "not publishing them" in new_html                                      # rejected: lost the keyword
    assert len(changes) == 1 and "<h2>Why headlines fail</h2>" in new_html


def test_humanizer_survives_a_broken_model_reply():
    import humanizer

    html = "<p>Specificity is what makes a promise believable.</p>"
    assert humanizer.humanize_html(html, "", ask=lambda *a: "not json") == (html, [])


def test_contractions_only_in_running_text():
    import humanizer

    html = ('<h2>It is not a plan</h2><p>You are <strong>sure</strong> it does not work. '
            'Keep "it is not" quoted, <code>do not</code> touch code. That is, as it is.</p><li>You will see it.</li>')
    out = humanizer.contract_html(html)
    assert "<h2>It is not a plan</h2>" in out and "You're <strong>sure</strong> it doesn't work." in out
    assert '"it is not"' in out and "<code>do not</code>" in out and "That is, as it is." in out
    assert "<li>You'll see it.</li>" in out


def test_round3_patterns_from_detector_screenshots():
    import style

    machine = [
        "The table below compares the employee playbook with the founder barbell.",
        "Picture one stock you can't sell and can't diversify.",
        "Treating it as a retirement plan is the most common founder mistake.",
        "Its job is to remove the fear that forces bad decisions during downturns.",
        "The match quietly sets the ceiling on what they put away.",
        "That's not free money, it's a transfer from company reserves.",
        "The honest framing: equity is a call option.",
    ]
    assert all(style.ai_patterns([m]) for m in machine)
    human = [
        "Your income arrives in lumps.",
        "Founders with high cash flow years get a lot of mileage out of the mega backdoor Roth.",
        "If the company isn't profitable yet, it's fine to wait a quarter.",
        "Routing that money off the top keeps lifestyle creep from eating your retirement.",
    ]
    assert style.ai_patterns(human) == []


def test_round4_patterns_meta_intro_label_lists_and_superlatives():
    import style

    for s in [
        "This post explains what financial independence for founders means.",
        "Side by side, the table shows how they stack up on the criteria that matter most.",
        "Secondary sales are the fastest way to put cash in your pocket.",
        "A full exit pays the most, but you control it the least.",
        "You're not independent no matter what the cap table says.",
    ]:
        assert style.ai_patterns([s]), s
    items = [f"Item {n} label: do thing {n} today." for n in range(5)]
    assert [k for k, _ in style.ai_patterns(items)].count("'Label: explanation' list template") == 3
    assert style.ai_patterns(["Target 24 to 36 months of personal burn in liquid assets as your liquidity floor."]) == []


def test_voice_pass_keeps_links_numbers_and_keyword():
    import json as _json
    import humanizer

    html = ('<h2>Runway</h2><p>Your personal runway is the number of months your household can survive '
            'without income, and <a href="https://x.com/r">a runway calculator</a> helps you find 12 months '
            'for financial independence quickly.</p><p>Short one.</p>')

    def ask(items_json, keyword):
        items = _json.loads(items_json)
        assert len(items) == 1 and "[L1]" in items[0]["paragraph"]
        return _json.dumps({"rewrites": [{"id": items[0]["id"], "rewrite":
            "Count the months your household could last with zero income from the company. "
            "Most people aim for 12 months, and [L1] makes that quick, which is the first real step "
            "toward financial independence for anyone running a startup."}]})

    out, changes = humanizer.voice_html(html, "financial independence", ask=ask)
    assert changes and '<a href="https://x.com/r">a runway calculator</a>' in out
    assert "Count the months" in out and "<p>Short one.</p>" in out


def test_voice_pass_rejects_invented_numbers_and_lost_links():
    import json as _json
    import humanizer

    html = ('<p>Keep twelve months of essential spending in cash before you cut your salary, and check '
            '<a href="https://x.com/r">the calculator</a> once a quarter so the target stays current.</p>')
    bad = [
        "Keep 12 months of spending in cash before you cut your salary, and check [L1] every quarter so it stays right.",
        "Keep twelve months of essential spending in cash before you cut your salary and revisit the target each quarter.",
    ]
    for rewrite in bad:
        def ask(items_json, keyword, rewrite=rewrite):
            return _json.dumps({"rewrites": [{"id": 0, "rewrite": rewrite}]})
        out, changes = humanizer.voice_html(html, "", ask=ask)
        assert out == html and not changes


def test_voice_pass_rejects_flatter_rhythm():
    import json as _json
    import humanizer

    html = ('<p>Cash first. Before you cut your own salary, put enough money aside to cover the household for '
            'a long stretch without any income at all from the business. Then check it again each quarter.</p>')
    flat = ("Put cash aside before you cut salary. Cover the household for a long time. "
            "Check the amount again every quarter. Keep the business income out of it.")

    def ask(items_json, keyword):
        return _json.dumps({"rewrites": [{"id": 0, "rewrite": flat}]})

    out, changes = humanizer.voice_html(html, "", ask=ask)
    assert out == html and not changes


def test_round5_patterns_echo_enumeration_connectives_and_contraction_guard():
    import style

    paras = [
        "Three conditions must hold. First, two years of runway. Second, a diversified base. Third, one outside income.",
        "Seeing the gap clearly beats pretending it isn't there.",
        "The number you find is the number you can fix.",
        "That false sense of security is the real cost of waiting.",
        "Here's the math and the sequence.",
        "Skipping salary. Instead, set a salary you can live on.",
        "Lifestyle creep. Instead, raise spending only after the runway mark.",
        "Holding it all inside. Instead, move savings outside the company.",
    ]
    kinds = [k for k, _ in style.ai_patterns(paras)]
    assert any("enumeration" in k for k in kinds)
    assert kinds.count("one-line slogan") >= 2
    assert any("back-reference" in k for k in kinds)
    assert any("reveal" in k for k in kinds)
    assert any("template" in k for k in kinds)
    human = ["If you spend $5,000 a month, keep about $60,000 in a savings account you can reach in two days.",
             "I'd check the number again after every funding round, because salaries usually move then."]
    assert style.ai_patterns(human) == []
    assert style.contract("a plan from where you are today") == "a plan from where you are today"
    assert style.contract("where you are headed") == "where you're headed"


def test_semicolon_antithesis_and_look_like_this_lead_in():
    import style

    kinds = [k for k, _ in style.ai_patterns(["That's not a plan; it's a hope.",
                                               "One founder's numbers before and after look like this."])]
    assert len(kinds) == 2


def test_rewriter_reply_parsing_and_model_list(monkeypatch):
    import humanizer

    reply = 'Sure!\n```json\n{"rewrites": [{"id": 0, "rewrite": "Keep a year of cash."}]}\n```'
    assert humanizer.SentenceRewrites.model_validate_json(humanizer._json_text(reply)).rewrites[0].id == 0
    monkeypatch.delenv("HUMANIZER_MODELS", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "deepseek/deepseek-v4.1-flash-1017")
    assert humanizer.rewrite_models() == ["deepseek/deepseek-v4.1-flash-1017"]
    monkeypatch.setenv("HUMANIZER_MODELS", "a/one, b/two")
    assert humanizer.rewrite_models() == ["a/one", "b/two"]


def _long_article(opening, closing):
    filler = " ".join(["Teams compare tools, costs and support before they commit to anything."] * 12)
    return (f"<p>{opening}</p><h2>Costs</h2><p>{filler}</p><h2>Support</h2><p>{filler}</p>"
            f"<h2>Next steps</h2><p>{closing}</p>")


def test_keyword_is_worked_into_the_opening_and_closing_paragraphs():
    # Audit row 96: "Keyword prominence" failed on both ends and nothing repaired it.
    import seo_autofix

    kw = "custom crm"
    opening = 'Picking software is hard for a small firm with <a href="https://x.example/a">12 staff</a>.'
    closing = "Book a call and we will walk you through the choice."
    html = _long_article(opening, closing)
    assert seo_autofix.prominence(html, kw) == (False, False)

    def ask(inner, keyword, where):
        if where == "opening":
            return inner.replace("Picking software", "Picking a custom CRM")
        return "Book a call about a custom CRM and we will walk you through the choice."

    out, changes = seo_autofix.keyword_prominence(html, kw, ask)
    assert seo_autofix.prominence(out, kw) == (True, True) and len(changes) == 2
    assert 'href="https://x.example/a"' in out and "12 staff" in out


def test_a_keyword_rewrite_that_drops_a_link_or_adds_a_figure_is_not_kept():
    import seo_autofix

    kw = "custom crm"
    html = _long_article('Picking software is hard for <a href="https://x.example/a">small firms</a>.',
                         "Book a call and we will walk you through it.")
    answers = {"opening": "Picking a custom CRM is hard for small firms.",            # link dropped
               "closing": "Book a call: 87% of firms pick a custom CRM within a week."}  # new figure
    out, changes = seo_autofix.keyword_prominence(html, kw, lambda inner, k, where: answers[where])
    assert out == html and changes == []


def test_the_keyword_rewrite_is_off_when_switched_off(monkeypatch):
    import seo_autofix

    monkeypatch.setenv("SEO_KEYWORD_REWRITE", "false")
    html = _long_article("Picking software is hard.", "Book a call.")
    assert seo_autofix.keyword_prominence(html, "custom crm") == (html, [])
