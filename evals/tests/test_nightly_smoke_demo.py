"""The nightly smoke driver end to end against the DEMO runtime (offline, no keys, no cost).

Marked ``slow``: it runs in the nightly ``slow-tests`` job, not in normal CI. It drives the installed
CLI through init → direction → verify one point in a fresh temporary workspace under an isolated
``ORANGE_HOME`` (the repository's autouse isolation fixture). It uses the driver's DEFAULT command form
(``uv run --frozen --project <repo root> orange``), which must work from the temp workspace outside the
checkout (A1). The demo runtime is scripted and its literature is the offline corpus, so this needs no
network, TeX or Docker.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVER = REPO_ROOT / ".github" / "scripts" / "nightly_smoke.py"


@pytest.mark.slow
@pytest.mark.timeout(300)
def test_nightly_smoke_demo_ok(tmp_path: Path) -> None:
    out = tmp_path / "smoke-out"
    env = dict(os.environ)
    # the autouse isolation fixture already points ORANGE_HOME at a fresh tmp dir and uses the memory
    # secret backend; make sure the demo runtime and a clean locale reach the spawned CLI and server.
    env["ORANGE_SECRETS_BACKEND"] = "memory"
    env.pop("ORANGE_RUNTIME", None)
    proc = subprocess.run(
        [
            sys.executable,
            str(DRIVER),
            "run",
            "--runtime",
            "demo",
            "--out",
            str(out),
            "--step-timeout",
            "120",
            "--verify-timeout",
            "240",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=280,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    smoke = json.loads((out / "smoke.json").read_text(encoding="utf-8"))
    assert smoke["ok"] is True
    assert smoke["runtime"] == "demo"
    assert smoke["point"]["status"] in {
        "verified",
        "inconclusive",
        "below_bar",
        "rejected",
        "selected",
        "in_progress",
        "completed",
    }
    assert smoke["point"]["scores"]  # the point carries scores
    assert smoke["llm_calls"] > 0  # the demo runtime charges its scripted calls to the ledger
    assert all(step["ok"] for step in smoke["steps"])
    # the workspace is never written into the output directory
    assert {p.name for p in out.iterdir()} == {"smoke.json"}
