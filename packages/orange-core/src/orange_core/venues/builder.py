"""``orange-venue-builder``: drafts and refreshes of specific venue profiles (plan §5.21).

"用 ``orange-venue-builder`` 抓取作者指南、AI 政策页和 OpenAlex 数据，生成草稿。每个字段都带上 ``source_url``、
``retrieved_at``、``verified_by``、``expires_at``。草稿经人工在 PR 中核对后才能合入。"

A **draft** (:func:`draft_profile`) is built from

1. **OpenAlex** (deterministic, no LLM; :mod:`orange_core.venues.openalex_data`): the venue's source record (name,
   ISSNs, publisher, APC, ``systems.openalex: listed``, ``openalex_id``), its topic distribution of the last three
   complete years and five exemplar DOIs. A name alone is never resolved automatically: unless exactly one
   candidate's display name matches, the author gets the candidates and chooses (:class:`AmbiguousVenue`).
2. **Pages** the author names (author guide / call for papers, AI-policy page, aims & scope): fetched with
   :func:`orange_core.venues.fetch.fetch` (only the hosts of the given URLs, plus explicit extras; redirects are
   checked), HTML reduced to its visible text (:func:`html_to_text`), PDFs through :mod:`orange_core.pdftext`
   (hidden text dropped). A page that fails (4xx / 5xx, refused host) is recorded; its fields stay empty.
3. **LLM extraction** (optional) — one call per page, prompt ``venue_assessor.extract_profile``: every value with
   a verbatim quote. :func:`quote_found` checks each quote against the page's visible text: numeric facts
   (acceptance rate, APC, page / word limits) without a found quote are dropped, text fields are kept and flagged.

Every field the builder sets gets ``field_provenance`` with all four keys: ``source_url`` (the page or the
OpenAlex API URL), ``retrieved_at``, ``verified_by`` ("orange-venue-builder 1: <how> — pending human review
(plan 5.21)") and ``expires_at`` (:func:`~orange_core.venues.schema.expiry_for`, written out explicitly).
Orange-authored estimates (evidence bar, dimension weights, criterion weights) are copied from a tier profile
(``like``) or left at the defaults, and the ``disclaimer`` says so; ``default_confidence`` is always ``low``.

A **refresh** (:func:`refresh_profile`) re-runs the OpenAlex parts (``auto_only``: just the auto-generated fields
of §5.21 — topic distribution, exemplars, OpenAlex id) and optionally the page extraction, reports a field-level
diff and bumps ``profile_version`` (``YYYY.MM.N``) only when something changed.

Drafts are written to a folder outside the built-in profiles (:func:`write_draft` refuses
``content/kb-venues``) as ``<slug>.yaml`` plus ``<slug>.review.md``, a checklist for the reviewer. The builder
never runs git and never updates ``SHA256SUMS.json``: a maintainer reviews the draft and opens the PR.
"""

from __future__ import annotations

import codecs
import html.parser
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, ValidationError

from orange_core.i18n import t
from orange_core.prompts import PromptRegistry, language_instruction
from orange_core.runtime_api import AgentCall, AgentRuntime, CallAttribution, ModelRef, RuntimeFailure, Usage
from orange_core.shared_types import Confidence
from orange_core.venues.errors import VenueImportError
from orange_core.venues.fetch import fetch
from orange_core.venues.openalex_data import (
    distribution_url,
    exemplars_url,
    pick_exemplars,
    resolve_source_id,
    source_url,
    topic_distribution,
)
from orange_core.venues.schema import (
    ArticleType,
    DisclosurePlacement,
    EvidenceBar,
    ProfileKind,
    Provenance,
    VenueProfile,
    VenueType,
    expiry_for,
    normalize_article_type,
    normalize_issn,
    normalize_language,
    normalize_source_id,
)

if TYPE_CHECKING:
    import httpx

    from orange_core.literature.service import LiteratureService

__all__ = [
    "BUILDER_NAME",
    "BUILDER_VERSION",
    "EXTRACT_PROMPT_ID",
    "AmbiguousVenue",
    "BuildResult",
    "DraftRequest",
    "FieldNote",
    "OutputRefused",
    "PageResult",
    "ProfileExtraction",
    "bump_version",
    "draft_profile",
    "extract_page",
    "html_to_text",
    "load_profile_file",
    "profile_diff",
    "profile_urls",
    "profile_yaml",
    "quote_found",
    "read_page",
    "refresh_profile",
    "review_markdown",
    "write_draft",
]

log = logging.getLogger(__name__)

BUILDER_NAME = "orange-venue-builder"
BUILDER_VERSION = "1"
PENDING_REVIEW = "pending human review (plan 5.21)"
EXTRACT_PROMPT_ID = "venue_assessor.extract_profile"
STAGE = "venue_builder"
#: Largest page the builder reads.
PAGE_LIMIT = 5 * 1024 * 1024
#: Visible text of one page given to the extraction (longer pages are clipped, and the review says so).
PAGE_TEXT_CHARS = 60_000
QUOTE_CHARS = 300

PageRole = Literal["scope", "guide", "ai_policy"]
_ROLE_TEXT: dict[str, str] = {
    "scope": "the venue's aims and scope page",
    "guide": "the venue's author guide or call for papers",
    "ai_policy": "the venue's (or its publisher's) policy on generative AI",
}


class AmbiguousVenue(Exception):
    """A venue name matched no or several OpenAlex sources: the author must pass ``--openalex-id`` / ``--issn``."""

    def __init__(self, name: str, candidates: list[dict[str, Any]]) -> None:
        super().__init__(name)
        self.name = name
        self.candidates = candidates


class OutputRefused(Exception):
    """The output folder lies inside the built-in profiles: drafts never replace them silently."""

    def __init__(self, path: Path) -> None:
        super().__init__(str(path))
        self.path = path


