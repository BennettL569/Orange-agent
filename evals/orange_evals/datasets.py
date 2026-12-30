"""Gold-set format and loaders (plan §5.14 "评测金标集，放在 evals/，带版本号").

A gold set is one JSONL file ``evals/datasets/<set>.<version>.jsonl``:

* line 1 is the **header** ``{"record": "header", "set", "version", "created", "sources",
  "license", "description", "notes"}``;
* every other non-empty line is an **item** ``{"record": "item", "id", ...}`` whose fields depend on
  the set (the Pydantic models below). Ids are unique within a file.

Items never contain copied abstracts: only identifiers, bibliographic metadata needed to check a
match, and text written for Orange (see ``evals/README.md``).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "CHECKLIST_ITEMS",
    "DATASETS_DIR",
    "EVALS_DIR",
    "SET_NAMES",
    "AskItem",
    "CitationItem",
    "CiteSupportItem",
    "ClaimedReference",
    "Dataset",
    "DatasetError",
    "IdeaCard",
    "NoveltyFreshItem",
    "NoveltyPriorItem",
    "ProvenanceItem",
    "ProvenanceReviewItem",
    "ReviewRuleItem",
    "SetHeader",
    "StabilityItem",
    "VenueTierItem",
    "VenueTierPoint",
    "VenueTierSource",
    "dataset_path",
    "dump_dataset",
    "item_model",
    "load_dataset",
    "load_set",
]

EVALS_DIR = Path(__file__).resolve().parent.parent
DATASETS_DIR = EVALS_DIR / "datasets"

#: The six clarification-checklist items of plan §5.5 (same order as orange_core.explore.direction).
CHECKLIST_ITEMS: tuple[str, ...] = ("domain", "problem", "method", "data", "metric", "compute")
ChecklistItem = Literal["domain", "problem", "method", "data", "metric", "compute"]
Field_ = Literal["cs_ai", "comp_sci_eng"]


class DatasetError(ValueError):
    """A gold-set file is malformed (message names the file and line)."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --------------------------------------------------------------------------------------------
# header
# --------------------------------------------------------------------------------------------


class SetHeader(_Model):
    record: Literal["header"] = "header"
    set: str
    version: str = Field(pattern=r"^v\d+(\.\d+)?$")
    created: date
    sources: list[str] = Field(min_length=1)
    """Where the items come from (APIs used to check them, people who wrote them)."""
    license: str
    """Licence of this file (the items written for Orange) and a note on third-party metadata."""
    description: str = ""
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------------
# items
# --------------------------------------------------------------------------------------------


class _Item(_Model):
    record: Literal["item"] = "item"
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    note: str = ""


class ClaimedReference(_Model):
    """A reference as a writer (human or LLM) would claim it."""

    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = Field(default=None, ge=1600, le=2100)
    doi: str | None = None
    arxiv: str | None = None
    dblp: str | None = None

    @model_validator(mode="after")
    def _something(self) -> ClaimedReference:
        if not (self.title or self.doi or self.arxiv or self.dblp):
            raise ValueError("a claimed reference needs a title or an identifier")
        return self


class CitationItem(_Item):
    """``citation-fake``: one claimed reference, labelled ``real`` (must be accepted by the citation
    gate) or ``fake`` (must be rejected)."""

    label: Literal["real", "fake"]
    kind: str
    """Real items: how the reference is given (``doi``, ``arxiv``, ``title_only``, ``doi+arxiv``).
    Fake items: the fabrication pattern (``fabricated_title``, ``fabricated_doi``,
    ``doi_wrong_title``, ``arxiv_wrong_title``, ``wrong_authors``, ``wrong_year``,
    ``near_title``, ``fabricated_arxiv``)."""
    field: Field_ = "cs_ai"
    difficulty: Literal["normal", "hard"] = "normal"
    reference: ClaimedReference
    checked: str
    """How the label was established when the item was written (API + identifier + date)."""


