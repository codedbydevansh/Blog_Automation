"""Laws replaced after many models' training data: the old one stated as current law is caught.

src/legal_checks.py, rules ipc_as_current ... gst_old_slabs. Each rule fires on the old law
alone and passes when the same paragraph names the new law or says the old one was replaced.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

import legal_checks

LEGAL = "What the court and the police can do: a guide to the statute and your petition."
TAX = "How to file your income tax return (ITR) this year."
GST = "GST rates for small businesses in India."

CASES = [
    # key, context, wrong (old law as current), right (new law, or the old one named as old)
    ("ipc_as_current", LEGAL,
     "Causing death by negligence is punishable under Section 304A IPC with up to two years in jail.",
     "Causing death by negligence is punishable under Section 106(1) BNS (formerly Section 304A IPC)."),
    ("crpc_as_current", LEGAL,
     "Under Section 154 CrPC the police must register an FIR for a cognizable offence.",
     "Under Section 173 of the BNSS the police must register an FIR for a cognizable offence."),
    ("evidence_act_as_current", LEGAL,
     "Electronic records are admissible under the Indian Evidence Act with a certificate.",
     "Electronic records are admissible under the Bharatiya Sakshya Adhiniyam (BSA) with a certificate."),
    ("income_tax_1961_as_current", TAX,
     "Deductions are claimed under Chapter VI-A of the Income-tax Act, 1961 when you file.",
     "For FY 2025-26 income, deductions are still claimed under the Income-tax Act, 1961."),
    ("assessment_year_after_2026", TAX,
     "File your return for assessment year 2027-28 by 31 July.",
     "File your return for tax year 2026-27 by the due date."),
    ("gst_old_slabs", GST,
     "Most packaged foods attract 12% GST, while cars and cement are taxed at 28%.",
     "Since 22 September 2025, most of these goods moved from 12% to 5% and from 28% to 18%."),
]


@pytest.mark.parametrize("key,context,wrong,right", CASES, ids=[c[0] for c in CASES])
def test_an_old_law_stated_as_current_is_caught(key, context, wrong, right):
    found = {f.key: f for f in legal_checks.check([context, wrong])}
    assert key in found and found[key].fix


@pytest.mark.parametrize("key,context,wrong,right", CASES, ids=[c[0] for c in CASES])
def test_the_new_law_or_the_old_named_as_old_passes(key, context, wrong, right):
    assert key not in [f.key for f in legal_checks.check([context, right])]


def test_naming_the_2025_act_anywhere_in_the_article_clears_the_1961_rule():
    blocks = [TAX, "The Income-tax Act, 2025 now applies.", "Section 80C of the Income-tax Act, 1961 had a limit."]
    assert "income_tax_1961_as_current" not in [f.key for f in legal_checks.check(blocks)]


def test_the_rules_stay_out_of_unrelated_articles():
    assert legal_checks.check(["Our IPC (inter-process communication) layer is fast.",
                               "We grew 12% this year and 28% the year before."]) == []
