"""The eval runner end to end, offline: DEMO runtime + recorded literature fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from orange_core.models.errors import ProviderKeyMissing
from orange_evals import cli
from orange_evals.datasets import load_set
from orange_evals.httpfixtures import FixtureStore
from orange_evals.literature import fixture_path
from orange_evals.runners.base import RunContext
from orange_evals.runtime import RuntimeUnavailable, make_env


def _summary(out: Path) -> dict:
    runs = sorted(p for p in out.iterdir() if p.is_dir())
    assert len(runs) == 1
    run = runs[0]
    assert (run / "summary.md").exists()
    return json.loads((run / "summary.json").read_text(encoding="utf-8"))


@pytest.mark.uses_tex("xelatex")
def test_cli_demo_llm_sets_report_info_gates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "results"
    code = cli.main(
        [
            "ask-or-not",
            "score-stability",
            "provenance",
            "--runtime",
            "demo",
            "--limit",
            "4",
            "--out",
            str(out),
            "-q",
        ]
    )
    summary = _summary(out)
    by_set = {s["set"]: s for s in summary["sets"]}
    assert by_set["ask-or-not"]["status"] == "ok" and by_set["ask-or-not"]["n_items"] == 4
    assert by_set["ask-or-not"]["gates"][0]["status"] == "info"  # demo: never enforced
    assert by_set["ask-or-not"]["llm_calls"] >= 4  # from the scratch workspaces' budget ledgers
    assert by_set["ask-or-not"]["run_errors"] == 0 and by_set["ask-or-not"]["run_units"] == 4
    ss = by_set["score-stability"]
    assert ss["metrics"]["max_std_N"] is not None and ss["metrics"]["max_model_std_N"] is not None
    assert ss["metrics"]["cards_incomplete"] == []
    assert {g["status"] for g in ss["gates"]} == {"info"}
    assert {g["metric"] for g in ss["gates"]} == {
        "max_std_N",
        "max_std_F",
        "max_model_std_N",
        "max_model_std_F",
    }
    pv = by_set["provenance"]
    assert pv["status"] == "ok" and pv["n_items"] == 4 and pv["metrics"]["unsourced_numbers"] == 0
    assert pv["gates"][0]["status"] == "pass"  # rule-based: enforced under demo too
    # what a baseline comparison checks is recorded per set
    assert by_set["ask-or-not"]["runtime"] == "demo" and by_set["ask-or-not"]["items_digest"]
    assert by_set["ask-or-not"]["limit"] == 4 and by_set["ask-or-not"]["literature_mode"] is None
    assert code == 0 and summary["overall"] == "pass"
    run_dir = next(out.iterdir())
    detail = json.loads((run_dir / "ask-or-not.json").read_text(encoding="utf-8"))
    assert len(detail["items"]) == 4 and all("asked" in r for r in detail["items"])
    # the report says plainly that a demo run does not evaluate prompts
    assert "a prompt change is not evaluated by this run" in (run_dir / "summary.md").read_text(
        encoding="utf-8"
    )


@pytest.mark.skipif(not fixture_path("citation-fake").exists(), reason="fixture not recorded")
def test_cli_offline_citation_sample_and_baseline(tmp_path: Path) -> None:
    out = tmp_path / "results"
    code = cli.main(["citation-fake", "--offline", "--limit", "6", "--out", str(out), "-q"])
    summary = _summary(out)
    cf = summary["sets"][0]
    assert cf["status"] == "ok" and cf["n_items"] == 6
    assert cf["metrics"]["n_real"] == 3 and cf["metrics"]["n_fake"] == 3
    assert code == (0 if summary["overall"] == "pass" else 1)
    assert cf["literature_mode"] == "replay" and cf["privacy"] == "keywords_only" and cf["limit"] == 6
    # regression gate: a comparable baseline that was better fails the run
    base = tmp_path / "base.json"
    better = json.loads(json.dumps(summary))
    better["sets"][0]["metrics"] |= {"detection_rate": 2.0, "false_reject_rate": -1.0}
    base.write_text(json.dumps(better), encoding="utf-8")
    out2 = tmp_path / "results2"
    code2 = cli.main(
        ["citation-fake", "--offline", "--limit", "6", "--out", str(out2), "-q", "--baseline", str(base)]
    )
    summary2 = _summary(out2)
    assert code2 == 1 and {r["metric"] for r in summary2["regressions"]} == {
        "detection_rate",
        "false_reject_rate",
    }
    # ... but a baseline of another sample (the full set) is only a warning, never a comparison
    other = json.loads(json.dumps(better))
    other["sets"][0] |= {"n_items": 95, "items_digest": "0123456789abcdef", "limit": None}
    base.write_text(json.dumps(other), encoding="utf-8")
    out3 = tmp_path / "results3"
    cli.main(
        ["citation-fake", "--offline", "--limit", "6", "--out", str(out3), "-q", "--baseline", str(base)]
    )
    summary3 = _summary(out3)
    assert summary3["regressions"] == []
    assert summary3["baseline_not_compared"][0]["reason"] == "not comparable"


@pytest.mark.skipif(not fixture_path("novelty-prior").exists(), reason="fixture not recorded")
def test_cli_offline_novelty_prior_with_demo_critic(tmp_path: Path) -> None:
    out = tmp_path / "results"
    cli.main(["novelty-prior", "--offline", "--limit", "2", "--out", str(out), "-q"])
    summary = _summary(out)
    np_ = summary["sets"][0]
    assert np_["status"] == "ok" and np_["metrics"]["recall_at_10"] is not None
    assert "critic_identified_rate" in np_["metrics"]
    assert np_["gates"][0]["status"] in {"pass", "fail"}  # retrieval recall is enforced even under demo
    assert summary["sets"][0]["n_items"] == 2
    detail = json.loads((next(out.iterdir()) / "novelty-prior.json").read_text(encoding="utf-8"))
    lit = detail["config"]["literature"]
    # complete, except requests the fixture header declares it could not record (they are reported)
    assert lit["fixture_misses_undeclared"] == 0, lit.get("fixture_miss_keys")
    # the abstract profiles cover every card term: the replay's local ordering is the live one
    assert lit["abstract_profiles"] and lit["abstract_profiles"]["version"] == 1
    assert not lit["abstract_profiles"]["incomplete"] and lit["abstract_profile_uncovered_terms"] == 0
    assert not any("abstract profiles" in n for n in np_["notes"])


@pytest.mark.skipif(not fixture_path("novelty-prior").exists(), reason="fixture not recorded")
def test_cli_offline_novelty_prior_replays_the_live_ranks(tmp_path: Path) -> None:
    """The committed fixture keeps abstract profiles, so the offline replay ranks each source where the
    live run of 2026-11-29 did (docs/dev/NOVELTY-RETRIEVAL.md §4.1 and §8; np-02 misses two declared
    list calls: its co-referenced list, which the live measurement lacked too, and a co-citing pair; the
    complete rankings equal the raw recording's, §8.3)."""
    out = tmp_path / "results"
    cli.main(["novelty-prior", "--offline", "--out", str(out), "-q"])
    detail = json.loads((next(out.iterdir()) / "novelty-prior.json").read_text(encoding="utf-8"))
    ranks = {row["id"]: row["rank"] for row in detail["items"]}
    live = {"np-01": 1, "np-02": 2, "np-03": 1, "np-04": 1, "np-05": 1, "np-06": 1, "np-07": 2, "np-08": 2,
            "np-09": 1, "np-10": 2}
    assert ranks == live
    assert detail["metrics"]["recall_at_10"] == 1.0
    lit = detail["config"]["literature"]
    assert lit["fixture_misses_undeclared"] == 0 and lit["abstract_profile_uncovered_terms"] == 0


@pytest.mark.skipif(not fixture_path("novelty-fresh").exists(), reason="fixture not recorded")
def test_cli_offline_novelty_fresh_with_demo_critic(tmp_path: Path) -> None:
    out = tmp_path / "results"
    code = cli.main(["novelty-fresh", "--offline", "--out", str(out), "-q"])
    summary = _summary(out)
    nf = summary["sets"][0]
    assert nf["status"] == "ok" and nf["n_items"] == 5
    assert nf["metrics"]["false_refutation_rate"] is not None
    assert {g["status"] for g in nf["gates"]} == {"info"}  # the critic is an LLM: demo never gates
    detail = json.loads((next(out.iterdir()) / "novelty-fresh.json").read_text(encoding="utf-8"))
    lit = detail["config"]["literature"]
    # complete, except requests the fixture header declares it could not record (they are reported)
    assert lit["fixture_misses_undeclared"] == 0, lit.get("fixture_miss_keys")
    store = FixtureStore.load(fixture_path("novelty-fresh"))
    assert lit["fixture_misses_declared"] == len(store.header.get("not_recorded") or {})
    if lit["fixture_misses_declared"]:
        assert any("never recorded" in n for n in nf["notes"])
    sources = {it.id: it.source_ids for it in load_set("novelty-fresh").items}
    for row in detail["items"]:
        assert row["dropped_source"] >= 0 and row["shown"] <= 15
        # the citation stage never expanded from the source (works after the cutoff did not exist yet)
        lookups = " ".join(row["citation_lookups"]).casefold()
        assert row["citation_lookups"] and not any(i.split(":", 1)[1].casefold() in lookups for i in sources[row["id"]])
    assert code == 0


def test_unknown_set_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["nope"]) == 2
    assert "unknown set" in capsys.readouterr().err


