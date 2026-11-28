"""M0 P0-2, short drill: ``scripts/m0_crash_drill.py`` with 3 kills (slow).

``test_crash_recovery.py`` kills one exploration three times and compares it with a crash-free run.
This test adds what that one does not check: the verify job, the blocking question surviving two
restarts (killed while the exploration waits for it, then again during the verify job), and the
budget ledger against the demo provider's bill, with at least one model request in flight at a kill
(charged as interrupted). The full 10-kill run and its results are in ``docs/dev/M0-CRASH-DRILL.md``.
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

    kills = report["drill"]["kills"]
    assert [k["slot"] for k in kills] == ["B", "D", "E"]
    assert all(k["recovery"]["progress_s"] < 30 for k in kills)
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
    assert {role: job["state"] for role, job in report["drill"]["jobs"].items()} == {
        "analyze": "completed",
        "explore": "completed",
        "verify": "completed",
    }