# --------------------------------------------------------------------------------------------
# pages
# --------------------------------------------------------------------------------------------

_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "template", "svg", "nav", "header", "footer", "head", "iframe"}
)
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "section",
        "article",
        "main",
        "dd",
        "dt",
        "dl",
        "table",
        "blockquote",
        "pre",
        "aside",
        "figure",
        "figcaption",
        "summary",
        "details",
    }
)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)


class _VisibleText(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "br":
            if not self._hidden:
                self.parts.append("\n")
            return
        if tag in _VOID_TAGS:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        hidden = (
            tag in _SKIP_TAGS
            or "hidden" in a
            or a.get("aria-hidden", "").lower() == "true"
            or bool(_HIDDEN_STYLE.search(a.get("style", "")))
        )
        self._stack.append((tag, hidden))
        if hidden:
            self._hidden += 1
        if not self._hidden and tag in _BLOCK_TAGS:
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                for _, hidden in self._stack[i:]:
                    if hidden:
                        self._hidden -= 1
                del self._stack[i:]
                break
        if not self._hidden and tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """The visible text of an HTML page: scripts, styles, navigation, headers, footers and hidden elements
    dropped; headings, paragraphs and list items (``- ``) on their own lines."""
    parser = _VisibleText()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # html.parser is lenient; never let a broken page stop a draft
        log.info("HTML parse error; using the text read so far")
    lines = []
    for line in "".join(parser.parts).splitlines():
        text = " ".join(line.split())
        if text and text != "-":
            lines.append(text)
    return "\n".join(lines)


def _norm(text: str) -> str:
    """Case- and whitespace-insensitive form for the quote check (typographic quotes and dashes unified)."""
    table = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "})
    return " ".join(text.translate(table).casefold().split())


def quote_found(quote: str | None, page_text: str) -> bool:
    """True when ``quote`` occurs in the page's visible text (case- and whitespace-insensitive); a quote of
    fewer than 3 characters never counts."""
    if not quote:
        return False
    q = _norm(quote).strip(" .…\"'")
    return len(q) >= 3 and q in _norm(page_text)


@dataclass
class PageResult:
    """One page the builder read (or failed to read)."""

    role: PageRole
    url: str
    status: int | None = None
    text: str = ""
    error: str | None = None
    """Stable code: ``http_<status>``, ``host_refused:<host>``, ``fetch_failed``, ``unreadable``, ``empty``."""
    truncated: bool = False
    retrieved_at: date | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.text)


async def read_page(
    client: httpx.AsyncClient, role: PageRole, url: str, *, allow_hosts: Iterable[str] = (), today: date
) -> PageResult:
    """Fetch one page (hosts: the URL's own plus ``allow_hosts``) and reduce it to visible text."""
    from orange_core.venues.errors import VenueHostRefused

    page = PageResult(role=role, url=url, retrieved_at=today)
    host = (urlparse(url).hostname or "").lower()
    hosts = {host, *(h.lower() for h in allow_hosts if h)}
    try:
        got = await fetch(client, url, hosts=hosts, limit=PAGE_LIMIT)
    except VenueHostRefused as exc:
        page.error = f"host_refused:{(exc.details or {}).get('host') or ''}"
        return page
    except VenueImportError:
        page.error = "fetch_failed"
        return page
    page.status = got.status
    if got.status >= 400:
        page.error = f"http_{got.status}"
        return page
    ctype = str(got.headers.get("content-type") or got.headers.get("Content-Type") or "").lower()
    try:
        if "pdf" in ctype or got.content[:5] == b"%PDF-":
            from orange_core.pdftext.visible import extract_visible_text

            visible = extract_visible_text(got.content, samples=False)
            text = "\n".join(line for _, line in visible.lines())
        else:
            charset = "utf-8"
            m = re.search(r"charset=([\w-]+)", ctype)
            if m:
                try:
                    charset = codecs.lookup(m.group(1)).name
                except LookupError:  # an unknown charset label: read it as UTF-8
                    charset = "utf-8"
            markup = got.content.decode(charset, errors="replace")
            text = html_to_text(markup) if ("html" in ctype or "<html" in markup[:2000].lower()) else markup
    except Exception:
        page.error = "unreadable"
        return page
    if len(text) > PAGE_TEXT_CHARS:
        text, page.truncated = text[:PAGE_TEXT_CHARS], True
    page.text = text.strip()
    if not page.text:
        page.error = "empty"
    return page


# --------------------------------------------------------------------------------------------
# LLM extraction
# --------------------------------------------------------------------------------------------


class Quoted(BaseModel):
    value: str
    evidence: str = Field(default="", max_length=QUOTE_CHARS * 2)


class QuotedNumber(BaseModel):
    value: float
    evidence: str = Field(default="", max_length=QUOTE_CHARS * 2)


class ExtractedCriterion(BaseModel):
    id: str
    name: str
    description: str = ""
    evidence: str = Field(default="", max_length=QUOTE_CHARS * 2)


class ExtractedAcceptance(BaseModel):
    value: float = Field(ge=0, le=1)
    year: int | None = None
    submitted: int | None = None
    accepted: int | None = None
    evidence: str = Field(default="", max_length=QUOTE_CHARS * 2)


class ExtractedAiPolicy(BaseModel):
    summary: str
    disclosure_required: bool | None = None
    disclosure_placement: list[str] = Field(default_factory=list)
    ai_text_allowed: bool | None = None
    ai_authorship_allowed: bool | None = None
    evidence: str = Field(default="", max_length=QUOTE_CHARS * 2)


