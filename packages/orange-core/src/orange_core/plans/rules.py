"""The results of a research point beside its experiment plan: rules only, no model, nothing stored.

:class:`PlanCheck` answers two questions.

* :meth:`PlanCheck.compare`: how far the plan is carried out. What is missing is *progress*, never a deviation;
  what differs from the plan is a *deviation*; what only the user can say is a *question*. Names are never guessed.
* :meth:`PlanCheck.evidence`: whether the metric of some evidence was planned before the runs it uses started. The
  versions that may have been in force at the start of each run decide that, not the version of today. *yes* and
  *no* come from the plan; where it *cannot tell*, the user's own answer counts, as without a plan.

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
)
from orange_core.plans.events import PlanVersion, PointPlan
from orange_core.plans.model import METHOD_KEYS, PlannedMetric, PlanValue, changed_fields, norm
from orange_core.points.evidence import ArmStats, Observation, assess_arms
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

__all__ = ["Finding", "PlanCheck"]

#: Changes that count as a deviation once a run has started. What to do, budget and limits are notes.
_DEVIATING = ("hypothesis", "card_hypothesis", "method", "metrics", "baselines", "ablations", "datasets", "seeds", "success", "stop")  # fmt: skip
_MAX_VALUES = 200
_METHOD = ("method", "")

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
        self.unusable: dict[str, Literal["void", "not_succeeded", "duplicate_files"]] = {}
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
        self._values: dict[tuple[str, str], list[tuple[LedgerEntry, PlanValue | None]]] = {}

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
        datasets, other = self._datasets_of(run, said.datasets if said else None)
        aside = said if item == ("none", "") else None
        return _Match(item, source, datasets, other, aside.why if aside else "", aside.at if aside else None)

    def _datasets_of(self, run: RunSummary, said: Sequence[str] | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """(planned, not planned): the user's word, else the label, else the datasets of the values that the user
        explained, else the only one of the plan."""

        def planned(names: Iterable[str]) -> tuple[str, ...]:
            keys = {norm(name) for name in names} - {""}
            return tuple(name for name in self.datasets if norm(name) in keys)

        if said:
            return planned(said), ()
        label = run.labels.get("dataset", "")
        names = [label] if planned([label]) else [p.strip() for p in re.split("[,;，；、]", label) if norm(p)]
        if names:
            return planned(names), tuple(name for name in names if not planned([name]))
        explained = [v for s in self.plan.values.values() if isinstance(s.values, list) for v in s.values if v.dataset]
        held = [v.dataset or "" for v in explained for entry in self._entries(run) if _covers(v, entry)]
        return planned(held) or (tuple(self.datasets) if len(self.datasets) == 1 else ()), ()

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
        """Whether ``run`` started before or after the lock of ``version``, and why it is not *after*."""
        lock, start = version.locked_at, run.started_at
        if self._first_import[run.content_sha256 or run.id] < version.seq:
            return "before", "imported_before"
        if start is None:
            return "unknown", "no_start"
        if self._clock_changed:
            return "unknown", "clock_back"
        check = run.start_check
        if check is None:  # a run from before Orange looked at the zone
            check = check_start(start, run.ended_at, run.imported_at or start, start_zoned=False, end_zoned=False)
        if check == "impossible":
            return "unknown", "start_impossible"
        early, late = (timedelta(), CLOCK_SLACK) if check == "zoned" else (ZONE_AHEAD, ZONE_BEHIND)
        if start >= lock + early:
            return "after", ""
        if start < lock - late:
            return "before", "started_before"
        return "unknown", "close" if check == "zoned" else "no_zone"

    def _in_force(self, run: RunSummary) -> range:
        """The versions that may have been in force when ``run`` started; 0 stands for none."""
        orders = [self.order(run, version)[0] for version in self.plan.versions]
        after = [number for number, order in enumerate(orders, 1) if order == "after"]
        before = [number for number, order in enumerate(orders, 1) if order == "before"]
        return range(max(after, default=0), min(before, default=len(orders) + 1))

    def _early(self, run: RunSummary) -> bool:
        """It certainly started before the plan was locked first."""
        return self.order(run, self.plan.versions[0])[0] == "before"

    # --- which value is a planned metric -------------------------------------------------------
    def _hits(self, metric: PlannedMetric, run: RunSummary) -> list[tuple[LedgerEntry, PlanValue | None]]:
        """The values of ``run`` that are ``metric``, each with the word of the user that says so (``None``: it has
        the same name). A name the user explained is taken as explained."""
        name = norm(metric.name)
        if (name, run.id) not in self._values:
            said = self.plan.said_values(metric.name)
            words = said.values if said is not None and isinstance(said.values, list) else []
            hits: list[tuple[LedgerEntry, PlanValue | None]] = []
            for entry in self._entries(run):
                word = next((w for w in words if _covers(w, entry)), None)
                same = name and norm(entry.name) == name and all(w.name != entry.name for w in words)
                if word is not None or same:
                    hits.append((entry, word))
            self._values[name, run.id] = hits
        return self._values[name, run.id]

    def _state(self, metric: PlannedMetric, runs: Iterable[RunSummary]) -> str:
        """``found``, ``split_open``, ``not_measured`` or ``name_open``. A value that is there counts more than an
        earlier "it was not measured"."""
        hits = [hit for run in runs for hit in self._hits(metric, run)]
        if len({entry.split or "" for entry, word in hits if word is None}) > 1:
            return "split_open"
        said = self.plan.said_values(metric.name)
        return "found" if hits else "not_measured" if said and said.values == "not_measured" else "name_open"

    def _on(self, metric: PlannedMetric, dataset: str, run: RunSummary) -> dict[_Key, list[LedgerEntry]]:
        """The values of ``metric`` on ``dataset``, by name and split. In a run on several datasets the user has to
        say which value belongs to which."""
        datasets, out = self.match(run).datasets, {}
        for entry, word in self._hits(metric, run):
            said = word.dataset if word else None
            here = norm(said) == norm(dataset) if said else datasets in ((dataset,), ())
            if here:
                out.setdefault(_key(entry), []).append(entry)
        return out

    def _stats(self, metric: PlannedMetric, dataset: str, runs: Iterable[RunSummary]) -> ArmStats:
        observations = []
        for run in runs:
            found = self._on(metric, dataset, run)
            if dataset in self.match(run).datasets and len(found) == 1:  # with two names nobody can say which
                for entry, seed in run_observations(run, *found.values()) or []:
                    observations.append(Observation(run_id=run.id, entry_id=entry.id, seed=seed, value=entry.value))
        return assess_arms(observations, [], better=metric.better or "higher", ablation_runs=0).method

    # --- the comparison ------------------------------------------------------------------------
    def compare(self) -> Comparison:
        arms = [run for run in self.counted if self.match(run).kind != "ablation"]
        states = {metric.name: self._state(metric, arms) for metric in self.now.metrics} if arms else {}
        items, first = self._plan_items(), self.plan.versions[0]
        matches = [(run, self.match(run)) for run in self.own]
        aside = [(run, m) for run, m in matches if m.kind == "none" and run.id not in self.unusable]
        return Comparison(
            got=sum(item.got for item in items),
            wanted=sum(item.wanted for item in items),
            items=items,
            time=self._time(),
            deviations=self._deviations(arms, states),
            questions=self._questions(arms, states),
            numbers=self._numbers(arms, states),
            set_aside=[
                RunAside(run=run.id, reason="set_aside", why=m.why, started=self.order(run, first)[0], at=m.at)
                for run, m in aside
            ],
            not_counted=[RunAside(run=rid, reason=reason) for rid, reason in self.unusable.items()],
            runs=[
                ComparisonRun(
                    run=run.id, kind=m.kind, name=m.item[1] if m.item else "", datasets=list(m.datasets), source=m.source
                )
                for run, m in matches
            ],
            pairs=self._pairs(states),
        )  # fmt: skip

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
                    seeds = [
                        {*run.seeds.values(), *(e.seed for e in self._entries(run) if e.seed is not None)} for run in here
                    ]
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
        starts = [(run.started_at, run.id) for run in self.counted if run.started_at is not None]
        at, rid = min(starts, default=(None, None))
        return ComparisonTime(
            state="no_fit" if "before" in found else "cannot_tell" if "unknown" in found else "fit",
            locked_at=first.locked_at,
            first_run=rid,
            first_started_at=at,
            unknown=[PlanAnswerRun(run=rid, why=why) for rid, order, why in orders if order == "unknown"],
        )

    def _deviations(self, arms: Sequence[RunSummary], states: Mapping[str, str]) -> list[Deviation]:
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
            if states.get(metric.name) == "not_measured":
                out.append(Deviation(kind="not_measured", metric=metric.name))
            lack = [run.id for run in arms if not self._hits(metric, run)]
            if lack and states.get(metric.name) in ("found", "split_open"):
                out.append(Deviation(kind="metric_absent", metric=metric.name, runs=lack))
        return out

    def _questions(self, arms: Sequence[RunSummary], states: Mapping[str, str]) -> list[Question]:
        out: list[Question] = []
        if runs := [run.id for run in self.usable if self.match(run).item is None]:
            out.append(Question(kind="run_not_said", runs=runs))
        if runs := [run.id for run in self.usable if self._outside(run) == "dataset_not_said"]:
            out.append(Question(kind="dataset_not_said", runs=runs))
        for metric in self.now.metrics:
            state = states.get(metric.name)
            if state == "name_open":
                keys = {_key(entry) for run in arms for entry in self._entries(run)}
            elif state == "split_open":
                keys = {_key(entry) for run in arms for entry, _ in self._hits(metric, run)}
            else:
                continue
            values = [FoundValue(name=name, split=split or None) for name, split in sorted(keys)[:_MAX_VALUES]]
            out.append(Question(kind=state, metric=metric.name, values=values))
        return out

    def _numbers(self, arms: Sequence[RunSummary], states: Mapping[str, str]) -> list[NumberTable]:
        out = []
        for metric in self.now.metrics if arms else ():
            for dataset in self.datasets:
                rows: list[NumberRow] = []
                for kind, name in self.items:
                    if kind == "ablation":
                        continue
                    runs = [run for run in arms if self.match(run).item == (kind, name)]
                    stats = self._stats(metric, dataset, runs if states[metric.name] == "found" else [])
                    gap = _minus(rows[0].mean, stats.mean) if rows else None
                    rows.append(
                        NumberRow(kind=kind, name=name, mean=stats.mean, std=stats.std, n=stats.n, difference=gap)
                    )
                out.append(NumberTable(metric=metric.name, better=metric.better or "higher", dataset=dataset, rows=rows))
        return out

    def _pairs(self, states: Mapping[str, str]) -> list[EvidencePair]:
        """Runs that started before the plan are left out as long as the item has others."""
        arms: dict[_Item, list[RunSummary]] = {}
        for item in self.items:
            runs = [run for run in self.counted if self.match(run).item == item]
            arms[item] = [run for run in runs if not self._early(run)] or runs
        checks = [run for (kind, _), runs in arms.items() if kind == "ablation" for run in runs]

        def holding(metric: PlannedMetric, dataset: str, runs: Iterable[RunSummary]) -> dict[_Key, list[str]]:
            out: dict[_Key, list[str]] = {}
            for run in runs:
                where = self.match(run).datasets
                for key in self._on(metric, dataset, run) if dataset in where or not where else ():
                    out.setdefault(key, []).append(run.id)
            return out

        out = []
        for metric in (m for m in self.now.metrics if states.get(m.name) == "found"):
            for dataset in self.datasets:
                ours, checked = holding(metric, dataset, arms[_METHOD]), holding(metric, dataset, checks)
                for baseline in self.now.baselines:
                    theirs = holding(metric, dataset, arms["baseline", baseline.name])
                    for key in (key for key in ours if key in theirs):
                        out.append(
                            EvidencePair(
                                planned_metric=metric.name, dataset=dataset, planned_baseline=baseline.name,
                                metric=key[0], split=key[1] or None, better=metric.better or "higher",
                                method=ours[key], baseline=theirs[key], ablation=checked.get(key, []),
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
            return "set_aside"
        if arm is not None and match.kind != arm:
            return "other_item"
        return "" if match.counts else "other_dataset" if match.other else "dataset_not_said"

    def _says(self, version: PlanVersion, runs: Sequence[RunSummary], key: _Key, better: str) -> str:
        """What ``version`` says about the value ``key``: it is one of its metrics (``named``), one with an open split,
        one with the other direction; or one of its metrics is still to be found (``name_open``); or ``other``."""
        words = set()
        for metric in version.plan.metrics:
            state, said = self._state(metric, runs), self.plan.said_values(metric.name)
            explained = said.values if said is not None and isinstance(said.values, list) else []
            if any(_key(entry) == key for run in runs for entry, _ in self._hits(metric, run)):
                good = "named" if metric.better == better else "direction_differs"
                words.add("split_open" if state == "split_open" else good)
            elif any(word.name == key[0] for word in explained):
                words.add("split_open")  # the user named another split of this value
            else:
                words.add("name_open" if state == "name_open" else "other")
        order = ("named", "split_open", "direction_differs", "name_open", "other")
        return next(word for word in order if word in words)

    def answers(self, arms: Mapping[str, str], metric: str, split: str | None, better: str) -> Finding:
        """What the plan says about evidence on ``metric`` from the runs ``arms`` (``{run: arm}``), which all hold
        that value. The first rule that fits decides."""
        runs = [self.runs[rid] for rid in arms]
        if not runs:
            return Finding("cannot_tell", "cannot_tell", "no_run_used", [])
        if outside := [(run.id, why) for run in runs if (why := self._outside(run, arms[run.id]))]:
            return Finding("cannot_tell", "cannot_tell", "runs_not_in_plan", outside)
        in_force = {run.id: self._in_force(run) for run in runs}
        versions = self._in_question(runs)
        says = {v.version: self._says(v, runs, (metric, split or ""), better) for v in versions} | {0: "no_plan"}
        words = {rid: {says[number] for number in numbers} for rid, numbers in in_force.items()}

        def having(only: str) -> list[tuple[str, str]]:
            return [(rid, "") for rid, own in words.items() if own == {only}]

        if found := having("other"):
            return Finding("no", "no", "metric_not_in_plan", found)
        if found := having("no_plan"):
            return Finding("no", "cannot_tell", "locked_after_runs", found)
        if len(having("named")) == len(runs):
            if any(version.claim_differs(self.card) for version in versions):
                return Finding("cannot_tell", "cannot_tell", "other_hypothesis", [])
            earliest = min(numbers.start for numbers in in_force.values())
            return Finding("yes", "yes", "planned_before_runs", [], earliest)
        for word in ("name_open", "split_open", "direction_differs"):
            if found := [(rid, "") for rid, own in words.items() if word in own]:
                return Finding("cannot_tell", "cannot_tell", word, found)
        open_ = [run for run in runs if words[run.id] != {"named"}]
        orders = [(run.id, *self.order(run, version)) for run in open_ for version in self.plan.versions]
        unknown = {rid: why for rid, order, why in orders if order == "unknown"}
        return Finding("cannot_tell", "cannot_tell", "start_unknown", list(unknown.items()))

    def _in_question(self, runs: Iterable[RunSummary]) -> list[PlanVersion]:
        numbers = {number for run in runs for number in self._in_force(run)}
        return [version for version in self.plan.versions if version.version in numbers]

    def evidence(self, evidence: ExperimentEvidence) -> ExperimentEvidence:
        """``evidence`` with what the plan says about it, and with the rigor answers that count."""
        arms = {run.run_id: str(run.arm) for run in evidence.runs if run.used}
        found = self.answers(arms, evidence.metric, evidence.split, evidence.better)
        rigor, answers = dict(evidence.rigor), {}
        for item, word in (
            (RigorItem.PREREGISTERED_METRIC, found.preregistered),
            (RigorItem.NO_POST_HOC_METRIC_SWAP, found.no_swap),
        ):
            elsewhere = rigor.get(item) is True and bool((evidence.rigor_notes.get(item) or "").strip())
            by_user = word == "cannot_tell" or (found.reason == "locked_after_runs" and elsewhere)
            if not by_user:
                rigor[item] = word == "yes"
            answers[item] = PlanAnswer(
                answer=word,
                reason=found.reason,
                runs=[PlanAnswerRun(run=rid, why=why) for rid, why in found.runs],
                version=found.version,
                source="user" if by_user else "plan",
            )
        plan = EvidencePlan(
            version=self.locked.version,
            sha256=self.locked.sha256,
            locked_at=self.locked.locked_at,
            answers=answers,
            **self._beside(evidence, arms),
        )
        return evidence.model_copy(update={"plan": plan, "rigor": rigor})

    def _beside(self, evidence: ExperimentEvidence, arms: Mapping[str, str]) -> dict[str, Any]:
        """What a reader has to know besides the answers: compared with what, what was left out, what the user said,
        what is still to run, and what else was planned for these runs, whatever came of it."""
        runs, key = [self.runs[rid] for rid in arms], (evidence.metric, evidence.split or "")
        sides = [[run for run in runs if arms[run.id] == arm] for arm in ("method", "baseline")]
        planned = {norm(m.name): m for v in reversed(self._in_question(runs) or [self.locked]) for m in v.plan.metrics}
        words = [(metric, self.plan.said_values(metric.name)) for metric in planned.values()]
        said: list[PlanSaid] = []
        datasets: set[str] = set()
        for run in (run for side in sides for run in side):
            hits = [word for m in planned.values() for entry, word in self._hits(m, run) if _key(entry) == key]
            named = {word.dataset for word in hits if word is not None and word.dataset}
            datasets |= {norm(name) for name in named or self.match(run).datasets}
        for metric, word in words:
            if word is not None and isinstance(word.values, list):
                covering = [v for v in word.values if v.name == key[0] and v.split in (None, key[1])]
                said += [PlanSaid(metric=metric.name, at=word.at, **v.model_dump()) for v in covering]
            elif word is not None:
                said.append(PlanSaid(metric=metric.name, name=None, at=word.at))
        on = [name for name in self.datasets if norm(name) in datasets]
        against = {self.match(run).item for run in sides[1]}
        baselines = [name for kind, name in self.items if kind == "baseline" and (kind, name) in against]

        others = []
        for metric in planned.values():
            if any(_key(entry) == key for run in runs for entry, _ in self._hits(metric, run)):
                continue
            there = self._state(metric, [run for side in sides for run in side]) == "found"
            for dataset in on:
                ours, theirs = (self._stats(metric, dataset, side if there else []).mean for side in sides)
                others.append(
                    PlanOtherMetric(
                        metric=metric.name, better=metric.better or "higher", dataset=dataset,
                        method_mean=ours, baseline_mean=theirs, difference=_minus(ours, theirs),
                    )
                )  # fmt: skip

        fields = set(PlanOpenItem.model_fields)
        return {
            "compared": PlanCompared(
                baselines=baselines, baselines_planned=len(self.now.baselines), datasets=on, datasets_planned=len(self.datasets)
            ),
            "left_out": self._left_out({run.run_id for run in evidence.runs}, against, set(on)),
            "said": said,
            "still_to_run": [
                PlanOpenItem.model_validate(item.model_dump(include=fields))
                for item in self._plan_items()
                if item.got < item.wanted
            ],
            "other_metrics": others,
        }  # fmt: skip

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
                    out.append(PlanLeftOut(run=run.id, reason="set_aside" if match.kind else "not_said", why=match.why))
            elif match.counts and (match.kind != "baseline" or match.item in against):
                if not match.datasets or on & set(match.datasets):
                    out.append(PlanLeftOut(run=run.id, reason="before_lock" if early else "not_selected"))
        return out


def _key(entry: LedgerEntry) -> _Key:
    return entry.name, entry.split or ""


def _covers(word: PlanValue, entry: LedgerEntry) -> bool:
    """The user's word is about this value of the results."""
    return word.name == entry.name and word.split in (None, entry.split or "")


def _minus(ours: float | None, theirs: float | None) -> float | None:
    return None if ours is None or theirs is None else ours - theirs
