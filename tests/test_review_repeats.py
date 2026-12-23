"""Code, tables and amounts are never taken for a repeated phrase (found by the independent review of the audit fixes)."""
import pytest

import seo_autofix


@pytest.mark.parametrize("html", ["<p>Bind to <code>0.0.0.0</code>.</p>", "<table><tr><td>10.10.10.10</td></tr></table>",
                                  "<pre>run the test now\nrun the test now</pre>", "<p>You pay Rs 5. You pay Rs 5,000 later.</p>",
                                  "<p>Ratio 1:1 1:1 1:1 holds.</p>"])
def test_code_numbers_and_longer_amounts_are_not_collapsed(html):
    assert seo_autofix.without_stutters(html) == html