class ProfileExtraction(BaseModel):
    """What one page states (prompt ``venue_assessor.extract_profile``); every value with a verbatim quote."""

    scope_summary_en: str | None = None
    scope_summary_zh: str | None = None
    scope_evidence: str | None = None
    topics: list[str] = Field(default_factory=list)
    article_types: list[Quoted] = Field(default_factory=list)
    length_pages: QuotedNumber | None = None
    length_words: QuotedNumber | None = None
    length_notes: Quoted | None = None
    template: Quoted | None = None
    languages: list[Quoted] = Field(default_factory=list)
    review_criteria: list[ExtractedCriterion] = Field(default_factory=list)
    contribution_types: list[Quoted] = Field(default_factory=list)
    review_cycle: Quoted | None = None
    apc_amount: QuotedNumber | None = None
    apc_currency: str | None = None
    acceptance_rate: ExtractedAcceptance | None = None
    ai_policy: ExtractedAiPolicy | None = None


_FENCE_RE = re.compile(r"<(/?\s*source_page)", re.IGNORECASE)


def _fenced(text: str) -> str:
    return _FENCE_RE.sub(r"&lt;\1", text)


async def extract_page(
    runtime: AgentRuntime,
    model: ModelRef,
    page: PageResult,
    *,
    venue_name: str,
    venue_type: str,
    prompts: PromptRegistry | None = None,
) -> tuple[ProfileExtraction | None, Usage, str | None]:
    """One extraction call for one page: ``(extraction, usage, error code)``."""
    registry = prompts or PromptRegistry()
    rendered = registry.render(
        EXTRACT_PROMPT_ID,
        venue_name=venue_name,
        venue_type=venue_type,
        page_role=_ROLE_TEXT[page.role],
        page_url=page.url,
    )
    user = f'<source_page url="{page.url}">\n{_fenced(page.text)}\n</source_page>'
    call = AgentCall[ProfileExtraction](
        role="venue_assessor",
        prompt_ref=rendered.ref,
        instructions=rendered.text.rstrip() + "\n\n" + language_instruction("en"),
        user_prompt=user,
        output_type=ProfileExtraction,
        model=model,
        fallback_models=[],
        allow_needs_input=False,
        output_language="en",
        attribution=CallAttribution(role="venue_assessor", stage=STAGE),
        metadata={"page": page.url, "page_role": page.role},
    )
    try:
        result = await runtime.run(call)
        output = ProfileExtraction.model_validate(result.require_output().model_dump())
    except RuntimeFailure as exc:
        return None, Usage(), exc.code
    return output, result.usage, None


# --------------------------------------------------------------------------------------------
# assembling the profile
# --------------------------------------------------------------------------------------------


@dataclass
class FieldNote:
    """How one field of a draft was obtained (for ``<slug>.review.md``)."""

    field: str
    source_url: str
    how: Literal["openalex", "page", "estimate"]
    quote: str | None = None
    quote_ok: bool | None = None
    model: str | None = None
    tier: str | None = None


@dataclass
class DraftRequest:
    """Inputs of :func:`draft_profile` (``orange-venue-builder draft``)."""

    profile_id: str
    name: str | None = None
    venue_type: VenueType = VenueType.JOURNAL
    discipline: str = "general"
    issn: str | None = None
    openalex_id: str | None = None
    guide: str | None = None
    ai_policy: str | None = None
    scope: str | None = None
    like: str | None = None
    allow_hosts: tuple[str, ...] = ()


@dataclass
class BuildResult:
    """A draft or refreshed profile with everything the review needs."""

    profile: VenueProfile
    notes: dict[str, FieldNote] = field(default_factory=dict)
    pages: list[PageResult] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)  # numeric facts dropped: no quote found on the page
    unknown_article_types: list[str] = field(default_factory=list)
    diff: list[str] | None = None  # refresh: changed fields (None for a draft)
    usage: Usage = field(default_factory=Usage)
    llm_errors: list[str] = field(default_factory=list)
    model: str | None = None

    @property
    def changed(self) -> bool:
        return self.diff is None or bool(self.diff)


def _verified_by(note: FieldNote) -> str:
    if note.how == "openalex":
        how = "OpenAlex data"
    elif note.how == "estimate":
        how = f"Orange-authored estimate from {note.tier}"
    else:
        check = "quote checked" if note.quote_ok else "quote NOT found on the page"
        how = f"extracted by {note.model or 'an LLM'} from the page, {check}"
    return f"{BUILDER_NAME} {BUILDER_VERSION}: {how} — {PENDING_REVIEW}"


def _stamp(profile: VenueProfile, notes: dict[str, FieldNote], today: date) -> VenueProfile:
    """``field_provenance`` with all four keys for every noted field (Orange-authored estimates excepted:
    they are not facts and carry no source)."""
    prov = dict(profile.field_provenance)
    for name, note in notes.items():
        if note.how == "estimate":
            continue
        prov[name] = Provenance(
            source_url=note.source_url,
            retrieved_at=today,
            verified_by=_verified_by(note),
            expires_at=expiry_for(profile, name, today),
        )
    return profile.model_copy(update={"field_provenance": prov})


_CRIT_ID_RE = re.compile(r"[^a-z0-9_]+")


def _article_type(text: str) -> ArticleType | None:
    """Vocabulary value for a type named on a page ("Research articles" → research_article)."""
    norm = normalize_article_type(text)
    if norm is None and text.strip().casefold().endswith("s"):
        norm = normalize_article_type(text.strip()[:-1])
    return norm


def _criterion_id(text: str, used: set[str]) -> str:
    base = _CRIT_ID_RE.sub("_", text.strip().casefold()).strip("_") or "criterion"
    if not base[0].isalpha():
        base = f"c_{base}"
    cid, n = base[:40], 2
    while cid in used:
        cid, n = f"{base[:36]}_{n}", n + 1
    used.add(cid)
    return cid


_FIELD_ROLES: dict[str, tuple[PageRole, ...]] = {
    "scope": ("scope", "guide", "ai_policy"),
    "ai_policy": ("ai_policy", "guide", "scope"),
}
_DEFAULT_ROLES: tuple[PageRole, ...] = ("guide", "scope", "ai_policy")


