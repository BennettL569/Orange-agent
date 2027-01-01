"""Venue and tier profiles (plan §5.4 item 1, D11a, §5.21).

A profile is a YAML file (see ``content/kb-venues``) describing either one concrete venue
(``venue/<slug>``, e.g. ``venue/neurips``) or a *tier class* (``tier/<slug>``, e.g.
``tier/ccf-a-ai-ml-conf``). Tier profiles are Orange-authored empirical profiles and must say so in
``disclaimer``. ``default_confidence`` is the highest confidence any verdict against the profile may
carry; it must be ``low`` for every non-CS profile and every Chinese-language journal (plan §5.4
item 5, D9: no public review data to calibrate against). ``discipline`` defaults to ``general``
(non-CS), so a profile has to say ``discipline: cs`` explicitly to claim more.

Article types use one controlled vocabulary (:class:`ArticleType`); common spellings are mapped onto
it (``Research Article`` → ``research_article``, ``survey`` → ``review_article``).

Facts carry provenance: ``field_provenance`` maps a field name (top-level, or dotted such as
``systems.ccf`` or ``scope.topic_distribution``) to :class:`Provenance`.

Auto-generated fields (§5.4 item 1, §5.21 "主题分布、示范论文 DOI，由定时任务自动生成"): ``openalex_id`` (the
venue's OpenAlex *source*), ``scope.topic_distribution`` (:class:`TopicDistribution`, the OpenAlex topic shares of
the last three complete years) and ``exemplars`` (DOIs only) are written by ``orange-venue-builder``
(:mod:`orange_core.venues.builder`) from OpenAlex data; a human checks them in a PR like every other field. Expiry (§5.21): conference profiles 12 months, journal
profiles 24 months, AI-policy fields 6 months after ``retrieved_at`` unless ``expires_at`` says
otherwise; :func:`expired_fields` lists what is stale at a given time.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticCustomError

from orange_core.shared_types import Confidence, Dimension, PageCount
from orange_core.venues.errors import InvalidTier
from orange_core.venues.systems import SYSTEMS, canonical_system_id, normalize_tier

__all__ = [
    "AI_POLICY_EXPIRY_MONTHS",
    "ARTICLE_TYPE_ALIASES",
    "CONFERENCE_EXPIRY_MONTHS",
    "CONFIDENCE_ORDER",
    "JOURNAL_EXPIRY_MONTHS",
    "VENUE_PROFILE_SCHEMA_VERSION",
    "AcceptanceRate",
    "AiPolicy",
    "Apc",
    "ArticleType",
    "Discipline",
    "DisclosurePlacement",
    "EvidenceBar",
    "Length",
    "LocalizedText",
    "ProfileKind",
    "ProfileWarning",
    "Provenance",
    "ReviewCriterion",
    "Scope",
    "SystemRank",
    "TopicDistribution",
    "TopicShare",
    "VenueProfile",
    "VenueType",
    "add_months",
    "article_type_accepted",
    "confidence_min",
    "expired_fields",
    "expiry_for",
    "field_expiry_dates",
    "issn_checksum_ok",
    "normalize_article_type",
    "normalize_issn",
    "normalize_language",
    "normalize_source_id",
]

#: Format version of venue profile files (plan §5.19). A file written for a newer format is refused
#: ("upgrade Orange") instead of being half-read; the JSON Schema is ``schemas/venues/profile.schema.json``.
#: 2 added "my own statement" as a source and acceptance rates without one; 3 what the page limit counts and
#: whether reviewers see the names (``length.counts``, ``length.uncounted_sections``, ``author_names``). A file
#: says the lowest version that has all it uses.
VENUE_PROFILE_SCHEMA_VERSION = 3

CONFERENCE_EXPIRY_MONTHS = 12
JOURNAL_EXPIRY_MONTHS = 24
AI_POLICY_EXPIRY_MONTHS = 6

CONFIDENCE_ORDER: dict[Confidence, int] = {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}

_ID_RE = re.compile(r"^(tier|venue)/[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_URL_RE = re.compile(r"^https?://\S+$")
_DIM_VALUES = {d.value for d in Dimension}


_ISSN_RE = re.compile(r"^(\d{4})-?(\d{3}[\dX])$")


def normalize_issn(value: str | None) -> str | None:
    """``"0018-9448"`` form (upper-case ``X``) or ``None`` if ``value`` does not look like an ISSN.

    The check digit is not enforced here (real lists contain typos); see :func:`issn_checksum_ok`.
    """
    if value is None:
        return None
    text = str(value).strip().upper().replace(" ", "")
    for prefix in ("ISSN:", "EISSN:", "ISSN", "EISSN"):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    m = _ISSN_RE.match(text.replace("\u2010", "-").replace("\u2013", "-"))
    if m is None:
        return None
    return f"{m.group(1)}-{m.group(2)}"


def issn_checksum_ok(issn: str) -> bool:
    """True if the ISSN check digit (mod 11) is correct; ``issn`` must be normalised."""
    digits = issn.replace("-", "")
    if len(digits) != 8:
        return False
    total = sum(int(c) * w for c, w in zip(digits[:7], range(8, 1, -1), strict=True))
    check = (11 - total % 11) % 11
    expected = "X" if check == 10 else str(check)
    return digits[7] == expected


class ProfileKind(StrEnum):
    TIER = "tier"
    VENUE = "venue"


class VenueType(StrEnum):
    CONFERENCE = "conference"
    JOURNAL = "journal"


class Discipline(StrEnum):
    """Broad field of a profile. Only ``cs`` profiles may claim more than low confidence."""

    CS = "cs"
    ENGINEERING = "engineering"
    SCIENCE = "science"
    GENERAL = "general"


class ArticleType(StrEnum):
    """Controlled vocabulary of article types (profiles and points must use these values).

    ``full_paper`` (conference) and ``research_article`` (journal) are the same regular paper, and
    ``short_paper`` / ``short_communication`` the same short paper, for feasibility checks.
    """

    FULL_PAPER = "full_paper"
    SHORT_PAPER = "short_paper"
    WORKSHOP_PAPER = "workshop_paper"
    RESEARCH_ARTICLE = "research_article"
    SHORT_COMMUNICATION = "short_communication"
    REVIEW_ARTICLE = "review_article"
    PREPRINT = "preprint"


#: Other spellings (normalised: casefolded, spaces / ``-`` → ``_``) → :class:`ArticleType`.
ARTICLE_TYPE_ALIASES: dict[str, ArticleType] = {
    "full": ArticleType.FULL_PAPER,
    "long_paper": ArticleType.FULL_PAPER,
    "regular_paper": ArticleType.FULL_PAPER,
    "main_track": ArticleType.FULL_PAPER,
    "conference_paper": ArticleType.FULL_PAPER,
    "short": ArticleType.SHORT_PAPER,
    "workshop": ArticleType.WORKSHOP_PAPER,
    "article": ArticleType.RESEARCH_ARTICLE,
    "research_paper": ArticleType.RESEARCH_ARTICLE,
    "regular_article": ArticleType.RESEARCH_ARTICLE,
    "original_article": ArticleType.RESEARCH_ARTICLE,
    "original_research": ArticleType.RESEARCH_ARTICLE,
    "journal_article": ArticleType.RESEARCH_ARTICLE,
    "letter": ArticleType.SHORT_COMMUNICATION,
    "brief_communication": ArticleType.SHORT_COMMUNICATION,
    "rapid_communication": ArticleType.SHORT_COMMUNICATION,
    "technical_note": ArticleType.SHORT_COMMUNICATION,
    "review": ArticleType.REVIEW_ARTICLE,
    "survey": ArticleType.REVIEW_ARTICLE,
    "survey_paper": ArticleType.REVIEW_ARTICLE,
    "arxiv": ArticleType.PREPRINT,
    "研究论文": ArticleType.RESEARCH_ARTICLE,
    "综述": ArticleType.REVIEW_ARTICLE,
    "短文": ArticleType.SHORT_COMMUNICATION,
    "预印本": ArticleType.PREPRINT,
}

_ARTICLE_TYPE_GROUP: dict[ArticleType, str] = {
    ArticleType.FULL_PAPER: "regular",
    ArticleType.RESEARCH_ARTICLE: "regular",
    ArticleType.SHORT_PAPER: "short",
    ArticleType.SHORT_COMMUNICATION: "short",
}


def normalize_article_type(value: Any) -> ArticleType | None:
    """The :class:`ArticleType` for ``value`` (case-, space- and hyphen-insensitive, aliases
    accepted), or ``None`` when it is not a known article type."""
    if value is None:
        return None
    raw = getattr(value, "value", value)
    text = re.sub(r"[\s\-]+", "_", str(raw).strip().casefold()).strip("_")
    if not text:
        return None
    try:
        return ArticleType(text)
    except ValueError:
        return ARTICLE_TYPE_ALIASES.get(text)


def article_type_accepted(accepted: list[ArticleType], article_type: ArticleType) -> bool:
    """True if ``article_type`` is in ``accepted`` or equivalent to one of them (regular paper:
    ``full_paper`` ≡ ``research_article``; short paper: ``short_paper`` ≡ ``short_communication``)."""
    if article_type in accepted:
        return True
    group = _ARTICLE_TYPE_GROUP.get(article_type)
    return group is not None and any(_ARTICLE_TYPE_GROUP.get(a) == group for a in accepted)


_LANGUAGE_NAMES: dict[str, str] = {
    "english": "en",
    "英文": "en",
    "英语": "en",
    "chinese": "zh-CN",
    "simplified chinese": "zh-CN",
    "mandarin": "zh-CN",
    "中文": "zh-CN",
    "汉语": "zh-CN",
    "简体中文": "zh-CN",
    "traditional chinese": "zh-TW",
    "繁体中文": "zh-TW",
}
_LANG_TAG_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


def normalize_language(value: str) -> str:
    """Canonical BCP-47-like tag for a paper language (``"en-US"`` → ``"en"``, ``"zh_CN"`` /
    ``"Chinese"`` / ``"中文"`` → ``"zh-CN"``); raises ``ValueError`` for anything that is not a
    language tag (e.g. ``"Klingon language"``)."""
    from orange_core.i18n import normalize_locale

    text = str(value).strip()
    named = _LANGUAGE_NAMES.get(text.casefold())
    tag = named or normalize_locale(text)
    if not text or not _LANG_TAG_RE.match(tag):
        raise ValueError(f"not a language tag (use e.g. 'en' or 'zh-CN'): {value!r}")
    return tag


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LocalizedText(_Model):
    """English text plus an optional Simplified Chinese version. YAML may give a plain string (= ``en``)."""

    en: str = Field(min_length=1)
    zh: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_str(cls, value: Any) -> Any:
        if isinstance(value, str):
            return {"en": value}
        return value

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema: Any, handler: Any) -> dict[str, Any]:
        # the exported JSON Schema must accept what the YAML may hold: a plain string means ``en``
        schema = handler.resolve_ref_schema(handler(core_schema))
        return {"anyOf": [{"type": "string", "minLength": 1}, dict(schema)], "title": "LocalizedText"}

    def get(self, locale: str | None = None) -> str:
        """Text for ``locale`` (``zh*`` → ``zh`` if present, else English)."""
        if locale and locale.lower().startswith("zh") and self.zh:
            return self.zh
        return self.en


def _check_url(value: str | None) -> str | None:
    if value is not None and not _URL_RE.match(value):
        raise ValueError(f"not an http(s) URL: {value!r}")
    return value


class SystemRank(_Model):
    """Rank of the venue (or the defining rank of a tier class) in one evaluation system."""

    tier: str
    edition: str | None = None
    source: str | None = None  # URL of the list / data file the rank comes from
    retrieved_at: date | None = None


_SOURCE_ID_RE = re.compile(r"^(?:https?://(?:api\.)?openalex\.org/(?:sources/)?|openalex:)?(s\d+)$", re.IGNORECASE)


def normalize_source_id(value: str) -> str:
    """Canonical OpenAlex source id (``S148709879``) from ``S148709879``, ``s148709879``,
    ``https://openalex.org/S148709879`` or ``openalex:S148709879``; raises ``ValueError`` for anything else
    (a work id ``W…``, another URL)."""
    m = _SOURCE_ID_RE.match(str(value or "").strip())
    if m is None:
        raise ValueError(f"not an OpenAlex source id (S followed by digits): {value!r}")
    return m.group(1).upper()


#: At most this many topics are kept in a :class:`TopicDistribution`.
MAX_DISTRIBUTION_TOPICS = 25


class TopicShare(_Model):
    """One OpenAlex topic of a venue's works: its share of all works of the window (0–1) and the count."""

    id: str | None = None  # OpenAlex topic id (``T10173``)
    name: str = Field(min_length=1)
    share: float = Field(ge=0, le=1)
    count: int = Field(ge=0)

    @field_validator("id")
    @classmethod
    def _topic_id(cls, v: str | None) -> str | None:
        if v is None:
            return None
        text = str(v).strip().rsplit("/", 1)[-1].upper()
        if not re.match(r"^T\d+$", text):
            raise ValueError(f"not an OpenAlex topic id: {v!r}")
        return text


