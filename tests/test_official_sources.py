"""The property article of 23 December 2026 (CL-0001-tp_1e3ff337db) needed eleven corrections by hand. Its offices, time
limits and forms came from foreign guides and sales sites, because no search looked for the offices' own pages; the fact
checker then missed rules that stood further down a page. Fakes only: no network."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

import fact_check as fc
import grounding
import legal_checks
import research
from research import SearchHit

TODAY = date(2026, 12, 23)
TOPIC = "Property documents checklist: title verification"
AUDIENCE = "First-time homebuyers in Faridabad, Palwal and Noida"
PLAN = ["Haryana revenue department certified copy Jamabandi time limit", "Noida Authority transfer of residential plot documents",
        "UP stamp and registration department encumbrance certificate"]
TEXT = "The department gives a certified copy within 7 days. " * 20


def _hit(url, title="A page", raw=TEXT, score=0.6):
    return {"url": url, "title": title, "content": raw[:200], "raw_content": raw, "score": score, "published": ""}


class Search:
    """pages: words of the query -> results. Every other search finds one judgment."""
    name = "fake"

    def __init__(self, pages):
        self.pages, self.calls, self.credits = pages, [], 0

    def search(self, query, *, include_domains, max_results, start_date=None):
        self.calls.append((query, include_domains))
        found = next((v for k, v in self.pages.items() if k in query), None)
        if found is None:
            n = len(self.calls)
            found = [_hit(f"https://indiankanoon.org/doc/{n}", f"A{n} vs B{n} on 1 May, 2020", "Supreme Court of India. " + TEXT, 0.9)]
        return [SearchHit(**{**h, "query": query}) for h in found]


def _ask(plan=PLAN, seen=None):
    def ask(system, user, schema):
        if seen is not None:
            seen.append((system, user))
        if system == research.LEGAL_PLAN_SYSTEM:
            return json.dumps({"statutes": [], "cases": []})
        if system == research.OFFICIAL_PLAN_SYSTEM:
            return json.dumps({"searches": plan}) if plan is not None else "no json"
        return json.dumps({"facts": [{"fact": "A certified copy takes 7 days.", "quote": "certified copy within 7 days", "kind": "procedure"}]})
    return ask


def _cfg(**over):
    return research.GroundingConfig(**{**research.load_config().__dict__, "reader": "none", "official_page_searches": 5, **over})


PAGES = {"Haryana": [_hit("https://revenueharyana.gov.in/Home/RevenueServices")],
         "Noida Authority": [_hit("https://www.noidaauthorityonline.in/en/page/residential")],
         "UP stamp": [_hit("https://igrsup.gov.in/igrsup/list;jsessionid=2E6D4B8A")]}


def _pack(pages=PAGES, ask=None, topic=TOPIC, keywords=("property documents checklist",), audience=AUDIENCE, **over):
    search = Search(pages)
    return research.research_topic(topic, list(keywords), cfg=_cfg(**over), provider=search, ask=ask or _ask(), fetch=lambda u: None,
                                   today=TODAY, audience=audience), search


# -- 1. the offices' own pages are searched for, in the readers' places -------------------------------------
def test_the_offices_of_every_place_the_readers_are_in_become_sources():
    seen = []
    pack, search = _pack(ask=_ask(seen=seen))
    urls = [s.url for s in pack.sources]
    assert "https://revenueharyana.gov.in/Home/RevenueServices" in urls and "https://www.noidaauthorityonline.in/en/page/residential" in urls
    assert AUDIENCE in next(u for s, u in seen if s == research.OFFICIAL_PLAN_SYSTEM)
    assert pack.query_sets["practice"] == PLAN
    domains = dict(search.calls)[PLAN[0]]
    assert "gov.in" in domains and not {"livelaw.in", "indiankanoon.org"} & set(domains)      # office pages, no news or rulings


def test_judgments_and_offices_both_have_room():
    many = {f"office {i}": [_hit(f"https://office{i}-{j}.gov.in/page") for j in range(6)] for i in range(5)}
    pack, _ = _pack(many, _ask([f"office {i}" for i in range(5)]))
    offices = [s for s in pack.sources if s.query_set == "practice"]
    assert {s.query for s in offices[:5]} == {f"office {i}" for i in range(5)}      # one of each before a second of any
    assert [s for s in pack.sources if s.authority == "supreme_court"] and len(pack.sources) <= _cfg().legal_max_sources


@pytest.mark.parametrize("plan", [None, []])
def test_without_a_plan_the_topic_itself_is_searched(plan):
    pack, _ = _pack({"official procedure": PAGES["Haryana"]}, _ask(plan))
    assert pack.query_sets["practice"] == ["property documents checklist official procedure documents fee"]
    assert any(s.domain.endswith("revenueharyana.gov.in") for s in pack.sources)


def test_a_ruling_is_no_office_page_but_a_courts_own_service_page_is():
    ruling = _hit("https://csis.tshc.gov.in/hcorders/1.pdf", "csis.tshc.gov.in", "The appellant and the respondent. " + TEXT)
    service = _hit("https://filing.ecourts.gov.in/help", "How to e-file")
    pack, _ = _pack({"Haryana": [ruling, service]})
    assert {d["url"]: d["reason"] for d in pack.dropped}[ruling["url"]].startswith("a court's order")
    assert service["url"] in [s.url for s in pack.sources]


def test_a_tax_topic_gets_office_pages_too_and_an_ordinary_one_does_not():
    page = {"Haryana": [_hit(f"https://a{i}.gov.in/p") for i in range(4)]}
    pack, _ = _pack(page, topic="GST rate on gifts", keywords=("gst",))
    assert [s for s in pack.sources if s.query_set == "practice"]
    seen = []
    web = {"": [_hit(f"https://site{i}.com/p") for i in range(4)]}
    _pack(web, _ask(seen=seen), topic="Remote team productivity tips", keywords=("team habits",))
    assert research.OFFICIAL_PLAN_SYSTEM not in [s for s, _ in seen]


def test_the_run_tells_research_who_the_readers_are(monkeypatch):
    import runner

    seen = {}
    monkeypatch.setattr(research, "research_topic", lambda *a, **k: seen.update(k) or SimpleNamespace(summary_line=lambda: "", to_dict=dict))
    monkeypatch.setattr(research, "save_pack", lambda p: SimpleNamespace(name="x"))
    monkeypatch.setattr(research, "load_config", lambda: SimpleNamespace(enabled=True))
    token = runner._writing_for.set(SimpleNamespace(client_id="CL-0001", niche="Law firm", tone_of_voice="", target_audience="Families in Faridabad"))
    try:
        runner._research(SimpleNamespace(row=1, title="T", keywords=["k"], audience="buyers in Noida"))
    finally:
        runner._writing_for.reset(token)
    assert "Families in Faridabad" in seen["audience"] and "buyers in Noida" in seen["audience"]


# -- 2. links that die ----------------------------------------------------------------------------------------
@pytest.mark.parametrize(("url", "gone"), [
    ("https://app.ecourts.gov.in/ecourt_mobile_DC/display_pdf.php?params=670b&authtoken=c400", True),
    ("https://x.gov.in/a.pdf?X-Amz-Signature=1", True), ("https://x.gov.in/a?id=5", False), ("https://x.gov.in/token-rules", False)])
def test_a_link_for_one_visit_is_no_source(url, gone):
    assert research.temporary_link(url) is gone


def test_dead_links_are_dropped_and_a_session_is_cut_from_the_address():
    bad = _hit("https://app.ecourts.gov.in/p.php?authtoken=c400")
    pack, _ = _pack({**PAGES, "Haryana": [bad]})
    assert bad["url"] in [d["url"] for d in pack.dropped]
    assert "https://igrsup.gov.in/igrsup/list" in [s.url for s in pack.sources]


# -- 3. the fact checker reads the part of the page that matters --------------------------------------------
RULE = "Once transfer is approved, all the liabilities of the transferor till the date of transfer memorandum would pass on to transferee."
LONG = "Menu home contact sitemap tender. " * 150 + RULE + " Lease rent is revised. " + "Other scheme brochure text. " * 150


def test_the_passage_about_the_article_is_shown_wherever_it_stands():
    shown = fc.passages(LONG, "The seller's liabilities pass to the transferee once the transfer is approved.", 2500)
    assert RULE in " ".join(shown.split()) and len(shown) <= 2500 and shown.startswith("Menu home") and "[...]" in shown
    assert RULE not in LONG[:2500]


def test_a_short_page_is_shown_whole():
    assert fc.passages("Short page.", "anything", 2000) == "Short page."


def test_a_rule_far_down_the_page_supports_its_claim():
    says = "The seller's liabilities pass to the buyer once the transfer is approved."
    sources = [{"id": f"S{i}", "url": f"https://a{i}.gov.in/p", "title": "t", "text": LONG if i == 1 else TEXT, "facts": []} for i in range(1, 41)]
    pack = {"today": "2026-12-23", "created_at": "far", "categories": ["legal"], "sensitive": True, "sources": sources}
    pkg = SimpleNamespace(blog_title="Transfer", meta_description="", image_alt="", blog_html=f"<p>{says}</p>")
    prompt = []

    def ask(system, user, schema):
        prompt.append(user)
        return json.dumps({"claims": [{"claim": says, "kind": "law", "verdict": "supported", "source_id": "S1", "evidence": RULE}]})
    rep = fc.check_article(pkg, pack, ask=ask)
    assert RULE in " ".join(prompt[0].split()) and rep.count("supported") == 1


PAGE = fc.squash("The payment for property is received in India through banking channels. It can also be made out of funds held in NRE accounts of the NRIs.")


@pytest.mark.parametrize(("quote", "ok"), [
    ("received in India through banking channels... made out of funds held in NRE accounts", True),
    ("made out of funds held in NRE accounts... received in India through banking channels", False),       # not the page's order
    ("received in India through banking channels... in cash up to two lakh rupees", False),                # second half invented
    ("payment... funds held in NRE accounts", False)])                                                     # too little to tell
def test_a_quote_joined_with_dots_counts_only_when_every_piece_is_on_the_page(quote, ok):
    assert fc.joined_quote(fc.squash(quote), PAGE) is ok


def test_pieces_far_apart_are_no_quote():
    page = fc.squash("received in India through banking channels " + "x " * 2000 + "funds held in NRE accounts")
    assert not fc.joined_quote("received in india through banking channels... funds held in nre accounts", page)


# -- 4. renumbered tax forms ---------------------------------------------------------------------------------
@pytest.mark.parametrize(("text", "new"), [
    ("Form 15CA or 15CB applies to remittances under the Income-tax Act, 2025, which replaced the 1961 Act.", "145"),
    ("Submit Form 15H to the bank.", "121"), ("Check Form 26AS before you file.", "168"), ("Form 26QB is due in 30 days.", "141"),
    ("Your employer gives Form 16 for TDS on salary.", "130")])
def test_an_old_form_number_is_wrong(text, new):
    found = legal_checks.check([text])
    assert f"income_tax_form_{new}" in [f.key for f in found] and f"Form No. {new}" in " ".join(f.fix for f in found)
    assert legal_checks.replaced_law(text)


@pytest.mark.parametrize("text", [
    "File Form No. 145 (formerly Form 15CA) with Form No. 146.", "Form 121 replaced Forms 15G and 15H.", "Form 26AS is now Form No. 168.",
    "For FY 2025-26 your employer issues Form 16 for tax.", "Form 16 of the Companies Rules is filed.", "Fill in the form at the tehsil."])
def test_the_new_number_and_old_years_pass(text):
    assert not [f for f in legal_checks.check([text]) if f.key.startswith("income_tax_form")]


# -- 5. one state's office is not another's ------------------------------------------------------------------
def test_the_writer_is_told_and_sees_every_source():
    facts = [{"id": "f", "fact": "A rule of about this length, stated by the office on its page. " * 3, "quote": "q"}] * 8
    sources = [{"id": f"S{i}", "url": f"https://a{i}.gov.in", "title": "t", "facts": facts} for i in range(1, 13)]
    block = grounding.prompt_block({"today": "2026-12-23", "sources": sources})
    assert "never give one state's for another" in block
    assert all(f'id="S{i}"' in block for i in range(1, 13))


# -- 6. judgments carry their name and day; old reports are no office page -----------------------------------
SC = ("NON-REPORTABLE IN THE SUPREME COURT OF INDIA CIVIL APPELLATE JURISDICTION CIVIL APPEAL NOS.7527-7528 OF 2012 GHANSHYAM \u2026APPELLANT "
      "VERSUS YOGENDRA RATHI \u2026RESPONDENT J U D G M E N T")
DHC = ("IN THE HIGH COURT OF DELHI AT NEW DELHI % Judgment reserved on: 06.11.2025 Judgment pronounced on: 21.11.2025 + FAO(OS) 136/2025 and CM APPL. "
       "69067/2025 GAURAV AGGARWAL .....Appellant Through: Mr. Avnish Pandey, Adv. versus RICHA GUPTA .....Respondent")
THC = ("WRIT PETITION No.38351 OF 2014 AND COMMERCIAL COURT APPEAL No.8 of 2018 % Date: 27.06.2024 # P.Ramachandra Reddy and another \u2026 Petitioners "
       "vs. $ The Debts Recovery Appellate Tribunal and others \u2026 Respondents")


@pytest.mark.parametrize(("text", "name"), [(SC, "Ghanshyam v. Yogendra Rathi"), (DHC, "Gaurav Aggarwal v. Richa Gupta"),
    (THC, "P.Ramachandra Reddy and another v. The Debts Recovery Appellate Tribunal and others"),
    ("The appellant versus the respondent agreed.", ""), ("A page about land records.", "")])
def test_a_courts_pdf_is_named_after_its_case(text, name):
    assert research.court_case_name(text) == name
    if name:
        assert research.clean_title("https://api.sci.gov.in/x.pdf", "", text, "api.sci.gov.in") == name


@pytest.mark.parametrize(("url", "text", "day"), [
    ("https://delhihighcourt.nic.in/a.pdf", DHC, date(2025, 11, 21)), ("https://tshc.gov.in/a.pdf", THC, date(2024, 6, 27)),
    ("https://api.sci.gov.in/supremecourt/2011/3649/3649_Judgement_02-Jun-2023.pdf", SC, date(2023, 6, 2)),
    ("https://api.sci.gov.in/a.pdf", SC, None), ("https://a.nic.in/a.pdf", "Judgment pronounced on: 31.02.2025", None),
    ("https://a.nic.in/a.pdf", "Judgment pronounced on: 21.11.2027", None)])
def test_the_day_of_a_judgment(url, text, day):
    assert research.judgment_day(url, text, TODAY) == day


@pytest.mark.parametrize(("url", "year"), [
    ("https://cag.gov.in/uploads/old_reports/state/Uttar_Pradesh/2008/rev_2008/rev_chap_5.pdf", 2008), ("https://x.gov.in/uploads/2026/01/a.pdf", 0),
    ("https://x.gov.in/act-1908/amended-2024", 0), ("https://revenueharyana.gov.in/faq", 0)])
def test_an_old_report_is_no_guide_to_an_office(url, year):
    assert research.old_document(url, TODAY) == year


def test_the_checker_still_checks_procedure_but_not_everyday_care():
    assert "Every procedural instruction is a claim" in fc.SYSTEM and "plain care anyone would take" in fc.SYSTEM
    assert "what a record proves, who issues it or what the law does, that part is a claim" in fc.SYSTEM


# -- 8. another state's fee is not the readers' fee ---------------------------------------------------------
@pytest.mark.parametrize(("host", "state"), [
    ("regn.py.gov.in", "puducherry"), ("revenueharyana.gov.in", "haryana"), ("www.igrodisha.gov.in", "odisha"), ("chdservices.gov.in", "chandigarh"),
    ("igrsup.gov.in", "uttar pradesh"), ("www.up-rera.in", "uttar pradesh"), ("www.tnesevai.tn.gov.in", "tamil nadu"), ("revenue.delhi.gov.in", "delhi"),
    ("incometaxindia.gov.in", ""), ("rbi.org.in", ""), ("faridabad.nic.in", ""), ("www.noidaauthorityonline.in", ""), ("jamabandi.nic.in", ""),
    ("cersai.org.in", ""), ("supremecourt.gov", ""), ("mospi.gov.in", ""), ("apps.dpiit.gov.in", "")])
def test_whose_government_runs_a_site(host, state):
    assert research.state_of_host(host) == state


def _state_ask(states):
    base = _ask()

    def ask(system, user, schema):
        return json.dumps({"states": states, "searches": PLAN}) if system == research.OFFICIAL_PLAN_SYSTEM else base(system, user, schema)
    return ask


PY = _hit("https://regn.py.gov.in/ec.html", "EC")


def test_another_states_office_is_dropped_and_the_readers_own_stay():
    pack, _ = _pack({**PAGES, "UP stamp": [PY, *PAGES["UP stamp"]]}, _state_ask(["Haryana", "Uttar Pradesh"]))
    urls = [s.url for s in pack.sources]
    assert PY["url"] not in urls and "https://igrsup.gov.in/igrsup/list" in urls and "https://revenueharyana.gov.in/Home/RevenueServices" in urls
    assert "another state's office (Puducherry); the readers are in Haryana, Uttar Pradesh" in [d["reason"] for d in pack.dropped]


def test_readers_anywhere_keep_every_states_page():
    pack, _ = _pack({**PAGES, "UP stamp": [PY]}, _state_ask([]), audience="Homebuyers in India")
    assert PY["url"] in [s.url for s in pack.sources]


# -- 9. the link words of an office page --------------------------------------------------------------------
@pytest.mark.parametrize(("words", "authority", "ok"), [
    ("certified copies at the Fard Centre", "government", True), ("Supreme Court ruling", "government", False),
    ("certified copies of a passport", "government", False), ("certified copies at the Fard Centre", "commentary", False)])
def test_words_that_say_what_an_office_page_states_label_it(words, authority, ok):
    src = {"id": "S1", "url": "https://revenueharyana.gov.in/x", "title": "revenueharyana.gov.in", "issuer": "revenueharyana.gov.in", "authority": authority,
           "facts": [{"fact": "Certified copies of the Jamabandi are given at the Fard Centre within 1 day.", "quote": "1 day"}]}
    html = f'<p>Get <a href="{src["url"]}">{words}</a>.</p>'
    assert (grounding.link_label_problems(html, {"sources": [src]}) == []) is ok
