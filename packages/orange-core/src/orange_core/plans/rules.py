"""The results of a research point beside its experiment plan: rules only, no model, nothing stored.

:class:`PlanCheck` answers two questions.

* :meth:`PlanCheck.compare`: how far the plan is carried out. What is missing is *progress*, never a deviation;
  what differs from the plan is a *deviation*; what only the user can say is a *question*. Names are never guessed.
* :meth:`PlanCheck.evidence`: whether the metric of some evidence was planned before the runs it uses started. The
  versions that may have been in force at the start of each run decide that, not the version of today. *yes* and
  *no* come from the plan; where it *cannot tell*, the user's own answer counts, as without a plan. So it does when
  the user says no against a *yes*, or says with a note that a *no* rests on a wrong time in ``run.json``.

What a run is (method, baseline, ablation, dataset) is read under the version in force today: the user's word, else
the labels ``plan`` and ``dataset`` of ``run.json``.

**When a run started** is what ``run.json`` says, and the user's own script wrote it: the times can fit, the order is
never proven. Orange itself knows only its log: what was imported before a lock started before it. The dates of locks
and imports come from the clock of this computer. Where they do not rise as the log does, the clock was changed
in between and nobody can say which date is wrong: then only the log counts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, Literal, NamedTuple

from orange_core.experiments.model import (
    CLOCK_SLACK,
    ZONE_AHEAD,
    ZONE_BEHIND,
    LedgerEntry,
    RunSummary,
    StartCheck,
    check_start,
)
from orange_core.plans.comparison import (
    Comparison,
    ComparisonItem,
    ComparisonRun,
    ComparisonTime,
    Deviation,
    EvidencePair,
    FoundValue,
    NumberRow,
    NumberTable,
    Order,
    Question,
    RunAside,
    RunFolder,
    Unusable,
)
from orange_core.plans.events import PlanVersion, PointPlan
from orange_core.plans.model import (
    BEFORE_PLAN,
    METHOD_KEYS,
    PlannedMetric,
    PlanValue,
    changed_fields,
    mentions,
    norm,
)
from orange_core.points.evidence import ArmStats, Observation, assess_arms, fraction_and_percent
from orange_core.points.experiment_evidence import run_observations
from orange_core.points.model import (
    EvidencePlan,
    ExperimentEvidence,
    PlanAnswer,
    PlanAnswerRun,
    PlanCompared,
    PlanLeftOut,
    PlanOpenItem,
    PlanOtherMetric,
    PlanSaid,
)
from orange_core.shared_types import RigorItem

__all__ = ["NOTE_COUNTS", "Finding", "PlanCheck"]

#: Changes that count as a deviation once a run has started. What to do, budget and limits are notes.
_DEVIATING = ("hypothesis", "card_hypothesis", "method", "metrics", "baselines", "ablations", "datasets", "seeds", "success", "stop")  # fmt: skip
_MAX_VALUES = 200
_METHOD = ("method", "")
#: How much earlier or later than written a start may really be, by how exactly it is written.
_EARLY_LATE = {
    "zoned": (timedelta(), CLOCK_SLACK),
    "no_zone": (ZONE_AHEAD, ZONE_BEHIND),
    "date_only": (ZONE_AHEAD, ZONE_BEHIND + timedelta(days=1)),
}
#: A *no* that rests on the times in run.json (or on this plan being the first): the user may know better.
NOTE_COUNTS = ("locked_after_runs", "other_version")

_Item = tuple[Any, str]
"""``(kind, name)``: ``method``, ``baseline``, ``ablation``, or ``none`` for a run that is not part of the plan."""
_Key = tuple[str, str]
"""Name and split of a value in the results."""


@dataclass(frozen=True)
class _Match:
    """What a run is under the version in force."""

    item: _Item | None
    """``None`` while nobody said it."""
    source: Literal["user", "label", "none"]
    datasets: tuple[str, ...]
    """Planned ones, as the plan spells them."""
    other: tuple[str, ...]
    """Named by the run, but not planned."""
    by_values: bool = False
    """Only the names of explained values say the datasets. Each says where its own value is from; the run may have used
    more, and its other values may be from there."""
    why: str = ""
    at: datetime | None = None

    @property
    def kind(self) -> Any:
        return self.item[0] if self.item else None

    @property
    def counts(self) -> bool:
        """A result of the plan. An ablation may use any planned dataset and need not say which."""
        anywhere = self.kind == "ablation" and not self.other
        return self.kind not in (None, "none") and bool(self.datasets or anywhere)


class _Which(NamedTuple):
    """Which value of the results a planned metric is on one dataset."""

    state: Literal["found", "split_open", "name_open", "not_measured"]
    values: set[_Key]
    """That value; while it is open, every value that it may be."""


class Finding(NamedTuple):
    """What the plan says about the two rigor items."""

    preregistered: Literal["yes", "no", "cannot_tell"]
    no_swap: Literal["yes", "no", "cannot_tell"]
    reason: str
    runs: list[tuple[str, str]]
    """The runs it is about, each with the code of its reason (may be empty)."""
    version: int | None = None


class PlanCheck:
    """The locked plan of one point beside what was imported.

    ``card``: the research point as it is now. ``runs``: every run of the project, void ones included (the files of a
    void run may be imported again). ``own``: those of the point. ``entries``: the values of a run."""

    def __init__(
        self,
        plan: PointPlan,
        card: Any,
        *,
        runs: Iterable[RunSummary],
        own: Iterable[str],
        entries: Mapping[str, Sequence[LedgerEntry]],
    ) -> None:
        assert plan.locked is not None
        self.plan, self.locked, self.card, self.entries = plan, plan.locked, card, entries
        self.now = plan.locked.plan
        self.datasets = [d.name for d in self.now.datasets]
        self.items: list[_Item] = [_METHOD]
        self.items += [("baseline", b.name) for b in self.now.baselines]
        self.items += [("ablation", a.name) for a in self.now.ablations]
        self.runs = {run.id: run for run in runs}
        self.own = sorted((self.runs[rid] for rid in set(own)), key=lambda run: run.imported_seq)
        self._first_import: dict[str, int] = {}
        for run in sorted(self.runs.values(), key=lambda run: run.imported_seq):
            self._first_import.setdefault(run.content_sha256 or run.id, run.imported_seq)
        self.unusable: dict[str, Unusable] = {}
        seen: set[str] = set()
        for run in self.own:  # the same conditions as for evidence
            files = run.content_sha256
            if not run.citable:
                self.unusable[run.id] = "void"
            elif run.status != "succeeded":
                self.unusable[run.id] = "not_succeeded"
            elif files and files in seen:
                self.unusable[run.id] = "duplicate_files"
            elif files:
                seen.add(files)
        self.usable = [run for run in self.own if run.id not in self.unusable]
        self._clock_changed = not self._dates_rise()
        self._matches: dict[str, _Match] = {}
        self._values: dict[tuple[str, str, str], list[tuple[LedgerEntry, PlanValue | None]]] = {}

    # --- what a run is -------------------------------------------------------------------------
    def match(self, run: RunSummary) -> _Match:
        if run.id not in self._matches:
            self._matches[run.id] = self._match(run)
        return self._matches[run.id]

    def _match(self, run: RunSummary) -> _Match:
        said, label = self.plan.runs.get(run.id), norm(run.labels.get("plan"))
        item: _Item | None = None
        if said is not None:  # with a name that the plan no longer has, the user has to say it again
            choices = [*self.items, ("none", "")]
            item = next((i for i in choices if i[0] == said.kind and norm(i[1]) == norm(said.name)), None)
        source: Literal["user", "label", "none"] = "user" if item else "none"
        if said is None and label:
            item = _METHOD if label in METHOD_KEYS else next((i for i in self.items if norm(i[1]) == label), None)
            source = "label" if item else "none"
        datasets, other, by_values = self._datasets_of(run, said.datasets if said else None)
        aside = said if item == ("none", "") else None
        return _Match(
            item, source, datasets, other, by_values, aside.why if aside else "", aside.at if aside else None
        )

    def _datasets_of(
        self, run: RunSummary, said: Sequence[str] | None
    ) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
        """(planned, not planned, only by its values): the user's word, else the label, else the datasets that the
        names of explained values carry, else the only one of the plan. Both empty: nobody said it. A dataset that has
        left the plan is never taken for the one that remains."""

        def planned(names: Iterable[str]) -> tuple[str, ...]:
            keys = {norm(name) for name in names} - {""}
            return tuple(name for name in self.datasets if norm(name) in keys)

        names = list(said or ())
        if said and not planned(said):
            return (), (), False  # all of it has left the plan: the user has to say it again
        if label := "" if names else run.labels.get("dataset", ""):
            names = [label] if planned([label]) else [p.strip() for p in re.split("[,;，；、]", label) if norm(p)]
        by_values = not names
        if names := names or self._told_by_values(run):
            by_values = by_values and not self._only_dataset(run)
            return planned(names), tuple(name for name in names if not planned([name])), by_values
        return (tuple(self.datasets) if self._only_dataset(run) else ()), (), False

    def _told_by_values(self, run: RunSummary) -> list[str]:
        """The datasets that the names of explained values carry (``cifar100/acc``). A name such as ``acc`` says nothing
        about the dataset of a run: the next one may hold it too, from another dataset. Nor does one that was given to
        several datasets. Empty as well when the user gave another value of the run to a further dataset."""
        each = [{norm(w.dataset): w.dataset or "" for w in self._placing if _covers(w, e)} for e in self._entries(run)]
        given = [(e.name, *of.items()) for e, of in zip(self._entries(run), each, strict=True) if len(of) == 1]
        told = {key: dataset for name, (key, dataset) in given if mentions(name, dataset)}
        return [*told.values()] if all(key in told for _, (key, _) in given) else []

    @cached_property
    def _placing(self) -> list[PlanValue]:
        """What the user said about a value on one dataset."""
        return [v for s in self.plan.values.values() if isinstance(s.values, list) for v in s.values if v.dataset]

    def _from(self, run: RunSummary, key: _Key) -> set[str]:
        """The planned datasets that the value ``key`` of ``run`` is from, as far as anybody said it: with several
        datasets in the run, or when only names of values tell them, it takes a word about this value."""
        match = self.match(run)
        if len(match.datasets) < 2 and not match.other and not match.by_values:
            return {*match.datasets}
        said = {norm(w.dataset) for w in self._placing if w.name == key[0] and w.split in (None, key[1])}
        return {name for name in match.datasets if norm(name) in said}

    def _only_dataset(self, run: RunSummary) -> bool:
        """The plan has one dataset, and had no other one when ``run`` started (for a run from before the whole plan:
        in its first version). Otherwise a run that names none may have used the one that is gone."""
        then = [self.locked, *(self._in_question([run]) or self.plan.versions[:1])]
        return len(self.datasets) == 1 and len({norm(d.name) for v in then for d in v.plan.datasets}) == 1

    def _entries(self, run: RunSummary) -> Sequence[LedgerEntry]:
        return self.entries.get(run.id, ())

    @cached_property
    def counted(self) -> list[RunSummary]:
        """The results of the plan."""
        return [run for run in self.usable if self.match(run).counts]

    # --- before or after a lock ----------------------------------------------------------------
    def _dates_rise(self) -> bool:
        """The dates of the locks fit their order in the log, among themselves and with every import of the point."""
        second = timedelta(seconds=1)  # a lock has the date of the next full second
        imports = [(run.imported_seq, run.imported_at) for run in self.own if run.imported_at is not None]
        for version in self.plan.versions:
            others = [(v.seq, v.locked_at) for v in self.plan.versions if v is not version]
            for seq, at in [*others, *imports]:
                if at > version.locked_at if seq < version.seq else at + second < version.locked_at:
                    return False
        return True

    def order(self, run: RunSummary, version: PlanVersion) -> tuple[Order, str]:
        """Whether ``run`` started before or after the lock of ``version``, and why it is not *after*. Only
        ``imported_before`` is certain: everything else is what ``run.json`` says."""
        lock, start = version.locked_at, run.started_at
        if self._imported(run) < version.seq:
            return "before", "imported_before"
        if start is None:
            return "unknown", "no_start"
        if self._clock_changed:
            return "unknown", "clock_back"
        check = self._start_check(run)
        if check is None or check == "impossible":
            return "unknown", "start_impossible"
        early, late = _EARLY_LATE[check]
        if start >= lock + early:
            return "after", ""
        if start < lock - late:
            return "before", "started_before"
        if check == "zoned":
            return "unknown", "close"
        return "unknown", check if run.start_check else "zone_not_noted"

    @staticmethod
    def _start_check(run: RunSummary) -> StartCheck | None:
        """A run from before Orange looked at the zone has none, and is read as a time without one."""
        imported = run.imported_at or run.started_at
        if run.start_check is not None or imported is None:
            return run.start_check
        return check_start(run.started_at, run.ended_at, imported, start="no_zone", end="no_zone")

    def _imported(self, run: RunSummary) -> int:
        """Log number of the first import of the same files."""
        return self._first_import[run.content_sha256 or run.id]

    def in_force(self, run: RunSummary) -> range:
        """The versions that may have been in force when ``run`` started; 0 stands for none."""
        orders = [self.order(run, version)[0] for version in self.plan.versions]
        after = [number for number, order in enumerate(orders, 1) if order == "after"]
        before = [number for number, order in enumerate(orders, 1) if order == "before"]
        return range(max(after, default=0), min(before, default=len(orders) + 1))

    def _early(self, run: RunSummary) -> bool:
        """It certainly started before the plan was locked first."""
        return self.order(run, self.plan.versions[0])[0] == "before"

    # --- which value is a planned metric -------------------------------------------------------
    def _words(self, metric: PlannedMetric) -> list[PlanValue]:
        """The values that the user said are ``metric``."""
        said = self.plan.said_values(metric.name)
        return said.values if said is not None and isinstance(said.values, list) else []

    def _hits(self, metric: PlannedMetric, dataset: str, run: RunSummary) -> list[tuple[LedgerEntry, PlanValue | None]]:
        """The values of ``run`` that are ``metric`` on ``dataset``, each with the word of the user that says so, else
        (``None``) those of the same name. The user's word replaces the name: in every run that holds what the user
        named, and everywhere once one run holds both."""
        name = norm(metric.name)
        if (name, dataset, run.id) not in self._values:
            here = [w for w in self._words(metric) if w.dataset is None or norm(w.dataset) == norm(dataset)]
            here.sort(key=lambda w: (w.split is None, w.dataset is None))  # the word that says most comes first
            hits: list[tuple[LedgerEntry, PlanValue | None]] = []
            for entry in self._entries(run):
                if word := next((w for w in here if _covers(w, entry)), None):
                    hits.append((entry, word))
            if name and not hits and not (here and self._both(name, here)):
                away = self._elsewhere(metric, dataset, run)
                same = [e for e in self._entries(run) if norm(e.name) == name and _key(e) not in away]
                splits = {w.split for w in here if norm(w.name) == name}  # when the user named some, only these
                hits = [(e, None) for e in same if not splits or {None, e.split or ""} & splits]
            self._values[name, dataset, run.id] = hits
        return self._values[name, dataset, run.id]

    def _both(self, name: str, words: Sequence[PlanValue]) -> bool:
        """Some run holds a value the user named, and beside it another one with the name of the metric."""
        named = {word.name for word in words}
        return any(
            any(_covers(word, entry) for word in words for entry in entries)
            and any(norm(entry.name) == name and entry.name not in named for entry in entries)
            for entries in map(self._entries, self.usable)
        )

    def _elsewhere(self, metric: PlannedMetric, dataset: str, run: RunSummary) -> set[_Key]:
        """The values that the user said are ``metric`` on another dataset of ``run``."""
        others = {norm(name) for name in (*self.match(run).datasets, *self.match(run).other)} - {norm(dataset)}
        words = [word for word in self._words(metric) if word.dataset and norm(word.dataset) in others]
        return {_key(entry) for entry in self._entries(run) if any(_covers(word, entry) for word in words)}

    def _which(
        self, metric: PlannedMetric, dataset: str, runs: Sequence[RunSummary], beside: Iterable[PlannedMetric]
    ) -> _Which:
        """Which value of ``runs`` is ``metric`` on ``dataset``. ``beside``: what else is planned. It is open while there
        is none, while there are several for one number, and while the value only has the name of the metric and another
        one mentions it (``accuracy``, ``val_accuracy``). Several data splits are several values, whatever the names,
        unless they are in different runs and the user named each with its split. A value that is there counts more
        than an earlier "it was not measured"."""
        held = [{_key(entry): word for entry, word in self._hits(metric, dataset, run)} for run in runs]
        values, said = {key for keys in held for key in keys}, self.plan.said_values(metric.name)
        if not values and said is not None and said.values == "not_measured":
            return _Which("not_measured", values)
        others: set[_Key] = set()
        if not values or any(word is None for keys in held for word in keys.values()):
            for run in runs:
                taken = {_key(e) for m in beside if m is not metric for e, _ in self._hits(m, dataset, run)}
                others |= set(map(_key, self._entries(run))) - self._elsewhere(metric, dataset, run) - taken
        others -= {key for key in others if values and norm(key[0]) == norm(metric.name)}  # the split not meant
        alike = {key for key in others - values if not values or mentions(key[0], metric.name)}
        # the user gave it to another planned metric, so its name alone does not make it this one as well
        twice = any(
            word and keys.get(_key(entry), word) is None
            for run, keys in zip(runs, held, strict=True)
            for m in beside
            if m is not metric
            for entry, word in self._hits(m, dataset, run)
        )
        if not values or alike or twice or any(len({name for name, _ in keys}) > 1 for keys in held):
            return _Which("name_open", values | alike)
        words = [(key, word) for keys in held for key, word in keys.items()]
        named = all(word is not None and (word.split is not None or not key[1]) for key, word in words)
        for splits in map(_splits, held) if named else [_splits(values)]:
            if len(splits) > 1:
                return _Which("split_open", values)
        return _Which("found", values)

    def _on(self, metric: PlannedMetric, dataset: str, run: RunSummary) -> dict[_Key, list[LedgerEntry]]:
        """The values of ``metric`` on ``dataset``, by name and split. In a run on several datasets, planned or not,
        or on those that the names of its values tell, the user has to say which value belongs to which."""
        match, out = self.match(run), {}
        alone = match.datasets in ((dataset,), ()) and not match.other and not match.by_values
        for entry, word in self._hits(metric, dataset, run):
            if alone or (word is not None and word.dataset):
                out.setdefault(_key(entry), []).append(entry)
        return out

    @cached_property
    def _found(self) -> dict[tuple[str, str], _Which]:
        """Which value each planned metric is on each dataset, in the results of the method and of the baselines."""
        arms = [run for run in self.counted if self.match(run).kind != "ablation"]
        return {
            (metric.name, dataset): self._which(metric, dataset, runs, self.now.metrics)
            for dataset in self.datasets
            if (runs := self._there(arms, dataset))
            for metric in self.now.metrics
        }

    def reading(self, rid: str, metric: str, split: str | None) -> list[LedgerEntry]:
        """The values of a run that evidence on ``metric`` uses: those of this name, else those of another name that is
        the same planned metric, by what the user said. Empty when that is open, and when the run is on several datasets
        and it could be several values."""
        run, key = self.runs[rid], (metric, split or "")
        if same := [entry for entry in self._entries(run) if _key(entry) == key]:
            return same
        out: dict[_Key, list[LedgerEntry]] = {}
        for planned in self.now.metrics if self.match(run).counts else ():
            for dataset in self.match(run).datasets or self.datasets:
                which = self._found.get((planned.name, dataset))
                if which is not None and which.state == "found" and key in which.values:
                    # an ablation is not looked at in ``_found``: with another data split it is no check of this value
                    splits, own = _splits(which.values), self._on(planned, dataset, run)
                    named = {_key(e) for e, word in self._hits(planned, dataset, run) if word and word.split}
                    out |= {k: values for k, values in own.items() if k in named or k[1] in splits}
        return next(iter(out.values())) if len(out) == 1 else []

    def _there(self, runs: Iterable[RunSummary], dataset: str) -> list[RunSummary]:
        """The ones of ``runs`` that are on ``dataset``, or do not say on which."""
        return [run for run in runs if dataset in (self.match(run).datasets or (dataset,))]

    def _stats(self, metric: PlannedMetric, dataset: str, runs: Iterable[RunSummary]) -> ArmStats:
        observations = []
        for run in runs:
            found = self._on(metric, dataset, run)
            if dataset in self.match(run).datasets and len(found) == 1:
                for entry, seed in run_observations(run, *found.values()) or []:
                    observations.append(Observation(run_id=run.id, entry_id=entry.id, seed=seed, value=entry.value))
        return assess_arms(observations, [], better=metric.better or "higher", ablation_runs=0).method

    # --- the comparison ------------------------------------------------------------------------
    def compare(self) -> Comparison:
        arms = [run for run in self.counted if self.match(run).kind != "ablation"]
        states = {where: which.state for where, which in self._found.items()}
        items, first = self._plan_items(), self.plan.versions[0]
        matches = [(run, self.match(run)) for run in self.own]
        aside = [(run, m) for run, m in matches if m.kind == "none" and run.id not in self.unusable]
        return Comparison(
            got=sum(item.got for item in items),
            wanted=sum(item.wanted for item in items),
            items=items,
            time=self._time(),
            deviations=self._deviations(arms, states),
            questions=self._questions(arms),
            numbers=self._numbers(arms, states),
            set_aside=[
                RunAside(run=run.id, reason="set_aside", why=m.why, started=self.order(run, first)[0], at=m.at)
                for run, m in aside
            ],
            not_counted=[RunAside(run=rid, reason=reason) for rid, reason in self.unusable.items()],
            runs=[
                ComparisonRun(
                    run=run.id, kind=m.kind, name=m.item[1] if m.item else "", datasets=list(m.datasets), source=m.source,
                    not_counted=self.unusable.get(run.id)
                    or ("other_dataset" if self._outside(run) == "other_dataset" else None),
                )
                for run, m in matches
            ],
            started=[run.id for run in self.usable if self.match(run).kind != "none" and not self._early(run)],
            pairs=self._pairs(states),
        )  # fmt: skip

    def _seeds(self, run: RunSummary) -> set[int]:
        """The seeds of its values, else the only one in ``run.json``. Several there are kinds of seed (data, model)
        of one result, as for evidence (:func:`run_observations`)."""
        own = set(run.seeds.values())
        return {e.seed for e in self._entries(run) if e.seed is not None} or (own if len(own) == 1 else set())

    def _plan_items(self) -> list[ComparisonItem]:
        """Progress: one finished run per cell without randomness, else every seed once; one run per ablation."""
        each, out = self.now.seeds if isinstance(self.now.seeds, int) else None, []
        for kind, name in self.items:
            for dataset in self.datasets if kind != "ablation" else [None]:
                here = [
                    run
                    for run in self.counted
                    if self.match(run).item == (kind, name) and (dataset is None or dataset in self.match(run).datasets)
                ]
                got, blind, wanted = len(here), 0, 1
                if each is not None and dataset is not None:
                    seeds = [self._seeds(run) for run in here]
                    blind, wanted = seeds.count(set()), each
                    got = len(set().union(*seeds)) + blind
                out.append(
                    ComparisonItem(
                        kind=kind, name=name, dataset=dataset, got=min(got, wanted), wanted=wanted,
                        runs=[run.id for run in here], without_seed=blind,
                    )
                )  # fmt: skip
        return out

    def _time(self) -> ComparisonTime | None:
        if not self.counted:
            return None
        first = self.plan.versions[0]
        orders = [(run.id, *self.order(run, first)) for run in self.counted]
        found = {order for _, order, _ in orders}
        known = [run for run in self.counted if self._start_check(run) != "impossible"]
        starts = [(run.started_at, run.id) for run in known if run.started_at is not None]
        at, rid = min(starts, default=(None, None))
        return ComparisonTime(
            state="no_fit" if "before" in found else "cannot_tell" if "unknown" in found else "fit",
            locked_at=first.locked_at,
            first_run=rid,
            first_started_at=at,
            first_check=self.runs[rid].start_check if rid else None,
            unknown=[PlanAnswerRun(run=rid, why=why) for rid, order, why in orders if order == "unknown"],
        )

    def _deviations(self, arms: Sequence[RunSummary], states: Mapping[tuple[str, str], str]) -> list[Deviation]:
        out: list[Deviation] = []
        elsewhere: dict[tuple[tuple[str, ...], bool], list[str]] = {}
        for run in self.usable:
            match = self.match(run)
            if match.other and match.kind not in (None, "none"):
                elsewhere.setdefault((match.other, match.counts), []).append(run.id)
        for (datasets, counts), ids in elsewhere.items():
            out.append(Deviation(kind="other_dataset", runs=ids, datasets=list(datasets), counted=counts))
        if early := [run.id for run in self.counted if self._early(run)]:
            out.append(Deviation(kind="started_before_lock", runs=early))
        for before, version in zip(self.plan.versions, self.plan.versions[1:], strict=False):
            ids = [run.id for run in self.counted if self.order(run, version)[0] == "before"]
            fields = changed_fields((before.plan, before.claim), (version.plan, version.claim))
            changed = [name for name in fields if name in _DEVIATING]
            if ids and changed:
                about: dict[str, Any] = {"version": version.version, "changed": changed, "reason": version.reason}
                out.append(Deviation(kind="changed_after_start", runs=ids, **about))
        for metric in self.now.metrics:
            here = {dataset: states[metric.name, dataset] for dataset in self.datasets if (metric.name, dataset) in states}
            if "not_measured" in here.values():
                out.append(Deviation(kind="not_measured", metric=metric.name))
            there = [dataset for dataset, state in here.items() if state in ("found", "split_open")]
            lack = {
                run.id: where
                for run in arms
                if (where := [d for d in there if d in self.match(run).datasets and not self._hits(metric, d, run)])
            }
            if lack:
                where = [dataset for dataset in there if any(dataset in names for names in lack.values())]
                out.append(Deviation(kind="metric_absent", metric=metric.name, runs=[*lack], datasets=where))
        return out

    def _questions(self, arms: Sequence[RunSummary]) -> list[Question]:
        out: list[Question] = []
        if runs := [run.id for run in self.usable if self.match(run).item is None]:
            out.append(Question(kind="run_not_said", runs=runs, sources=self._sources(runs)))
        unplaced = [run for run in self.usable if self._outside(run) == "dataset_not_said"]
        if unplaced:
            runs = [run.id for run in unplaced]
            out.append(Question(kind="dataset_not_said", runs=runs, sources=self._sources(runs)))
        unplaced = [run for run in unplaced if self.match(run).kind != "ablation"]
        # a metric of the version at the start of a run is asked for although it has left the plan since
        asked: set[str] = set()
        for version in [self.locked, *reversed(self._in_question([*arms, *unplaced]))]:
            for metric in version.plan.metrics:
                if norm(metric.name) not in asked:
                    asked.add(norm(metric.name))
                    out += self._open(metric, version, arms, unplaced)
        return out

    def _sources(self, runs: Iterable[str]) -> list[RunFolder]:
        def label(run: RunSummary) -> str:
            return run.labels.get("plan", "") if self.match(run).item is None else ""

        return [RunFolder(run=rid, folder=self.runs[rid].folder, label=label(self.runs[rid])) for rid in runs]

    def _open(
        self, metric: PlannedMetric, version: PlanVersion, arms: Sequence[RunSummary], unplaced: Sequence[RunSummary]
    ) -> list[Question]:
        """Which value ``metric`` is. Values can name the datasets of runs that do not, so these are asked about too
        where no other run is."""

        def named(dataset: str) -> list[RunSummary]:
            """Runs of which the values tell other datasets, with a further value named after this one."""
            runs = [run for run in arms if self.match(run).by_values]
            return [run for run in runs if any(mentions(entry.name, dataset) for entry in self._entries(run))]

        out = []
        there = {dataset: self._there(arms, dataset) or [*unplaced, *named(dataset)] for dataset in self.datasets}
        found = {d: self._which(metric, d, runs, version.plan.metrics) for d, runs in there.items() if runs}
        for state in ("name_open", "split_open"):
            where = [dataset for dataset, which in found.items() if which.state == state]
            keys = sorted(set().union(*(found[dataset].values for dataset in where)))[:_MAX_VALUES]
            if where:
                values = [FoundValue(name=name, split=split or None) for name, split in keys]
                taken = not keys and any(self._entries(run) for dataset in where for run in there[dataset])
                out.append(Question(kind=state, metric=metric.name, values=values, taken=taken, datasets=where))
        return out

    def _numbers(self, arms: Sequence[RunSummary], states: Mapping[tuple[str, str], str]) -> list[NumberTable]:
        out = []
        for metric in self.now.metrics if arms else ():
            for dataset in self.datasets:
                state = states.get((metric.name, dataset))
                there = self._there(arms, dataset) if state == "found" else []
                hits = {run.id: self._hits(metric, dataset, run) for run in there}
                unplaced = [run.id for run in there if hits[run.id] and not self._on(metric, dataset, run)]
                units = self._units(metric, dataset, there)
                mixed = len(units - {None}) > 1  # as for evidence, which refuses such runs
                rows: list[NumberRow] = []
                for kind, name in self.items:
                    if kind == "ablation":
                        continue
                    runs = [run for run in there if self.match(run).item == (kind, name) and not mixed]
                    stats = self._stats(metric, dataset, runs)
                    ours = rows[0].mean if rows else None
                    rows.append(
                        NumberRow(
                            kind=kind, name=name, mean=stats.mean, std=stats.std, n=stats.n,
                            difference=_minus(ours, stats.mean),
                            looks_percent=None in units and fraction_and_percent(ours, stats.mean),
                        )
                    )  # fmt: skip
                table = NumberTable(metric=metric.name, better=metric.better or "higher", dataset=dataset, rows=rows)
                table.by_name = any(word is None for own in hits.values() for _, word in own)
                if state in ("name_open", "split_open"):
                    table.open = state
                elif mixed:
                    table.open = "unit_mismatch"
                elif unplaced:
                    keys = sorted({_key(entry) for rid in unplaced for entry, _ in hits[rid]})
                    table.open, table.open_runs = "dataset_open", unplaced
                    table.open_values = [FoundValue(name=name, split=split or None) for name, split in keys]
                out.append(table)
        return out

    def _units(self, metric: PlannedMetric, dataset: str, runs: Iterable[RunSummary]) -> set[str | None]:
        return {entry.unit for run in runs for entry, _ in self._hits(metric, dataset, run)}

    def _pairs(self, states: Mapping[tuple[str, str], str]) -> list[EvidencePair]:
        """Runs that started before the plan are left out as long as the item has others."""
        arms: dict[_Item, list[RunSummary]] = {}
        for item in self.items:
            runs = [run for run in self.counted if self.match(run).item == item]
            arms[item] = [run for run in runs if not self._early(run)] or runs
        checks = [run for (kind, _), runs in arms.items() if kind == "ablation" for run in runs]

        def holding(metric: PlannedMetric, dataset: str, runs: Iterable[RunSummary]) -> dict[str, _Key]:
            there = self._there(runs, dataset)
            return {run.id: key for run in there for key in self._on(metric, dataset, run)}

        out = []
        for metric in self.now.metrics:
            for dataset in (name for name in self.datasets if states.get((metric.name, name)) == "found"):
                ours = holding(metric, dataset, arms[_METHOD])
                key = next(iter(ours.values()), ("", ""))

                def used(side: Mapping[str, _Key], key: _Key = key) -> dict[str, _Key]:
                    return {rid: own for rid, own in side.items() if {*map(_key, self.reading(rid, *key))} == {own}}

                ours, checked = used(ours), used(holding(metric, dataset, checks))
                for baseline in self.now.baselines:
                    if not (theirs := used(holding(metric, dataset, arms["baseline", baseline.name]))) or not ours:
                        continue
                    here = {**ours, **theirs, **checked}
                    others = {rid: own for rid, own in here.items() if own != key}
                    splits = {e.split or "" for rid in here for e in self._entries(self.runs[rid]) if e.name == key[0]}
                    out.append(
                        EvidencePair(
                            planned_metric=metric.name, dataset=dataset, planned_baseline=baseline.name,
                            metric=key[0], split=key[1] or ("" if len(splits) > 1 else None), better=metric.better or "higher",
                            method=[*ours], baseline=[*theirs], ablation=[*checked],
                            renamed={rid: FoundValue(name=name, split=split or None) for rid, (name, split) in others.items()},
                        )
                    )  # fmt: skip
        return out

    # --- evidence ------------------------------------------------------------------------------
    def _outside(self, run: RunSummary, arm: str | None = None) -> str:
        """Why the plan says nothing about a run (that is used as ``arm``); empty when it does."""
        match = self.match(run)
        if match.item is None:
            return "not_said"
        if match.kind == "none":
            return BEFORE_PLAN if match.why == BEFORE_PLAN else "set_aside"
        if arm is not None and match.kind != arm:
            return "other_item"
        return "" if match.counts else "other_dataset" if match.other else "dataset_not_said"

    def _unplaced(self, run: RunSummary, key: _Key) -> str:
        """The run also used a dataset that is not planned, or only the names of other values tell its dataset, and
        nobody said that the value ``key`` is from a planned one: it may be a result of another."""
        match = self.match(run)
        return "dataset_open" if (match.other or match.by_values) and not self._from(run, key) else ""

    def _says(
        self, version: PlanVersion, runs: Sequence[RunSummary], keys: Mapping[str, _Key], better: str
    ) -> dict[str, str]:
        """What ``version`` says about the value of each run: it is one of its metrics (``named``), or with the other
        direction; it may be one (``name_open``, ``split_open``); or ``other``."""
        about = {name for run in runs if self.match(run).datasets for name in self._from(run, keys[run.id])}

        def there(runs: Sequence[RunSummary], dataset: str) -> list[RunSummary]:
            """An ablation that names no dataset stands beside the values of the others, so it is looked at where
            these are from."""
            on = self._there(runs, dataset)
            return on if not about or dataset in about else [run for run in on if self.match(run).datasets]

        found = [
            (metric, dataset, self._which(metric, dataset, here, version.plan.metrics))
            for dataset in self.datasets
            if (here := there(runs, dataset))
            for metric in version.plan.metrics
        ]
        out = {}
        for run in runs:
            words, key = set(), keys[run.id]
            for metric in version.plan.metrics:
                here = [which for m, dataset, which in found if m is metric and there([run], dataset)]
                states = {which.state for which in here if key in which.values}
                splits = [word.split for word in self._words(metric) if norm(word.name) == norm(key[0])]
                if still_open := states - {"found"}:
                    words |= still_open
                elif states:
                    words.add("named" if metric.better == better else "direction_differs")
                elif splits:  # the user named another split of it, or it on another dataset
                    words.add("name_open" if {None, key[1]} & set(splits) else "split_open")
            order = ("named", "split_open", "direction_differs", "name_open")
            out[run.id] = next((word for word in order if word in words), "other")
        return out

    def answers(self, arms: Mapping[str, str], keys: Mapping[str, _Key], better: str) -> Finding:
        """What the plan says about evidence from the runs ``arms`` (``{run: arm}``), each with its value ``keys``. The
        first rule that fits decides."""
        runs = [self.runs[rid] for rid in arms]
        if not runs:
            return Finding("cannot_tell", "cannot_tell", "no_run_used", [])
        whys = {run.id: self._outside(run, arms[run.id]) or self._unplaced(run, keys[run.id]) for run in runs}
        if outside := [(rid, why) for rid, why in whys.items() if why]:
            return Finding("cannot_tell", "cannot_tell", "runs_not_in_plan", outside)
        in_force = {run.id: self.in_force(run) for run in runs}
        says = {v.version: self._says(v, runs, keys, better) for v in self.plan.versions}
        says[0] = dict.fromkeys(arms, "no_plan")
        words = {rid: {says[number][rid] for number in numbers} for rid, numbers in in_force.items()}
        first = self.plan.versions[0]

        def having(only: str) -> list[RunSummary]:
            return [run for run in runs if words[run.id] == {only}]

        if found := having("other"):
            # the log alone leaves open which version before the import it was: a time in run.json decided
            by_log = {run.id: [v.version for v in self.plan.versions if v.seq < self._imported(run)] for run in found}
            sure = [rid for rid, numbers in by_log.items() if all(says[n][rid] == "other" for n in numbers)]
            reason = "metric_not_in_plan" if sure else "other_version"
            return Finding("no", "no", reason, [(rid, "") for rid in sure or by_log])
        if found := having("no_plan"):
            return Finding("no", "cannot_tell", "locked_after_runs", [(run.id, self.order(run, first)[1]) for run in found])
        if len(having("named")) == len(runs):
            if any(version.claim_differs(self.card) for version in self._in_question(runs)):
                return Finding("cannot_tell", "cannot_tell", "other_hypothesis", [])
            earliest = min(numbers.start for numbers in in_force.values())
            return Finding("yes", "yes", "planned_before_runs", [], earliest)
        for word in ("name_open", "split_open", "direction_differs"):
            if which := [(rid, "") for rid, own in words.items() if word in own]:
                return Finding("cannot_tell", "cannot_tell", word, which)
        open_ = [run for run in runs if words[run.id] != {"named"}]
        orders = [(run.id, *self.order(run, version)) for run in open_ for version in self.plan.versions]
        unknown = {rid: why for rid, order, why in orders if order == "unknown"}
        return Finding("cannot_tell", "cannot_tell", "start_unknown", list(unknown.items()))

    def _in_question(self, runs: Iterable[RunSummary]) -> list[PlanVersion]:
        numbers = {number for run in runs for number in self.in_force(run)}
        return [version for version in self.plan.versions if version.version in numbers]

    @staticmethod
    def _used(evidence: ExperimentEvidence) -> tuple[dict[str, str], dict[str, _Key]]:
        """The role of each run that ``evidence`` uses, and the value it has in this run."""
        used, own = [run for run in evidence.runs if run.used], (evidence.metric, evidence.split or "")
        keys = {run.run_id: (run.metric, run.split or "") if run.metric else own for run in used}
        return {run.run_id: str(run.arm) for run in used}, keys

    def evidence(self, evidence: ExperimentEvidence) -> ExperimentEvidence:
        """``evidence`` with what the plan says about it, and with the rigor answers that count."""
        arms, keys = self._used(evidence)
        found = self.answers(arms, keys, evidence.better)
        rigor, answers = dict(evidence.rigor), {}
        for item, word in (
            (RigorItem.PREREGISTERED_METRIC, found.preregistered),
            (RigorItem.NO_POST_HOC_METRIC_SWAP, found.no_swap),
        ):
            noted = rigor.get(item) is True and bool((evidence.rigor_notes.get(item) or "").strip())
            by_user = (
                word == "cannot_tell"
                or (word == "yes" and rigor.get(item) is False)  # the user knows of a reason against it
                or (word == "no" and noted and found.reason in NOTE_COUNTS)
            )
            if not by_user:
                rigor[item] = word == "yes"
            answers[item] = PlanAnswer(
                answer=word,
                reason=found.reason,
                runs=[self._about(rid, why) for rid, why in found.runs],
                version=found.version,
                source="user" if by_user else "plan",
            )
        plan = EvidencePlan(
            version=self.locked.version,
            sha256=self.locked.sha256,
            locked_at=self.locked.locked_at,
            answers=answers,
            **self._beside(evidence, arms, keys),
        )
        return evidence.model_copy(update={"plan": plan, "rigor": rigor})

    def _about(self, rid: str, why: str) -> PlanAnswerRun:
        match = self.match(self.runs[rid])
        words = match.why if why == "set_aside" else ""
        return PlanAnswerRun(run=rid, why=why, said=words, at=match.at if why in ("set_aside", BEFORE_PLAN) else None)

    def _beside(
        self, evidence: ExperimentEvidence, arms: Mapping[str, str], keys: Mapping[str, _Key]
    ) -> dict[str, Any]:
        """What a reader has to know besides the answers: compared with what, what was left out, what the user said,
        what is still to run, and what else was planned for these runs, whatever came of it."""
        runs, used = [self.runs[rid] for rid in arms], {(evidence.metric, evidence.split or ""), *keys.values()}
        sides = [[run for run in runs if arms[run.id] == arm] for arm in ("method", "baseline")]
        planned = {norm(m.name): m for v in reversed(self._in_question(runs) or [self.locked]) for m in v.plan.metrics}
        said: list[PlanSaid] = []
        for metric in planned.values():
            word = self.plan.said_values(metric.name)
            if word is not None and isinstance(word.values, list):
                own = norm(metric.name) in {norm(name) for name, _ in used}  # then what the user named instead matters
                about = [v for v in word.values if own or any(v.name == k[0] and v.split in (None, k[1]) for k in used)]
                said += [PlanSaid(metric=metric.name, at=word.at, **v.model_dump()) for v in about]
            elif word is not None:
                said.append(PlanSaid(metric=metric.name, name=None, at=word.at))

        def is_(metric: PlannedMetric, dataset: str, run: RunSummary) -> bool:
            return any(_key(entry) == keys[run.id] for entry, _ in self._hits(metric, dataset, run))

        compared = [run for side in sides for run in side]
        used_on = {run.id: self._from(run, keys[run.id]) for run in compared}
        unknown = [run.id for run in compared if not used_on[run.id] and (self.match(run).datasets or not self.match(run).other)]
        ours, theirs = ({name for run in side for name in used_on[run.id]} for side in sides)
        on = [name for name in self.datasets if name in ours & theirs]
        apart = [name for name in self.datasets if name in ours ^ theirs] if all(sides) and not unknown else []
        perhaps = {name for run in compared for name in used_on[run.id] or self.match(run).datasets}
        against = {self.match(run).item for run in sides[1]}
        baselines = [name for kind, name in self.items if kind == "baseline" and (kind, name) in against]
        later = [b for b in baselines if self._later("baselines", b, [r for r in sides[1] if self.match(r).item == ("baseline", b)])]
        later += [d for d in self.datasets if self._later("datasets", d, [r for r in compared if d in used_on[r.id]])]
        gone = dict.fromkeys(name for run in compared for name in self._dropped(run))

        others = []
        for metric in planned.values():
            if any(is_(metric, dataset, run) for run in runs for dataset in self.datasets):
                continue
            for dataset in (name for name in self.datasets if name in perhaps):
                there = self._there(compared, dataset)
                which = self._which(metric, dataset, there, planned.values())
                if which.state != "found" and used & which.values:  # it may be this one; the answers say so
                    continue
                units = self._units(metric, dataset, there)
                known = sides if which.state == "found" and len(units - {None}) < 2 else [[], []]
                method, baseline = (self._stats(metric, dataset, side).mean for side in known)
                others.append(
                    PlanOtherMetric(
                        metric=metric.name, better=metric.better or "higher", dataset=dataset,
                        method_mean=method, baseline_mean=baseline, difference=_minus(method, baseline),
                        looks_percent=None in units and fraction_and_percent(method, baseline),
                    )
                )  # fmt: skip

        fields = set(PlanOpenItem.model_fields)
        return {
            "compared": PlanCompared(
                baselines=baselines, baselines_planned=len(self.now.baselines),
                datasets=on, datasets_planned=len(self.datasets), one_side=apart, dataset_open=unknown,
                added_later=later, dropped_later=[*gone],
            ),
            "left_out": self._left_out({run.run_id for run in evidence.runs}, against, perhaps),
            "said": said,
            "still_to_run": [
                PlanOpenItem.model_validate(item.model_dump(include=fields))
                for item in self._plan_items()
                if item.got < item.wanted
            ],
            "other_metrics": others,
        }  # fmt: skip

    def since(self, evidence: ExperimentEvidence) -> list[PlanAnswerRun]:
        """The runs that recorded ``evidence`` uses and of which the user has said something since that does not fit it:
        set aside, another entry of the plan, other data, or a value that is not the planned metric. The record stays as
        it is, and a version that was locked later changes nothing about it."""
        if evidence.plan is None or evidence.recorded_at is None:
            return []
        did, stored = evidence.plan.compared, [*evidence.plan.answers.values()]
        # the first rule of ``answers``: a run that is not named here was matched, with a value from planned data
        outside = {run.run: run.why for answer in stored if answer.reason == "runs_not_in_plan" for run in answer.runs}
        arms, keys = self._used(evidence)
        baselines, data = ({norm(name) for name in names} for names in (did.baselines, (*did.datasets, *did.one_side)))
        kept = baselines <= {norm(b.name) for b in self.now.baselines}  # else the entry may only have a new name
        out: dict[str, str] = {}
        for rid in sorted(arms.keys() & self.runs.keys()):
            match, before = self.match(self.runs[rid]), outside.get(rid)
            on = {norm(name) for name in (*match.datasets, *match.other)}
            if match.kind == "none":
                out |= {} if before in ("set_aside", BEFORE_PLAN) else {rid: "set_aside"}
            elif match.kind and match.kind != arms[rid]:
                out |= {} if before == "other_item" else {rid: "other_item"}
            elif before is None and kept and match.item and match.kind == "baseline" and norm(match.item[1]) not in baselines:
                out[rid] = "other_item"
            elif before is None and arms[rid] != "ablation" and data and on and not on & data and not did.dataset_open:
                out[rid] = "other_data"
        if not out and not outside and any(said.at > evidence.recorded_at for said in self.plan.values.values()):
            now = self.answers({rid: arm for rid, arm in arms.items() if rid in self.runs}, keys, evidence.better)
            new = now.reason not in {answer.reason for answer in stored}
            if new and now.reason in ("metric_not_in_plan", "other_version", "name_open", "split_open"):
                out = {rid: "other_value" for rid, _ in now.runs}
        return [self._about(rid, why) for rid, why in out.items()]

    def _later(self, group: str, name: str, runs: Iterable[RunSummary]) -> bool:
        """One of ``runs`` certainly started before a version that has this name. That the whole plan is later is said
        by the answers, so a run from before it is measured by the first version."""

        def has(version: PlanVersion) -> bool:
            return any(norm(item.name) == norm(name) for item in getattr(version.plan, group))

        return any(not any(map(has, self._in_question([run]) or self.plan.versions[:1])) for run in runs)

    def _dropped(self, run: RunSummary) -> list[str]:
        """What the plan asked for when ``run`` started, under every version that may have been in force then, and the
        present one does not. For a run from before the whole plan the first version is the measure, as in
        :meth:`_later`."""
        then = self._in_question([run]) or self.plan.versions[:1]
        return [
            item.name
            for group in ("baselines", "datasets", "ablations")
            for item in getattr(then[0].plan, group)
            if norm(item.name) not in {norm(i.name) for i in getattr(self.now, group)}
            if all(norm(item.name) in {norm(i.name) for i in getattr(v.plan, group)} for v in then)
        ]

    def _left_out(self, named: set[str], against: set[_Item | None], on: set[str]) -> list[PlanLeftOut]:
        """Usable runs of what was compared that the evidence does not name, so that picking the best ones shows; and
        runs that were set aside or never explained, unless they certainly started before the plan."""
        out = []
        for run in self.usable:
            match, early = self.match(run), self._early(run)
            if run.id in named:
                continue
            if match.kind in (None, "none"):
                if not early:
                    reason = "set_aside" if match.kind else "not_said"
                    out.append(PlanLeftOut(run=run.id, reason=reason, why=match.why, at=match.at))
            elif match.counts and (match.kind != "baseline" or match.item in against):
                if not match.datasets or on & set(match.datasets):
                    out.append(PlanLeftOut(run=run.id, reason="before_lock" if early else "not_selected"))
        return out


def _key(entry: LedgerEntry) -> _Key:
    return entry.name, entry.split or ""


def _splits(keys: Iterable[_Key]) -> set[str]:
    return {split for _, split in keys}


def _covers(word: PlanValue, entry: LedgerEntry) -> bool:
    """The user's word is about this value of the results."""
    return word.name == entry.name and word.split in (None, entry.split or "")


def _minus(ours: float | None, theirs: float | None) -> float | None:
    return None if ours is None or theirs is None else ours - theirs