class TopicDistribution(_Model):
    """Topic distribution of a venue (plan §5.4 item 1 "近 3 年的 OpenAlex 主题分布"): the primary topics of the
    works the venue published in ``from_year``–``to_year``. ``works`` is every work of the window (works without a
    primary topic included), so the shares of the listed topics add up to at most 1."""

    source: str  # OpenAlex source id the counts are for
    from_year: int = Field(ge=1900, le=2200)
    to_year: int = Field(ge=1900, le=2200)
    works: int = Field(ge=0)
    topics: list[TopicShare] = Field(default_factory=list, max_length=MAX_DISTRIBUTION_TOPICS)
    retrieved_at: date

    @field_validator("source")
    @classmethod
    def _source(cls, v: str) -> str:
        return normalize_source_id(v)

    @field_validator("topics")
    @classmethod
    def _shares(cls, topics: list[TopicShare]) -> list[TopicShare]:
        if sum(t.share for t in topics) > 1 + 1e-6:
            raise ValueError("the topic shares add up to more than 1")
        return sorted(topics, key=lambda t: (-t.share, t.name))

    @model_validator(mode="after")
    def _window(self) -> TopicDistribution:
        if self.from_year > self.to_year:
            raise ValueError(f"from_year {self.from_year} is after to_year {self.to_year}")
        return self


