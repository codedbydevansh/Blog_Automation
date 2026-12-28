"""What the audit of one generation log showed (Bakshi, "Property Documents Checklist", 2026-12-23)."""
import json
from array import array
from datetime import date
from types import SimpleNamespace

import pytest
from test_cannibalization import HOST, fake_vectors
from test_legal_authorities import AUTHORITIES, CURRENT, SetSearch, _cfg, _h

import cannibalization as can
import content_evaluator as ce
import content_generator as cg
import content_index as ci
import embeddings
import fact_check as fc
import humanizer
import legal_checks
import research
import seo_autofix
import seo_store
import style
import visuals as vis
from content_generator import ContentPackage
from topic_planner import KnownTopic


def _pkg(html="<p>x</p>", **k):
    return ContentPackage(**{"blog_title": "Property papers", "seo_title": "T", "meta_description": "M", "estimated_ai_cost": "", "blog_html": html,
                             "linkedin_post": "", "x_post": "", "instagram_caption": "", **k})


# -- 1. a topic on hold came back in other words -------------------------------------------------
@pytest.fixture
def scored(monkeypatch):
    monkeypatch.setenv("SEO_CANNIBALIZATION_ENABLED", "true")
    monkeypatch.setattr(embeddings, "embed", fake_vectors)
    monkeypatch.setattr(ci, "sync_site", lambda *a, **k: None)

    def guard(score):
        monkeypatch.setattr(embeddings, "similarity", lambda a, b: score)
        return can.Guard(f"https://{HOST}", [KnownTopic("Property Title Verification in Faridabad", "property title verification", "plan", "tp_1")])
    return guard


def test_a_topic_on_hold_stays_on_hold_in_other_words(scored):
    first, second = "Property Documents Checklist: 2026 Guide for Buyers", "Property Documents Checklist: 2026 Title Verification Guide"
    assert scored(0.84).check(first, "property documents checklist", "", {}).action == can.REVIEW
    d = scored(0.70).check(second, "property documents checklist", "what to collect", {})
    assert d.action == can.REVIEW and "waits for a decision" in d.reason and first in d.reason
    with seo_store.db() as con:
        assert [tuple(r) for r in con.execute("SELECT title, state FROM topic_reviews")] == [(first, "held")]


@pytest.mark.parametrize(("answer", "action"), [("approved", can.ALLOW), ("dropped", can.BLOCK)])
def test_a_persons_answer_counts_whatever_the_score(scored, answer, action):
    scored(0.84).check("Property Documents", "property documents checklist", "", {})
    with seo_store.db() as con:
        rid = con.execute("SELECT id FROM topic_reviews").fetchone()[0]
    can.decide_review(rid, answer, "Asha (1)")
    assert scored(0.10).check("Property Documents", "property documents checklist", "", {}).action == action


def test_new_ideas_are_compared_with_topics_on_hold(scored):
    scored(0.84).check("Property Documents", "property documents checklist", "", {})
    d = scored(0.90).check("Papers for a House Purchase", "house purchase papers", "", {})
    assert d.action == can.BLOCK and any(c.status == "held" for c in d.conflicts)


def test_a_sentence_about_the_reader_does_not_lower_the_score(monkeypatch):
    monkeypatch.setattr(embeddings, "embed", lambda ts: [array("f", [0.73 if "searcher" in t else 0.77]) for t in ts])
    monkeypatch.setattr(ci, "vectors", lambda host, rows: {r.ref: array("f", [1.0]) for r in rows})
    monkeypatch.setattr(embeddings, "similarity", lambda a, b: a[0])
    planned = ci.Item(HOST, "plan:1", "plan", "A planned topic", focus_keyword="q", status="planned")
    assert can.decide("B", "z", "the searcher wants a list", [planned]).action == can.REVIEW


# -- 2. a law firm's property topic was "ordinary" --------------------------------------------------
TOPIC = "Property Documents Checklist: 2026 Title Verification Guide"


@pytest.mark.parametrize("topic", [TOPIC, "Sale deed registration steps", "Encumbrance certificate explained", "Agreement to sell format", "Mutation of property in Haryana"])
def test_property_papers_are_a_legal_topic(topic):
    assert "legal" in research.classify_topic(topic, research.load_config())


