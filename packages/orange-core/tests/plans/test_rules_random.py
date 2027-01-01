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
    assert found["yes"] > 30 and found["no"] > 300 and found["cannot_tell"] > 1000


class ZoneIgnored(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        zoned = run.start_check in ("no_zone", "zoned")
        return super().order(run.model_copy(update={"start_check": "zoned"}) if zoned else run, version)


class ImpossibleAccepted(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        impossible = run.start_check == "impossible"
        return super().order(run.model_copy(update={"start_check": "zoned"}) if impossible else run, version)


class UsedRunsNotMatched(PlanCheck):
    def _outside(self, run: Any, arm: str | None = None) -> str:
        return ""


class FirstVersionOnly(PlanCheck):
    def _in_force(self, run: Any) -> range:
        return range(min(super()._in_force(run).start, 1), 2)


class UnknownIsAfter(PlanCheck):
    def order(self, run: Any, version: Any) -> Any:
        order, why = super().order(run, version)
        return ("after" if order == "unknown" else order), why


class DatesTrusted(PlanCheck):
    """The dates of the locks count although they fall."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._clock_changed = False


@pytest.mark.parametrize(
    "rules",
    [ZoneIgnored, ImpossibleAccepted, UsedRunsNotMatched, FirstVersionOnly, UnknownIsAfter, DatesTrusted],
)
def test_wrong_rules_are_noticed(rules: type[PlanCheck]) -> None:
    assert wrong(violations(rules, 1, 40_000, first=True))


def test_an_ignored_hypothesis_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PlanVersion, "claim_differs", lambda self, card: False)
    assert wrong(violations(PlanCheck, 1, 40_000, first=True))
