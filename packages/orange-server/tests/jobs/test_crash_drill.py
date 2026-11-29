"""M0 P0-2, short drill: ``scripts/m0_crash_drill.py`` with 3 kills (slow).

``test_crash_recovery.py`` kills one exploration three times and compares it with a crash-free run.
This test adds what that one does not check: the verify job, the blocking question surviving two
restarts (killed while the exploration waits for it, then again during the verify job), and the
budget ledger against the demo provider's bill, with at least one model request in flight at a kill
(charged as interrupted). Recovery is DBOS dispatching each live workflow again (its
``recovery_attempts``), also for the workflow that only waits for the answer. The full 10-kill run
and its results are in ``docs/dev/M0-CRASH-DRILL.md``; ``test_crash_drill_checks.py`` checks the
drill's checks on synthetic runs.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("orange_core.explore.demo")

pytestmark = [pytest.mark.slow, pytest.mark.timeout(600)]

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "m0_crash_drill.py"


def _drill_module() -> Any:
    spec = importlib.util.spec_from_file_location("m0_crash_drill", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def test_three_kills_question_and_budget(tmp_path: Path) -> None:
    drill = _drill_module()
    out = tmp_path / "out"
    code = drill.main(
        ["--kills", "3", "--seed", "7", "--work-dir", str(tmp_path / "work"), "--out", str(out), "--quiet"]
    )
    report = json.loads((out / "m0-crash-drill.json").read_text(encoding="utf-8"))
    failed = [c for c in report.get("checks", []) if not c["passed"]]
    assert code == 0 and report["passed"], failed or report
    assert (out / "m0-crash-drill.md").read_text(encoding="utf-8").startswith("# M0 P0-2 crash drill")

    names = {c["name"] for c in report["checks"]}
    assert {"kills_landed", "dbos_dispatches", "ledger_matches_bill_per_call"} <= names

    kills = report["drill"]["kills"]
    assert [k["slot"] for k in kills] == ["B", "D", "E"]
    assert all(k["landed"]["in_phase"] and k["landed"]["live_workflows"] for k in kills)
    assert all(k["recovery"]["recovered_s"] < 30 for k in kills)
    # recovery is DBOS dispatching the workflow again, also for the one that only waits for an answer
    # (its state and question come from the event log and would look the same without a recovery)
    waiting = kills[1]
    assert waiting["recovery"]["progress_s"] is None and waiting["recovery"]["question_s"] is not None
    ((before, after),) = waiting["recovery"]["dispatches"].values()
    assert after == before + 1
    assert waiting["recovery"]["recovered_s"] >= waiting["recovery"]["dispatched_s"]
    # the verify job's kill hit model requests in flight; they were billed and are in the ledger
    assert kills[2]["in_flight"]["llm"]
    money = report["evidence"]["budget"]
    assert money["ledger_interrupted_entries"] >= len(kills[2]["in_flight"]["llm"])
    assert money["error_vs_bill"] < 0.02
    assert money["ledger_usd"] > report["evidence"]["baseline_budget"]["ledger_usd"]
    # the scope question asked before the kills is the one answered at the end
    checks = report["drill"]["question_checks"]
    assert [c["question"] for c in checks] == ["open", "open", "answered"]
    assert all(c["same_id"] and c["explore_state"] == "waiting_input" for c in checks[:2])
    assert all(c["open_blocking"] == [report["drill"]["question"]["id"]] for c in checks[:2])
    assert all(c["explore_workflow"] == "PENDING" for c in checks[:2])
    # the exploration lived through all three kills: dispatched once at the start, once per kill
    explore = report["drill"]["jobs"]["explore"]["workflow_id"].split(":", 1)[1]
    assert report["drill"]["dbos_workflows"][explore]["dispatches"] == 4
    assert {role: job["state"] for role, job in report["drill"]["jobs"].items()} == {
        "analyze": "completed",
        "explore": "completed",
        "verify": "completed",
    }