def test_every_topic_of_a_law_firm_is_legal_and_a_vendor_to_law_firms_is_not():
    cfg = research.load_config()
    assert "legal" in research.classify_topic("Checklist before you sign up", cfg, "Law firm in Faridabad")
    assert "legal" in research.classify_topic("Checklist before you sign up", cfg, "Full-service legal practice (family, criminal, property)")
    for niche in ("Custom software for law firms", "Website security scanner", "Legal tech software", "Digital marketing for clinics", ""):
        assert research.classify_topic("Checklist before you sign up", cfg, niche) == [], niche


@pytest.mark.parametrize("topic", ["How to choose a CRM", "Next.js vs Remix", "Tenant isolation in PostgreSQL", "Software deed of maintenance checklist", "Inheritance in Java", "Succession planning software"])
def test_ordinary_topics_stay_ordinary(topic):
    assert research.classify_topic(topic, research.load_config()) == []


def test_the_run_passes_the_clients_trade_to_research(monkeypatch):
    import runner

    seen = {}
    monkeypatch.setattr(research, "research_topic", lambda *a, **k: seen.update(k) or SimpleNamespace(summary_line=lambda: "", to_dict=dict, save=lambda *a, **k: ""))
    token = runner._writing_for.set(SimpleNamespace(client_id="CL-0001", niche="Law firm", brand_tone="", target_audience=""))
    try:
        runner._research(SimpleNamespace(row=1, title="T", keywords=["k"], plan_id=""))
    except Exception:  # noqa: BLE001, S110 - only the call matters here
        pass
    finally:
        runner._writing_for.reset(token)
    assert seen.get("niche") == "Law firm"


def test_the_trade_comes_from_the_researched_profile_and_then_the_name(monkeypatch):
    """The panel's niche field is empty for every client: a rule on it alone would never work."""
    import runner

    class Registry:
        def get_site_profile(self, client_id):
            return {"profile": {"niche": "Full-service law firm"}} if client_id == "CL-0001" else None

    monkeypatch.setattr(runner, "ClientRegistry", Registry)
    name = "Bakshi & Associates - Law Firm in Faridabad"
    assert runner.client_trade(SimpleNamespace(client_id="CL-0001", niche="", name=name)) == "Full-service law firm"
    assert runner.client_trade(SimpleNamespace(client_id="CL-0002", niche="", name=name)) == name
    assert runner.client_trade(SimpleNamespace(client_id="CL-0001", niche="Set by hand", name=name)) == "Set by hand"
    assert runner.client_trade(None) == ""
    assert "legal" in research.classify_topic("Checklist", research.load_config(), name)

    def down(self, client_id):
        raise runner.RegistryError("down")
    monkeypatch.setattr(Registry, "get_site_profile", down)
    assert runner.client_trade(SimpleNamespace(client_id="CL-0001", niche="", name=name)) == name


def test_the_reader_of_pages_is_told_where_the_readers_are():
    asked = []
    research.extract_facts("t", "title", "x" * 400, lambda s, u, j: asked.append(u) or '{"facts": []}', 5, "india")
    research.extract_facts("t", "title", "x" * 400, lambda s, u, j: asked.append(u) or '{"facts": []}', 5)
    assert "The readers are in India" in asked[0] and "readers" not in asked[1]


# -- 3. sources about another country ------------------------------------------------------------------
@pytest.mark.parametrize(("title", "url", "text", "sensitive", "foreign"), [
    ("How to Verify Land in Kenya: Complete Checklist 2026", "https://a.com/x", "Buying land in Kenya. " * 5, False, True),
    ("Due diligence for Bali property", "https://a.com/bali-indonesia", "Indonesia law. " * 5, False, False),
    ("Property Documentation Report", "https://a.gov/x", "A homeowner in North Carolina, United States. The United States closing disclosure.", True, True),
    ("Property Documentation Report", "https://a.gov/x", "A homeowner in North Carolina, United States. In India the sale deed is registered.", True, False),
    ("NRI guide: buying in India from the United States", "https://a.com/x", "India", True, False),
    ("RERA rules", "https://haryanarera.gov.in/x", "Registration of projects in Haryana.", True, False),
])
def test_a_page_about_another_country_is_no_source(title, url, text, sensitive, foreign):
    assert bool(research.other_country(title, url, text, "india", TOPIC, sensitive)) is foreign