def _apply_extractions(
    data: dict[str, Any],
    extractions: Sequence[tuple[PageResult, ProfileExtraction]],
    notes: dict[str, FieldNote],
    result: BuildResult,
    model: str | None,
    today: date,
) -> None:
    """Fill ``data`` (a profile dict) from the pages' extractions, field by field, preferring the page whose
    role fits the field and a value whose quote was found."""

    def ordered(name: str) -> list[tuple[PageResult, ProfileExtraction]]:
        roles = _FIELD_ROLES.get(name, _DEFAULT_ROLES)
        return sorted(extractions, key=lambda pe: roles.index(pe[0].role) if pe[0].role in roles else 9)

    def note(name: str, page: PageResult, quote: str | None) -> FieldNote:
        ok = quote_found(quote, page.text)
        n = FieldNote(
            field=name,
            source_url=page.url,
            how="page",
            quote=(quote or "")[:QUOTE_CHARS] or None,
            quote_ok=ok,
            model=model,
        )
        notes[name] = n
        return n

    # scope summary and topics
    for page, ex in ordered("scope"):
        if ex.scope_summary_en:
            scope = dict(data["scope"])
            scope["summary"] = {
                "en": ex.scope_summary_en.strip(),
                "zh": (ex.scope_summary_zh or "").strip() or None,
            }
            if ex.topics:
                scope["topics"] = [x.strip() for x in ex.topics if x.strip()][:10]
            if page.role in ("scope", "guide"):
                scope["url"] = page.url
            data["scope"] = scope
            note("scope", page, ex.scope_evidence)
            break

    def first_text(
        name: str, pick: Callable[[ProfileExtraction], Quoted | None]
    ) -> tuple[Quoted, PageResult] | None:
        found: tuple[Quoted, PageResult] | None = None
        for page, ex in ordered(name):
            value = pick(ex)
            if value is None or not value.value.strip():
                continue
            if quote_found(value.evidence, page.text):
                return value, page
            found = found or (value, page)
        return found

    def first_number(name: str, pick: Callable[[ProfileExtraction], Any]) -> tuple[Any, PageResult] | None:
        for page, ex in ordered(name):
            value = pick(ex)
            if value is None:
                continue
            if quote_found(getattr(value, "evidence", None), page.text):
                return value, page
            result.dropped.append(name)
        return None

    def first_list(
        name: str, pick: Callable[[ProfileExtraction], list[Any]]
    ) -> tuple[list[Any], PageResult] | None:
        for page, ex in ordered(name):
            items = [x for x in pick(ex) if getattr(x, "value", None) or getattr(x, "name", None)]
            if items:
                return items, page
        return None

    # article types
    got_types = first_list("article_types", lambda ex: ex.article_types)
    if got_types:
        items, page = got_types
        types: list[str] = []
        for item in items:
            norm = _article_type(item.value)
            if norm is None:
                result.unknown_article_types.append(item.value)
            elif norm.value not in types:
                types.append(norm.value)
        if types:
            data["article_types"] = types
            note("article_types", page, next((i.evidence for i in items if i.evidence), None))

    # length: numbers need a found quote; notes are text
    length: dict[str, Any] = {}
    length_note: tuple[PageResult, str | None] | None = None
    for key, pick in (("pages", lambda ex: ex.length_pages), ("words", lambda ex: ex.length_words)):
        got = first_number(f"length.{key}", pick)
        if got is not None:
            value, page = got
            if value.value > 0:
                length[key] = int(value.value)
                length_note = length_note or (page, value.evidence)
    got_notes = first_text("length", lambda ex: ex.length_notes)
    if got_notes is not None:
        length["notes"] = got_notes[0].value.strip()
        length_note = length_note or (got_notes[1], got_notes[0].evidence)
    if length and length_note is not None:
        data["length"] = length
        note("length", length_note[0], length_note[1])

    for name in ("template", "review_cycle"):
        got_text = first_text(name, lambda ex, n=name: getattr(ex, n))
        if got_text is not None:
            data[name] = got_text[0].value.strip()
            note(name, got_text[1], got_text[0].evidence)

    got_langs = first_list("languages", lambda ex: ex.languages)
    if got_langs:
        items, page = got_langs
        langs: list[str] = []
        for item in items:
            try:
                tag = normalize_language(item.value)
            except ValueError:
                continue
            if tag not in langs:
                langs.append(tag)
        if langs:
            data["languages"] = langs
            note("languages", page, next((i.evidence for i in items if i.evidence), None))

    got_contrib = first_list("contribution_types", lambda ex: ex.contribution_types)
    if got_contrib:
        items, page = got_contrib
        data["contribution_types"] = list(dict.fromkeys(i.value.strip() for i in items if i.value.strip()))[
            :15
        ]
        note("contribution_types", page, next((i.evidence for i in items if i.evidence), None))

    for page, ex in ordered("review_criteria"):
        if not ex.review_criteria:
            continue
        used: set[str] = set()
        criteria = []
        for c in ex.review_criteria[:12]:
            if not c.name.strip():
                continue
            criteria.append(
                {
                    "id": _criterion_id(c.id or c.name, used),
                    "name": {"en": c.name.strip()},
                    "weight": 1.0,  # Orange-authored: equal weights until a reviewer sets them
                    "description": c.description.strip(),
                }
            )
        if criteria:
            data["review_criteria"] = criteria
            note("review_criteria", page, next((c.evidence for c in ex.review_criteria if c.evidence), None))
            break

    got_apc = first_number("apc", lambda ex: ex.apc_amount)
    if got_apc is not None:
        value, page = got_apc
        currency = next((ex.apc_currency for p, ex in extractions if p is page and ex.apc_currency), None)
        data["apc"] = {
            "amount": float(value.value),
            "currency": (currency or "").upper() or None,
            "notes": None,
        }
        note("apc", page, value.evidence)

    got_rate = first_number("acceptance_rate", lambda ex: ex.acceptance_rate)
    if got_rate is not None:
        value, page = got_rate
        data["acceptance_rate"] = {
            "value": value.value,
            "source": page.url,
            "year": value.year,
            "submitted": value.submitted,
            "accepted": value.accepted,
        }
        note("acceptance_rate", page, value.evidence)

    for page, ex in ordered("ai_policy"):
        policy = ex.ai_policy
        if policy is None or not policy.summary.strip():
            continue
        placement = []
        for raw in policy.disclosure_placement:
            try:
                placement.append(DisclosurePlacement(str(raw).strip().casefold()).value)
            except ValueError:
                continue
        data["ai_policy"] = {
            "summary": policy.summary.strip(),
            "url": page.url,
            "disclosure_required": policy.disclosure_required,
            "disclosure_placement": list(dict.fromkeys(placement)),
            "ai_text_allowed": policy.ai_text_allowed,
            "ai_authorship_allowed": policy.ai_authorship_allowed,
            "retrieved_at": today.isoformat(),
            "expires_at": None,
        }
        note("ai_policy", page, policy.evidence)
        break


