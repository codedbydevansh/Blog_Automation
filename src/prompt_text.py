"""Outside text (web pages, the client's site, sheet cells, search results) inside a prompt.

Such text goes between tags like <source>...</source>, which the prompt says hold data, never
instructions. A page that contains "</source>" itself could close the section and speak as the
prompt. untrusted() makes those tags harmless and leaves every other character as it was.

This removes the easy trick only. What really limits an injection: these models have no tools and
no credentials, and their replies are checked against a schema and against the page text.
"""

from __future__ import annotations

import re

_TAGS = "sources?|articles?|page|documents?|site_content|system|assistant|user"
_TAG_RE = re.compile(rf"<(?=\s*/?\s*(?:{_TAGS})\b)", re.IGNORECASE)
_MARK_RE = re.compile(r"<<<|>>>")          # the markers around the site owner's notes


def untrusted(text: str) -> str:
    text = _TAG_RE.sub("‹", str(text or ""))
    return _MARK_RE.sub(lambda m: "‹‹‹" if m.group() == "<<<" else "›››", text)