def test_real_runtime_without_provider_is_skipped(tmp_path: Path) -> None:
    # the test ORANGE_HOME is empty: no provider, no routing
    with pytest.raises(RuntimeUnavailable, match="no model provider"):
        make_env("real")
    out = tmp_path / "results"
    code = cli.main(["ask-or-not", "--runtime", "real", "--limit", "2", "--out", str(out), "-q"])
    summary = _summary(out)
    assert summary["sets"][0]["status"] == "skipped"
    assert "no model provider" in summary["sets"][0]["reason"]
    assert code == 0


def test_run_context_env_is_cached() -> None:
    ctx = RunContext(runtime="demo", literature_mode="replay")
    assert ctx.env() is ctx.env()


# --- a real runtime whose every call fails must not pass ----------------------------------


class _FailingRuntime:
    """Every call fails, as with a revoked API key."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def run(self, call: object) -> object:
        raise self.exc

    def describe(self) -> dict[str, str]:
        return {"runtime": "failing"}


def _failing_ctx(tmp_path: Path, exc: Exception) -> RunContext:
    from orange_core.explore.demo import demo_app_config
    from orange_evals.runtime import EvalEnv

    ctx = RunContext(
        runtime="real", literature_mode="replay", scratch=tmp_path / "scratch", log=lambda _m: None
    )
    ctx._env = EvalEnv(kind="real", app_config=demo_app_config(), runtime=_FailingRuntime(exc))  # type: ignore[arg-type]
    return ctx


@pytest.mark.parametrize(
    "exc",
    # a plain exception, and an OrangeError (the pipelines turn those into a "failed" result)
    [RuntimeError("401 invalid api key"), ProviderKeyMissing("no key for provider 'x'")],
    ids=["exception", "orange_error"],
)
def test_real_runtime_whose_calls_all_fail_is_an_error_not_a_pass(tmp_path: Path, exc: Exception) -> None:
    import asyncio

    from orange_evals.report import new_run_dir, write_report

    sets = ["ask-or-not", "score-stability"]
    if fixture_path("novelty-fresh").exists():
        sets.append("novelty-fresh")
    results = asyncio.run(cli.run_sets(sets, _failing_ctx(tmp_path, exc)))
    by_set = {r.set: r for r in results}
    for r in results:
        assert r.status == "error", (r.set, r.status, r.metrics)
        assert r.run_errors == r.run_units > 0 and "failed" in (r.reason or "")
    # errored items count against the gated metrics (they are not silently dropped)
    assert by_set["ask-or-not"].metrics["ask_recall"] == 0.0
    assert by_set["ask-or-not"].metrics["errors"] == by_set["ask-or-not"].n_items
    assert by_set["score-stability"].metrics["max_std_N"] is None  # nothing scored: not computable
    if "novelty-fresh" in by_set:
        assert by_set["novelty-fresh"].metrics["false_refutation_rate"] == 1.0
        assert by_set["novelty-fresh"].metrics["false_refutation_rate_scored"] is None
    summary = write_report(
        new_run_dir(tmp_path / "out"),
        results,
        started="t",
        runtime="real",
        literature_mode="replay",
        privacy="keywords_only",
        limit=None,
    )
    assert summary["overall"] == "fail" and set(summary["error_sets"]) == set(sets)


def test_partial_failures_count_against_ask_recall() -> None:
    """15 errored + 5 correct under-specified items is a recall of 0.25, not 1.0 (the runner keeps
    errored rows as asked=False, missing_predicted=None)."""
    from orange_evals.metrics import ask_metrics

    rows = [{"missing_gold": ["data"], "asked": False, "missing_predicted": None}] * 15  # errored
    rows += [{"missing_gold": ["data"], "asked": True, "missing_predicted": ["data"]}] * 5
    m = ask_metrics(
        [r["missing_gold"] for r in rows], [r["asked"] for r in rows], [r["missing_predicted"] for r in rows]
    )
    assert m["ask_recall"] == 0.25


def test_github_annotations_name_failing_absolute_gates() -> None:
    summary = {
        "sets": [
            {
                "set": "citation-fake",
                "status": "ok",
                "gates": [
                    {
                        "metric": "detection_rate",
                        "status": "fail",
                        "value": 0.972,
                        "op": ">=",
                        "threshold": 1.0,
                        "plan": "检出 100%",
                    },
                    {
                        "metric": "false_reject_rate",
                        "status": "pass",
                        "value": 0.017,
                        "op": "<=",
                        "threshold": 0.02,
                    },
                ],
            },
            {
                "set": "ask-or-not",
                "status": "ok",
                "gates": [
                    {
                        "metric": "ask_recall",
                        "status": "n/a",
                        "value": None,
                        "op": ">=",
                        "threshold": 0.9,
                        "enforced": False,
                    }
                ],
            },
            {"set": "novelty-prior", "status": "error", "reason": "50% failed", "gates": []},
        ]
    }
    lines = cli.github_annotations(summary)
    assert len(lines) == 2 and all(line.startswith("::error title=") for line in lines)
    assert (
        "citation-fake detection_rate = 0.972" in lines[0]
        and "novelty-prior errors: 50%25 failed" in lines[1]
    )


def test_cite_support_demo_run_and_all_real_skips_without_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Demo run executes all 24 items, reports baseline-only metrics and zero gates
    out = tmp_path / "results-demo"
    code = cli.main(["cite-support", "--runtime", "demo", "--offline", "--out", str(out), "-q"])
    assert code == 0
    summary = _summary(out)
    assert summary["overall"] == "pass"
    [cs_set] = summary["sets"]
    assert cs_set["set"] == "cite-support"
    assert cs_set["status"] == "ok"
    assert cs_set["baseline_only"] is True
    assert cs_set["gates"] == []
    assert cs_set["n_items"] == 24
    m = cs_set["metrics"]
    assert set(m) >= {"accuracy", "per_verdict", "false_contradiction_rate", "quote_lowered_rate"}
    assert set(m["per_verdict"]) == {
        "supported",
        "partly_supported",
        "contradicted",
        "not_found",
        "cannot_check",
    }
    detail = json.loads((next(out.iterdir()) / "cite-support.json").read_text(encoding="utf-8"))
    cc_items = [r for r in detail["items"] if r["gold"] == "cannot_check"]
    assert len(cc_items) >= 2 and all(r["pred"] == "cannot_check" and r["called"] is False for r in cc_items)

    # 2. `all --runtime real` skips cite-support and logs why, making ZERO model calls
    calls: list[str] = []

    class _NoCallRuntime:
        async def run(self, call: object) -> object:
            calls.append("called")
            raise AssertionError("cite-support must not make any model call under `all --runtime real`")

        def describe(self) -> dict[str, str]:
            return {"runtime": "no-call"}

    logs: list[str] = []
    monkeypatch.setattr(cli, "SET_NAMES", ("cite-support",))
    monkeypatch.setattr(
        "orange_evals.runners.base.make_env",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("make_env must not be called")),
    )
    out_real = tmp_path / "results-real-all"
    code_real = cli.main(["all", "--runtime", "real", "--out", str(out_real)])
    assert code_real == 0 and calls == []
    real_summary = _summary(out_real)
    [skipped] = real_summary["sets"]
    assert skipped["set"] == "cite-support" and skipped["status"] == "skipped"
    assert "all" in (skipped["reason"] or "") and "--runtime real" in (skipped["reason"] or "")

    # Direct run_sets check confirming logs record why
    import asyncio

    ctx_real = RunContext(runtime="real", literature_mode="replay", scratch=tmp_path / "s", log=logs.append)
    res = asyncio.run(cli.run_sets(["cite-support"], ctx_real, explicit=set()))
    assert len(res) == 1 and res[0].status == "skipped"
    assert any("skipped:" in line and "--runtime real" in line for line in logs)
    assert calls == []