class Scope(_Model):
    """Aims & scope: link to the original plus a short summary (never a bulk copy, §5.21), hand-written
    ``topics`` and, for a specific venue, the auto-generated ``topic_distribution``."""

    summary: LocalizedText
    url: str | None = None
    topics: list[str] = Field(default_factory=list)
    topic_distribution: TopicDistribution | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return _check_url(v)


class Length(_Model):
    pages: int | None = Field(default=None, ge=1)
    words: int | None = Field(default=None, ge=1)
    notes: str | None = None
    counts: PageCount | None = None
    """What ``pages`` counts; ``None``: not stated."""
    uncounted_sections: list[str] | None = None
    """Sections at the end of the main text that do not count (``ethics``; also when called ``ethics-statement``)."""

    @field_validator("uncounted_sections")
    @classmethod
    def _section_names(cls, v: list[str] | None, info: ValidationInfo) -> list[str] | None:
        """As the files of a paper's sections are named; an empty list is not stored (an older Orange reads the file).
        Refused with a limit that counts more than the main text: these sections stand before the references."""
        names = ["-".join(name.replace("_", " ").split()).lower() for name in v or []]
        found = list(dict.fromkeys(n for n in names if n)) or None
        if found and info.data.get("counts") in ("with_references", "all"):
            raise PydanticCustomError("uncounted_sections", "only possible when the limit counts the main text only")
        return found


