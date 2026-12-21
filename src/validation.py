"""Parse a main-sheet row into a request and validate it before any work starts."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from reliability import env_flag
from sheets_client import COLUMNS

_MAX_TITLE = 200
_MAX_KEYWORDS = 15
_MAX_KEYWORD_LEN = 80
# Sheet cells are written by people and flow into LLM prompts: bound them so
# a pasted wall of text cannot inflate token spend or smuggle long prompts.
_MAX_AUDIENCE = 200
_MAX_TONE = 200
_MAX_URL = 500
_MAX_EXPERIENCE = 3000
_NA = {"", "N/A", "NA", "NONE", "-"}
# Control characters (except tab/newline) have no business in a request.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _cell(row: list[str], key: str) -> str:
    idx = COLUMNS[key]
    return row[idx].strip() if idx < len(row) else ""


def split_keywords(raw: str) -> tuple[str, ...]:
    parts = re.split(r"[,;\n]", raw or "")
    out: list[str] = []
    for p in parts:
        kw = " ".join(p.split())
        if kw and kw.lower() not in (k.lower() for k in out):
            out.append(kw)
    return tuple(out)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


def site_host(value: str) -> str:
    """'https://www.Example.com/blog' -> 'example.com'; '' when it is not a usable URL/domain."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        parts = urlsplit(value if "://" in value else f"https://{value}")
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError on an out-of-range port
    except ValueError:  # malformed input such as "https://[::1"
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


@dataclass(frozen=True)
class RequestInput:
    row: int
    title: str
    audience: str
    tone: str
    keywords: tuple[str, ...]
    website: str
    source_url: str
    status: str
    request_id: str
    attempts: int
    plan_id: str = ""   # column T, set by the topic planner
    experience: str = ""  # column U: first-hand results, data and opinions the article must use

    @property
    def keywords_text(self) -> str:
        """Keywords for the prompt and quality check; the title when none were given."""
        return ", ".join(self.keywords) or self.title

    @property
    def fingerprint(self) -> str:
        """Same title, audience, tone, keywords and site => the same request."""
        key = "|".join(
            [
                _norm(self.title),
                _norm(self.audience),
                _norm(self.tone),
                ",".join(sorted(_norm(k) for k in self.keywords)),
                site_host(self.website),
            ]
            # Only when filled, so rows from before column U keep their fingerprint.
            + ([_norm(self.experience)] if self.experience else [])
        )
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def parse_row(row_idx: int, row: list[str]) -> RequestInput:
    attempts_raw = _cell(row, "attempts")
    source = _cell(row, "source_url")
    return RequestInput(
        row=row_idx,
        title=" ".join(_cell(row, "topic").split()),
        audience=_cell(row, "audience"),
        tone=_cell(row, "tone"),
        keywords=split_keywords(_cell(row, "keywords")),
        website=_cell(row, "website"),
        source_url="N/A" if source.upper() in _NA else source,
        status=_cell(row, "status").upper(),
        request_id=_cell(row, "request_id"),
        attempts=int(attempts_raw) if attempts_raw.isdigit() else 0,
        plan_id=_cell(row, "topic_plan_id"),
        experience=_cell(row, "experience"),
    )


def is_blank(row: list[str]) -> bool:
    """A row with none of the user-entered fields filled is padding, not a request."""
    return not any(_cell(row, k) for k in ("topic", "audience", "tone", "keywords", "website", "source_url", "experience"))


_env_flag = env_flag


@dataclass(frozen=True)
class ValidationSettings:
    # Optional by default: blank keywords fall back to the title, a blank
    # website means the configured WP_SITE_URL. Filled-in values are still
    # validated. Set REQUIRE_KEYWORDS / REQUIRE_WEBSITE=true to make them mandatory.
    require_keywords: bool = False
    require_website: bool = False
    wp_site_host: str = ""   # configured WordPress host; a row's website must match it
    require_full_brief: bool = False

    @classmethod
    def from_env(cls) -> ValidationSettings:
        return cls(
            require_keywords=_env_flag("REQUIRE_KEYWORDS", False),
            require_website=_env_flag("REQUIRE_WEBSITE", False),
            require_full_brief=_env_flag("REQUIRE_FULL_BRIEF", False),
            wp_site_host=site_host(os.environ.get("WP_SITE_URL", "")),
        )


def _is_http_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises ValueError on an out-of-range port
    except ValueError:
        return False
    return (
        parts.scheme in {"http", "https"}
        and bool(parts.hostname)
        and not (parts.username or parts.password)  # no credentials in URLs
        and not any(c.isspace() for c in value)
        and len(value) <= _MAX_URL
    )


