"""Paper projects: ``paper.toml`` (the user-editable manifest of one paper) and the projected
:class:`Paper` (plan §5.1, §5.11, §5.13; ``docs/dev/WRITING.md``).

A paper lives in ``papers/<ID>-<venue-slug>/`` (``papers/<ID>/`` without a target venue)::

    paper.toml          manifest (user-editable; validated on every read)
    outline.md          outline (user-editable; confirmed by the user before section writing)
    sections/*.tex      section text (user-editable; cites only as [@citekey], numbers as \\ov{key})
    figures/            figures produced by code, each with <file>.provenance.json
    ai-use.jsonl        AI-use ledger (append-only, written by Orange)
    main.tex, orange-values.tex, values.json, library.bib, disclosure.tex   generated (header says so)
    submission/         generated submission material (AI-use statement for forms / cover letters)
    build/              build directory (git-ignored)
    export/             one-way Word DOCX and its report (git-ignored)

Paper ids are display ids with their own prefix (default ``W``: ``W0001``); the prefix may be any
1–3 upper-case letters that no other kind of entity uses (:data:`RESERVED_PREFIXES`).

Authors are the humans the user names. Orange and language models are never authors (plan D11c):
:func:`ai_author_reason` refuses such names when ``paper.toml`` is written or read.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from orange_core.shared_types import PageCount

__all__ = [
    "BUILD_ISSUES_KEPT",
    "DEFAULT_SECTIONS",
    "HISTORY_KEPT",
    "PAPER_LANGUAGES",
    "PAPER_PREFIX",
    "PAPER_TOML_VERSION",
    "RESERVED_PREFIXES",
    "SECTION_NAME_RE",
    "VALUE_KEY_RE",
    "BuildRecord",
    "DisclosureSettings",
    "FormatSettings",
    "Paper",
    "PaperAuthor",
    "PaperToml",
    "PaperType",
    "ReviewSettings",
    "ValueFormat",
    "WordRecord",
    "ai_author_reason",
    "check_prefix",
    "normalize_paper_id",
    "normalize_paper_language",
]

PAPER_PREFIX = "W"
#: Display-id prefixes of other entities (points, questions, assumptions, jobs, MVEs, experiments, runs).
RESERVED_PREFIXES = frozenset({"P", "Q", "A", "J", "X", "E", "R"})
PAPER_TOML_VERSION = 1
PAPER_LANGUAGES: tuple[str, ...] = ("en", "zh-CN")
#: Section names: file ``sections/<name>.tex``.
SECTION_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
#: Keys of ``orange-values.tex`` (``\ov{key}``): letters, digits, ``.`` and ``-`` only (TeX-safe).
VALUE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,119}$")
_PREFIX_RE = re.compile(r"^[A-Z]{1,3}$")
_PAPER_ID_RE = re.compile(r"^([A-Za-z]{1,3})0*(\d{1,9})$")
_ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")


class PaperType(StrEnum):
    """What kind of paper (plan §5.11: papers without experiments are allowed; the citation gate
    is the same for every type)."""

    EMPIRICAL = "empirical"
    SURVEY = "survey"
    THEORY = "theory"
    POSITION = "position"


#: Section skeleton per paper type (file names; headings come from ``papers.section.<name>``).
DEFAULT_SECTIONS: dict[PaperType, tuple[str, ...]] = {
    PaperType.EMPIRICAL: ("abstract", "introduction", "related-work", "method", "experiments", "conclusion"),
    PaperType.SURVEY: (
        "abstract",
        "introduction",
        "scope",
        "background",
        "taxonomy",
        "discussion",
        "conclusion",
    ),
    PaperType.THEORY: (
        "abstract",
        "introduction",
        "related-work",
        "preliminaries",
        "main-results",
        "proofs",
        "conclusion",
    ),
    PaperType.POSITION: (
        "abstract",
        "introduction",
        "background",
        "position",
        "alternative-views",
        "call-to-action",
        "conclusion",
    ),
}


def normalize_paper_language(value: str | None) -> str:
    """``en`` / ``zh-CN`` (``zh``, ``zh_CN``, ``zh-Hans`` → ``zh-CN``; ``en-US`` → ``en``); anything
    else raises ``ValueError`` (Orange has templates for these two languages)."""
    from orange_core.i18n import normalize_locale

    text = (value or "").strip()
    if not text:
        raise ValueError("paper_language is empty")
    tag = normalize_locale(text)
    if tag.lower().startswith("zh"):
        tag = "zh-CN"
    elif tag.lower().startswith("en"):
        tag = "en"
    if tag not in PAPER_LANGUAGES:
        raise ValueError(f"paper_language must be one of {', '.join(PAPER_LANGUAGES)}, got {value!r}")
    return tag


def normalize_paper_id(value: str | None) -> str | None:
    """``w1`` / ``W1`` / ``W0001`` → ``W0001`` (any 1–3 letter prefix); ``None`` if not an id."""
    if not isinstance(value, str):
        return None
    m = _PAPER_ID_RE.match(value.strip())
    if m is None or int(m.group(2)) < 1:
        return None
    return f"{m.group(1).upper()}{int(m.group(2)):04d}"


def check_prefix(prefix: str) -> str:
    """A paper prefix: 1–3 upper-case letters not used by another entity kind."""
    text = (prefix or "").strip().upper()
    if not _PREFIX_RE.match(text) or text in RESERVED_PREFIXES:
        raise ValueError(
            f"paper prefix must be 1-3 letters other than {', '.join(sorted(RESERVED_PREFIXES))}"
        )
    return text


# ============================================================================================
# authors (plan D11c: Orange and LLMs are never authors)
# ============================================================================================

#: Whole names (normalized) that name an AI system, not a person.
_AI_EXACT = frozenset(
    {
        "orange",
        "orange agent",
        "orange ai",
        "orange research agent",
        "the orange agent",
        "chatgpt",
        "chat gpt",
        "gpt",
        "openai",
        "claude",
        "anthropic",
        "gemini",
        "google gemini",
        "bard",
        "copilot",
        "github copilot",
        "microsoft copilot",
        "llama",
        "meta llama",
        "deepseek",
        "qwen",
        "kimi",
        "moonshot",
        "doubao",
        "ernie",
        "ernie bot",
        "chatglm",
        "glm",
        "zhipu",
        "mistral",
        "mixtral",
        "grok",
        "perplexity",
        "sonnet",
        "opus",
        "haiku",
        "o1",
        "o3",
        "ai",
        "llm",
        "llms",
        "an ai",
        "the ai",
        "assistant",
        "ai assistant",
        "language model",
        "large language model",
        "文心一言",
        "通义千问",
        "通义",
        "豆包",
        "智谱清言",
        "讯飞星火",
        "星火",
        "元宝",
        "腾讯元宝",
        "人工智能",
        "大模型",
        "大语言模型",
        "语言模型",
        "智能助手",
        "ai助手",
    }
)
#: Words that, anywhere in a name, mark it as an AI system ("Research Agent", "AI Assistant").
_AI_WORDS = frozenset(
    {
        "ai",
        "llm",
        "llms",
        "gpt",
        "chatgpt",
        "bot",
        "chatbot",
        "agent",
        "assistant",
        "copilot",
        "openai",
        "anthropic",
        "deepmind",
        "model",
    }
)
_AI_SUBSTRINGS = (
    "人工智能",
    "大模型",
    "语言模型",
    "智能体",
    "机器人",
    "助手",
    "chatgpt",
    "deepseek",
    "chatglm",
)
_MODEL_REF_RE = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_./-]+$")
#: Model families and the tier / product words that follow them in model names ("Claude Sonnet",
#: "Gemini Pro", "Qwen Max"): a family word followed later by a tier word is a model, not a person
#: ("Max Claude", tier first, and "Claude Shannon" stay people).
_MODEL_FAMILIES = frozenset(
    {"claude", "gemini", "gpt", "llama", "qwen", "mistral", "mixtral", "grok", "kimi", "glm", "ernie",
     "doubao", "deepseek", "chatglm", "phi", "gemma", "copilot", "bard", "baichuan", "hunyuan", "minimax",
     "moonshot"}
)  # fmt: skip
_MODEL_TIERS = frozenset(
    {"sonnet", "opus", "haiku", "pro", "ultra", "flash", "nano", "mini", "max", "plus", "turbo", "large",
     "medium", "small", "lite", "air", "chat", "instruct", "coder", "code", "team", "beta", "preview",
     "vision", "omni", "reasoner", "thinking", "base", "next", "instant"}
)  # fmt: skip


def _normalize_name(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"[\s\-_.,;:()\[\]{}'\"/\\]+", " ", text)
    return " ".join(text.split())


def ai_author_reason(name: str) -> str | None:
    """Why ``name`` cannot be an author (``orange``, ``ai_system``, ``model_ref``, ``digits``), or
    ``None`` for a plausible human name. Orange and language models are never authors (plan D11c);
    human names that merely contain a model's word (Claude Shannon, Hannah Orange) are fine."""
    raw = unicodedata.normalize("NFKC", name).strip()
    if _MODEL_REF_RE.match(raw.casefold()):
        return "model_ref"
    norm = _normalize_name(raw)
    if not norm:
        return None
    if norm in _AI_EXACT:
        return "orange" if norm.startswith(("orange", "the orange")) else "ai_system"
    tokens = norm.split()
    words = set(tokens)
    if "orange" in words and words & (_AI_WORDS | {"system", "research"}):
        return "orange"
    if words & _AI_WORDS:
        return "ai_system"
    for i, word in enumerate(tokens):
        if word in _MODEL_FAMILIES and any(later in _MODEL_TIERS for later in tokens[i + 1 :]):
            return "ai_system"
    if any(s in norm for s in _AI_SUBSTRINGS):
        return "ai_system"
    if re.search(r"\d", norm):
        # people's names carry no digits; model names do (gpt-4o, claude-3.5, qwen2.5, llama 3.1)
        return "digits"
    return None