def test_a_topic_about_that_country_keeps_its_pages():
    assert research.other_country("How to verify land in Kenya", "https://a.com", "Kenya " * 5, "india", "Buying land in Kenya from India", False) == ""


def test_the_foreign_page_is_dropped_with_its_reason():
    from test_research import LONG, TODAY, FakeSearch, _hit, quoting_ask

    hits = [{**_hit(f"https://site{i}.in/a", published="2026-11-01")} for i in range(4)] + [
        {**_hit("https://propertybyfridah.com/x", published="2026-11-01", raw="Land in Kenya. " + LONG), "title": "How to Verify Land in Kenya"}]
    pack = research.research_topic("Office chairs checklist", cfg=_cfg(), provider=FakeSearch(hits), ask=quoting_ask, fetch=lambda u: None, today=TODAY)
    assert {d["reason"] for d in pack.dropped if "fridah" in d["url"]} == {"about another country (Kenya)"}
    assert not [s for s in pack.sources if "fridah" in s.url]


def test_searches_prefer_the_readers_country():
    """The search service can, but nobody had set the country."""
    assert research.load_config().country == "india"


# -- 4. the Act's own text --------------------------------------------------------------------------------
SECTION = ("[Cites\n0, Cited by10989] \\[Entire Act]\nUnion of India - Section\nSection 55 in The Transfer of Property Act, 1882\n"
           "55. Rights and liabilities of buyer and seller. The seller is bound to disclose to the buyer any material defect in the property.")


class ActSearch(SetSearch):
    def search(self, query, *, include_domains, max_results, start_date=None):
        if query.startswith("Section 55 in "):
            self.calls.append({"query": query, "include": include_domains, "start_date": start_date})
            return [research.SearchHit(**{**_h(f"https://indiankanoon.org/doc/{n}", t, raw=SECTION), "query": query}) for n, t in (
                (1, "Section 55 in The Transfer of Property Act, 1882"), (2, "Section 5 in The Transfer of Property Act, 1882"), (3, "Section 55 in The Delhi Rent Act, 1995"))]
        return super().search(query, include_domains=include_domains, max_results=max_results, start_date=start_date)


def _ask(system, user, schema):
    if system == research.LEGAL_PLAN_SYSTEM:
        return json.dumps({"statutes": [{"act": "Transfer of Property Act, 1882", "section": "55"}], "cases": []})
    quote = "any material defect in the property" if "material defect" in user else "the cooling-off period" if "cooling-off" in user else "The consent must continue"
    return json.dumps({"facts": [{"fact": "A fact.", "quote": quote}]})


def test_the_section_itself_is_the_first_source():
    pack = research.research_topic(TOPIC, [], cfg=_cfg(), provider=ActSearch(AUTHORITIES, CURRENT), ask=_ask, fetch=lambda u: None, today=date(2026, 12, 21))
    assert pack.sources[0].url.endswith("/doc/1") and (pack.sources[0].authority, pack.sources[0].issuer) == ("statute", "The Transfer of Property Act, 1882")
    assert not [s for s in pack.sources if s.url.endswith(("/doc/2", "/doc/3"))]


@pytest.mark.parametrize(("query", "title", "same"), [
    ("Section 80 in The Code of Civil Procedure, 1908", "Section 80 in The Code of Civil Procedure, 1908", True),
    ("Section 17 in The Registration Act, 1908", "Section 17 in The Registration Act, 1908 - Indian Kanoon", True),
    ("Section 13 in The Hindu Marriage Act, 1955", "Section 13B in The Hindu Marriage Act, 1955", False),
    ("Section 17 in The Registration Act, 1908", "A vs B on 1 May, 2020", False)])
def test_only_the_searched_section_is_taken(query, title, same):
    assert research.is_section(research.SearchHit(**{**_h("https://indiankanoon.org/doc/1", title), "query": query})) is same