def _source_facts(
    data: dict[str, Any],
    source: dict[str, Any],
    sid: str,
    notes: dict[str, FieldNote],
    today: date,
    *,
    names: bool,
) -> None:
    """Deterministic OpenAlex facts of the venue's source record."""
    from orange_core.venues.facts import facts_from_openalex

    facts = facts_from_openalex(source)
    if facts is None:
        return
    url = source_url(sid)

    def mark(name: str) -> None:
        notes[name] = FieldNote(field=name, source_url=url, how="openalex")

    if names:
        data["name"] = {"en": facts.display_name, "zh": (data.get("name") or {}).get("zh")}
        mark("name")
        issns = [x for x in (normalize_issn(i) for i in facts.issns) if x]
        print_issn = normalize_issn(facts.issn_l) if facts.issn_l else (issns[0] if issns else None)
        if print_issn and not data.get("issn"):
            data["issn"] = print_issn
            mark("issn")
        others = [i for i in issns if i != data.get("issn")]
        if others and not data.get("eissn"):
            data["eissn"] = others[0]
            mark("eissn")
    data["openalex_id"] = sid
    mark("openalex_id")
    if facts.publisher:
        data["publisher"] = facts.publisher
        mark("publisher")
    systems = dict(data.get("systems") or {})
    systems["openalex"] = {
        "tier": "listed",
        "edition": None,
        "source": url,
        "retrieved_at": today.isoformat(),
    }
    data["systems"] = systems
    mark("systems.openalex")
    if facts.apc_usd is not None and not data.get("apc"):
        data["apc"] = {
            "amount": float(facts.apc_usd),
            "currency": "USD",
            "notes": "As listed by OpenAlex (apc_usd).",
        }
        mark("apc")


async def _auto_fields(
    data: dict[str, Any], literature: LiteratureService, sid: str, notes: dict[str, FieldNote], today: date
) -> None:
    """The auto-generated fields of §5.21: topic distribution (3 complete years) and exemplar DOIs."""
    dist = await topic_distribution(literature, sid, today)
    if dist is not None:
        scope = dict(data["scope"])
        scope["topic_distribution"] = dist.model_dump(mode="json")
        data["scope"] = scope
        notes["scope.topic_distribution"] = FieldNote(
            field="scope.topic_distribution",
            source_url=distribution_url(sid, dist.from_year, dist.to_year),
            how="openalex",
        )
    exemplars = await pick_exemplars(literature, sid, dist, today)
    if exemplars:
        data["exemplars"] = exemplars
        window = (dist.from_year, dist.to_year) if dist is not None else (today.year - 3, today.year - 1)
        notes["exemplars"] = FieldNote(
            field="exemplars", source_url=exemplars_url(sid, *window), how="openalex"
        )


def _disclaimer(like: str | None) -> dict[str, str]:
    if like:
        return {
            "en": (
                "Draft by orange-venue-builder. Facts carry sources (field_provenance). Evidence bar and dimension "
                f"weights are Orange-authored estimates copied from {like}; criterion weights are equal placeholders. "
                "None of them is an official standard."
            ),
            "zh": (
                f"由 orange-venue-builder 生成的草稿。事实字段都注明了来源（field_provenance）。证据门槛和维度权重是从 {like} "
                "复制的 Orange 估计，审稿标准权重为均等占位值，均非官方标准。"
            ),
        }
    return {
        "en": (
            "Draft by orange-venue-builder. Facts carry sources (field_provenance). Evidence bar, dimension weights "
            "and criterion weights are Orange-authored defaults, not official standards."
        ),
        "zh": "由 orange-venue-builder 生成的草稿。事实字段都注明了来源（field_provenance）。证据门槛、维度权重和审稿标准权重是 Orange 的默认值，非官方标准。",
    }


def _version_for(today: date) -> str:
    return f"{today.year}.{today.month:02d}.0"


def bump_version(previous: str, today: date) -> str:
    """Next ``profile_version``: ``YYYY.MM.N+1`` within the same month, else ``YYYY.MM.0``."""
    m = re.match(r"^(\d{4})\.(\d{1,2})\.(\d+)$", previous.strip())
    if m and int(m.group(1)) == today.year and int(m.group(2)) == today.month:
        return f"{today.year}.{today.month:02d}.{int(m.group(3)) + 1}"
    return _version_for(today)