_MAIL_RE = re.compile(r"[<(（]?\s*([^\s<>()（）,，;；]+@[^\s<>()（）,，;；]+)\s*[>)）]?")


class PaperAuthor(BaseModel):
    """A human author as the user gives it. The data stays on this computer (it is typeset into the
    PDF only); it is never part of a network request."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    affiliation: str | None = Field(default=None, max_length=300)
    email: str | None = Field(default=None, max_length=254)
    orcid: str | None = None
    corresponding: bool = False

    @model_validator(mode="before")
    @classmethod
    def _taken_apart(cls, data: Any) -> Any:
        """``Ada Lovelace <ada@example.org> (Example University)`` in ``name``: an address is no part of a name, and a
        template prints each where its class wants it. What has a key of its own stays."""
        name = data.get("name") if isinstance(data, dict) else None
        found = _MAIL_RE.search(name) if isinstance(name, str) else None
        if found is None:
            return data
        before, behind = name[: found.start()].strip(" ,，;；"), name[found.end() :].strip(" ,，;；)）")
        after = behind.lstrip("(（ ")
        several = "@" in after or re.match(r"and\b|[&和与、]", after) or (after == behind and ai_author_reason(after))
        if several or not (before or after):  # the whole entry is checked and searched for as a name
            return data
        given = {"name": before or after, "email": data.get("email") or found[1]}
        return {**data, **given, **({"affiliation": data.get("affiliation") or after} if before and after else {})}

    @field_validator("name")
    @classmethod
    def _human(cls, value: str) -> str:
        text = " ".join(value.split())
        if not text:
            raise ValueError("an author needs a name")
        if any(ord(ch) < 0x20 for ch in text):
            raise ValueError("an author name cannot contain control characters")
        reason = ai_author_reason(text)
        if reason is not None:
            raise ValueError(f"ai_author:{reason}: {text!r} is not a human author")
        return text

    @field_validator("orcid")
    @classmethod
    def _orcid(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        text = value.strip().removeprefix("https://orcid.org/")
        if not _ORCID_RE.match(text):
            raise ValueError(f"not an ORCID iD (0000-0000-0000-0000): {value!r}")
        return text


class ValueFormat(BaseModel):
    """How one ``orange-values.tex`` key is printed (``[values."<key>"]`` in ``paper.toml``)."""

    model_config = ConfigDict(extra="forbid")

    precision: int | None = Field(default=None, ge=0, le=10)
    """Decimal places (``None``: up to 4, trailing zeros dropped; scientific below 0.001)."""
    unit: str | None = Field(default=None, max_length=32)
    """Unit printed after the number by ``\\ov`` (``None``: the ledger's unit; ``""``: none)."""
    scale: float | None = Field(default=None, gt=0)
    """Multiply the ledger value before printing (``100`` with unit ``%`` for a percentage)."""


class DisclosureSettings(BaseModel):
    """``[disclosure]`` of ``paper.toml``: the authors' own AI-use statement (``docs/dev/WRITING.md`` §7)."""

    model_config = ConfigDict(extra="forbid")

    ai_text_rewritten_on: date | None = None
    """Date the authors confirm they had rewritten all model-generated text."""

    statement: str | None = Field(default=None, max_length=4000)
    """Plain text, typeset as written (LaTeX special characters are escaped). Orange uses it when it
    recorded no AI use but the venue requires a statement — Orange never asserts on its own that no
    tool was used — and adds it after its own sentences otherwise."""

    @field_validator("statement")
    @classmethod
    def _statement(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = " ".join(value.split())
        if any(ord(ch) < 0x20 for ch in text):
            raise ValueError("the statement cannot contain control characters")
        return text or None


class FormatSettings(BaseModel):
    """``[format]``, written only when the user sets something: what differs from the venue's profile."""

    model_config = ConfigDict(extra="forbid")

    page_limit: int | None = Field(default=None, ge=1, le=1000)
    """This paper's own page limit, instead of the one in the profile."""
    page_limit_counts: PageCount | None = None
    """What it counts (default: as the profile says, else the main text)."""
    short_title: str | None = Field(default=None, max_length=100)
    """For the page head, where the template has a place for it."""
    names: Literal["auto", "print", "omit"] | None = None
    """The author names in the PDF; ``auto`` (the same as no key): left out when the venue reviews blind."""

    @field_validator("names")
    @classmethod
    def _names(cls, value: str | None) -> str | None:
        return None if value == "auto" else value

    @field_validator("short_title")
    @classmethod
    def _short_title(cls, value: str | None) -> str | None:
        return (" ".join(value.split()) or None) if value is not None else None

    @model_validator(mode="after")
    def _of_a_limit(self) -> FormatSettings:
        if self.page_limit_counts is not None and self.page_limit is None:
            raise ValueError("page_limit_counts says what page_limit counts: write page_limit too, or leave both out")
        return self


class ReviewSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_rounds: int = Field(default=2, ge=1, le=10)
    """Review rounds of one review job: the revise → re-review loop stops after this many rounds
    (plan §5.12; ``docs/dev/WRITING.md`` part 3). ``orange paper review --rounds`` overrides it per job."""
    panel: bool = False
    """Review with the panel (several methods reviewers from different model families and an area chair
    that merges their items) instead of one methods reviewer; ``--panel`` / ``--no-panel`` override it
    per job."""


def _id_list(prefix: str) -> Any:
    def check(values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            text = str(raw).strip().upper()
            m = re.match(rf"^{prefix}0*(\d+)$", text)
            if m is None or int(m.group(1)) < 1:
                raise ValueError(f"{raw!r} is not an id of the form {prefix}0001")
            ident = f"{prefix}{int(m.group(1)):04d}"
            if ident not in out:
                out.append(ident)
        return out

    return check


class PaperToml(BaseModel):
    """``paper.toml`` — the user-editable manifest of one paper (plan §5.1, §5.11).

    ``runs`` names runs used explicitly: for-paper runs of the listed points and experiments are used
    anyway; a run that is not marked for the paper is used only when it is listed here; a void run
    never (``docs/dev/WRITING.md`` §3)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = PAPER_TOML_VERSION
    id: str
    title: str = Field(min_length=1, max_length=500)
    type: PaperType = PaperType.EMPIRICAL
    paper_language: str = "en"
    venue: str | None = Field(default=None, max_length=128)
    template: str | None = Field(default=None, max_length=64)
    points: list[str] = Field(default_factory=list, max_length=50)
    experiments: list[str] = Field(default_factory=list, max_length=200)
    runs: list[str] = Field(default_factory=list, max_length=2000)
    authors: list[PaperAuthor] = Field(default_factory=list, max_length=100)
    keywords: list[str] = Field(default_factory=list, max_length=30)
    sections: list[str] = Field(default_factory=list, max_length=60)
    """Section names in reading order (``sections/<name>.tex``); ``abstract`` goes into the abstract
    and ``acknowledgements`` before the references, wherever they are listed."""
    appendix: list[str] = Field(default_factory=list, max_length=30)
    values: dict[str, ValueFormat] = Field(default_factory=dict)
    review: ReviewSettings = Field(default_factory=ReviewSettings)
    disclosure: DisclosureSettings = Field(default_factory=DisclosureSettings)
    format: FormatSettings = Field(default_factory=FormatSettings)

    @field_validator("schema_version")
    @classmethod
    def _version(cls, value: int) -> int:
        if value > PAPER_TOML_VERSION:
            raise ValueError(f"schema_version {value} is newer than this Orange ({PAPER_TOML_VERSION})")
        return value

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        pid = normalize_paper_id(value)
        if pid is None:
            raise ValueError(f"not a paper id: {value!r}")
        return pid

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        text = " ".join(value.split())
        if not text:
            raise ValueError("the title is empty")
        return text

    @field_validator("paper_language")
    @classmethod
    def _language(cls, value: str) -> str:
        return normalize_paper_language(value)

    @field_validator("points")
    @classmethod
    def _points(cls, value: list[str]) -> list[str]:
        return _id_list("P")(value)

    @field_validator("experiments")
    @classmethod
    def _experiments(cls, value: list[str]) -> list[str]:
        return _id_list("E")(value)

    @field_validator("runs")
    @classmethod
    def _runs(cls, value: list[str]) -> list[str]:
        return _id_list("R")(value)

    @field_validator("sections", "appendix")
    @classmethod
    def _sections(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for name in value:
            if not SECTION_NAME_RE.match(name):
                raise ValueError(
                    f"section names use a-z, 0-9, '-' and '_' (file sections/<name>.tex): {name!r}"
                )
            if name in out:
                raise ValueError(f"section {name!r} is listed twice")
            out.append(name)
        return out

    @field_validator("keywords")
    @classmethod
    def _keywords(cls, value: list[str]) -> list[str]:
        return [" ".join(k.split())[:100] for k in value if k and k.strip()]

    @field_validator("values")
    @classmethod
    def _value_keys(cls, value: dict[str, ValueFormat]) -> dict[str, ValueFormat]:
        for key in value:
            if not VALUE_KEY_RE.match(key):
                raise ValueError(f"not a value key (letters, digits, '.', '-'): {key!r}")
        return value

    @model_validator(mode="after")
    def _no_overlap(self) -> PaperToml:
        both = set(self.sections) & set(self.appendix)
        if both:
            raise ValueError(f"sections listed both in sections and appendix: {', '.join(sorted(both))}")
        return self


# ============================================================================================
# projected state
# ============================================================================================


_LAYOUT = ConfigDict(frozen=True, extra="ignore", use_attribute_docstrings=True)


class LayoutPages(BaseModel):
    """What a build counted (:func:`orange_core.papers.layout.page_facts`)."""

    model_config = _LAYOUT

    total: int | None = None
    """Pages of the PDF."""
    main: int | None = None
    """The last page with main text or one of its figures and tables; ``None``: not known."""
    with_references: int | None = None
    """The same with acknowledgements, AI-use statement and references."""
    text_end: int | None = None
    """The page on which the text itself ends (a figure of it may stand later)."""
    used: float | None = None
    """The share of page ``text_end`` above the end of the text (0 to 1); ``None``: not known, a break follows it."""
    columns: int | None = None
    uncounted: tuple[str, ...] = ()
    """Sections after the main text that are not in ``main``: the venue does not count them."""


class LayoutIssue(BaseModel):
    """One thing of the last build to look at. It names the thing by kind, number and place and holds no
    word of the paper: clients read caption and first words from the source when they show it."""

    model_config = _LAYOUT

    code: str
    """``too_wide``, ``too_tall``, ``font_not_embedded``, ``font_type3``, ``low_resolution``, ``small_text``,
    ``title_suppressed`` (the class prints a sentence of its own instead of a long title in the page head)."""
    kind: str
    """``figure``, ``table``, ``algorithm``, ``formula``, ``paragraph``, ``reference``, ``title``, ``statement``
    (on the use of AI), ``page``, ``picture`` (a file that several places show, or one of several files) or
    ``document``."""
    number: str | None = None
    key: str | None = None
    """The citekey of a ``reference``; the files a ``picture`` may be."""
    page: int | None = None
    file: str | None = None
    """Relative to the workspace."""
    line: int | None = None
    """Where the thing begins."""
    mm: float | None = None
    inner: bool | None = None
    """``too_wide``: text inside the table or figure is wider than its column or box."""
    pt: float | None = None
    width_mm: int | None = None
    """``small_text``: the printed width of the figure; on a finding about its fonts when it has both."""
    scaled: bool | None = None
    """With ``width_mm``: the paper does not give the figure a width (``scale=``, ``height=``), so one that is drawn
    narrower is also printed narrower, with text as small as before."""
    dpi: int | None = None
    font: str | None = None
    chart: str | None = None
    """The file of a chart that Orange drew, as the paper includes it (``small_text``, ``font_not_embedded``)."""
    chart_sha256: str | None = None
    """That file when the paper was built."""


class NamePlace(BaseModel):
    """A place that shows who the authors are, or may do so (:mod:`orange_core.papers.anonymity`): where it is,
    never what it says. In the log no one can read from it whom it names."""

    model_config = _LAYOUT

    code: str
    """``name_in_text``, ``email_in_text``, ``orcid_in_text``, ``name_on_page`` (only found in the PDF: from a macro,
    a figure or the template), ``name_in_metadata``, ``name_alone`` (two Chinese characters that stand alone: all
    places of the word are one); to look at only: ``name_maybe`` (the same inside other words, or a name of one word),
    ``link_may_identify``, ``thanks_printed`` (acknowledgements that are not a section of their own)."""
    file: str | None = None
    """Relative to the workspace; ``None``: only found in the PDF. ``name_in_metadata``: the figure that brings it."""
    line: int | None = None
    page: int | None = None
    author: int | None = None
    """Which author of ``paper.toml`` (from 1)."""
    count: int | None = None
    """``name_alone``, ``name_maybe``: how often; ``file``, ``line`` and ``page`` are those of the first."""
    host: str | None = None
    """``link_may_identify``: the site, when it is one of the well-known ones."""
    hash: str
    """SHA-256 of code, file, name and the whole sentence, or only of the name that is a word: what the user accepts."""


class LayoutFacts(BaseModel):
    """``format`` of ``paper.built``: facts about the PDF, never a verdict (that depends on the venue)."""

    model_config = _LAYOUT

    v: int = 1
    pages: LayoutPages = LayoutPages()
    issues: tuple[LayoutIssue, ...] = ()
    """At most :data:`LAYOUT_ISSUES_KEPT`."""
    more: int = 0
    """Further issues that are not listed."""
    unchecked: tuple[str, ...] = ()
    """Checks that could not run: ``boxes``, ``figures``, ``names``, ``authors`` (``paper.toml`` lists none to search for)."""
    names: Literal["print", "omit"] | None = None
    """Whether the build was asked to print the authors; ``None``: a build from before that could be chosen (it did)."""
    names_in_pdf: bool | None = None
    """One of them stands before the first section of the PDF; ``None``: not known."""
    places: tuple[NamePlace, ...] = ()
    """Only when the names are left out: at most :data:`NAME_PLACES_KEPT`, those that block first."""
    more_places: int = 0


class BuildRecord(BaseModel):
    """Outcome of the last build (``paper.built``)."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    stage: str = "compile"
    """Where it stopped: ``prepare``, ``sanitize``, ``citations``, ``figures``, ``compile`` (or ``done``)."""
    engine: str | None = None
    engine_version: str | None = None
    """The TeX engine's version line (TeX Live year, or the Docker image reference)."""
    image_digest: str | None = None
    """Docker engine: the digest of the image the build ran in (``sha256:…``)."""
    program: str | None = None
    template: str | None = None
    bibliography: str | None = None
    errors: int = 0
    warnings: int = 0
    pages: int | None = None
    pdf: str | None = None
    """Path relative to the workspace."""
    pdf_sha256: str | None = None
    sources_sha256: str | None = None
    template_sha256: str | None = None
    """SHA-256 over the files of the template; ``None`` for a build from before it was recorded."""
    duration_ms: int | None = None
    undefined_citations: int = 0
    """Citations TeX could not resolve (``[?]`` in the PDF): they block the submittable state."""
    undefined_references: int = 0
    """``\ref``s TeX could not resolve (``??`` in the PDF): they block the submittable state."""
    issues: tuple[dict[str, Any], ...] = ()
    """The first errors, then the first warnings of the build (``paper.built`` ``issues``, at most
    :data:`BUILD_ISSUES_KEPT` of each, text fields shortened): ``{severity, stage, code, file?, line?,
    column?, key?, token?, detail?, message?}``. ``errors`` / ``warnings`` keep the full counts."""
    format: LayoutFacts | None = None
    """What the PDF looks like; ``None`` for a failed build and for one from before this check."""
    at: datetime | None = None


class WordRecord(BaseModel):
    """Outcome of the last Word export (``paper.word_exported``)."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    stage: str = "word"
    file: str | None = None
    sha256: str | None = None
    bytes: int = 0
    pandoc_version: str | None = None
    csl: str | None = None
    reference_doc: str = "default"
    figure_converter: str | None = None
    sources_sha256: str | None = None
    equations: int = 0
    figures: int = 0
    tables: int = 0
    cited: tuple[str, ...] = ()
    layout_ignored: int = 0
    timed_out: bool = False
    duration_ms: int | None = None
    errors: int = 0
    warnings: int = 0
    issues: tuple[dict[str, Any], ...] = ()
    at: datetime | None = None


#: Errors and warnings of one build kept in ``paper.built`` (each kind; the counts are complete).
BUILD_ISSUES_KEPT = 20
#: Issues of :class:`LayoutFacts` kept in ``paper.built``.
LAYOUT_ISSUES_KEPT = 30
#: Places of one build that show who the authors are.
NAME_PLACES_KEPT = 50
#: Entries of :attr:`Paper.history` kept (the oldest are dropped first; the event log keeps all).
HISTORY_KEPT = 300


class Paper(BaseModel):
    """A paper as the ``papers`` slice projects it. Metadata is a copy of ``paper.toml`` as last
    read (the file stays the authority for it); status and history come from the event log."""

    model_config = ConfigDict(frozen=True)

    id: str
    dir: str
    """Path relative to the workspace root (``papers/W0001-neurips``)."""
    title: str = ""
    type: PaperType = PaperType.EMPIRICAL
    paper_language: str = "en"
    venue: str | None = None
    template: str | None = None
    points: tuple[str, ...] = ()
    experiments: tuple[str, ...] = ()
    runs: tuple[str, ...] = ()
    authors: int = 0
    authors_sha256: str | None = Field(default=None, exclude=True)
    keywords: tuple[str, ...] | None = Field(default=None, exclude=True)
    sections: tuple[str, ...] | None = Field(default=None, exclude=True)
    appendix: tuple[str, ...] | None = Field(default=None, exclude=True)
    values: dict[str, dict[str, Any]] | None = Field(default=None, exclude=True)
    review: dict[str, Any] | None = Field(default=None, exclude=True)
    disclosure: dict[str, Any] | None = Field(default=None, exclude=True)
    format: dict[str, Any] | None = Field(default=None, exclude=True)
    """The keys of ``[format]`` that are set."""
    format_accepted: dict[str, dict[str, Any]] | None = None
    """Gates about the author names that the user accepted (``paper.format_accepted``): for each the latest
    ``{reason, at, venue?, names?, places?, more?}``; it holds as long as what was accepted is all there is."""
    status: str = "draft"
    status_before: str | None = None
    """Status before ``cancelled`` / ``archived`` (what ``resume`` / ``restore`` return to)."""
    status_before_cancel: str | None = None
    """For an archived paper that was cancelled: the status before the cancellation (what ``resume``
    returns to after ``restore``)."""
    submitted_sources_sha256: str | None = None
    """``sources_sha256`` when the paper was marked submittable (a change moves it back to revising)."""
    toml_sha256: str | None = None
    outline_sha256: str | None = None
    review_round: int = 0
    sections_written: tuple[str, ...] = ()
    ai_use_entries: int = 0
    reference_proposals: tuple[dict[str, Any], ...] = ()
    """Works the writing job found and verified for missing citations (``paper.references_proposed``):
    ``{id, description, reason, section, job_id, status: pending|accepted|dismissed, candidates,
    citekey, accepted?}``. Nothing is cited before the user accepts one into the library."""
    last_build: BuildRecord | None = None
    last_word: WordRecord | None = None
    last_review: dict[str, Any] | None = None
    """The latest finished review round (``paper.reviewed``, not aborted): ``{round, job_id, blockers,
    majors, minors, open_blockers, disputed, accepted, accepted_reason, sources_sha256, pdf_sha256, path, at}``;
    ``accepted`` lists the open blockers the user accepted (``paper.review_accepted``)."""
    review_waived: dict[str, Any] | None = None
    """``{reason, at}`` when the user chose to mark the paper submittable without any self-check
    (``paper.review_accepted`` with round 0, before any review)."""
    last_lint: dict[str, Any] | None = None
    last_cite_check: dict[str, Any] | None = None
    last_cite_support: dict[str, Any] | None = None
    """Summary of the latest completed citation support check (``paper.cite_support_checked``)."""
    history: tuple[dict[str, Any], ...] = ()
    """The paper's timeline, oldest first (one entry per ``paper.*`` event except
    ``paper.ai_use_recorded``, at most :data:`HISTORY_KEPT`): ``{seq, ts, type, actor: {kind, id},
    data}`` with ``type`` the event type without ``paper.`` and ``data`` a small summary (status
    changes: ``from, to, action, reason?``; builds: ``ok, stage, errors, warnings, pages``; …)."""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    revision: int = 0
    updated_seq: int = 0

    def as_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