class ReviewCriterion(_Model):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: LocalizedText
    weight: float = Field(gt=0)
    description: str = ""


class EvidenceBar(_Model):
    """Minimum point scores (0–5 rubric, plan §5.3) a target expects. ``E_min`` ``None``: no evidence bar."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    N_min: float = Field(0.0, ge=0, le=5)
    S_min: float = Field(0.0, ge=0, le=5)
    E_min: float | None = Field(default=None, ge=0, le=5)
    requires_experiment: bool = False
    min_seeds: int | None = Field(default=None, ge=1)
    notes: str | None = None


class AcceptanceRate(_Model):
    """An acceptance rate. ``source`` is a public URL — Orange never invents statistics; only a user's own
    profile may leave it out (their own statement, or unconfirmed)."""

    value: float = Field(ge=0, le=1)
    source: str | None = None
    year: int | None = None
    submitted: int | None = Field(default=None, ge=0)
    accepted: int | None = Field(default=None, ge=0)

    @field_validator("source")
    @classmethod
    def _src(cls, v: str | None) -> str | None:
        _check_url(v)
        return v


class Apc(_Model):
    amount: float | None = Field(default=None, ge=0)
    currency: str | None = None
    notes: str | None = None


class DisclosurePlacement(StrEnum):
    """Where a venue wants the AI-use statement (plan §5.11 "披露声明放到期刊要求的位置")."""

    ACKNOWLEDGEMENTS = "acknowledgements"
    METHODS = "methods"
    DEDICATED_SECTION = "dedicated_section"  # its own section, before the references
    SUBMISSION_FORM = "submission_form"
    COVER_LETTER = "cover_letter"


class AiPolicy(_Model):
    """Generative-AI policy of the venue / publisher. ``None`` flags mean "unknown"."""

    summary: str
    url: str | None = None
    disclosure_required: bool | None = None
    disclosure_placement: list[DisclosurePlacement] = Field(default_factory=list)
    """Where the statement goes (empty: unknown; Orange then uses a dedicated section)."""
    ai_text_allowed: bool | None = None  # False: AI-generated text is prohibited
    ai_authorship_allowed: bool | None = None
    retrieved_at: date | None = None
    expires_at: date | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return _check_url(v)


class ProfileWarning(_Model):
    """A warning flag (预警标记), e.g. ``cas_warning_list``, ``discontinued``, ``predatory_suspected``."""

    code: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    note: str | None = None
    source: str | None = None


class Provenance(_Model):
    """Where a value comes from: a page (``source_url``) or the user's own statement, and the date checked."""

    source_url: str | None = None
    own_statement: bool = False
    """The user states it; there is no page."""
    retrieved_at: date
    verified_by: str | None = None  # person / process that checked the value
    expires_at: date | None = None

    @field_validator("source_url")
    @classmethod
    def _source_url(cls, v: str | None) -> str | None:
        _check_url(v)
        return v

    @model_validator(mode="after")
    def _one_source(self) -> Provenance:
        if (self.source_url is None) != self.own_statement:
            raise PydanticCustomError(
                "source_choice", "give exactly one of source_url and own_statement: true"
            )
        return self