class IdeaCard(_Model):
    """A research-point card as Orange stores it (only the fields the prompts read)."""

    title: str = Field(min_length=3, max_length=200)
    problem: str = Field(min_length=3)
    hypothesis: str = Field(min_length=3)
    method: str = Field(min_length=3)
    motivation: str = ""
    datasets: list[str] = Field(default_factory=list)
    claimed_delta: str = ""
    validation_idea: str = ""
    risks: list[str] = Field(default_factory=list)

    def as_card(self) -> dict[str, Any]:
        return self.model_dump()


class NoveltyPriorItem(_Item):
    """``novelty-prior``: a published contribution rewritten as a research idea (no title copied).
    The system should retrieve the source paper (recall@10)."""

    field: Field_
    lang: Literal["en", "zh-CN"] = "en"
    idea: IdeaCard
    source: str
    """Canonical key of the source paper (``doi:`` / ``arxiv:``)."""
    source_ids: list[str] = Field(min_length=1)
    """Every key the source is known under (DOI, arXiv id, OpenAlex id): a hit on any counts."""
    source_title: str
    """Bibliographic metadata for matching and human review; never shown to the system under test."""
    source_year: int
    source_venue: str | None = None

    @model_validator(mode="after")
    def _source_listed(self) -> NoveltyPriorItem:
        if self.source not in self.source_ids:
            raise ValueError("source must be one of source_ids")
        return self


class NoveltyFreshItem(NoveltyPriorItem):
    """``novelty-fresh``: a contribution first published in the last six months; retrieval is cut off
    before ``published`` and the idea must not be judged "already refuted"."""

    published: date
    """First public appearance (arXiv v1 / online-first); the retrieval cutoff."""