def validate_request(req: RequestInput, settings: ValidationSettings) -> list[str]:
    """Every problem with the row, so the person can fix them all at once."""
    errors: list[str] = []
    # Defaults: a row needs a topic OR keywords (the outline stage derives the
    # other); blank audience and tone are inferred from the topic. Set
    # REQUIRE_FULL_BRIEF=true to insist on topic, audience and tone.
    if not req.title and (settings.require_full_brief or not req.keywords):
        errors.append(
            "Blog title (column A) cannot be empty."
            if settings.require_full_brief
            else "Give a blog topic (column A) or at least one keyword (column M)."
        )
    elif req.title and len(req.title) > _MAX_TITLE:
        errors.append(f"Blog title is {len(req.title)} characters; the limit is {_MAX_TITLE}.")
    elif req.title and not re.search(r"[A-Za-z0-9]", req.title):
        errors.append("Blog title must contain letters or numbers.")

    if not req.audience:
        if settings.require_full_brief:
            errors.append("Audience (column B) must be provided.")
    elif len(req.audience) > _MAX_AUDIENCE:
        errors.append(f"Audience is {len(req.audience)} characters; the limit is {_MAX_AUDIENCE}.")
    if not req.tone:
        if settings.require_full_brief:
            errors.append("Tone (column C) must be provided.")
    elif len(req.tone) > _MAX_TONE:
        errors.append(f"Tone is {len(req.tone)} characters; the limit is {_MAX_TONE}.")

    if len(req.experience) > _MAX_EXPERIENCE:
        errors.append(f"Our Experience / Data (column U) is {len(req.experience)} characters; the limit is {_MAX_EXPERIENCE}.")

    fields = (req.title, req.audience, req.tone, req.website, req.source_url, req.experience, *req.keywords)
    if any(_CONTROL_RE.search(f) for f in fields):
        errors.append("The row contains invisible control characters; retype the affected cells.")

    if not req.keywords:
        if settings.require_keywords:
            errors.append("At least one keyword (column M, comma-separated) must be provided.")
    else:
        if len(req.keywords) > _MAX_KEYWORDS:
            errors.append(f"{len(req.keywords)} keywords given; the limit is {_MAX_KEYWORDS}.")
        long_kw = [k for k in req.keywords if len(k) > _MAX_KEYWORD_LEN]
        if long_kw:
            errors.append(f"Keyword longer than {_MAX_KEYWORD_LEN} characters: {long_kw[0][:40]}...")

    if not req.website:
        if settings.require_website:
            errors.append("Website (column N) must be provided.")
    else:
        host = site_host(req.website)
        if len(req.website) > _MAX_URL or not host or "." not in host:
            errors.append(f"Website {req.website!r} is not a valid URL or domain.")
        elif settings.wp_site_host and not req.plan_id and host != settings.wp_site_host:
            # A typed-in row only: a planned row names its client's own site (no test site).
            errors.append(
                f"Website {host} does not match the configured WordPress site {settings.wp_site_host}."
            )

    if req.plan_id and not re.match(r"^tp_[a-f0-9]{10}$", req.plan_id):
        errors.append(f"Topic Plan ID (column T) {req.plan_id[:40]!r} was not written by the topic planner; clear it.")

    if req.source_url != "N/A" and not _is_http_url(req.source_url):
        errors.append(f"Source URL (column K) {req.source_url[:80]!r} is not an http(s) URL.")
    return errors


# ---------------------------------------------------------------------------
# Duplicate detection across the rows of one batch
# ---------------------------------------------------------------------------
@dataclass
class RowClaim:
    row: int
    fingerprint: str
    request_id: str
    status: str


@dataclass
class DuplicateIndex:
    """Which row owns each request fingerprint in the sheet being processed."""

    claims: dict[int, RowClaim] = field(default_factory=dict)

    @classmethod
    def from_rows(cls, rows: list[list[str]]) -> DuplicateIndex:
        idx = cls()
        for row_idx in range(2, len(rows) + 1):
            raw = rows[row_idx - 1]
            if is_blank(raw):
                continue
            req = parse_row(row_idx, raw)
            idx.claims[row_idx] = RowClaim(row_idx, req.fingerprint, req.request_id, req.status)
        return idx

    def update(self, row: int, fingerprint: str, request_id: str, status: str) -> None:
        self.claims[row] = RowClaim(row, fingerprint, request_id, status)

    def find_duplicate(self, req: RequestInput, request_id: str) -> RowClaim | None:
        """Another row asking for the same content: one already holding a live
        request ID, or an earlier row (which is processed first)."""
        for other in sorted(self.claims.values(), key=lambda c: c.row):
            if other.row == req.row or other.fingerprint != req.fingerprint:
                continue
            if other.status in ("FAILED", "NEEDS_RESEARCH"):
                continue
            if other.request_id and other.request_id == request_id:
                continue
            if other.request_id or other.row < req.row:
                return other
        return None

    def find_request_id_clash(self, req: RequestInput) -> RowClaim | None:
        """A row copied with its Request ID: two rows must never share one."""
        if not req.request_id:
            return None
        for other in self.claims.values():
            if other.row < req.row and other.request_id == req.request_id:
                return other
        return None
