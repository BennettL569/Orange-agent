"""``--record-llm`` / ``--runtime replay``: LLM answers recorded per set and replayed without a provider."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from orange_core.explore.demo import build_demo_runtime, demo_app_config
from orange_evals import cli
from orange_evals.runners.base import RunContext
from orange_evals.runtime import ROUTING_FILE, EvalEnv, RuntimeUnavailable, make_env

SET = "ask-or-not"


def _recording_ctx(tmp_path: Path) -> RunContext:
    """A "real" run whose model is the scripted demo runtime (tests never call a provider)."""
    ctx = RunContext(
        runtime="real",
        literature_mode="replay",
        limit=3,
        scratch=tmp_path / "scratch-rec",
        log=lambda _m: None,
        record_llm=True,
        llm_dir=tmp_path / "llm",
    )
    ctx._envs[""] = EvalEnv(kind="real", app_config=demo_app_config(), runtime=build_demo_runtime())
    return ctx


def test_recorded_answers_replay_to_the_same_metrics(tmp_path: Path) -> None:
    [recorded] = asyncio.run(cli.run_sets([SET], _recording_ctx(tmp_path)))
    assert recorded.status == "ok" and recorded.run_errors == 0
    set_dir = tmp_path / "llm" / SET
    routing = json.loads((set_dir / ROUTING_FILE).read_text(encoding="utf-8"))
    assert routing["set"] == SET and routing["models"]["roles"]
    assert "api_key" not in json.dumps(routing)
    assert list(set_dir.glob("??/*.json"))
    assert any("recorded to" in note for note in recorded.notes)

    replay = RunContext(
        runtime="replay",
        literature_mode="replay",
        limit=3,
        scratch=tmp_path / "scratch-replay",
        log=lambda _m: None,
        llm_dir=tmp_path / "llm",
    )
    [replayed] = asyncio.run(cli.run_sets([SET], replay))
    assert replayed.status == "ok", replayed.reason
    assert replayed.run_errors == 0 and replayed.run_units == recorded.run_units
    assert replayed.metrics == recorded.metrics
    assert replayed.llm_calls == recorded.llm_calls and replayed.llm_cost_usd == 0.0
    assert any("replayed from" in note for note in replayed.notes)
    # the answers are a real model's (here: stand-in), so LLM gates are enforced
    assert replayed.gates and all(g["status"] != "info" for g in replayed.gates)
    assert replay._env is not None and replay._env.describe()["llm_cache"] == "replay"


def test_a_set_without_recordings_is_skipped(tmp_path: Path) -> None:
    with pytest.raises(RuntimeUnavailable, match="no LLM recordings"):
        make_env("replay", llm_dir=tmp_path / "none")
    out = tmp_path / "results"
    code = cli.main(
        [SET, "--runtime", "replay", "--llm-dir", str(tmp_path / "none"), "--out", str(out), "-q"]
    )
    [run] = list(out.iterdir())
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["sets"][0]["status"] == "skipped" and summary["literature_mode"] == "replay"
    assert code == 0
    assert "Replay runtime" in (run / "summary.md").read_text(encoding="utf-8")


def test_unrecorded_requests_count_as_failed_units(tmp_path: Path) -> None:
    asyncio.run(cli.run_sets([SET], _recording_ctx(tmp_path)))
    for entry in (tmp_path / "llm" / SET).glob("??/*.json"):
        entry.unlink()  # as if every prompt had changed since the recording
    replay = RunContext(
        runtime="replay",
        literature_mode="replay",
        limit=3,
        scratch=tmp_path / "scratch-replay",
        log=lambda _m: None,
        llm_dir=tmp_path / "llm",
    )
    [res] = asyncio.run(cli.run_sets([SET], replay))
    assert res.status == "error" and res.run_errors == res.run_units > 0


@pytest.mark.parametrize(
    "argv",
    [
        [SET, "--runtime", "demo", "--record-llm"],
        [SET, "--runtime", "replay", "--record"],
        [SET, "--runtime", "replay", "--record-missing"],
    ],
)
def test_conflicting_flags_are_usage_errors(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(argv) == 2
    assert capsys.readouterr().err