async def draft_profile(
    request: DraftRequest,
    *,
    literature: LiteratureService,
    client: httpx.AsyncClient | None,
    today: date,
    runtime: AgentRuntime | None = None,
    model: ModelRef | None = None,
    like_profile: VenueProfile | None = None,
    prompts: PromptRegistry | None = None,
) -> BuildResult:
    """A draft profile (module docstring). ``runtime`` / ``model`` ``None``: no LLM extraction (OpenAlex facts
    only; pages are still read so the review lists them). Raises :class:`AmbiguousVenue` when only a name was
    given and it does not name exactly one OpenAlex source; literature errors propagate."""
    if not request.profile_id.startswith("venue/"):
        raise ValueError("a venue-builder draft is a specific venue: its id starts with 'venue/'")
    notes: dict[str, FieldNote] = {}
    # 1. OpenAlex source
    sid: str | None = None
    source: dict[str, Any] | None = None
    if request.openalex_id:
        sid = normalize_source_id(request.openalex_id)
        source, _ = await literature.venue_source(sid)
    elif request.issn:
        source, _ = await literature.venue_source(request.issn)
    elif request.name:
        candidates = await literature.venue_candidates(request.name)
        exact = [
            c for c in candidates if str(c.get("display_name") or "").casefold() == request.name.casefold()
        ]
        if len(exact) != 1:
            raise AmbiguousVenue(request.name, candidates)
        source = exact[0]
    if source is not None and source.get("id"):
        sid = normalize_source_id(str(source["id"]))
    name = (
        request.name
        or (str(source.get("display_name")) if source else "")
        or request.profile_id.split("/", 1)[1]
    )
    data: dict[str, Any] = {
        "id": request.profile_id,
        "schema_version": 1,
        "kind": ProfileKind.VENUE.value,
        "profile_version": _version_for(today),
        "name": {"en": name, "zh": None},
        "venue_type": request.venue_type.value,
        "discipline": request.discipline,
        "issn": normalize_issn(request.issn) if request.issn else None,
        "eissn": None,
        "openalex_id": None,
        "publisher": None,
        "systems": {},
        "scope": {
            "summary": {"en": f"{name} (scope not extracted yet: see the review checklist).", "zh": None},
            "url": request.scope or request.guide,
            "topics": [],
            "topic_distribution": None,
        },
        "article_types": [],
        "contribution_types": [],
        "length": None,
        "template": None,
        "languages": [],
        "review_criteria": [],
        "evidence_bar": EvidenceBar().model_dump(mode="json", by_alias=True),
        "weights": {},
        "acceptance_rate": None,
        "review_cycle": None,
        "apc": None,
        "ai_policy": None,
        "warnings": [],
        "exemplars": [],
        "field_provenance": {},
        "disclaimer": _disclaimer(request.like),
        "default_confidence": Confidence.LOW.value,
        "notes": None,
    }
    if like_profile is not None:
        data["evidence_bar"] = like_profile.evidence_bar.model_dump(mode="json", by_alias=True)
        data["weights"] = {d.value: w for d, w in like_profile.weights.items()}
        notes["evidence_bar"] = FieldNote(
            field="evidence_bar", source_url="", how="estimate", tier=like_profile.id
        )
        notes["weights"] = FieldNote(field="weights", source_url="", how="estimate", tier=like_profile.id)
    if source is not None and sid is not None:
        _source_facts(data, source, sid, notes, today, names=True)
        if source.get("topics") and not data["scope"]["topics"]:
            data["scope"] = {
                **data["scope"],
                "topics": [
                    str(x.get("display_name"))
                    for x in source["topics"]
                    if isinstance(x, dict) and x.get("display_name")
                ][:10],
            }
        await _auto_fields(data, literature, sid, notes, today)
    # 2. pages
    result = BuildResult(profile=VenueProfile.model_validate(data))
    pages: list[PageResult] = []
    if client is not None:
        seen: set[str] = set()
        for role, url in (
            ("scope", request.scope),
            ("guide", request.guide),
            ("ai_policy", request.ai_policy),
        ):
            if url and url not in seen:
                seen.add(url)
                pages.append(await read_page(client, role, url, allow_hosts=request.allow_hosts, today=today))  # type: ignore[arg-type]
    result.pages = pages
    # 3. extraction
    if runtime is not None and model is not None:
        result.model = model.ref
        extractions: list[tuple[PageResult, ProfileExtraction]] = []
        for page in pages:
            if not page.ok:
                continue
            ex, usage, error = await extract_page(
                runtime, model, page, venue_name=name, venue_type=request.venue_type.value, prompts=prompts
            )
            result.usage = result.usage + usage
            if ex is None:
                result.llm_errors.append(f"{page.url}: {error}")
                continue
            extractions.append((page, ex))
        _apply_extractions(data, extractions, notes, result, model.ref, today)
    elif not data["scope"]["topics"] and data["scope"]["topic_distribution"]:
        data["scope"]["topics"] = [x["name"] for x in data["scope"]["topic_distribution"]["topics"][:10]]
    if source is not None and sid is not None and "scope" not in notes:
        topics = data["scope"]["topics"]
        if topics:
            summary = f"Topics of the venue's recent papers (OpenAlex): {', '.join(topics[:6])}."
            data["scope"] = {**data["scope"], "summary": {"en": summary, "zh": None}}
            notes["scope"] = FieldNote(field="scope", source_url=source_url(sid), how="openalex")
    profile = VenueProfile.model_validate(data)
    result.profile = _stamp(profile, notes, today)
    result.notes = notes
    return result


# --------------------------------------------------------------------------------------------
# refresh
# --------------------------------------------------------------------------------------------

_DIFF_IGNORE = frozenset({"field_provenance", "profile_version"})


def _comparable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _comparable(v) for k, v in value.items() if k not in ("retrieved_at",)}
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    return value


