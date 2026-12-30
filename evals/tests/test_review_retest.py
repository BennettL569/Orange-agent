"""Capped retest with fake runtimes only: read-only inputs, admission, booking, resume and demo."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import ProviderConfig
from orange_core.errors import OrangeError
from orange_core.explore.demo import build_demo_runtime, demo_app_config
from orange_core.models.catalog import ModelCost
from orange_core.points.service import PointService
from orange_core.runtime_api import (
    AgentCall,
    AgentResult,
    CallAttribution,
    ModelRef,
    RuntimeFailure,
    Usage,
)
from orange_evals.review_retest import (
    FEEDBACK_BYTES,
    CappedRuntime,
    CapReached,
    Redactor,
    RetestUsage,
    _resume_manifest,
    copy_project,
    input_bound,
    main,
)
from orange_evals.runtime import EvalEnv, new_workspace
from pydantic import BaseModel


class _Out(BaseModel):
    text: str = "ok"


class _Catalog:
    def __init__(self, *, unknown: bool = False) -> None:
        self.cost = None if unknown else ModelCost(input=1.0, output=2.0)

    def estimate_usd(self, _ref: ModelRef, *, input_tokens: int, output_tokens: int) -> float | None:
        if self.cost is None:
            return None
        return self.cost.price_usd(Usage(input_tokens=input_tokens, output_tokens=output_tokens))

    def price_info(self, _ref: ModelRef) -> tuple[ModelCost | None, str]:
        return self.cost, "user"

    def multiplier(self, _provider: str) -> None:
        return None


class _Inner:
    def __init__(self, *, fail: bool = False, no_usage: bool = False) -> None:
        self.calls: list[AgentCall[Any]] = []
        self.fail = fail
        self.no_usage = no_usage

    def describe(self) -> dict[str, str]:
        return {"runtime": "fake"}

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        self.calls.append(call)
        if self.fail:
            raise RuntimeFailure("planted-secret https://provider.invalid/private /Users/alice/project")
        usage = (
            Usage()
            if self.no_usage
            else Usage(requests=1, input_tokens=10, output_tokens=5, cost_usd=0.001)
        )
        return AgentResult[Any](
            output=None if self.no_usage else _Out(),
            model=call.model,
            prompt_ref=call.prompt_ref,
            trace_id="fake",
            usage=usage,
        )


def _call(model: str = "openai:gpt-test") -> AgentCall[Any]:
    return AgentCall[Any](
        role="judge",
        prompt_ref="judge.reasoning_review@1#test",
        instructions="Review the constructed point.",
        user_prompt="Return structured output.",
        output_type=_Out,
        model=ModelRef.parse(model),
        fallback_models=[ModelRef.parse("anthropic:claude-test")],
        attribution=CallAttribution(role="judge"),
    )


def test_cap_stops_before_the_call_that_could_exceed_it(tmp_path: Path) -> None:
    inner = _Inner()
    probe = CappedRuntime(inner, _Catalog(), math.inf, 7.0, tmp_path / "ledger.jsonl", 100)
    worst_cny = probe.worst_case_usd(_call()) * 7.0
    capped = CappedRuntime(inner, _Catalog(), worst_cny / 2, 7.0, tmp_path / "ledger.jsonl", 100)
    with pytest.raises(CapReached):
        asyncio.run(capped.run(_call()))
    assert inner.calls == []
    assert not (tmp_path / "ledger.jsonl").exists()


def test_cap_is_serial_across_several_reviewers_and_higher_cap_resumes(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    inner = _Inner(no_usage=True)
    probe = CappedRuntime(inner, _Catalog(), math.inf, 7.0, ledger, 100)
    worst_cny = probe.worst_case_usd(_call()) * 7.0
    capped = CappedRuntime(inner, _Catalog(), worst_cny, 7.0, ledger, 100)

    async def two_reviewers() -> list[Any]:
        return await asyncio.gather(capped.run(_call()), capped.run(_call("anthropic:claude-test")), return_exceptions=True)

    outcomes = asyncio.run(two_reviewers())
    assert len(inner.calls) == 1
    assert sum(isinstance(outcome, CapReached) for outcome in outcomes) == 1
    assert capped.spent_cny == pytest.approx(worst_cny)

    resumed = CappedRuntime(inner, _Catalog(), 2 * worst_cny, 7.0, ledger, 100)
    asyncio.run(resumed.run(_call()))
    assert len(inner.calls) == 2
    assert resumed.spent_cny == pytest.approx(2 * worst_cny)


def test_failed_call_without_usage_is_booked_at_worst_case_and_redacted(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    inner = _Inner(fail=True)
    runtime = CappedRuntime(inner, _Catalog(), 1000.0, 7.0, ledger, 100)
    worst_cny = runtime.worst_case_usd(_call()) * 7.0
    with pytest.raises(RuntimeFailure):
        asyncio.run(runtime.run(_call()))
    row = json.loads(ledger.read_text(encoding="utf-8"))
    assert row["cost_cny"] == pytest.approx(worst_cny)
    assert row["status"] == "error" and row["error"] == "RuntimeFailure"
    text = ledger.read_text(encoding="utf-8")
    assert "planted-secret" not in text and "provider.invalid" not in text and "/Users/alice" not in text


def test_unknown_price_stops_before_call_and_fallbacks_are_removed(tmp_path: Path) -> None:
    inner = _Inner()
    unknown = CappedRuntime(inner, _Catalog(unknown=True), 1000.0, 7.0, tmp_path / "unknown.jsonl", 100)
    with pytest.raises(RetestUsage, match="no price"):
        asyncio.run(unknown.run(_call()))
    assert inner.calls == []

    runtime = CappedRuntime(inner, _Catalog(), 1000.0, 7.0, tmp_path / "priced.jsonl", 123)
    asyncio.run(runtime.run(_call()))
    [call] = inner.calls
    assert call.fallback_models == []
    assert call.max_requests == 2 and call.max_output_tokens == 123


def _project(root: Path) -> str:
    ws = new_workspace(root, name="alice-private-project")
    point = PointService(ws).create_candidate(
        title="A constructed demo hypothesis",
        problem="A constructed problem with enough detail for the retest.",
        hypothesis="A constructed intervention improves the constructed metric.",
        method="Compare the intervention with the unchanged baseline.",
        claimed_delta="The constructed metric improves.",
        validation={"mve_plan": "Run the constructed comparison."},
        resources={"datasets": ["constructed demo data"]},
        closest_work=[{"key": "dblp:eval/demo", "title": "Constructed closest work", "verified": True}],
    )
    ws.close()
    return point.id


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    return {
        str(path.relative_to(root)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def _output_text(out: Path) -> str:
    return "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in out.rglob("*") if path.is_file())


def test_copy_project_does_not_follow_links(tmp_path: Path) -> None:
    source = tmp_path / "source"
    pid = _project(source)
    assert pid == "P0001"
    override = source / ".orange" / "prompts" / "judge"
    override.mkdir(parents=True)
    (override / "reasoning_review.md").write_text("local override", encoding="utf-8")
    (source / "secret-target").write_text("do not copy", encoding="utf-8")
    (override / "linked.md").symlink_to(source / "secret-target")
    copied = tmp_path / "copy"
    copy_project(source, copied)
    assert (copied / ".orange" / "prompts" / "judge" / "reasoning_review.md").is_file()
    assert not (copied / ".orange" / "prompts" / "judge" / "linked.md").exists()
    assert not (copied / "secret-target").exists()


def test_demo_project_is_source_readonly_and_marks_card_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "alice" / "private-project"
    pid = _project(source)
    before = _snapshot(source)
    out = tmp_path / "out"
    assert main(["--demo", "--project", str(source), pid, "--out", str(out)]) == 0
    assert _snapshot(source) == before
    [row] = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert row["works_source"] == "card"
    text = _output_text(out)
    assert str(source) not in text and "alice-private-project" not in text

    async def fail(_item: Any, _out: Path, _depth: str) -> dict[str, Any]:
        raise RuntimeError(f"planted-secret at {source} https://provider.invalid/private")

    monkeypatch.setattr("orange_evals.review_retest._run_item", fail)
    failed_out = tmp_path / "failed-out"
    assert main(["--demo", "--project", str(source), pid, "--out", str(failed_out)]) == 4
    assert _snapshot(source) == before
    failed_text = _output_text(failed_out)
    assert "planted-secret" not in failed_text and str(source) not in failed_text
    assert "provider.invalid" not in failed_text


def test_demo_set_resume_makes_only_missing_calls(tmp_path: Path) -> None:
    out = tmp_path / "resume"
    first = ["--demo", "--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out)]
    assert main(first) == 0
    ledger = out / "ledger.jsonl"
    count_first = len(ledger.read_text(encoding="utf-8").splitlines())
    assert count_first > 0
    second = [
        "--demo", "--set", "review-rule", "--items", "rr-fix-en-1", "rr-fix-en-2", "--out", str(out)
    ]
    assert main(second) == 0
    count_second = len(ledger.read_text(encoding="utf-8").splitlines())
    assert count_second > count_first
    assert main(second) == 0
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == count_second
    assert len(json.loads((out / "results.json").read_text(encoding="utf-8"))) == 2


def test_changed_inputs_are_refused(tmp_path: Path) -> None:
    out = tmp_path / "changed"
    args = ["--demo", "--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out)]
    assert main(args) == 0
    manifest = json.loads((out / "run.json").read_text(encoding="utf-8"))
    manifest["input_digests"]["rr-fix-en-1"] = "changed"
    (out / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RetestUsage, match="inputs for rr-fix-en-1 differ"):
        _resume_manifest(out, manifest | {"input_digests": {"rr-fix-en-1": "original"}})


def test_estimate_only_without_yes_makes_no_runtime_call_and_leaks_no_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = build_demo_runtime()
    app = demo_app_config()
    app.providers["demo"] = ProviderConfig(
        kind="local", base_url="https://provider.invalid/alice/private", key_ref="planted-secret"
    )
    env = EvalEnv(kind="real", app_config=app, runtime=runtime)
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: env)
    monkeypatch.setattr("orange_core.models.ModelCatalog.require_prices", lambda *_a, **_kw: None)
    out = tmp_path / "plan"
    code = main([
        "--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100"
    ])
    assert code == 0
    assert runtime.calls == []
    # A plan records nothing: it must not bind the paid run to its points or its cap.
    assert not (out / "run.json").exists() and not (out / "results.json").exists()
    text = _output_text(out)
    assert "provider.invalid" not in text and "planted-secret" not in text and "alice/private" not in text


class _SlowInner(_Inner):
    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        await asyncio.sleep(0.01)
        return await super().run(call)


def _priced_app_config(
    *,
    panel: list[str] | None = None,
    prices: dict[str, tuple[float, float, str]] | None = None,
    base_url: str = "https://provider.invalid/alice/private",
    key_ref: str = "planted-secret",
) -> Any:
    from orange_core.config import AppConfig, ModelPrice, ModelsSection

    model_prices = {
        model: ModelPrice(input=inp, output=out, currency=cur)
        for model, (inp, out, cur) in (
            prices
            or {
                "gpt-test": (1.0, 2.0, "USD"),
                "claude-test": (1.0, 2.0, "USD"),
                "gemini-test": (1.0, 2.0, "USD"),
            }
        ).items()
    }
    providers = {
        "custom": ProviderConfig(
            kind="openai-compatible",
            base_url=base_url,
            key_ref=key_ref,
            model_prices=model_prices,
        )
    }
    models = ModelsSection(
        panels={
            "judge": panel
            or ["custom:gpt-test", "custom:claude-test", "custom:gemini-test"]
        }
    )
    return AppConfig(providers=providers, models=models)


class _ScriptedStructuredRuntime:
    def __init__(self, *, raise_fatal: bool = False, cost_usd: float | None = None) -> None:
        self.calls: list[AgentCall[Any]] = []
        self.raise_fatal = raise_fatal
        self.cost_usd = cost_usd

    def describe(self) -> dict[str, str]:
        return {"runtime": "fake-structured"}

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        from orange_core.explore.schemas import DefectChecks, ReasoningDefects

        self.calls.append(call)
        if call.output_type is ReasoningDefects:
            defects = []
            if self.raise_fatal and "gpt" in call.model.model:
                defects = [
                    {
                        "severity": "fatal",
                        "kind": "premise_contradicted",
                        "statement": f"Fatal claim for {call.metadata.get('idem', '')}",
                        "proof": "A worked-out counterexample longer than forty characters for the test.",
                        "work_key": "",
                        "quote": "",
                        "repair": "",
                    }
                ]
            output: Any = ReasoningDefects.model_validate(
                {
                    "literature_chain": [],
                    "argument": "A detailed structured reasoning review argument for testing.",
                    "counterexamples": [],
                    "defects": defects,
                    "upgrade_experiment": "Run a controlled benchmark.",
                }
            )
        elif call.output_type is DefectChecks:
            output = DefectChecks.model_validate(
                {
                    "answers": [
                        {
                            "n": 1,
                            "verdict": "does_not_hold",
                            "reasoning": "Checked the derivation carefully and it does not refute the point.",
                            "repair": "",
                        }
                    ]
                }
            )
        else:
            raise AssertionError(f"unexpected output type {call.output_type}")
        usage = Usage(requests=1, input_tokens=200, output_tokens=100, cost_usd=self.cost_usd)
        return AgentResult[Any](
            output=output,
            model=call.model,
            prompt_ref=call.prompt_ref,
            trace_id=f"trc-{len(self.calls)}",
            usage=usage,
        )


def test_cap_holds_across_multiple_capped_runtimes_sharing_ledger_concurrently(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    inner = _SlowInner(no_usage=True)
    probe = CappedRuntime(inner, _Catalog(), math.inf, 7.0, ledger, 100)
    worst_cny = probe.worst_case_usd(_call()) * 7.0
    rt1 = CappedRuntime(inner, _Catalog(), worst_cny, 7.0, ledger, 100)
    rt2 = CappedRuntime(inner, _Catalog(), worst_cny, 7.0, ledger, 100)

    async def concurrent_two_projects() -> list[Any]:
        return await asyncio.gather(
            rt1.run(_call("openai:gpt-test")),
            rt2.run(_call("anthropic:claude-test")),
            return_exceptions=True,
        )

    outcomes = asyncio.run(concurrent_two_projects())
    assert len(inner.calls) == 1
    assert sum(isinstance(item, CapReached) for item in outcomes) == 1
    assert rt1.spent_cny == pytest.approx(worst_cny)
    assert rt2.spent_cny == pytest.approx(worst_cny)


def test_cap_holds_across_two_projects_in_one_run_and_later_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = tmp_path / "proj-one"
    p2 = tmp_path / "proj-two"
    pid1 = _project(p1)
    pid2 = _project(p2)
    app = _priced_app_config(
        prices={
            "gpt-test": (500.0, 1000.0, "USD"),
            "claude-test": (500.0, 1000.0, "USD"),
            "gemini-test": (500.0, 1000.0, "USD"),
        }
    )
    runtime = _ScriptedStructuredRuntime()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))

    # Measure one call's actual worst case by letting a generous cap run on a probe dir, or compute a tight cap:
    # With max_output_tokens=200 and input/output rates 500/1000 USD per 1M tokens at FX 7.2:
    # one call's worst case is roughly ~20 CNY; 2 calls ~40 CNY, actual call ~1.44 CNY.
    # Use a cap big enough for 2 calls (p1) + 1 call? Use no-usage or high price so 3rd call hits cap!
    out = tmp_path / "multi-cap"
    # Run once with tiny cap to stop before 1st call and confirm 0 calls
    assert main(["--project", str(p1), pid1, "--project", str(p2), pid2, "--out", str(out), "--max-cost", "1", "--max-output-tokens", "200", "--yes"]) == 3
    assert len(runtime.calls) == 0

    # Find exact worst-case from a dry run via CappedRuntime? Instead, use a cap that allows p1 (2 cheap actual calls)
    # plus 0 calls of p2 by charging worst-case (empty usage) on p1? No, real structured calls have actual cost ~1.44 CNY,
    # worst case ~20 CNY. If actual cost is 10 CNY per call and worst case is 20 CNY:
    # Before call 1: spent 0 + 20 <= 35 -> runs (actual 10)
    # Before call 2: spent 10 + 20 <= 35 -> runs (actual 10, spent 20)
    # Before call 3 (p2): spent 20 + 20 = 40 > 35 -> CapReached!
    runtime.cost_usd = None
    # Make actual cost ~10 CNY per call by setting high USD rates? Wait: 200 input + 100 output tokens at 500/1000 per 1M is tiny ($0.0002).
    # Instead, set high rates (e.g. input=5000, output=5000 -> 200*5000+100*5000 / 1e6 = 1.5 USD = 10.8 CNY;
    # worst case with input_bound~2000, max_output_tokens=100 -> (4100*5000 + 200*5000)/1e6 = 21.5 USD = 154.8 CNY).
    # Better: use a small cap that lets p1's 2 calls finish (actual cost ~21.6 CNY) while 3rd call (p2) needs 21.6 + ~155 > cap!
    app2 = _priced_app_config(
        prices={
            "gpt-test": (5000.0, 5000.0, "USD"),
            "claude-test": (5000.0, 5000.0, "USD"),
            "gemini-test": (5000.0, 5000.0, "USD"),
        }
    )
    runtime2 = _ScriptedStructuredRuntime()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app2, runtime=runtime2))
    out2 = tmp_path / "multi-cap-2"
    # First get worst_call_cny by running without --yes and parsing stdout? Or compute directly:
    # Even simpler: run with cap = 200 (allows 1st call: 0 + ~170 <= 200 -> spent 10.8; 2nd call: 10.8 + ~170 <= 200 -> spent 21.6;
    # 3rd call on p2: 21.6 + ~170? Wait, 170+21.6=191.6 <= 200). So compute exact worst case from one call!
    out_probe = tmp_path / "probe-out"
    assert main(["--project", str(p1), pid1, "--out", str(out_probe), "--max-cost", "1000", "--max-output-tokens", "100", "--yes"]) == 0
    probe_rows = [json.loads(line) for line in (out_probe / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    one_worst = probe_rows[0]["worst_case_cny"]
    one_actual = probe_rows[0]["cost_cny"]
    assert one_actual > 0 and one_worst > one_actual
    # Set cap so p1's 2 calls fit (spent after 1st = one_actual; one_actual + one_worst <= cap),
    # and p2's 1st call does NOT fit (2 * one_actual + one_worst > cap).
    cap = 1.5 * one_actual + one_worst
    runtime2.calls.clear()
    code = main([
        "--project", str(p1), pid1,
        "--project", str(p2), pid2,
        "--out", str(out2),
        "--max-cost", str(cap),
        "--max-output-tokens", "100",
        "--yes",
    ])
    assert code == 3
    assert len(runtime2.calls) == 2
    ledger_rows = [json.loads(line) for line in (out2 / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(row["cost_cny"] for row in ledger_rows) <= cap

    # A later run with the same cap must still see prior spend and make 0 calls.
    code_again = main([
        "--project", str(p1), pid1,
        "--project", str(p2), pid2,
        "--out", str(out2),
        "--max-cost", str(cap),
        "--max-output-tokens", "100",
        "--yes",
    ])
    assert code_again == 3
    assert len(runtime2.calls) == 2

    # Resuming with a higher cap finishes only p2's 2 missing calls (total 4, never re-pays p1).
    code_resumed = main([
        "--project", str(p1), pid1,
        "--project", str(p2), pid2,
        "--out", str(out2),
        "--max-cost", str(cap + 10 * one_worst),
        "--max-output-tokens", "100",
        "--yes",
    ])
    assert code_resumed == 0
    assert len(runtime2.calls) == 4
    results = json.loads((out2 / "results.json").read_text(encoding="utf-8"))
    assert [row["item"] for row in results] == [f"p1:{pid1}", f"p2:{pid2}"]
    assert all(row["cost_cny"] == pytest.approx(2 * one_actual) for row in results)


def test_cny_model_price_uses_project_fx_rate_in_capped_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.workspace import open_workspace

    proj = tmp_path / "cny-proj"
    pid = _project(proj)
    # Set a non-default FX rate in project orange.toml.
    ws = open_workspace(proj, register=False)
    cfg = ws.config.model_copy(deep=True)
    cfg.budget.usd_to_cny = 10.0
    ws.save_config(cfg)
    ws.close()
    app = _priced_app_config(
        prices={
            "gpt-test": (1000.0, 2000.0, "CNY"),
            "claude-test": (1000.0, 2000.0, "CNY"),
            "gemini-test": (1000.0, 2000.0, "CNY"),
        }
    )
    runtime = _ScriptedStructuredRuntime()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))
    out = tmp_path / "cny-out"
    assert main(["--project", str(proj), pid, "--out", str(out), "--max-cost", "1000", "--max-output-tokens", "100", "--yes"]) == 0
    # 200 input tokens at 1000 CNY/1M = 0.2 CNY; 100 output tokens at 2000 CNY/1M = 0.2 CNY -> exact 0.4 CNY!
    # Before fix, catalog used default 7.2 instead of 10.0, giving 0.4 * (10.0 / 7.2) = 0.5556 CNY.
    rows = [json.loads(line) for line in (out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["cost_cny"] == pytest.approx(0.4)


def test_price_preflight_covers_every_project_and_set_before_first_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    p1 = tmp_path / "secret-proj-one"
    p2 = tmp_path / "secret-proj-two"
    pid1 = _project(p1)
    pid2 = _project(p2)
    # p1 overrides judge panel to priced models; p2 overrides to include an unpriced model.
    (p1 / "orange.toml").write_text(
        (p1 / "orange.toml").read_text(encoding="utf-8")
        + '\n[models.panels]\njudge = ["custom:gpt-test", "custom:claude-test", "custom:gemini-test"]\n',
        encoding="utf-8",
    )
    (p2 / "orange.toml").write_text(
        (p2 / "orange.toml").read_text(encoding="utf-8")
        + '\n[models.panels]\njudge = ["custom:gpt-test", "custom:claude-test", "custom:unpriced-model"]\n',
        encoding="utf-8",
    )
    app = _priced_app_config()
    runtime = _ScriptedStructuredRuntime()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))

    out1 = tmp_path / "preflight-projects"
    code1 = main([
        "--project", str(p1), pid1,
        "--project", str(p2), pid2,
        "--out", str(out1),
        "--max-cost", "100",
        "--yes",
    ])
    err1 = capsys.readouterr().err
    assert code1 == 2
    assert runtime.calls == []
    assert not (out1 / "ledger.jsonl").exists()
    assert "secret-proj" not in err1 and "provider.invalid" not in err1 and "planted-secret" not in err1

    # Also test --project (priced in project orange.toml) + --set (unpriced in app config).
    app_unpriced_set = _priced_app_config(
        panel=["custom:gpt-test", "custom:claude-test", "custom:unpriced-set-model"]
    )
    monkeypatch.setattr(
        "orange_evals.runtime.make_env",
        lambda _kind, **_kw: EvalEnv(kind="real", app_config=app_unpriced_set, runtime=runtime),
    )
    out2 = tmp_path / "preflight-set"
    code2 = main([
        "--project", str(p1), pid1,
        "--set", "review-rule", "--items", "rr-fix-en-1",
        "--out", str(out2),
        "--max-cost", "100",
        "--yes",
    ])
    err2 = capsys.readouterr().err
    assert code2 == 2
    assert runtime.calls == []
    assert not (out2 / "ledger.jsonl").exists()
    assert "secret-proj" not in err2 and "provider.invalid" not in err2 and "planted-secret" not in err2


def test_usage_and_config_errors_exit_2_without_leaking_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Changed inputs for a saved answer (both without results.json and with completed results.json).
    out = tmp_path / "saved-changed"
    args = ["--demo", "--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out)]
    assert main(args) == 0
    answer_file = out / "answers" / "rr-fix-en-1" / "reason-0.json"
    saved = json.loads(answer_file.read_text(encoding="utf-8"))
    saved["digest"] = "tampered-digest"
    answer_file.write_text(json.dumps(saved), encoding="utf-8")
    # Even while results.json still has outcome, tampered saved answer must exit 2!
    assert main(args) == 2
    capsys.readouterr()
    # Without results.json, RetestUsage inside _run_item must NOT be swallowed into code 4!
    (out / "results.json").unlink()
    assert main(args) == 2
    capsys.readouterr()

    # 2. Routing file that cannot be read (missing and invalid TOML) -> exit 2, no path leaked.
    secret_dir = tmp_path / "alice-secret-dir"
    secret_dir.mkdir()
    missing_routing = secret_dir / "missing.toml"
    monkeypatch.setattr(
        "orange_evals.runtime.make_env",
        lambda _kind, **_kw: EvalEnv(kind="real", app_config=_priced_app_config(), runtime=_ScriptedStructuredRuntime()),
    )
    code = main([
        "--set", "review-rule", "--items", "rr-fix-en-1",
        "--routing", str(missing_routing),
        "--out", str(tmp_path / "bad-routing-1"),
        "--max-cost", "10",
    ])
    err = capsys.readouterr().err
    assert code == 2
    assert "alice-secret-dir" not in err

    bad_toml = secret_dir / "broken.toml"
    bad_toml.write_text("not valid = [toml\n", encoding="utf-8")
    code = main([
        "--set", "review-rule", "--items", "rr-fix-en-1",
        "--routing", str(bad_toml),
        "--out", str(tmp_path / "bad-routing-2"),
        "--max-cost", "10",
    ])
    err = capsys.readouterr().err
    assert code == 2
    assert "alice-secret-dir" not in err

    # 3. Project that cannot be opened (corrupt orange.toml, and missing orange.toml on p2).
    bad_proj = secret_dir / "broken-project"
    bad_proj.mkdir()
    (bad_proj / "orange.toml").write_text("corrupt = [toml\n", encoding="utf-8")
    code = main(["--demo", "--project", str(bad_proj), "P0001", "--out", str(tmp_path / "bad-proj")])
    err = capsys.readouterr().err
    assert code == 2
    assert "alice-secret-dir" not in err

    good_proj = tmp_path / "good-proj"
    pid = _project(good_proj)
    missing_p2 = secret_dir / "not-a-project"
    missing_p2.mkdir()
    code = main([
        "--demo",
        "--project", str(good_proj), pid,
        "--project", str(missing_p2), "P0001",
        "--out", str(tmp_path / "bad-p2"),
    ])
    err = capsys.readouterr().err
    assert code == 2
    assert "p2" in err and "p1" not in err and "alice-secret-dir" not in err

    # 4. No runtime configured (RuntimeUnavailable with raw path/key/URL) -> exit 2, never leaked.
    from orange_evals.runtime import RuntimeUnavailable

    def no_runtime(_kind: str, **_kw: Any) -> Any:
        raise RuntimeUnavailable(
            "no provider at /Users/alice/secret/config.toml https://provider.invalid/private sk-1234567890abcdef"
        )

    monkeypatch.setattr("orange_evals.runtime.make_env", no_runtime)
    code = main(["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(tmp_path / "no-rt"), "--max-cost", "10"])
    err = capsys.readouterr().err
    assert code == 2
    assert "/Users/alice" not in err and "provider.invalid" not in err and "sk-1234567890abcdef" not in err

    # 5. --out inside a source project is refused with exit 2 and writes nothing under source.
    before = _snapshot(good_proj)
    code = main(["--demo", "--project", str(good_proj), pid, "--out", str(good_proj / "retest-out")])
    capsys.readouterr()
    assert code == 2
    assert _snapshot(good_proj) == before
    assert not (good_proj / "retest-out").exists()


def test_crash_between_paid_call_and_ledger_line_still_enforces_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = tmp_path / "ledger.jsonl"
    inner = _Inner()
    probe = CappedRuntime(inner, _Catalog(), math.inf, 7.0, ledger, 100)
    worst_cny = probe.worst_case_usd(_call()) * 7.0

    # Simulate a hard crash right after inner.run returns, before _book appends to ledger.jsonl.
    crashed_rt = CappedRuntime(inner, _Catalog(), worst_cny, 7.0, ledger, 100)

    def crash_book(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("simulated crash before ledger append")

    monkeypatch.setattr(crashed_rt, "_book", crash_book)
    with pytest.raises(OSError, match="simulated crash"):
        asyncio.run(crashed_rt.run(_call()))
    assert len(inner.calls) == 1

    # A new runtime instance on the same ledger must account for the uncommitted paid call
    # and refuse a second call that would exceed the cap!
    next_rt = CappedRuntime(inner, _Catalog(), worst_cny, 7.0, ledger, 100)
    assert next_rt.spent_cny == pytest.approx(worst_cny)
    with pytest.raises(CapReached):
        asyncio.run(next_rt.run(_call()))
    assert len(inner.calls) == 1
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["status"] == "interrupted" and rows[0]["cost_cny"] == pytest.approx(worst_cny)

    # Simulate a crash AFTER ledger.jsonl was appended and BEFORE the pending file was cleared:
    # the next instance must recognize the call_id is already settled and NOT double-count it.
    ledger_settled = tmp_path / "ledger-settled.jsonl"
    rt_settled = CappedRuntime(inner, _Catalog(), 10 * worst_cny, 7.0, ledger_settled, 100)
    monkeypatch.setattr(rt_settled, "_clear_pending", lambda: None)
    asyncio.run(rt_settled.run(_call()))
    settled_rows = [json.loads(line) for line in ledger_settled.read_text(encoding="utf-8").splitlines()]
    assert len(settled_rows) == 1
    actual_cost = settled_rows[0]["cost_cny"]
    recovered_rt = CappedRuntime(inner, _Catalog(), 10 * worst_cny, 7.0, ledger_settled, 100)
    assert recovered_rt.spent_cny == pytest.approx(actual_cost)
    asyncio.run(recovered_rt.run(_call()))
    assert recovered_rt.spent_cny == pytest.approx(2 * actual_cost)
    assert len(ledger_settled.read_text(encoding="utf-8").splitlines()) == 2


def test_crash_after_paid_call_before_metered_settle_does_not_pay_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.budget.metered import MeteredRuntime

    app = _priced_app_config()
    runtime = _ScriptedStructuredRuntime()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))

    original_settle = MeteredRuntime._settle
    fail_once = {"armed": True}

    def crash_once(self: Any, *args: Any, **kwargs: Any) -> None:
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise RuntimeError("simulated crash between CappedRuntime and ask() saving answer")
        original_settle(self, *args, **kwargs)

    monkeypatch.setattr(MeteredRuntime, "_settle", crash_once)
    out = tmp_path / "crash-answer"
    code1 = main(["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100", "--yes"])
    assert code1 == 4
    calls_after_crash = len(runtime.calls)
    assert calls_after_crash >= 1
    # Every call that already returned from CappedRuntime must have its answer saved on disk.
    saved_files = list((out / "answers" / "rr-fix-en-1").glob("*.json"))
    assert len(saved_files) == calls_after_crash

    # Resuming must NOT pay again for already-answered step(s)! Total calls across both runs == 2.
    code2 = main(["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100", "--yes"])
    assert code2 == 0
    assert len(runtime.calls) == 2


def test_failed_empty_and_incomplete_usage_calls_booked_conservatively(tmp_path: Path) -> None:
    # 1. Provider returned output with requests=1 but missing token counts (0, 0) and cost_usd=None -> book worst_cny, NOT 0!
    class _MissingTokensInner:
        def describe(self) -> dict[str, str]:
            return {"runtime": "missing-tokens"}

        async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
            return AgentResult[Any](
                output=_Out(),
                model=call.model,
                prompt_ref=call.prompt_ref,
                trace_id="t1",
                usage=Usage(requests=1, input_tokens=0, output_tokens=0, cost_usd=None),
            )

    ledger1 = tmp_path / "missing-tokens.jsonl"
    rt1 = CappedRuntime(_MissingTokensInner(), _Catalog(), 1000.0, 7.0, ledger1, 100)
    worst_cny = rt1.worst_case_usd(_call()) * 7.0
    asyncio.run(rt1.run(_call()))
    row1 = json.loads(ledger1.read_text(encoding="utf-8"))
    assert row1["cost_cny"] == pytest.approx(worst_cny)

    # 2. Empty output (output=None) must be booked as status="error" at >= worst_cny, not status="ok".
    ledger2 = tmp_path / "empty-output.jsonl"
    rt2 = CappedRuntime(_Inner(no_usage=True), _Catalog(), 1000.0, 7.0, ledger2, 100)
    asyncio.run(rt2.run(_call()))
    row2 = json.loads(ledger2.read_text(encoding="utf-8"))
    assert row2["status"] == "error"
    assert row2["cost_cny"] == pytest.approx(worst_cny)

    # 3. Failed call whose reported usage exceeds worst_cny must book the higher actual cost.
    class _OverLimitFailInner:
        def describe(self) -> dict[str, str]:
            return {"runtime": "over-limit-fail"}

        async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
            raise RuntimeFailure(
                "failed after huge output",
                details={"usage": {"requests": 2, "input_tokens": 500_000, "output_tokens": 500_000}},
            )

    ledger3 = tmp_path / "over-limit-fail.jsonl"
    rt3 = CappedRuntime(_OverLimitFailInner(), _Catalog(), 1000.0, 7.0, ledger3, 100)
    with pytest.raises(RuntimeFailure):
        asyncio.run(rt3.run(_call()))
    row3 = json.loads(ledger3.read_text(encoding="utf-8"))
    # (500k * 1.0 + 500k * 2.0) / 1M * 7.0 = 1.5 * 7.0 = 10.5 CNY >> worst_cny
    assert row3["cost_cny"] == pytest.approx(10.5)
    assert row3["cost_cny"] > worst_cny

    # 4. NaN or negative cost_cny in ledger.jsonl must be refused as RetestUsage (never bypass cap).
    bad_ledger = tmp_path / "bad.jsonl"
    bad_ledger.write_text('{"cost_cny": -5.0}\n', encoding="utf-8")
    with pytest.raises(RetestUsage):
        CappedRuntime(_Inner(), _Catalog(), 10.0, 7.0, bad_ledger, 100)


def test_duplicate_points_refused_and_two_items_with_same_step_names_resume_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = tmp_path / "proj-a"
    p2 = tmp_path / "proj-b"
    pid1 = _project(p1)
    pid2 = _project(p2)
    assert pid1 == pid2 == "P0001"

    # Duplicate point in the same --project must exit 2.
    assert main(["--demo", "--project", str(p1), pid1, pid1, "--out", str(tmp_path / "dup")]) == 2

    # Two projects with identical point id P0001 and identical step names (reason:0, reason:1, check:0):
    # interrupt mid-p2 after check/reason calls, then resume with higher cap -> zero double pay!
    app = _priced_app_config(
        prices={
            "gpt-test": (5000.0, 5000.0, "USD"),
            "claude-test": (5000.0, 5000.0, "USD"),
            "gemini-test": (5000.0, 5000.0, "USD"),
        }
    )
    runtime = _ScriptedStructuredRuntime(raise_fatal=True)
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))

    probe_out = tmp_path / "step-probe"
    assert main(["--project", str(p1), pid1, "--out", str(probe_out), "--max-cost", "5000", "--max-output-tokens", "100", "--yes"]) == 0
    probe_ledger = [json.loads(line) for line in (probe_out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(probe_ledger) == 3  # reason:0, reason:1, check:0
    one_actual = probe_ledger[0]["cost_cny"]
    one_worst = max(row["worst_case_cny"] for row in probe_ledger)

    # Cap allows 4 calls (all 3 of p1 + reason:0 of p2), stops before p2's reason:1.
    cap = 3.5 * one_actual + one_worst
    runtime.calls.clear()
    out = tmp_path / "two-same-steps"
    code1 = main([
        "--project", str(p1), pid1,
        "--project", str(p2), pid2,
        "--out", str(out),
        "--max-cost", str(cap),
        "--max-output-tokens", "100",
        "--yes",
    ])
    assert code1 == 3
    assert len(runtime.calls) == 4
    assert (out / "answers" / "p1-P0001" / "check-0.json").is_file()
    # The two reviewers run in parallel, so either of them can be the one that was paid.
    assert len(list((out / "answers" / "p2-P0001").glob("reason-*.json"))) == 1

    # Resume with higher cap: only p2's remaining 2 calls (reason:1, check:0) execute -> total 6!
    code2 = main([
        "--project", str(p1), pid1,
        "--project", str(p2), pid2,
        "--out", str(out),
        "--max-cost", str(cap + 10 * one_worst),
        "--max-output-tokens", "100",
        "--yes",
    ])
    assert code2 == 0
    assert len(runtime.calls) == 6
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert [row["item"] for row in results] == ["p1:P0001", "p2:P0001"]
    assert all(row["cost_cny"] == pytest.approx(3 * one_actual) for row in results)


def test_changed_briefing_refused_on_resume_and_symlink_cache_skipped(tmp_path: Path) -> None:
    source = tmp_path / "briefing-proj"
    pid = _project(source)
    out = tmp_path / "briefing-out"
    assert main(["--demo", "--project", str(source), pid, "--out", str(out)]) == 0
    (source / "ORANGE.md").write_text("# Briefing\n\nNew project constraint.\n", encoding="utf-8")
    assert main(["--demo", "--project", str(source), pid, "--out", str(out)]) == 2

    # Symlinked .orange-cache must not be followed by copy_project.
    outside = tmp_path / "outside-cache"
    (outside / "http").mkdir(parents=True)
    (outside / "http" / "secret.txt").write_text("do not copy", encoding="utf-8")
    cache_link = source / ".orange-cache"
    if cache_link.exists():
        import shutil

        shutil.rmtree(cache_link)
    cache_link.symlink_to(outside)
    copied = tmp_path / "copied-proj"
    copy_project(source, copied)
    assert not (copied / ".orange-cache" / "http" / "secret.txt").exists()


def _families(out: Path) -> dict[str, tuple[str, str]]:
    return {
        path.stem: (saved["model"], saved["family"])
        for path in sorted((out / "answers").rglob("*.json"))
        for saved in [json.loads(path.read_text(encoding="utf-8"))["result"]]
    }


def test_key_ref_named_like_the_provider_never_reaches_answers_or_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _priced_app_config(key_ref="custom")
    runtime = _ScriptedStructuredRuntime(raise_fatal=True)
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))
    out = tmp_path / "out"
    base = ["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--yes", "--max-output-tokens", "200"]
    # Stop after the reviewers: only the check is left for the resume.
    original = CappedRuntime.run

    async def stop_before_check(self: Any, call: Any) -> Any:
        if call.prompt_ref.startswith("judge.defect_check"):
            raise CapReached("stopped")
        return await original(self, call)

    monkeypatch.setattr(CappedRuntime, "run", stop_before_check)
    assert main([*base, "--max-cost", "100"]) == 3
    assert _families(out) == {
        "reason-0": ("custom:gpt-test", "gpt"), "reason-1": ("custom:claude-test", "claude"),
    }
    monkeypatch.setattr(CappedRuntime, "run", original)
    assert main([*base, "--max-cost", "100"]) == 0
    assert sorted(call.model.ref for call in runtime.calls[:2]) == ["custom:claude-test", "custom:gpt-test"]
    assert [call.model.ref for call in runtime.calls[2:]] == ["custom:claude-test"]
    [row] = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert [review["model"] for review in row["reviews"]] == ["custom:gpt-test", "custom:claude-test"]
    assert row["check"]["defects"][0]["check"]["family"] == "claude"


def test_relative_out_named_like_a_word_of_the_answers_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    args = ["--demo", "--set", "review-rule", "--items", "rr-fix-en-1", "--out", "point"]
    assert main(args) == 0
    answer = tmp_path / "point" / "answers" / "rr-fix-en-1" / "reason-0.json"
    assert "<out>" not in _output_text(tmp_path / "point")
    assert "point" in answer.read_text(encoding="utf-8")
    (tmp_path / "point" / "results.json").unlink()
    assert main(args) == 0


def test_redactor_replaces_whole_absolute_paths_only(tmp_path: Path) -> None:
    redactor = Redactor()
    redactor.add_path("/data/me", "~")
    redactor.add_url("https://relay.invalid/v1", "<provider-url>")
    redactor.add_url("relay", "<provider-url>")
    text = "/data/me /data/me/x (/data/me). /data/meow /srv/data/me me relay https://relay.invalid/v1/chat"
    assert redactor.text(text) == "~ ~/x (~). /data/meow /srv/data/me me relay <provider-url>/chat"
    row = {"model": "/data/me:x", "raised_by": ["/data/me"], "statement": "in /data/me", "check": {"family": "/data/me"}}
    assert redactor.data(row) == row | {"statement": "in ~"}


class _FailingCheck(_ScriptedStructuredRuntime):
    def __init__(self, *, failures: int, target: str = "judge.defect_check", model: str = "") -> None:
        super().__init__(raise_fatal=True)
        self.failures, self.target, self.model = failures, target, model

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        if self.failures and call.prompt_ref.startswith(self.target) and self.model in call.model.ref:
            self.failures -= 1
            raise RuntimeFailure("temporary")
        return await super().run(call)


def test_failed_check_is_incomplete_and_only_that_call_is_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runtime = _FailingCheck(failures=2)
    app = _priced_app_config()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))
    out = tmp_path / "out"
    args = ["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100", "--yes"]
    assert main(args) == 4
    printed = capsys.readouterr().out
    assert "| incomplete |" in printed and "check:0" in printed
    assert "right" not in printed and "wrong" not in printed
    [row] = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert row["missing"] == ["check:0"] and row["right"] is None
    assert len(runtime.calls) == 2

    # A row of the earlier version of the tool has no list of missing steps.
    del row["missing"]
    (out / "results.json").write_text(json.dumps([row]), encoding="utf-8")
    assert main(args) == 0
    assert len(runtime.calls) == 3 and runtime.calls[-1].prompt_ref.startswith("judge.defect_check")
    [row] = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert row["outcome"] == "passed" and row["missing"] == [] and row["right"] is True
    assert "group=fixable_only: right" in capsys.readouterr().out
    assert main(args) == 0 and len(runtime.calls) == 3


def test_missing_third_reviewer_delays_the_checks_and_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _FailingCheck(failures=2, target="judge.reasoning_review", model="gemini")
    app = _priced_app_config()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))
    out = tmp_path / "out"
    args = ["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100", "--depth", "deep", "--yes"]
    assert main(args) == 4
    [row] = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert row["missing"] == ["check:0", "reason:2"]
    assert len(runtime.calls) == 2
    assert main(args) == 0
    assert [c.prompt_ref.split("@")[0].removeprefix("judge.") for c in runtime.calls[2:]] == ["reasoning_review", "defect_check"]


@pytest.mark.parametrize("protocol", ["openai-chat", "anthropic-messages"])
def test_every_http_request_is_a_counted_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from orange_core.config import AppConfig
    from orange_core.models.providers import ResolvedProvider
    from orange_evals.runtime import make_env

    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            hits.append(self.path)
            self.send_response(504)
            self.send_header("content-length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        provider = ResolvedProvider(
            id="relay", protocol=protocol, base_url=f"http://127.0.0.1:{server.server_port}/v1", api_key="x"
        )
        app = AppConfig(providers={"relay": ProviderConfig(kind="openai-compatible", base_url=provider.base_url)})
        monkeypatch.setattr("orange_core.config.load_app_config", lambda: app)
        monkeypatch.setattr("orange_core.models.ProviderResolverImpl.resolve", lambda _self, _id: provider)
        call = _call("relay:m").model_copy(update={"fallback_models": [], "max_requests": 2})
        with pytest.raises(OrangeError):
            asyncio.run(make_env("real", sdk_retries=False).runtime.run(call))
        assert len(hits) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_retest_switches_the_sdk_retries_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[dict[str, Any]] = []

    def fake(_kind: str, **kwargs: Any) -> EvalEnv:
        asked.append(kwargs)
        return EvalEnv(kind="real", app_config=_priced_app_config(), runtime=_ScriptedStructuredRuntime())

    monkeypatch.setattr("orange_evals.runtime.make_env", fake)
    assert main(["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(tmp_path / "o"), "--max-cost", "9"]) == 0
    assert asked == [{"sdk_retries": False, "max_feedback_bytes": FEEDBACK_BYTES}]


def test_worst_case_covers_input_that_is_all_written_to_the_cache(tmp_path: Path) -> None:
    from orange_core.budget.metered import price_usage

    catalog = _Catalog()
    catalog.cost = ModelCost(input=1.0, output=2.0, cache_write=1.25)
    runtime = CappedRuntime(_Inner(), catalog, math.inf, 7.0, tmp_path / "ledger.jsonl", 100)
    tokens = 2 * input_bound(_call()) + 100 + FEEDBACK_BYTES // 2
    spent = Usage(requests=2, input_tokens=tokens, cache_write_tokens=tokens, output_tokens=200)
    assert runtime.worst_case_usd(_call()) >= price_usage(_call().model, spent, catalog)[0]
    catalog.cost = ModelCost(input=1.0, output=2.0, cache_write=0.5)
    assert runtime.worst_case_usd(_call()) == pytest.approx((tokens + 400) / 1e6)


GOOD_REVIEW = {
    "literature_chain": [],
    "argument": "The assumptions need testing first.",
    "counterexamples": [],
    "defects": [],
    "upgrade_experiment": "Run it.",
}
INVALID_REVIEW = {**GOOD_REVIEW, "defects": [{"statement": "No severity given."}]}


@pytest.mark.parametrize(
    ("plan", "requests"),
    [
        (["load", "load", "answer"], 1),  # a skill, then the reference it names
        (["load", "invalid", "answer"], 2),
        (["invalid", "answer"], 2),
    ],
)
def test_a_reviewer_that_would_read_skills_first_still_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], plan: list[str], requests: int
) -> None:
    """Orange offers skills with a tool and allows eight requests, the retest two: it must not name them."""
    from orange_runtime.testing import CallTools, final, function_model_runtime

    turns: list[Any] = []

    def script(turn: Any) -> Any:
        turns.append(turn)
        steps = plan if "load_skill" in turn.instructions + str(turn.tools) else [s for s in plan if s != "load"]
        step = steps[turn.index] if turn.index < len(steps) else "answer"
        if step == "load":
            return CallTools([("load_skill", {"name": "claim-appraisal"})], usage=(200, 100))
        return final(GOOD_REVIEW if step == "answer" else INVALID_REVIEW, usage=(200, 100))

    runtime = function_model_runtime(script, max_feedback_bytes=FEEDBACK_BYTES)
    app = _priced_app_config()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))
    out = tmp_path / "out"
    args = ["--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100", "--yes"]
    assert main(args) == 0
    printed = capsys.readouterr().out
    assert "left out here: claim-appraisal, novelty-check" in printed
    [row] = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert row["missing"] == [] and row["outcome"] == "passed"
    ledger = [json.loads(line) for line in (out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["status"] for r in ledger] == ["ok", "ok"] and len(turns) == 2 * requests
    assert all(r["cost_cny"] < r["worst_case_cny"] / 10 for r in ledger)


def test_skills_of_the_project_stay_in_the_retest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    pid = _project(source)
    skill = source / ".orange" / "skills" / "our-review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: our-review\ndescription: How we review.\nmetadata:\n  orange:\n    stage: verify\n---\n"
        "Check the units first.\n",
        encoding="utf-8",
    )
    runtime = _ScriptedStructuredRuntime()
    app = _priced_app_config()
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: EvalEnv(kind="real", app_config=app, runtime=runtime))
    assert main(["--project", str(source), pid, "--out", str(tmp_path / "out"), "--max-cost", "100", "--yes"]) == 0
    assert runtime.calls
    for call in runtime.calls:
        assert "Check the units first." in call.instructions
        assert not call.tools and "load_skill" not in call.instructions


def _raise(error: Exception) -> Any:
    async def run(_call: Any) -> Any:
        raise error

    return run


@pytest.mark.parametrize("reported", [True, False])
def test_a_reviewer_that_never_answers_is_booked_at_what_it_used(tmp_path: Path, reported: bool) -> None:
    """The runtime stops it before a third request, so its usage is complete if the provider reports it."""
    from orange_runtime.errors import UsageLimitReached
    from orange_runtime.testing import final, function_model_runtime

    inner: Any = function_model_runtime(lambda _turn: final({"text": 1}, usage=(200, 100)))
    if not reported:  # counted from the text: hidden reasoning is missing in it
        usage = Usage(requests=2, input_tokens=400, output_tokens=200, estimated=True)
        inner = _Inner()
        inner.run = _raise(UsageLimitReached("stopped", details={"usage": usage.model_dump()}))
    ledger = tmp_path / "ledger.jsonl"
    runtime = CappedRuntime(inner, _Catalog(), 1000.0, 7.0, ledger, 100)
    with pytest.raises(OrangeError) as exc:
        asyncio.run(runtime.run(_call()))
    assert exc.value.code == "runtime.usage_limit"
    row = json.loads(ledger.read_text(encoding="utf-8"))
    used = (400 * 1.0 + 200 * 2.0) / 1e6 * 7.0
    assert row["status"] == "error" and used < row["worst_case_cny"]
    assert row["cost_cny"] == pytest.approx(used if reported else row["worst_case_cny"])


@pytest.mark.parametrize("fill", ["a", "复"])
@pytest.mark.parametrize("length", [2_000, 40_000])
def test_worst_case_covers_the_correction_of_an_invalid_answer(tmp_path: Path, length: int, fill: str) -> None:
    from orange_runtime.testing import final, function_model_runtime

    sent: list[int] = []

    def script(turn: Any) -> Any:
        if turn.index == 0:
            return final({"text": [fill * (length // len(fill.encode()))]}, usage=(200, 100))
        sent.append(sum(len(str(part.content).encode()) for part in turn.messages[-1].parts))
        return final({"text": "done"}, usage=(200, 100))

    inner = function_model_runtime(script, max_feedback_bytes=FEEDBACK_BYTES)
    ledger = tmp_path / "ledger.jsonl"
    runtime = CappedRuntime(inner, _Catalog(), math.inf, 7.0, ledger, 100)
    if length > FEEDBACK_BYTES:  # it quotes the answer: too large, and not sent
        with pytest.raises(RuntimeFailure) as exc:
            asyncio.run(runtime.run(_call()))
        assert exc.value.details["reason"] == "feedback_limit" and not sent
        row = json.loads(ledger.read_text(encoding="utf-8"))
        assert row["cost_cny"] == pytest.approx((200 * 1.0 + 100 * 2.0) / 1e6 * 7.0)
        return
    asyncio.run(runtime.run(_call()))
    assert length <= sent[0] <= FEEDBACK_BYTES
    # what was sent fits the difference between the two requests at two bytes a token
    worst = runtime.worst_case_usd(_call()) * 1e6 - 2 * 200  # output tokens cost 2 per million
    assert worst - 2 * input_bound(_call()) - 100 >= sent[0] // 2


def test_out_around_a_project_is_refused_and_the_lock_file_stays(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    around = tmp_path / "around"
    source = around / "answers"
    pid = _project(source)
    before = _snapshot(around)
    assert main(["--demo", "--project", str(source), pid, "--out", str(around)]) == 2
    assert _snapshot(around) == before and "p1" in capsys.readouterr().err

    out = tmp_path / "out"
    args = ["--demo", "--project", str(source), pid, "--out", str(out)]
    assert main(args) == 0
    lock = out / ".retest.lock"
    inode = lock.stat().st_ino
    assert main(args) == 0 and lock.stat().st_ino == inode


def test_out_inside_a_project_is_refused_whatever_the_case(tmp_path: Path) -> None:
    source = tmp_path / "proj"
    pid = _project(source)
    if not (tmp_path / "PROJ").exists():
        pytest.skip("this volume tells upper and lower case apart")
    before = _snapshot(source)
    for out in (tmp_path / "PROJ" / "x", tmp_path / "Proj"):
        assert main(["--demo", "--project", str(source), pid, "--out", str(out)]) == 2
    assert _snapshot(source) == before and not (source / "x").exists()


@pytest.mark.parametrize("length", [0, 18000])
def test_printed_worst_case_includes_briefing_skills_and_full_checks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], length: int
) -> None:
    source = tmp_path / "source"
    pid = _project(source)
    (source / "ORANGE.md").write_text("Notes on the project. " * (length // 22), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["--demo", "--project", str(source), pid, "--out", str(out)]) == 0
    printed = float(capsys.readouterr().out.split("worst case of one call: ")[1].split(" CNY")[0])
    rows = [json.loads(line) for line in (out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows and printed + 1e-4 >= max(row["worst_case_cny"] for row in rows)


def test_searches_missing_from_the_cache_are_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "source"
    pid = _project(source)
    assert main(["--demo", "--project", str(source), pid, "--out", str(tmp_path / "out")]) == 0
    lines = [line for line in capsys.readouterr().err.splitlines() if "search cache" in line]
    assert len(lines) == 1 and lines[0].startswith(f"p1:{pid}: ")
    assert "offline_miss" not in caplog.text


def test_copies_stay_in_the_private_folder_and_leftovers_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    pid = _project(source)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x", encoding="utf-8")
    system_temp = tmp_path / "system-temp"
    system_temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(system_temp))
    out = tmp_path / "out"
    left = out / ".scratch" / "p1"
    left.mkdir(parents=True)
    (left / "orange.toml").write_text("left behind", encoding="utf-8")
    (left / "link").symlink_to(outside)
    args = ["--demo", "--project", str(source), pid, "--out", str(out)]
    assert main(args) == 0
    assert not (out / ".scratch").exists() and list(system_temp.iterdir()) == []
    (out / ".scratch").symlink_to(outside)
    assert main(args) == 0
    assert (outside / "keep").is_file() and not (out / ".scratch").is_symlink()


def test_sigterm_books_the_open_call_and_removes_the_copy(tmp_path: Path) -> None:
    source = tmp_path / "source"
    pid = _project(source)
    out = tmp_path / "out"
    script = tmp_path / "slow.py"
    script.write_text(
        "import asyncio, sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
        "import orange_core.explore.demo as demo\n"
        "class Slow:\n"
        "    def describe(self): return {}\n"
        "    async def run(self, call):\n"
        "        print('CALL', flush=True)\n"
        "        await asyncio.sleep(60)\n"
        "demo.build_demo_runtime = lambda **_kw: Slow()\n"
        "from orange_evals.review_retest import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    process = subprocess.Popen(
        [sys.executable, str(script), "--demo", "--project", str(source), pid, "--out", str(out)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout is not None
        while (line := process.stdout.readline()) and "CALL" not in line:
            pass
        assert (out / ".scratch" / "p1" / "orange.toml").is_file()
        process.send_signal(signal.SIGTERM)
        _stdout, stderr = process.communicate(timeout=30)
    finally:
        process.kill()
    assert process.returncode == 143 and "resume" in stderr
    assert not (out / ".scratch").exists()
    [row] = [json.loads(line) for line in (out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert row["status"] == "error" and row["cost_cny"] == row["worst_case_cny"] > 0


def test_a_plan_binds_no_later_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _ScriptedStructuredRuntime(raise_fatal=True)
    env = EvalEnv(kind="real", app_config=_priced_app_config(), runtime=runtime)
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind, **_kw: env)
    out = tmp_path / "out"
    base = ["--set", "review-rule", "--out", str(out), "--max-output-tokens", "200"]
    paid = [*base, "--items", "rr-fix-en-1", "--max-cost", "100", "--yes"]
    plan = [*base, "--items", "rr-fix-en-1", "rr-fix-en-2", "--max-cost", "500"]
    assert main(plan) == 0 and runtime.calls == [] and not (out / "inputs").exists()
    assert main(paid) == 0
    recorded, calls = (out / "run.json").read_text(encoding="utf-8"), len(runtime.calls)
    assert main(plan) == 0 and (out / "run.json").read_text(encoding="utf-8") == recorded
    assert main(paid) == 0 and len(runtime.calls) == calls
