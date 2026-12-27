"""``scripts/cost_baseline.py`` (plan M0 P1-4) with the demo runtime: an exploration on a scratch
workspace, the report under the results folder, and the stop rules."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cost_baseline.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cost_baseline", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["cost_baseline"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script() -> ModuleType:
    return _load()


def test_demo_run_writes_the_report(script: ModuleType, tmp_path: Path) -> None:
    out = asyncio.run(
        script.run_baseline(
            runtime="demo",
            points=5,
            directions=["Retrieval-augmented generation", "Surrogate models for finite-element simulation"],
            rounds=1,
            max_jobs=3,
            out_dir=tmp_path,
        )
    )
    run_dir = out["dir"]
    assert run_dir.parent == tmp_path and run_dir.name.startswith("cost-baseline-")
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert run["runtime"]["kind"] == "demo" and run["points"] >= 5 and run["stopped"] == "points_reached"
    assert report["version"] == 1 and report["totals"]["calls"] > 0
    assert report["per_point"]["units"] == run["points"]
    assert report["per_verification"]["units"] >= 1
    assert report["per_verification"]["cost"]["p50"] is not None
    assert report["target"]["status"] == "pass"  # demo prices are tiny
    assert report["totals"]["literature"]["openalex"] > 0
    assert {"verify", "screen", "scan"} <= {s["stage"] for s in report["stages"]}
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "# Cost baseline (demo runtime)" in md and "per_verification" in md and "only check the tooling" in md


def test_stops_when_no_new_points(script: ModuleType, tmp_path: Path) -> None:
    out = asyncio.run(
        script.run_baseline(
            runtime="demo", points=500, directions=["Graph transfer"], rounds=1, max_jobs=6, out_dir=tmp_path
        )
    )
    run = out["run"]
    assert run["stopped"] == "no_new_points" and len(run["jobs"]) < 6
    assert run["jobs"][-1]["points_added"] == []


def test_main_exit_codes(script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert script.main(["--points", "2", "--rounds", "1", "--max-jobs", "1", "--out", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("cost-baseline-*/report.json"))) == 1
    # no provider configured in the isolated ORANGE_HOME: the real runtime is unavailable
    assert script.main(["--runtime", "real", "--out", str(tmp_path / "real")]) == 2


def test_cost_cap_stops_the_run(script: ModuleType, tmp_path: Path) -> None:
    """``--max-cost`` is the scratch workspace's project budget: the exploration pauses when it is
    spent and the run stops with ``budget_exhausted`` instead of exploring more directions."""
    out = asyncio.run(
        script.run_baseline(
            runtime="demo",
            points=50,
            directions=["Retrieval-augmented generation", "Surrogate models for finite-element simulation"],
            rounds=1,
            max_jobs=4,
            out_dir=tmp_path,
            max_cost=0.05,
        )
    )
    run, report = out["run"], out["report"]
    assert run["stopped"] == "budget_exhausted" and run["max_cost"] == 0.05 and run["max_cost_currency"] == "CNY"
    assert len(run["jobs"]) == 1 and run["jobs"][0]["outcome"] == "paused" and run["jobs"][0]["reason"] == "budget"
    assert report.currency == "CNY" and report.totals.cost >= 0.05
    saved = json.loads((out["dir"] / "run.json").read_text(encoding="utf-8"))
    assert saved["max_cost"] == 0.05 and saved["stopped"] == "budget_exhausted"
    md = (out["dir"] / "report.md").read_text(encoding="utf-8")
    assert "cost cap: 0.05 CNY" in md and "stopped: budget_exhausted" in md and "| one unit is |" in md


def test_default_cost_cap(script: ModuleType) -> None:
    assert script.resolve_max_cost("real", None) == script.REAL_DEFAULT_MAX_COST == 30.0
    assert script.resolve_max_cost("demo", None) is None
    assert script.resolve_max_cost("demo", 2) == 2.0 and script.resolve_max_cost("real", 80) == 80.0
    with pytest.raises(ValueError):
        script.resolve_max_cost("real", 0)
    with pytest.raises(SystemExit):
        script.main(["--max-cost", "-1"])


def test_real_refuses_unknown_fallback_before_creating_workspace(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    from orange_core.config import AppConfig, save_app_config

    app = AppConfig.model_validate({
        "providers": {"relay": {"kind": "openai-compatible", "base_url": "https://relay.invalid/v1"}},
        "models": {
            "roles": {r: "relay:gpt-5.5" for r in ("explorer", "novelty_critic", "direction_clarifier", "venue_assessor")},
            "panels": {"judge": ["relay:gpt-5.5", "relay:claude-opus-5.5", "relay:kimi-k3"]},
            "fallbacks": {"explorer": ["relay:foo-1"]},
        },
    })
    save_app_config(app)
    out = tmp_path / "real"
    assert script.main(["--runtime", "real", "--out", str(out)]) == 2
    assert "budget.price_unknown" in capsys.readouterr().err and not out.exists()