# -- 5. the source named a replaced law ---------------------------------------------------------------------
OLD = "Form 15CA or 15CB applies to certain cross-border remittances under the Income Tax Act, 1961."
# The forms were renumbered with the Act: "15CA under the 2025 Act" is wrong too (Income-tax Rules, 2026).
NEW = "Form No. 145 or 146 (formerly Form 15CA or 15CB) applies to certain cross-border remittances under the Income-tax Act, 2025, which replaced the 1961 Act."
PORTAL = "Form 15CA or 15CB for certain cross-border remittances for compliance with the Income Tax Act, 1961."


def _check(sentence, verdict, evidence=PORTAL):
    claim = {"claim": sentence, "kind": "law", "verdict": verdict, "source_id": "S1", "evidence": evidence}
    pack = {"today": "2026-12-23", "created_at": sentence + verdict, "categories": ["tax"], "sensitive": True,
            "sources": [{"id": "S1", "url": "https://p.example/a", "title": "t", "text": PORTAL, "facts": []}]}
    return fc.check_article(_pkg(f"<p>{sentence}</p>"), pack, ask=lambda *a: json.dumps({"claims": [claim]}))


def test_a_source_does_not_make_a_replaced_law_right():
    [c] = _check(OLD, "supported").claims
    assert c.verdict == "outdated" and "1 April 2026" in c.note


def test_a_source_with_the_old_law_does_not_contradict_the_new_one():
    rep = _check(NEW, "contradicted")
    assert rep.wrong() == 0 and rep.claims[0].verdict == "unsupported" and "source still names the old law" in rep.claims[0].note


def test_the_corrected_version_now_wins():
    from content_reviser import _is_better

    def report(rep):
        sec = ce.SectionResult(name="Blog", score=76)
        return ce.QualityReport(overall_score=76, threshold=75, criterion_floor=50, passed=False, status="NEEDS_REVIEW", blog=sec,
                                social=ce.SectionResult(name="Social"), social_platforms={}, fact_check=rep, failure_reasons=[])
    assert _is_better(report(_check(NEW, "contradicted")), report(_check(OLD, "supported")))


def test_other_supported_and_contradicted_claims_are_untouched():
    text = "The seller must disclose material defects."
    assert _check(text, "supported", PORTAL[:40]).claims[0].verdict == "supported"
    assert _check(text, "contradicted", PORTAL[:12]).claims[0].verdict == "contradicted"


# -- 6. a false alarm no revision could fix --------------------------------------------------------------------
@pytest.mark.parametrize(("text", "wrong"), [
    ("An encumbrance certificate should cover thirty years, and at least 13 to 15 years if a bank loan is involved.", False),
    ("Trace the title back 12 to 30 years.", False), ("Search the records for the past 13-15 years.", False),
    ("A contested divorce takes 3 to 5 years.", True), ("The court decides the suit in 2-4 years.", True)])
def test_how_far_back_a_search_goes_is_no_court_timeline(text, wrong):
    assert ("timeline_as_fact" in [f.key for f in legal_checks.check(["The family court and the civil court decide such a petition.", text])]) is wrong


# -- 7. slips of the rewriter ----------------------------------------------------------------------------------------
def test_a_label_in_a_table_is_never_rewritten(monkeypatch):
    html = "<p>Some text here.</p><table><tr><td>Chain of title from the mother deed</td><td>How ownership reached the seller</td></tr></table>"
    monkeypatch.setattr(style, "ai_patterns", lambda ps: [("repeated sentence template", "Chain of title from the mother deed")] if len(ps) > 1 else [])
    monkeypatch.setattr(humanizer, "_acceptable", lambda *a, **k: True)
    out, _ = humanizer.humanize_html(html, ask=lambda items, kw: json.dumps({"rewrites": [{"id": 0, "rewrite": "Trace the chain of title from the mother deed."}]}))
    assert out == html


TWICE = "Match one against the other in a set order before you sign anything. Match one against the other in a set order before you sign anything."


def test_a_sentence_written_twice_is_kept_once():
    assert style.stutters(TWICE)
    assert seo_autofix.without_stutters(f"<p>What the seller hands you counts as claims. {TWICE}</p>").count("Match one") == 1
    pkg, notes = seo_autofix.autofix(_pkg(f"<p>{TWICE}</p>"), ce.ContentRequest(topic="t", audience="a", tone="t"))
    assert pkg.blog_html.count("Match one") == 1 and any("twice in a row" in n for n in notes)


