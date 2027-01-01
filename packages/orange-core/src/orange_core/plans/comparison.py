"""What a client shows of the results beside the plan (built by :class:`orange_core.plans.rules.PlanCheck`)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from orange_core.experiments.model import StartCheck
from orange_core.points.model import PlanAnswerRun, PlanOpenItem

__all__ = [
    "Comparison",
    "ComparisonItem",
    "ComparisonRun",
    "ComparisonTime",
    "Deviation",
    "EvidencePair",
    "FoundValue",
    "NumberRow",
    "NumberTable",
    "Question",
    "RunAside",
    "RunFolder",
    "Unusable",
]

ItemKind = Literal["method", "baseline", "ablation"]
Order = Literal["before", "after", "unknown"]
Unusable = Literal["void", "not_succeeded", "duplicate_files"]


class ComparisonItem(PlanOpenItem):
    """One line of the plan: an item on one dataset (``null`` for an ablation, which may use any)."""

    runs: list[str]
    without_seed: int = 0
    """Runs of which no seed is known (none given, or several kinds of seed); each counts as one result."""


class ComparisonRun(BaseModel):
    """What a run of the point is in the plan."""

    run: str
    kind: Literal["method", "baseline", "ablation", "none"] | None
    """``none``: not part of the plan; ``null``: not said."""
    name: str
    datasets: list[str]
    source: Literal["user", "label", "none"]
    """Who said it."""
    not_counted: Unusable | Literal["other_dataset"] | None
    """Why it is no result of the plan, whatever it is (``other_dataset``: it used only data that is not planned)."""


class ComparisonTime(BaseModel):
    """Whether the runs that count started after the plan was locked first. Never a proof."""

    state: Literal["fit", "no_fit", "cannot_tell"]
    locked_at: datetime
    """Of version 1."""
    first_run: str | None
    """The run with the earliest start time that can be right."""
    first_started_at: datetime | None
    first_check: StartCheck | None
    """How its start is written. A time without a zone was read as UTC: show it in UTC and say so, as it is the time
    that stands in ``run.json``. ``null``: an earlier Orange imported the run and did not note it."""
    unknown: list[PlanAnswerRun]
    """Runs for which it is open, and why (``plans.why.<code>``). Information only: no answer changes it."""


class Deviation(BaseModel):
    """Something that is not as planned. Results that are still missing are none."""

    kind: Literal["other_dataset", "started_before_lock", "changed_after_start", "metric_absent", "not_measured"]
    runs: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    """``other_dataset``: what the runs name; ``metric_absent``: where the value is missing."""
    counted: bool = True
    """``other_dataset``: false when the runs used no planned dataset, so they are no result of the plan."""
    metric: str | None = None
    version: int | None = None
    """``changed_after_start``: the version that was locked after ``runs`` had started."""
    changed: list[str] = Field(default_factory=list)
    """Its changed fields (``plans.field.<name>``)."""
    reason: str = ""
    """Its reason, in the user's words."""


class FoundValue(BaseModel):
    """A value of the results, by name and data split."""

    name: str
    split: str | None


class RunFolder(BaseModel):
    """Where a run came from, for somebody who knows the folders and not the numbers of the runs."""

    run: str
    folder: str
    """Name of the imported folder; empty for a run that an older Orange imported."""
    label: str
    """``plan`` in ``run.json`` when the plan has no such entry, else empty."""


class Question(BaseModel):
    """Something only the user can say (:meth:`orange_core.plans.service.PlanService.match`)."""

    kind: Literal["run_not_said", "dataset_not_said", "name_open", "split_open"]
    runs: list[str] = Field(default_factory=list)
    sources: list[RunFolder] = Field(default_factory=list)
    """Of ``runs``, in their order."""
    metric: str | None = None
    values: list[FoundValue] = Field(default_factory=list)
    """What to choose from."""
    taken: bool = False
    """Why there are no ``values``: the runs have some, but each belongs to another planned metric, or to this one on
    another dataset."""
    datasets: list[str] = Field(default_factory=list)
    """``name_open``, ``split_open``: where it is open. An answer for one dataset leaves the question for the others."""


class NumberRow(BaseModel):
    kind: Literal["method", "baseline"]
    name: str
    mean: float | None
    std: float | None
    n: int
    """Seeds, and values without a known seed."""
    difference: float | None
    """Method minus this baseline."""
    looks_percent: bool = False
    """A hint: the means of the method and of this baseline look like a fraction and a percentage."""


class NumberTable(BaseModel):
    """A planned metric on a planned dataset."""

    metric: str
    better: Literal["higher", "lower"]
    dataset: str
    rows: list[NumberRow]
    open: Literal["name_open", "split_open", "dataset_open", "unit_mismatch"] | None = None
    """Why there are no numbers although there are results (``plans.numbers.<code>``): it is open which value or which
    data split the metric is, or from which dataset the value of ``open_runs`` is; or the values have several units."""
    open_runs: list[str] = Field(default_factory=list)
    """``dataset_open``: runs on several datasets. Those of other runs still count."""
    open_values: list[FoundValue] = Field(default_factory=list)
    """``dataset_open``: what those runs hold."""
    by_name: bool = False
    """Some of the values only have the name of the metric, and nobody said what they are."""


class RunAside(BaseModel):
    """A run that the user set aside, or that cannot count."""

    run: str
    reason: Unusable | Literal["set_aside"]
    why: str = ""
    """``set_aside``: the user's words (``before_plan``: left out at the first lock)."""
    started: Order | None = None
    """``set_aside``: before or after the first lock."""
    at: datetime | None = None
    """``set_aside``: when the user said so."""


class EvidencePair(BaseModel):
    """Ready input for recording evidence on one planned metric, dataset and baseline: one for each of them that both
    sides have results for."""

    planned_metric: str
    dataset: str
    planned_baseline: str
    metric: str
    """As in the results: the name in the first run of the method."""
    split: str | None
    """``""``: the value without a data split, where the runs have others of this name with one."""
    renamed: dict[str, FoundValue]
    """The runs that have it under another name or split, which evidence on ``metric`` uses too."""
    better: Literal["higher", "lower"]
    method: list[str]
    baseline: list[str]
    ablation: list[str]


class Comparison(BaseModel):
    """The plan in force beside the results of the point."""

    got: int
    wanted: int
    items: list[ComparisonItem]
    time: ComparisonTime | None
    """``null`` while no run counts."""
    deviations: list[Deviation]
    questions: list[Question]
    numbers: list[NumberTable]
    set_aside: list[RunAside]
    not_counted: list[RunAside]
    runs: list[ComparisonRun]
    started: list[str]
    """Usable runs that are not set aside and did not start before version 1: for them a later version changes
    nothing, the one in force when they started counts."""
    pairs: list[EvidencePair]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def to_run(self) -> list[ComparisonItem]:
        """What is missing. This is progress, not a deviation."""
        return [item for item in self.items if item.got < item.wanted]
