"""Projects without a plan keep what they stored, and an Orange from before the plan reads the new events.

The fixtures come from commit 9b833b1, the last one before the experiment plan: what it stored and showed
for the same evidence (:mod:`.old_evidence`), and its exported schemas of the two events that got new fields."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from .lab import START, Lab
from .old_evidence import stored

FIXTURES = Path(__file__).parent / "fixtures"


def test_without_a_plan_evidence_is_stored_and_shown_byte_for_byte_as_before(tmp_path: Path) -> None:
    assert stored(tmp_path) == (FIXTURES / "evidence_9b833b1.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["run.imported", "point.evidence_recorded"])
def test_an_earlier_orange_reads_the_new_events(lab: Lab, name: str) -> None:
    lab.lock()
    lab.all()
    lab.run("method", 4, {"acc": 0.9}, start=START.isoformat()[:19])
    lab.points.record_evidence(lab.pid, lab.request())
    found = [event.data for event in lab.ws.events.iter_events() if event.type == name]
    new = [data["start_check"] if name == "run.imported" else data["evidence"]["plan"] for data in found]
    assert new and all(new)
    schemas = json.loads((FIXTURES / "events_9b833b1.schemas.json").read_text(encoding="utf-8"))
    for data in found:
        Draft202012Validator(schemas[name]).validate(data)