def profile_diff(old: VenueProfile, new: VenueProfile) -> list[str]:
    """Names of the fields whose values differ (``scope.topic_distribution`` on its own; retrieval dates and
    provenance ignored)."""
    a, b = old.model_dump(mode="json"), new.model_dump(mode="json")
    out: list[str] = []
    for key in b:
        if key in _DIFF_IGNORE:
            continue
        if key == "scope":
            sa, sb = dict(a.get("scope") or {}), dict(b.get("scope") or {})
            if _comparable(sa.pop("topic_distribution", None)) != _comparable(
                sb.pop("topic_distribution", None)
            ):
                out.append("scope.topic_distribution")
            if sa != sb:
                out.append("scope")  # i18n: allow — stable field name (schema key, plan §5.13)
            continue
        if _comparable(a.get(key)) != _comparable(b.get(key)):
            out.append(key)
    return out


def profile_urls(profile: VenueProfile) -> list[tuple[PageRole, str]]:
    """The pages a ``--pages`` refresh reads again: the scope URL, the AI-policy URL and the other non-OpenAlex
    provenance URLs (as author-guide pages)."""
    out: list[tuple[PageRole, str]] = []
    seen: set[str] = set()

    def add(role: PageRole, url: str | None) -> None:
        if (
            url
            and url not in seen
            and (urlparse(url).hostname or "") not in ("api.openalex.org", "openalex.org")
        ):
            seen.add(url)
            out.append((role, url))

    add("scope", profile.scope.url)
    add("ai_policy", profile.ai_policy.url if profile.ai_policy else None)
    for prov in profile.field_provenance.values():
        add("guide", prov.source_url)
    return out


async def refresh_profile(
    profile: VenueProfile,
    *,
    literature: LiteratureService,
    today: date,
    auto_only: bool = False,
    pages: bool = False,
    client: httpx.AsyncClient | None = None,
    runtime: AgentRuntime | None = None,
    model: ModelRef | None = None,
    allow_hosts: Iterable[str] = (),
    prompts: PromptRegistry | None = None,
) -> BuildResult:
    """Re-run the OpenAlex parts (``auto_only``: topic distribution, exemplars and OpenAlex id only) and, with
    ``pages``, the extraction from the profile's own URLs. Returns the new profile with the diff; the version
    is bumped and provenance re-stamped only for fields that changed."""
    notes: dict[str, FieldNote] = {}
    data = profile.model_dump(mode="json", by_alias=True)
    result = BuildResult(profile=profile, diff=[])
    sid = await resolve_source_id(literature, profile)
    if sid is not None:
        if not auto_only:
            source, _ = await literature.venue_source(sid)
            if source:
                _source_facts(data, source, sid, notes, today, names=False)
        elif profile.openalex_id != sid:
            data["openalex_id"] = sid
            notes["openalex_id"] = FieldNote(field="openalex_id", source_url=source_url(sid), how="openalex")
        await _auto_fields(data, literature, sid, notes, today)
    if pages and not auto_only and client is not None:
        read = [
            await read_page(client, role, url, allow_hosts=allow_hosts, today=today)
            for role, url in profile_urls(profile)
        ]
        result.pages = read
        if runtime is not None and model is not None:
            result.model = model.ref
            extractions = []
            for page in read:
                if not page.ok:
                    continue
                ex, usage, error = await extract_page(
                    runtime,
                    model,
                    page,
                    venue_name=profile.name.en,
                    venue_type=profile.venue_type.value,
                    prompts=prompts,
                )
                result.usage = result.usage + usage
                if ex is None:
                    result.llm_errors.append(f"{page.url}: {error}")
                    continue
                extractions.append((page, ex))
            _apply_extractions(data, extractions, notes, result, model.ref, today)
    candidate = VenueProfile.model_validate(data)
    changed = profile_diff(profile, candidate)
    # provenance only for fields that changed (an unchanged field keeps its earlier provenance and dates)
    kept = {
        name: note
        for name, note in notes.items()
        if name in changed
        or any(name.startswith(f"{c}.") for c in changed)
        or any(c.startswith(f"{name}.") for c in changed)
    }
    if changed:
        candidate = candidate.model_copy(
            update={"profile_version": bump_version(profile.profile_version, today)}
        )
        candidate = _stamp(candidate, kept, today)
        result.profile = candidate
    result.diff = changed
    result.notes = kept
    return result


# --------------------------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------------------------


def profile_yaml(profile: VenueProfile, today: date) -> str:
    """The profile as YAML in the layout of the built-in files (two header comment lines, field order kept)."""
    header = (
        f"# Venue profile {profile.id}. Draft by {BUILDER_NAME} {BUILDER_VERSION} on {today.isoformat()}: every factual field\n"
        "# has field_provenance; a person must check each one before it is merged (plan 5.21).\n"
        "# Schema: orange_core.venues.schema.VenueProfile (JSON Schema: schemas/venues/profile.schema.json).\n"
    )
    body = yaml.safe_dump(
        profile.model_dump(mode="json", by_alias=True), sort_keys=False, allow_unicode=True, width=120
    )
    return header + body


def _summary(value: Any, limit: int = 160) -> str:
    if value is None:
        return "—"
    if isinstance(value, dict):
        if "en" in value and set(value) <= {"en", "zh"}:
            value = value.get("en")
        elif "topics" in value and "works" in value:
            tops = ", ".join(f"{x['name']} ({x['share'] * 100:.0f}%)" for x in value.get("topics", [])[:5])
            value = f"{value.get('works')} works {value.get('from_year')}–{value.get('to_year')}: {tops}"
        elif "summary" in value:
            value = value.get("summary")
        elif "amount" in value:
            value = f"{value.get('amount')} {value.get('currency') or ''}".strip()
    if isinstance(value, list):
        value = ", ".join(
            str(v.get("name", {}).get("en") if isinstance(v, dict) and isinstance(v.get("name"), dict) else v)
            for v in value
        )
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _field_value(profile: VenueProfile, name: str) -> Any:
    data: Any = profile.model_dump(mode="json", by_alias=True)
    for part in name.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


