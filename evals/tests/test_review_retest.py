"""Capped retest with fake runtimes only: read-only inputs, admission, booking, resume and demo."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import ProviderConfig
from orange_core.explore.demo import build_demo_runtime, demo_app_config
from orange_core.models.catalog import ModelCost
from orange_core.points.service import PointService
from orange_core.runtime_api import AgentCall, AgentResult, CallAttribution, ModelRef, RuntimeFailure, Usage
from orange_evals.review_retest import (
    CappedRuntime,
    CapReached,
    RetestUsage,
    _resume_manifest,
    copy_project,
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

    async def fail(_item: Any, _out: Path, _depth: str, _redactor: Any) -> dict[str, Any]:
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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: env)
    monkeypatch.setattr("orange_core.models.ModelCatalog.require_prices", lambda *_a, **_kw: None)
    out = tmp_path / "plan"
    code = main([
        "--set", "review-rule", "--items", "rr-fix-en-1", "--out", str(out), "--max-cost", "100"
    ])
    assert code == 0
    assert runtime.calls == []
    assert (out / "run.json").is_file() and not (out / "results.json").exists()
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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: EvalEnv(kind="real", app_config=app, runtime=runtime))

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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: EvalEnv(kind="real", app_config=app2, runtime=runtime2))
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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: EvalEnv(kind="real", app_config=app, runtime=runtime))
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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: EvalEnv(kind="real", app_config=app, runtime=runtime))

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
        lambda _kind: EvalEnv(kind="real", app_config=app_unpriced_set, runtime=runtime),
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
        lambda _kind: EvalEnv(kind="real", app_config=_priced_app_config(), runtime=_ScriptedStructuredRuntime()),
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

    def no_runtime(_kind: str) -> Any:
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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: EvalEnv(kind="real", app_config=app, runtime=runtime))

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
    monkeypatch.setattr("orange_evals.runtime.make_env", lambda _kind: EvalEnv(kind="real", app_config=app, runtime=runtime))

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
    assert (out / "answers" / "p2-P0001" / "reason-0.json").is_file()
    assert not (out / "answers" / "p2-P0001" / "reason-1.json").exists()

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
