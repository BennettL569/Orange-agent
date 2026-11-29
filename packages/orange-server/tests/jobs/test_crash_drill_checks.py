"""The checks of ``scripts/m0_crash_drill.py`` on synthetic runs (fast; no server).

A drill whose checks pass on bad data proves nothing. These tests build a small, consistent run
(one model call interrupted by a kill and charged twice, as the provider billed it) and change
one thing at a time; each change must fail exactly the check that guards it.
"""

from __future__ import annotations

import copy
import importlib.util
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "m0_crash_drill.py"
WS = "ws-1"
KEY = "budget.charged:J0002:a0:r1:gap:explorer:demo:claude-demo-1"
OTHER = "budget.charged:J0002:a0:r1:judge:judge:demo:gpt-demo-1"


@pytest.fixture(scope="module")
def drill() -> Any:
    spec = importlib.util.spec_from_file_location("m0_crash_drill_checks", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _event(
    seq: int, type_: str, subject: str | None = None, data: Any = None, idem: str | None = None
) -> dict:
    return {
        "seq": seq,
        "id": f"evt_{seq}",
        "type": type_,
        "subject": subject,
        "data": data or {},
        "idem": idem,
    }


def _bill(rid: str, idem: str, role: str, model: str, cost: float) -> dict:
    return {
        "kind": "llm",
        "phase": "request",
        "id": rid,
        "idem": idem,
        "role": role,
        "model": model,
        "job_id": "J0002",
        "cost_usd": cost,
    }


def _run(drill: Any, tmp_path: Path) -> Any:
    """A consistent drill run with 1 kill: request ``llm-1-2`` (call KEY) was in flight, so the provider
    billed it; the recovered step sent it again (``llm-2-1``). The ledger has both executions."""
    events = [
        _event(1, "workspace.initialized"),
        _event(2, "job.created", "J0002"),
        _event(3, "budget.charged", "J0002", {"cost_usd": 0.002, "trace_id": "llm-1-1"}, OTHER),
        _event(4, "question.created", "Q0001", {"blocking": True}, "q"),
        _event(5, "budget.charged", "J0002", {"cost_usd": 0.003, "interrupted": True, "trace_id": None}, KEY),
        _event(
            6,
            "budget.charged",
            "J0002",
            {"cost_usd": 0.003, "attempt": 1, "trace_id": "llm-2-1"},
            f"{KEY}#attempt1",
        ),
        _event(7, "point.created", "P0001", {"point": {"title": "A"}}, "p1"),
        _event(8, "point.created", "P0002", {"point": {"title": "B"}}, "p2"),
    ]
    trace = [
        _bill("llm-1-1", "J0002:a0:r1:judge", "judge", "demo:gpt-demo-1", 0.002),
        {"kind": "llm", "phase": "response", "id": "llm-1-1"},
        _bill("llm-1-2", "J0002:a0:r1:gap", "explorer", "demo:claude-demo-1", 0.003),  # lost at the kill
        _bill("llm-2-1", "J0002:a0:r1:gap", "explorer", "demo:claude-demo-1", 0.003),
        {"kind": "llm", "phase": "response", "id": "llm-2-1"},
    ]
    res = drill.RunResult(name="drill", home=tmp_path, workspace=tmp_path / "ws")
    res.ws_id = WS
    res.events = events
    res.trace = trace
    res.job_views = {
        "analyze": {"state": "completed", "workflow_id": f"{WS}:J0001:1"},
        "explore": {
            "state": "completed",
            "resumes": 0,
            "workflow_id": f"{WS}:J0002:1",
            "rounds_completed": 3,
        },
        "verify": {"state": "completed", "workflow_id": f"{WS}:J0003:1"},
    }
    res.question = {"id": "Q0001"}
    res.question_checks = [
        {
            "when": "after the kill",
            "question": "open",
            "open_blocking": ["Q0001"],
            "same_id": True,
            "blocking": True,
            "explore_state": "waiting_input",
            "explore_workflow": "PENDING",
        },
        {"when": "at the end", "question": "answered", "blocking_questions": 1},
    ]
    res.kills = [
        {
            "n": 1,
            "slot": "G",
            "landed": {"in_phase": True, "detail": "the aimed request was in flight", "live_workflows": 1},
            "recovery": {"recovered_s": 2.0, "dispatches": {"J0002:1": [1, 2]}},
        }
    ]
    res.dbos = {
        "J0001:1": {"status": "SUCCESS", "dispatches": 1},
        "J0002:1": {"status": "SUCCESS", "dispatches": 2},
        "J0003:1": {"status": "SUCCESS", "dispatches": 1},
    }
    res.budget_api = {"spent_usd": 0.008}
    res.git = {"repo": False}
    return res


def _failed(drill: Any, res: Any) -> set[str]:
    checks, _ = drill.evaluate(res, None, len(res.kills))
    return {c.name for c in checks if not c.passed}


def test_a_consistent_run_passes(drill: Any, tmp_path: Path) -> None:
    res = _run(drill, tmp_path)
    checks, evidence = drill.evaluate(res, None, 1)
    assert [c.name for c in checks if not c.passed] == []
    money = evidence["budget"]
    assert money["bill_requests"] == money["ledger_calls"] == 3
    assert money["ledger_interrupted_entries"] == 1 and money["error_vs_bill"] == 0.0


def test_a_missing_charge_fails_the_per_call_check_even_within_two_percent(
    drill: Any, tmp_path: Path
) -> None:
    """The lost request is not in the ledger. With enough other calls the total stays within 2 %, but
    the per-call reconciliation still sees the missing execution."""
    res = _run(drill, tmp_path)
    res.events = [e for e in res.events if not (e.get("data") or {}).get("interrupted")]
    for i in range(400):  # many other calls make the gap small
        idem = f"J0002:a0:r2:x{i}"
        res.trace.append(_bill(f"llm-2-{i + 10}", idem, "judge", "demo:gpt-demo-1", 0.002))
        res.events.append(
            _event(
                100 + i,
                "budget.charged",
                "J0002",
                {"cost_usd": 0.002, "trace_id": f"llm-2-{i + 10}"},
                f"budget.charged:{idem}:judge:demo:gpt-demo-1",
            )
        )
    res.events.sort(key=lambda e: e["seq"])
    for n, e in enumerate(res.events, 1):
        e["seq"] = n
    res.budget_api = {"spent_usd": drill.budget_numbers(res)["ledger_usd"]}
    money = drill.budget_numbers(res)
    assert 0 < money["error_vs_bill"] < drill.BILL_ERROR_LIMIT
    assert _failed(drill, res) == {"ledger_matches_bill_per_call"}


def test_a_double_charge_and_a_wrong_trace_id_are_caught(drill: Any, tmp_path: Path) -> None:
    res = _run(drill, tmp_path)
    res.events[5]["data"]["trace_id"] = "llm-1-1"  # names another call's bill line
    assert "ledger_matches_bill_per_call" in _failed(drill, res)
    res = _run(drill, tmp_path)
    res.events[5]["data"]["trace_id"] = "llm-9-9"  # names no bill line
    assert "ledger_matches_bill_per_call" in _failed(drill, res)


def test_a_free_bill_is_not_a_match(drill: Any, tmp_path: Path) -> None:
    """Zero cost everywhere would make "ledger == bill" vacuous."""
    res = _run(drill, tmp_path)
    for r in res.trace:
        if "cost_usd" in r:
            r["cost_usd"] = 0.0
    for e in res.events:
        if e["type"] == "budget.charged":
            e["data"]["cost_usd"] = 0.0
    res.budget_api = {"spent_usd": 0.0}
    assert _failed(drill, res) == {"ledger_vs_provider_bill"}


@pytest.mark.parametrize(
    "landed",
    [
        {"in_phase": True, "detail": "exploration completed", "live_workflows": 0},  # nothing to recover
        {"in_phase": False, "detail": "the aimed request was already answered", "live_workflows": 1},
    ],
)
def test_a_kill_off_target_fails(drill: Any, tmp_path: Path, landed: dict[str, Any]) -> None:
    res = _run(drill, tmp_path)
    res.kills[0]["landed"] = landed
    assert _failed(drill, res) == {"kills_landed"}


def test_a_skipped_or_repeated_dispatch_fails(drill: Any, tmp_path: Path) -> None:
    res = _run(drill, tmp_path)
    res.dbos["J0002:1"]["dispatches"] = 1  # the kill did not make DBOS dispatch the workflow again
    assert _failed(drill, res) == {"dbos_dispatches"}
    res.dbos["J0002:1"]["dispatches"] = 3  # dispatched twice for one kill
    assert _failed(drill, res) == {"dbos_dispatches"}


def test_slow_recovery_fails(drill: Any, tmp_path: Path) -> None:
    res = _run(drill, tmp_path)
    res.kills[0]["recovery"]["recovered_s"] = drill.RECOVERY_LIMIT_S
    assert _failed(drill, res) == {"recovery_time"}


@pytest.mark.parametrize(
    "change",
    [
        {"open_blocking": ["Q0001", "Q0002"], "same_id": False},  # asked again after the restart
        {"explore_workflow": "ENQUEUED"},  # waiting only in the event log, not in DBOS
        {"question": "cancelled"},
    ],
)
def test_question_problems_fail(drill: Any, tmp_path: Path, change: dict[str, Any]) -> None:
    res = _run(drill, tmp_path)
    res.question_checks[0].update(change)
    assert _failed(drill, res) == {"question_survives_restart"}


def test_duplicated_events_fail(drill: Any, tmp_path: Path) -> None:
    res = _run(drill, tmp_path)
    dup = copy.deepcopy(res.events[6])
    dup["seq"] = len(res.events) + 1
    res.events.append(dup)  # the same point written twice under the same idem
    assert {"idem_unique", "points_unique"} <= _failed(drill, res)


def test_dbos_workflows_reads_a_live_database_read_only(drill: Any, tmp_path: Path) -> None:
    home = tmp_path / "home 主目录"
    home.mkdir()
    con = sqlite3.connect(home / "durable.sqlite")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE workflow_status (workflow_uuid TEXT, status TEXT, recovery_attempts INTEGER)")
    con.execute("INSERT INTO workflow_status VALUES ('ws:J0002:1', 'PENDING', 3)")
    con.commit()
    try:  # the writer keeps its connection open, like a running server
        assert drill.dbos_workflows(home) == {"ws:J0002:1": {"status": "PENDING", "dispatches": 3}}
    finally:
        con.close()
    assert drill.dbos_workflows(tmp_path / "missing") == {}
    assert drill.short_wf("ws:J0002:1") == "J0002:1"