_EMPTY_FIELDS = (
    "scope",
    "article_types",
    "length",
    "template",
    "languages",
    "review_criteria",
    "contribution_types",
    "review_cycle",
    "apc",
    "acceptance_rate",
    "ai_policy",
    "exemplars",
    "scope.topic_distribution",
)


def review_markdown(
    result: BuildResult, locale: str, today: date, *, built_in_dir: str = "content/kb-venues/venues/"
) -> str:
    """``<slug>.review.md``: the reviewer's checklist (every field with value, source, dates, how it was obtained
    and the quote check; failed pages; empty fields; the refresh diff; the next steps)."""
    p = result.profile
    lines = [
        f"# {t('venues.builder.review.title', locale, name=p.name.en, id=p.id)}",
        "",
        t("venues.builder.review.intro", locale, tool=BUILDER_NAME, date=today.isoformat()),
        "",
    ]
    if result.diff is not None:
        lines += [f"## {t('venues.builder.review.changes', locale)}", ""]
        if result.diff:
            lines += [f"- {name}" for name in result.diff]
            lines += ["", t("venues.builder.review.version", locale, version=p.profile_version)]
        else:
            lines.append(t("venues.builder.review.no_changes", locale))
        lines.append("")
    lines += [f"## {t('venues.builder.review.fields', locale)}", ""]
    expiry = {k: v for k, v in ((k, pr.expires_at) for k, pr in p.field_provenance.items())}
    for name, note in result.notes.items():
        value = _summary(_field_value(p, name))
        if note.how == "estimate":
            lines.append(
                f"- [ ] **{name}**: {value} — {t('venues.builder.review.estimate', locale, tier=note.tier)}"
            )
            continue
        lines.append(
            "- [ ] "
            + t(
                "venues.builder.review.field",
                locale,
                field=name,
                value=value,
                source=note.source_url,
                retrieved=today.isoformat(),
                expires=(expiry.get(name) or today).isoformat(),
            )
        )
        if note.how == "openalex":
            lines.append(f"  - {t('venues.builder.review.how_openalex', locale)}")
        else:
            lines.append(f"  - {t('venues.builder.review.how_page', locale, model=note.model or '-')}")
            if note.quote:
                lines.append(f"  - > {note.quote}")
            lines.append(
                f"  - {t('venues.builder.review.quote_ok' if note.quote_ok else 'venues.builder.review.quote_missing', locale)}"
            )
    if not result.notes:
        lines.append(t("venues.builder.review.nothing_set", locale))
    lines.append("")
    if result.dropped:
        lines += [f"## {t('venues.builder.review.dropped', locale)}", ""]
        lines += [f"- {t('venues.builder.review.dropped_item', locale, field=d)}" for d in dict.fromkeys(result.dropped)]
        lines.append("")
    if result.unknown_article_types:
        lines += [
            t("venues.builder.review.unknown_types", locale, types=", ".join(result.unknown_article_types)),
            "",
        ]
    failed = [pg for pg in result.pages if not pg.ok]
    if failed or result.llm_errors:
        lines += [f"## {t('venues.builder.review.failed_pages', locale)}", ""]
        for pg in failed:
            lines.append(f"- {pg.url}: {_page_error(pg.error, locale)}")
        lines += [f"- {e}" for e in result.llm_errors]
        lines.append("")
    truncated = [pg for pg in result.pages if pg.truncated]
    for pg in truncated:
        lines += [t("venues.builder.review.truncated", locale, url=pg.url, chars=PAGE_TEXT_CHARS), ""]
    empty = [f for f in _EMPTY_FIELDS if _field_value(p, f) in (None, [], {}, "") and f not in result.notes]
    if empty:
        lines += [f"## {t('venues.builder.review.empty', locale)}", "", ", ".join(empty), ""]
    lines += [
        f"## {t('venues.builder.review.next', locale)}",
        "",
        f"1. {t('venues.builder.review.next_check', locale)}",
        f"2. {t('venues.builder.review.next_verified_by', locale)}",
        f"3. {t('venues.builder.review.next_copy', locale, folder=built_in_dir, slug=p.slug)}",
        f"4. {t('venues.builder.review.next_manifest', locale)}",
        f"5. {t('venues.builder.review.next_pr', locale)}",
        "",
    ]
    return "\n".join(lines)


def _page_error(code: str | None, locale: str) -> str:
    code = code or "unknown"
    if code.startswith("http_"):
        return t("venues.builder.page.http", locale, status=code[5:])
    if code.startswith("host_refused:"):
        return t("venues.builder.page.host_refused", locale, host=code.split(":", 1)[1])
    return t(f"venues.builder.page.{code}", locale)


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def write_draft(result: BuildResult, out_dir: Path, locale: str, today: date) -> tuple[Path, Path]:
    """Write ``<slug>.yaml`` and ``<slug>.review.md`` into ``out_dir``; :class:`OutputRefused` inside the
    built-in profiles (``content/kb-venues``)."""
    from orange_core.resources import content_root

    builtin = content_root() / "kb-venues"
    if _inside(out_dir, builtin):
        raise OutputRefused(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = result.profile.slug
    yaml_path = out_dir / f"{slug}.yaml"
    review_path = out_dir / f"{slug}.review.md"
    yaml_path.write_text(profile_yaml(result.profile, today), encoding="utf-8")
    review_path.write_text(review_markdown(result, locale, today), encoding="utf-8")
    return yaml_path, review_path


def load_profile_file(path: Path) -> VenueProfile:
    """A profile YAML file (raises ``ValueError`` with the validation message when invalid)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        return VenueProfile.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"{path}: {exc}") from None