@pytest.mark.parametrize("html", ["<p>It gets more and more and more complex.</p>", "<p>File in the family court. The family court then lists it.</p>",
                                  "<p>Bind to <code>0.0.0.0</code>.</p>", "<pre>run the test now\nrun the test now</pre>",
                                  "<table><tr><td>10.10.10.10</td></tr></table>", "<p>You pay Rs 5. You pay Rs 5,000 later.</p>"])
def test_ordinary_repeats_stay(html):
    assert seo_autofix.without_stutters(html) == html


@pytest.mark.parametrize(("text", "n"), [("In Amardeep Singh v. Harveen Kaur the Court agreed. It waived the wait.", 2), ("Pay Rs. 500 under Sec. 5. Keep it.", 2),
                                         ("Can you appeal? No. The order is final.", 3)])
def test_an_abbreviation_ends_no_sentence(text, n):
    assert len(style._sentences(text)) == n


# -- 8. the judge saw two thirds of the article -------------------------------------------------------------------------
def test_the_judge_reads_the_whole_article():
    html = "".join(f"<p>Paragraph {i} explains one more step of the process in plain words.</p>" for i in range(400)) + "<h2>Next steps</h2><p>THE END.</p>"
    asked = {}
    ce.judge_blog(ce.ArticleView.from_html(html), _pkg(html), ce.ContentRequest(topic="t", audience="a", tone="t"), ce.QualitySettings(),
                  lambda system, user, schema, settings: asked.setdefault("user", user) and None)
    assert "THE END." in asked["user"] and "truncated" not in asked["user"]


# -- 9. the outline failed twice in a row -----------------------------------------------------------------------------------
GOOD = json.dumps({"search_intent": "how-to", "focus_keyword": "property papers", "sections": [{"h2": "A"}, {"h2": "B"}, {"h2": "C"}]})


@pytest.mark.parametrize("bad", ['{"search_intent": "how-t', json.dumps({"search_intent": "x", "focus_keyword": "", "sections": []}), None])
def test_an_unusable_outline_is_asked_for_once_more(monkeypatch, bad):
    answers = [bad, GOOD]
    monkeypatch.setattr(cg, "_ask_ollama", lambda **k: answers.pop(0))
    plan = cg._outline("m", "s", "u", {})
    assert plan is not None and plan.focus_keyword == "property papers" and answers == []


def test_two_unusable_outlines_leave_the_brief(monkeypatch):
    asked = []
    monkeypatch.setattr(cg, "_ask_ollama", lambda **k: asked.append(1) or "{}")
    assert cg._outline("m", "s", "u", {}) is None and len(asked) == 2


# -- 10. graphics that say what the article does not ------------------------------------------------------------------------------
def _graphic(kind, *items):
    return {"id": "g", "kind": kind, "title": "How long it takes", "alt_text": "x", "items": [{"label": a, "detail": b} if kind != "rating" else {"label": a, "value": b} for a, b in items]}


def test_a_timeline_may_only_show_the_articles_own_periods():
    html = "<p>Plan on two to three weeks. The records search takes a day or two.</p><p>[[visual:g]]</p>"
    made_up = _graphic("timeline", ("Days 1-2", "Tehsil"), ("Days 4-6", "RERA portal"), ("Days 6-10", "Court search"))
    own = _graphic("timeline", ("Week 1", "Tehsil"), ("Within 3 weeks", "Report"), ("Step 3", "Sign"))
    assert cg.settle_visuals(html, [made_up])[1] == []
    assert len(cg.settle_visuals(html, [own])[1]) == 1


def test_the_ais_own_scores_are_not_drawn_on_a_sensitive_topic():
    html, rating = "<p>x</p><p>[[visual:g]]</p>", _graphic("rating", ("Missing deed", 5), ("Old certificate", 3), ("No approval", 4))
    assert len(cg.settle_visuals(html, [rating])[1]) == 1
    with vis.for_topic(sensitive=True):
        out, specs = cg.settle_visuals(html, [rating])
        assert specs == [] and "[[visual" not in out
        with vis.skipping(["checklist"]):
            assert cg.settle_visuals(html, [rating])[1] == []