class VenueProfile(_Model):
    """A venue or tier-class profile (plan §5.4 item 1). Validates the rules of §5.21 / D9."""

    id: str
    schema_version: int = Field(VENUE_PROFILE_SCHEMA_VERSION, ge=1)
    """Format version of the file (plan §5.19); a newer version than this Orange reads is refused."""
    kind: ProfileKind
    profile_version: str
    name: LocalizedText
    venue_type: VenueType
    discipline: Discipline = Discipline.GENERAL  # non-CS unless stated: higher confidence must be opted into
    issn: str | None = None
    eissn: str | None = None
    openalex_id: str | None = None
    """The venue's OpenAlex source id (``S148709879``): where its recent works, topic distribution and
    exemplars come from (auto-generated fields, §5.21)."""
    publisher: str | None = None
    systems: dict[str, SystemRank] = Field(default_factory=dict)
    scope: Scope
    article_types: list[ArticleType] = Field(default_factory=list)
    contribution_types: list[str] = Field(default_factory=list)  # venue-specific, e.g. NeurIPS "theory"
    length: Length | None = None
    template: str | None = None
    languages: list[str] = Field(default_factory=list)
    review_criteria: list[ReviewCriterion] = Field(default_factory=list)
    evidence_bar: EvidenceBar = Field(default_factory=EvidenceBar)
    weights: dict[Dimension, float] = Field(default_factory=dict)
    acceptance_rate: AcceptanceRate | None = None
    review_cycle: str | None = None
    author_names: Literal["shown", "hidden"] | None = None
    """Whether the reviewers see who the authors are (``hidden``: double-blind); ``None``: not stated."""
    apc: Apc | None = None
    ai_policy: AiPolicy | None = None
    warnings: list[ProfileWarning] = Field(default_factory=list)
    exemplars: list[str] = Field(default_factory=list)  # DOIs only
    field_provenance: dict[str, Provenance] = Field(default_factory=dict)
    disclaimer: LocalizedText | None = None
    default_confidence: Confidence = Confidence.LOW  # upper bound for every verdict against this profile
    notes: str | None = None

    # --- validation ----------------------------------------------------------------------------
    @field_validator("schema_version")
    @classmethod
    def _supported_version(cls, v: int) -> int:
        if v > VENUE_PROFILE_SCHEMA_VERSION:
            raise ValueError(
                f"schema_version {v} was written by a newer Orange (this one reads up to "
                f"{VENUE_PROFILE_SCHEMA_VERSION}); upgrade Orange to use this profile"
            )
        return v

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"profile id must look like 'tier/<slug>' or 'venue/<slug>', got {v!r}")
        return v

    @field_validator("openalex_id")
    @classmethod
    def _source_id(cls, v: str | None) -> str | None:
        return normalize_source_id(v) if v is not None else None

    @field_validator("issn", "eissn")
    @classmethod
    def _valid_issn(cls, v: str | None) -> str | None:
        if v is None:
            return v
        norm = normalize_issn(v)
        if norm is None:
            raise ValueError(f"not an ISSN: {v!r}")
        return norm

    @field_validator("exemplars")
    @classmethod
    def _dois(cls, v: list[str]) -> list[str]:
        out = []
        for doi in v:
            doi = doi.strip()
            for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
                if doi.lower().startswith(prefix):
                    doi = doi[len(prefix) :]
            if not _DOI_RE.match(doi):
                raise ValueError(f"exemplars must be DOIs, got {doi!r}")
            out.append(doi.lower())
        return out

    @field_validator("weights")
    @classmethod
    def _weights(cls, v: dict[Dimension, float]) -> dict[Dimension, float]:
        for dim, w in v.items():
            if w < 0:
                raise ValueError(f"weight of {dim} must be >= 0")
        if v and sum(v.values()) <= 0:
            raise ValueError("at least one dimension weight must be positive")
        return v

    @field_validator("languages")
    @classmethod
    def _languages(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for item in v:
            tag = normalize_language(item)
            if tag not in out:
                out.append(tag)
        return out

    @field_validator("article_types", mode="before")
    @classmethod
    def _article_types(cls, v: Any) -> Any:
        if not isinstance(v, list):
            return v
        out: list[ArticleType] = []
        for item in v:
            norm = normalize_article_type(item)
            if norm is None:
                allowed = ", ".join(a.value for a in ArticleType)
                raise ValueError(f"unknown article type {item!r} (use one of: {allowed})")
            if norm not in out:
                out.append(norm)
        return out

    @model_validator(mode="after")
    def _rules(self) -> VenueProfile:
        prefix = self.id.split("/", 1)[0]
        if prefix != self.kind.value:
            raise PydanticCustomError(
                "id_kind_mismatch",
                f"id prefix {prefix!r} does not match kind {self.kind.value!r}",
                {"kind": self.kind.value, "prefix": f"{self.kind.value}/"},
            )
        normalized: dict[str, SystemRank] = {}
        for raw_id, rank in self.systems.items():
            system_id = canonical_system_id(raw_id) if canonical_system_id(raw_id) in SYSTEMS else raw_id
            if system_id in normalized:
                raise PydanticCustomError("system_twice", f"system {system_id!r} is listed twice")
            if system_id in SYSTEMS:
                try:
                    tier = normalize_tier(system_id, rank.tier)
                except InvalidTier as exc:
                    raise PydanticCustomError(
                        "invalid_tier", exc.message.replace("{", "{{"), {"system": raw_id}
                    ) from None
                rank = rank.model_copy(update={"tier": tier})
            elif not re.match(r"^[a-z][a-z0-9_]*$", system_id):
                raise PydanticCustomError("invalid_system_id", "invalid system id")
            normalized[system_id] = rank
        self.systems = normalized
        for key in list(self.field_provenance):
            if key.startswith("systems."):
                system = canonical_system_id(key.removeprefix("systems."))
                canonical = f"systems.{system}"
                if system in normalized and key != canonical:
                    self.field_provenance.setdefault(canonical, self.field_provenance.pop(key))
        if self.kind == ProfileKind.TIER and self.disclaimer is None:
            raise PydanticCustomError(
                "disclaimer_missing",
                "tier profiles must carry a disclaimer (Orange-authored empirical profile)",
            )
        if self.low_confidence_only and self.default_confidence != Confidence.LOW:
            raise PydanticCustomError(
                "low_confidence_required",
                "non-CS profiles and Chinese-language journals must use default_confidence: low "
                "(no public review data to calibrate against)",
            )
        total = sum(c.weight for c in self.review_criteria)
        if self.review_criteria and total <= 0:  # pragma: no cover - weight > 0 enforced per item
            raise ValueError("review criteria weights must be positive")
        ids = [c.id for c in self.review_criteria]
        if len(set(ids)) != len(ids):
            raise PydanticCustomError("criteria_ids_twice", "review criteria ids must be unique")
        for key in self.field_provenance:
            top = key.split(".", 1)[0]
            if top not in type(self).model_fields:
                raise PydanticCustomError("provenance_unknown_field", "field_provenance refers to an unknown field")
        return self

    # --- helpers -------------------------------------------------------------------------------
    @property
    def slug(self) -> str:
        return self.id.split("/", 1)[1]

    @property
    def is_cs(self) -> bool:
        return self.discipline == Discipline.CS

    @property
    def is_chinese_language(self) -> bool:
        """True for a Chinese-language venue: it accepts papers in Chinese or is ranked in a Chinese
        core-journal system (北大核心, CSSCI, CSCD)."""
        return any(lang.split("-")[0] == "zh" for lang in self.languages) or any(
            s in self.systems for s in ("pku_core", "cssci", "cscd")
        )

    @property
    def low_confidence_only(self) -> bool:
        """Verdicts are always low confidence: non-CS field or Chinese-language journal (§5.4 item 5)."""
        return not self.is_cs or self.is_chinese_language

    def display_name(self, locale: str | None = None) -> str:
        return self.name.get(locale)

    def normalized_weights(self) -> dict[Dimension, float]:
        """Weights summing to 1 (equal weights over all dimensions when none are given)."""
        weights = {d: w for d, w in self.weights.items() if w > 0} or {d: 1.0 for d in Dimension}
        total = sum(weights.values())
        return {d: w / total for d, w in weights.items()}


# --------------------------------------------------------------------------------------------
# expiry (§5.21)
# --------------------------------------------------------------------------------------------


def add_months(day: date, months: int) -> date:
    """Calendar month arithmetic; the day is clamped to the end of the target month, a month past the
    last representable one is ``date.max``."""
    import calendar

    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    if year > date.max.year:
        return date.max
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def _is_ai_policy_field(field: str) -> bool:
    return field == "ai_policy" or field.startswith("ai_policy.")


def expiry_for(profile: VenueProfile, field: str, retrieved_at: date, expires_at: date | None = None) -> date:
    """Expiry date of ``field`` retrieved on ``retrieved_at``: explicit ``expires_at`` wins; else AI-policy
    fields 6 months, conference profiles 12 months, journal profiles 24 months."""
    if expires_at is not None:
        return expires_at
    if _is_ai_policy_field(field):
        months = AI_POLICY_EXPIRY_MONTHS
    elif profile.venue_type == VenueType.CONFERENCE:
        months = CONFERENCE_EXPIRY_MONTHS
    else:
        months = JOURNAL_EXPIRY_MONTHS
    return add_months(retrieved_at, months)


def _as_date(now: datetime | date) -> date:
    if isinstance(now, datetime):
        from datetime import UTC

        return (now if now.tzinfo else now.replace(tzinfo=UTC)).astimezone(UTC).date()
    return now


def field_expiry_dates(profile: VenueProfile) -> dict[str, date]:
    """``{field: expiry date}`` of every date-carrying field (the same fields and precedence as
    :func:`expired_fields`): ``field_provenance`` entries, ``ai_policy`` and ``systems.<id>`` ranks."""
    out: dict[str, date] = {}
    explicit = {k for k, p in profile.field_provenance.items() if p.expires_at is not None}
    for field, prov in profile.field_provenance.items():
        out[field] = expiry_for(profile, field, prov.retrieved_at, prov.expires_at)
    policy = profile.ai_policy
    if (
        policy is not None
        and "ai_policy" not in explicit
        and (policy.retrieved_at is not None or policy.expires_at is not None)
    ):
        if policy.expires_at is not None:
            out["ai_policy"] = policy.expires_at
        else:
            assert policy.retrieved_at is not None
            out["ai_policy"] = expiry_for(profile, "ai_policy", policy.retrieved_at)
    for system_id, rank in profile.systems.items():
        key = f"systems.{system_id}"
        if rank.retrieved_at is not None and key not in explicit:
            out[key] = expiry_for(profile, key, rank.retrieved_at)
    return dict(sorted(out.items()))


def expired_fields(profile: VenueProfile, now: datetime | date) -> list[str]:
    """Fields whose data is stale at ``now`` (sorted). A field expires on its expiry date.

    Considered: every ``field_provenance`` entry, ``ai_policy`` (its own ``retrieved_at`` /
    ``expires_at``) and every ``systems.<id>`` rank with a ``retrieved_at``. An explicit
    ``field_provenance[<key>].expires_at`` wins over the dates stored inside ``ai_policy`` /
    ``systems.<id>``.
    """
    today = _as_date(now)
    return sorted(field for field, limit in field_expiry_dates(profile).items() if today >= limit)


def confidence_min(a: Confidence, b: Confidence) -> Confidence:
    """The lower of two confidence levels."""
    return a if CONFIDENCE_ORDER[a] <= CONFIDENCE_ORDER[b] else b
