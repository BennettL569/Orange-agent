"""No answer contradicts what really happened (:mod:`.random_world`); and the test notices wrong rules."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.plans.events import PlanVersion
from orange_core.plans.rules import PlanCheck

from .random_world import violations, wrong


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_no_answer_contradicts_what_really_happened(seed: int) -> None:
    found = violations(PlanCheck, seed, 5000)
    assert wrong(found) == {}
    assert found["yes"] > 30 and found["no"] > 300 and found["cannot_tell"] > 1000 and found["another name"] > 15


class ZoneIgnored(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        zoned = run.start_check in ("no_zone", "date_only", "zoned")
        return super().order(run.model_copy(update={"start_check": "zoned"}) if zoned else run, version)


class DateIsMidnight(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        only = run.start_check == "date_only"
        return super().order(run.model_copy(update={"start_check": "no_zone"}) if only else run, version)


class ImpossibleAccepted(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        impossible = run.start_check == "impossible"
        return super().order(run.model_copy(update={"start_check": "zoned"}) if impossible else run, version)


class UsedRunsNotMatched(PlanCheck):
    def _outside(self, run: Any, arm: str | None = None) -> str:
        return ""


class FirstVersionOnly(PlanCheck):
    def in_force(self, run: Any) -> range:
        return range(min(super().in_force(run).start, 1), 2)


class UnknownIsAfter(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        order, why = super().order(run, version)
        return ("after" if order == "unknown" else order), why


class DatesTrusted(PlanCheck):
    """The dates of the locks count although they fall."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._clock_changed = False


class NamesMixed(PlanCheck):
    """A run without the value counts with whatever else it holds."""

    def reading(self, rid: str, metric: str, split: str | None) -> Any:
        return super().reading(rid, metric, split) or self._entries(self.runs[rid])[:1]


class NoOtherCandidate(PlanCheck):
    """A value with the planned name is the metric, whatever else the results hold."""

    def _which(self, *args: Any) -> Any:
        which = super()._which(*args)
        same = {key for key in which.values if key[0] == args[0].name}
        return type(which)("found", same) if which.state == "name_open" and same else which


class SplitsMixed(PlanCheck):
    """The split of a value does not matter."""

    def _which(self, *args: Any) -> Any:
        which = super()._which(*args)
        return type(which)("found", which.values) if which.state == "split_open" else which


class OnlyDatasetOfToday(PlanCheck):
    """A run that names no dataset used the one that the plan has now."""

    def _only_dataset(self, run: Any) -> bool:
        return len(self.datasets) == 1


class OtherDatasetIgnored(PlanCheck):
    """A value of a run that also used another dataset is from the planned one."""

    def _unplaced(self, run: Any, key: Any) -> str:
        return ""


class PlacedByAnyName(PlanCheck):
    """A value that was explained for one dataset says where every run was that holds it."""

    def _told_by_values(self, run: Any) -> list[str]:
        held = {entry.name for entry in self._entries(run)}
        return list(dict.fromkeys(word.dataset or "" for word in self._placing if word.name in held))


@pytest.mark.parametrize(
    "rules",
    [
        ZoneIgnored, DateIsMidnight, ImpossibleAccepted, UsedRunsNotMatched, FirstVersionOnly, UnknownIsAfter, DatesTrusted,
        NamesMixed, NoOtherCandidate, SplitsMixed, OnlyDatasetOfToday, OtherDatasetIgnored,
        PlacedByAnyName,
    ],
)  # fmt: skip
def test_wrong_rules_are_noticed(rules: type[PlanCheck]) -> None:
    assert wrong(violations(rules, 1, 40_000, first=True))


def test_an_ignored_hypothesis_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PlanVersion, "claim_differs", lambda self, card: False)
    assert wrong(violations(PlanCheck, 1, 40_000, first=True))