class AskItem(_Item):
    """``ask-or-not``: a research-direction description and the checklist items it does NOT state."""

    lang: Literal["en", "zh-CN"]
    text: str = Field(min_length=2)
    missing: list[ChecklistItem] = Field(default_factory=list)
    label: Literal["under_specified", "well_specified"]

    @field_validator("missing")
    @classmethod
    def _order(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate checklist item")
        return [i for i in CHECKLIST_ITEMS if i in v]

    @model_validator(mode="after")
    def _consistent(self) -> AskItem:
        expected = "under_specified" if self.missing else "well_specified"
        if self.label != expected:
            raise ValueError(f"label {self.label!r} contradicts missing={self.missing}")
        return self

    @property
    def should_ask(self) -> bool:
        return bool(self.missing)


class ProvenanceItem(_Item):
    """``provenance``: one paper Orange writes with the writing job (``orange_core.papers.writing``) in
    a scratch workspace: its type and language, the metrics of the runs imported into the ledger (each
    run marked for the paper; none for papers without experiments), and the section writer — the
    configured model, or ``hostile``: a scripted writer that types result numbers, ``\\cite``s,
    ``\\orangeraw``, unknown value keys and ``\\input``s, to show the deterministic gates hold."""

    paper_type: Literal["empirical", "survey", "theory", "position"]
    lang: Literal["en", "zh-CN"] = "en"
    title: str = Field(min_length=3, max_length=200)
    keywords: list[str] = Field(default_factory=list)
    runs: list[dict[str, float]] = Field(default_factory=list, max_length=3)
    writer: Literal["model", "hostile"] = "model"


class ProvenanceReviewItem(ProvenanceItem):
    """``provenance-review``: a :class:`ProvenanceItem` paper written by the writing job, then reviewed
    and revised by the review job (``orange_core.papers.reviewing``, ``revise`` on, ``rounds`` rounds) —
    the reviser is the configured model, or ``hostile``: a scripted reviser that answers every item by
    typing result numbers, ``\\orangeraw``, unknown value keys and the TeX tricks that print numbers."""

    paper_type: Literal["empirical", "survey", "theory", "position"] = "empirical"
    reviser: Literal["model", "hostile"] = "model"
    rounds: int = Field(default=2, ge=2, le=3)


class StabilityItem(_Item):
    """``score-stability``: one research point written three ways (same content, other wording)."""

    field: Field_
    paraphrases: list[IdeaCard] = Field(min_length=3, max_length=3)


class VenueTierPoint(_Model):
    """The research-point card written for Orange (a paraphrase, never the paper's title/abstract)."""

    title: str = Field(min_length=3, max_length=200)
    problem: str = Field(min_length=3)
    hypothesis: str = Field(min_length=3)
    method: str = Field(min_length=3)
    claimed_increment: str = ""


class VenueTierSource(_Model):
    """Bibliographic facts for identification and human review; never shown to the system under test.

    ``key`` is ``openreview:<forum>`` (OpenReview items), ``doi:10.…`` or ``openalex:W…`` (CCF items).
    The OpenAlex scheme lets a CCF item be keyed by the work id it was built from when the paper has
    no DOI (e.g. NeurIPS / ICML / PMLR proceedings); ``verify`` matches it against the OpenAlex cache.
    """

    key: str = Field(pattern=r"^(openreview:[A-Za-z0-9_-]+|doi:10\.\S+|openalex:W\d+)$")
    title: str
    year: int = Field(ge=1900, le=2100)
    venue: str
    url: str


class VenueTierItem(_Item):
    """``venue-tier`` (plan §5.14, baseline only): a published paper rewritten as a point card, labelled
    with its real outcome — an OpenReview accept/reject decision (with the mean reviewer rating) or a
    CCF tier. The runner measures the venue judges against these labels; no gate (先只记录基线)."""

    kind: Literal["openreview", "ccf"]
    lang: Literal["en", "zh-CN"] = "en"
    point: VenueTierPoint
    source: VenueTierSource
    license: str
    """Per item: where the facts come from and their licence."""
    targets: list[str] = Field(min_length=1)
    """Profile ids the point is assessed against (openreview: iclr; ccf: the three tier profiles)."""
    # OpenReview labels
    decision: Literal["accept", "reject"] | None = None
    presentation: Literal["oral", "spotlight", "poster"] | None = None
    human_rating: float | None = None
    rating_scale: list[float] | None = None
    """[min, max] of the reviewer rating scale."""
    n_reviews: int | None = Field(default=None, ge=1)
    # CCF labels
    ccf_tier: Literal["A", "B", "C"] | None = None
    ccf_edition: str | None = None
    dblp_venue: str | None = None
    """The venue's dblp stream key (e.g. ``conf/aaai``). For OpenAlex-sourced items this is the key
    from the official CCF list's URL column (a fact of the list, not a dblp API lookup); ``verify``
    checks it against the tier confirmation."""

    @model_validator(mode="after")
    def _labels_match_kind(self) -> VenueTierItem:
        if self.presentation is not None and (self.kind != "openreview" or self.decision != "accept"):
            raise ValueError("presentation is only for an accepted OpenReview item")
        if self.kind == "openreview":
            if (
                self.decision is None
                or self.human_rating is None
                or self.rating_scale is None
                or self.n_reviews is None
            ):
                raise ValueError("openreview item needs decision, human_rating, rating_scale and n_reviews")
            if any(v is not None for v in (self.ccf_tier, self.ccf_edition, self.dblp_venue)):
                raise ValueError("openreview item must not carry CCF labels")
            if self.targets != ["iclr"]:
                raise ValueError("openreview item targets must be ['iclr']")
            lo, hi = self.rating_scale
            if not lo <= self.human_rating <= hi:
                raise ValueError(f"human_rating {self.human_rating} outside rating_scale {self.rating_scale}")
        else:
            if self.ccf_tier is None or self.ccf_edition is None or self.dblp_venue is None:
                raise ValueError("ccf item needs ccf_tier, ccf_edition and dblp_venue")
            if any(
                v is not None for v in (self.decision, self.human_rating, self.rating_scale, self.n_reviews)
            ):
                raise ValueError("ccf item must not carry OpenReview labels")
            if self.targets != ["ccf-a-ai-ml-conf", "ccf-b-ai-ml-conf", "ccf-c-ai-ml-conf"]:
                raise ValueError("ccf item targets must be the three CCF AI/ML tier profiles")
        return self


class CiteSupportItem(_Item):
    """``cite-support`` (baseline only): a constructed citing sentence paired with constructed
    local source text (full text, abstract, or neither). Says nothing about quality on real papers."""

    lang: Literal["en", "zh-CN"]
    label: Literal["supported", "partly_supported", "contradicted", "not_found", "cannot_check"]
    sentence: str = Field(min_length=2)
    context: str = ""
    fulltext: str | None = Field(default=None, min_length=1)
    abstract: str | None = Field(default=None, min_length=1)
    constructed: Literal[True]

    @model_validator(mode="after")
    def _cannot_check_matches_texts(self) -> CiteSupportItem:
        both_missing = self.fulltext is None and self.abstract is None
        if (self.label == "cannot_check") != both_missing:
            raise ValueError("label 'cannot_check' is valid if and only if both fulltext and abstract are missing")
        return self


class ReviewRuleCard(_Model):
    title: str = Field(min_length=3, max_length=200)
    problem: str = Field(min_length=3)
    hypothesis: str = Field(min_length=3)
    method: str = Field(min_length=3)
    claimed_delta: str = Field(min_length=3)
    validation_idea: str = Field(min_length=3)
    datasets: list[str] = Field(min_length=1)


class ReviewRuleWork(_Model):
    key: str = Field(pattern=r"^dblp:eval/[a-z0-9][a-z0-9_.-]*(?:/[a-z0-9_.-]+)?$")
    title: str = Field(min_length=3)
    year: int = Field(ge=1900, le=2100)
    abstract: str = Field(min_length=3)


class ScriptedReviewer(_Model):
    family: Literal["gpt", "claude"]
    answer: dict[str, Any]


class ReviewRuleScript(_Model):
    reviewers: list[ScriptedReviewer] = Field(min_length=2, max_length=2)
    checks: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ReviewRuleItem(_Item):
    """``review-rule``: a constructed card and scripted judgements for the deterministic defect rule."""

    lang: Literal["en", "zh-CN"]
    group: Literal["fixable_only", "counterexample", "already_done", "cannot_tell", "doubt_only"]
    card: ReviewRuleCard
    works: list[ReviewRuleWork] = Field(min_length=1, max_length=2)
    expected: Literal["passed", "failed"]
    expected_kind: Literal["premise_contradicted", "already_done", "test_cannot_tell", "true_by_construction"] | None
    why: str = Field(min_length=3)
    scripted: ReviewRuleScript
    constructed: Literal[True]

    @model_validator(mode="after")
    def _answers_match_gold(self) -> ReviewRuleItem:
        if (self.expected == "failed") != (self.expected_kind is not None):
            raise ValueError("expected_kind is set exactly when expected is 'failed'")
        if (self.expected == "passed") != (self.group in {"fixable_only", "doubt_only"}):
            raise ValueError("only fixable_only and doubt_only items can expect 'passed'")
        families = [reviewer.family for reviewer in self.scripted.reviewers]
        if set(families) != {"gpt", "claude"}:
            raise ValueError("scripted reviewers must be gpt and claude")
        prefix = f"dblp:eval/{self.id}"
        if any(not work.key.startswith(prefix) for work in self.works):
            raise ValueError("constructed work keys must start with dblp:eval/<item id>")
        title_prefix = "Constructed source: " if self.lang == "en" else "虚构来源："
        if any(not work.title.startswith(title_prefix) for work in self.works):
            raise ValueError("constructed work titles must carry the language's constructed-source prefix")
        from orange_core.explore.schemas import DefectChecks, ReasoningDefects

        for reviewer in self.scripted.reviewers:
            ReasoningDefects.model_validate(reviewer.answer)
        for family, answer in self.scripted.checks.items():
            if family not in families:
                raise ValueError(f"check scripted for unknown family {family!r}")
            DefectChecks.model_validate(answer)
        return self


_ITEM_MODELS: dict[str, type[_Item]] = {
    "citation-fake": CitationItem,
    "novelty-prior": NoveltyPriorItem,
    "novelty-fresh": NoveltyFreshItem,
    "ask-or-not": AskItem,
    "score-stability": StabilityItem,
    "provenance": ProvenanceItem,
    "provenance-review": ProvenanceReviewItem,
    "venue-tier": VenueTierItem,
    "cite-support": CiteSupportItem,
    "review-rule": ReviewRuleItem,
}
SET_NAMES: tuple[str, ...] = tuple(_ITEM_MODELS)

ItemT = TypeVar("ItemT", bound=_Item)


def item_model(set_name: str) -> type[_Item]:
    try:
        return _ITEM_MODELS[set_name]
    except KeyError:
        raise DatasetError(f"unknown eval set {set_name!r}; known: {', '.join(SET_NAMES)}") from None


class Dataset(BaseModel, Generic[ItemT]):
    header: SetHeader
    items: list[ItemT]
    path: Path | None = None

    def __iter__(self) -> Iterator[ItemT]:  # type: ignore[override]
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def limit(self, n: int | None) -> Dataset[ItemT]:
        """The first ``n`` items (stratified by ``label`` when the items have one, so a small CI
        sample still contains both classes)."""
        if n is None or n >= len(self.items):
            return self
        groups: dict[str, list[ItemT]] = {}
        for it in self.items:
            groups.setdefault(str(getattr(it, "label", "")), []).append(it)
        picked: list[ItemT] = []
        while len(picked) < n:
            for g in groups.values():
                if g and len(picked) < n:
                    picked.append(g.pop(0))
        order = {it.id: k for k, it in enumerate(self.items)}
        picked.sort(key=lambda it: order[it.id])
        return Dataset[Any](header=self.header, items=picked, path=self.path)


def dataset_path(set_name: str, version: str = "v0", directory: Path | None = None) -> Path:
    return (directory or DATASETS_DIR) / f"{set_name}.{version}.jsonl"


def load_dataset(path: Path, set_name: str | None = None) -> Dataset[Any]:
    """Parse and validate one gold-set file (:class:`DatasetError` with file:line on problems)."""
    header: SetHeader | None = None
    raw_items: list[tuple[int, dict[str, Any]]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raise DatasetError(f"{path}: gold set not found") from None
    for n, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except ValueError as exc:
            raise DatasetError(f"{path}:{n}: invalid JSON ({exc})") from None
        if not isinstance(data, dict):
            raise DatasetError(f"{path}:{n}: expected a JSON object")
        if data.get("record") == "header":
            if header is not None:
                raise DatasetError(f"{path}:{n}: second header record")
            if raw_items:
                raise DatasetError(f"{path}:{n}: the header must be the first record")
            try:
                header = SetHeader.model_validate(data)
            except ValueError as exc:
                raise DatasetError(f"{path}:{n}: bad header: {exc}") from None
        else:
            raw_items.append((n, data))
    if header is None:
        raise DatasetError(f"{path}: missing header record")
    name = set_name or header.set
    if set_name is not None and header.set != set_name:
        raise DatasetError(f"{path}: header says set {header.set!r}, expected {set_name!r}")
    model = item_model(name)
    items = []
    seen: set[str] = set()
    for n, data in raw_items:
        try:
            item = model.model_validate(data)
        except ValueError as exc:
            raise DatasetError(f"{path}:{n}: bad {name} item: {exc}") from None
        if item.id in seen:
            raise DatasetError(f"{path}:{n}: duplicate id {item.id!r}")
        seen.add(item.id)
        items.append(item)
    return Dataset[Any](header=header, items=items, path=path)


def load_set(set_name: str, version: str = "v0", directory: Path | None = None) -> Dataset[Any]:
    return load_dataset(dataset_path(set_name, version, directory), set_name)


def dump_dataset(header: SetHeader, items: Sequence[_Item], path: Path) -> Path:
    """Write a gold set (header first, items in the given order)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header.model_dump(mode="json"), ensure_ascii=False) + "\n")
        for it in items:
            fh.write(
                json.dumps(it.model_dump(mode="json", exclude_defaults=False), ensure_ascii=False) + "\n"
            )
    return path