def test_the_generator_knows_the_topic_is_sensitive(monkeypatch):
    import runner

    req = SimpleNamespace(row=1, title="Divorce", keywords=["divorce"], plan_id="", audience="a", tone="t", experience="")
    seen = []

    def stop(*a, **k):
        seen.append(vis.skipped_kinds())
        raise RuntimeError("stop")
    monkeypatch.setattr(runner, "generate_content_package", stop, raising=False)
    monkeypatch.setattr(cg, "generate_content_package", stop)
    for sensitive in (True, False):
        with pytest.raises(RuntimeError):
            runner._generate(req, research={"sensitive": sensitive, "sources": [], "today": "2026-12-23"}, internal_links=[])
    assert "rating" in seen[0] and "rating" not in seen[1]


# -- 11. the legal plan named no Act in 3 of 6 legal articles --------------------------------------
STATUTE = {"act": "Registration Act, 1908", "section": "17"}
CASE = {"name": "Suraj Lamp v. State of Haryana", "year": "2011", "court": "Supreme Court"}


@pytest.mark.parametrize("first", [{"statutes": [], "cases": [CASE]}, {"statutes": [{"act": "Registration Act, 1908", "section": ""}], "cases": [CASE]}, {}])
def test_a_legal_plan_without_a_section_is_asked_for_once_more(first):
    answers, asked = [first, {"statutes": [STATUTE], "cases": []}], []

    def ask(system, user, schema):
        asked.append(user)
        return json.dumps(answers[len(asked) - 1])
    plan = research.plan_legal_search(TOPIC, [], ask)
    assert [(s.act, s.section) for s in plan.statutes][-1] == ("Registration Act, 1908", "17") and len(asked) == 2 and "section numbers" in asked[1]
    assert [c.name for c in plan.cases] == ([CASE["name"]] if first else []), "the cases of the first answer are kept"


def test_a_complete_legal_plan_is_asked_for_once():
    asked = []
    research.plan_legal_search(TOPIC, [], lambda s, u, j: asked.append(u) or json.dumps({"statutes": [STATUTE], "cases": [CASE]}))
    assert len(asked) == 1


# -- 12. how the section pages really look ---------------------------------------------------------------
HEADER = ("Unlock Advanced Research with PRISMAI Integrated with over 4 crore judgments and laws — designed for legal practitioners - Know your Kanoon - Doc Gen "
          "Hub - ... Upgrade to Premium Document Options Get in PDF Print it! \\[Cites 0, Cited by 500] Union of India - Section Section 55 in The Transfer Of "
          "Property Act, 1882 55. Rights and liabilities of buyer and seller. The seller is bound to disclose to the buyer any material defect in the property.")


def _section_hits(*titles, query="Section 17 in The Registration Act, 1908"):
    return [research.SearchHit(**{**_h(f"https://indiankanoon.org/doc/{n}", t), "query": query}) for n, t in enumerate(titles)]


def test_a_section_page_under_the_sites_header_still_ranks_as_the_act():
    class Search(ActSearch):
        def search(self, query, **k):
            hits = super().search(query, **k)
            for h in hits:
                if query.startswith("Section 55 in "):
                    h.raw_content = HEADER
            return hits
    pack = research.research_topic(TOPIC, [], cfg=_cfg(), provider=Search(AUTHORITIES, CURRENT), ask=_ask, fetch=lambda u: None, today=date(2026, 12, 21))
    assert (pack.sources[0].authority, pack.sources[0].issuer) == ("statute", "The Transfer of Property Act, 1882")


def test_a_section_kept_as_sub_sections_is_found():
    got = research.section_pages(_section_hits("Section 17(1) in The Registration Act, 1908", "A vs B on 1 May, 2020", "Section 17(3) in The Registration Act, 1908",
                                               "Section 17(1)(b) in The Registration Act, 1908", "Section 17A in The Registration Act, 1908"))
    assert [h.title for h in got] == ["Section 17(1) in The Registration Act, 1908", "Section 17(3) in The Registration Act, 1908"]
    whole = research.section_pages(_section_hits("Section 17(1) in The Registration Act, 1908", "Section 17 in The Registration Act, 1908"))
    assert [h.title for h in whole] == ["Section 17 in The Registration Act, 1908"], "the whole section is better than a part"
