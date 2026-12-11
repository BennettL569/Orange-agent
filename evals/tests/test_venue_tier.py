"""venue-tier: the item model, the runner (fake runtime, scripted judge levels), baseline-only result."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.explore.demo import demo_app_config
from orange_core.testing import FakeRuntime
from orange_evals import cli
from orange_evals.datasets import VenueTierItem, load_dataset
from orange_evals.report import set_summary
from orange_evals.runners import venue_tier
from orange_evals.runners.base import RunContext
from orange_evals.runtime import EvalEnv

FIXTURE = Path(__file__).parent / "fixtures" / "venue-tier" / "venue-tier.v0.jsonl"
A, B, C = "ccf-a-ai-ml-conf", "ccf-b-ai-ml-conf", "ccf-c-ai-ml-conf"
# canonical profile ids (what assess_point_detailed puts in call.metadata["target_id"])
ICLR, TA, TB, TC = "venue/iclr", "tier/ccf-a-ai-ml-conf", "tier/ccf-b-ai-ml-conf", "tier/ccf-c-ai-ml-conf"


def test_fixture_loads_and_validates() -> None:
    ds = load_dataset(FIXTURE, "venue-tier")
    assert {it.kind for it in ds} == {"openreview", "ccf"}
    ids = [it.id for it in ds]
    assert len(ids) == len(set(ids))
    from orange_core.venues.loader import VenueRegistry

    reg = VenueRegistry()
    for it in ds:
        assert it.license
        for t in it.targets:
            assert reg.has(t), t
        if it.kind == "openreview":
            assert it.decision in {"accept", "reject"}
            assert it.human_rating is not None and it.rating_scale and it.n_reviews
            assert it.targets == ["iclr"]
            lo, hi = it.rating_scale
            assert lo <= it.human_rating <= hi
        else:
            assert it.ccf_tier in {"A", "B", "C"} and it.ccf_edition == "2022" and it.dblp_venue
            assert it.targets == [A, B, C]


def test_item_model_rejects_mismatched_labels() -> None:
    base = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[1])
    with pytest.raises(ValueError):
        VenueTierItem.model_validate({**base, "ccf_tier": "A"})  # openreview with a CCF label
    with pytest.raises(ValueError):
        VenueTierItem.model_validate({**base, "human_rating": 99})  # outside the scale


def test_presentation_requires_accepted_openreview() -> None:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    accept = json.loads(lines[1])  # vt-or-01: accept, presentation poster
    reject = json.loads(lines[3])  # vt-or-03: reject, presentation null
    ccf = json.loads(lines[5])  # vt-ccf-a
    # an accepted OpenReview item may carry a presentation
    assert VenueTierItem.model_validate(accept).presentation == "poster"
    # a rejected OpenReview item may not
    with pytest.raises(ValueError, match="presentation"):
        VenueTierItem.model_validate({**reject, "presentation": "poster"})
    # a CCF item may not
    with pytest.raises(ValueError, match="presentation"):
        VenueTierItem.model_validate({**ccf, "presentation": "oral"})


def _or_row(pid: str, uncapped: str, mean: float, failed: bool = False) -> dict[str, Any]:
    return {
        "id": pid,
        "kind": "openreview",
        "target": "iclr",
        "failed": failed,
        "uncapped": uncapped,
        "mean_level": mean,
    }


def _ccf_row(pid: str, target: str, uncapped: str, failed: bool = False) -> dict[str, Any]:
    return {
        "id": pid,
        "kind": "ccf",
        "target": target,
        "failed": failed,
        "uncapped": uncapped,
        "mean_level": venue_tier._ordinal(uncapped),
    }


def test_decision_metrics_and_spearman() -> None:
    items = [
        SimpleNamespace(id="o1", kind="openreview", decision="accept", human_rating=8.0, targets=["iclr"]),
        SimpleNamespace(id="o2", kind="openreview", decision="accept", human_rating=6.0, targets=["iclr"]),
        SimpleNamespace(id="o3", kind="openreview", decision="reject", human_rating=2.0, targets=["iclr"]),
    ]
    rows = [_or_row("o1", "meets", 3), _or_row("o2", "borderline", 2), _or_row("o3", "below", 1)]
    m = venue_tier._metrics(rows, items)
    assert m["decision_accuracy"] == pytest.approx(2 / 3)
    assert m["decision_balanced_accuracy"] == pytest.approx(0.75)  # accept recall 1/2, reject recall 1/1
    assert m["spearman_human"] == pytest.approx(1.0)  # [3,2,1] vs [8,6,2]
    assert m["n_openreview"] == 3 and m["n_failed"] == 0


def test_spearman_with_ties() -> None:
    items = [
        SimpleNamespace(
            id=f"o{i}", kind="openreview", decision="accept", human_rating=float(r), targets=["iclr"]
        )
        for i, r in enumerate([8, 8, 2])
    ]
    rows = [_or_row("o0", "meets", 3), _or_row("o1", "meets", 3), _or_row("o2", "below", 1)]
    m = venue_tier._metrics(rows, items)
    # mean levels [3,3,1] (tie) vs ratings [8,8,2] (tie): both rank identically -> 1.0
    assert m["spearman_human"] == pytest.approx(1.0)


def test_tier_prediction_including_below_c() -> None:
    items = [
        SimpleNamespace(id="cA", kind="ccf", ccf_tier="A", targets=[A, B, C]),
        SimpleNamespace(id="cB", kind="ccf", ccf_tier="B", targets=[A, B, C]),
        SimpleNamespace(id="cC", kind="ccf", ccf_tier="C", targets=[A, B, C]),
        SimpleNamespace(id="cX", kind="ccf", ccf_tier="C", targets=[A, B, C]),
    ]
    rows = [
        _ccf_row("cA", A, "meets"),
        _ccf_row("cA", B, "meets"),
        _ccf_row("cA", C, "meets"),
        _ccf_row("cB", A, "borderline"),
        _ccf_row("cB", B, "meets"),
        _ccf_row("cB", C, "meets"),
        _ccf_row("cC", A, "below"),
        _ccf_row("cC", B, "borderline"),
        _ccf_row("cC", C, "meets"),
        _ccf_row("cX", A, "below"),
        _ccf_row("cX", B, "below"),
        _ccf_row("cX", C, "below"),
    ]
    m = venue_tier._metrics(rows, items)
    assert m["tier_accuracy"] == pytest.approx(3 / 4)  # cX predicted "below C", gold C
    assert m["tier_within_one"] == pytest.approx(1.0)  # |0 - 1| = 1 for cX
    assert m["n_ccf"] == 4


def test_out_of_scope_and_failed_excluded() -> None:
    items = [
        SimpleNamespace(id="o1", kind="openreview", decision="reject", human_rating=2.0, targets=["iclr"]),
        SimpleNamespace(id="o2", kind="openreview", decision="accept", human_rating=8.0, targets=["iclr"]),
    ]
    rows = [_or_row("o1", "out_of_scope", 0), _or_row("o2", "meets", 3, failed=True)]
    m = venue_tier._metrics(rows, items)
    assert m["n_failed"] == 1
    assert m["n_items_excluded"] == 1  # o2 dropped (its only assessment failed)
    assert m["out_of_scope_rate"] == pytest.approx(1.0)  # only o1 assessed (o2 failed)
    assert m["n_openreview"] == 1  # o2 excluded (failed)
    assert m["decision_accuracy"] == pytest.approx(1.0)  # out_of_scope -> predicted reject, gold reject


def _item(kind: str, **labels: Any) -> VenueTierItem:
    point = {
        "title": "A paraphrased idea",
        "problem": "a problem statement",
        "hypothesis": "a falsifiable hypothesis",
        "method": "a method description",
        "claimed_increment": "a delta",
    }
    source = {
        "key": "openreview:TEST1" if kind == "openreview" else "doi:10.99999/test",
        "title": "A different source title",
        "year": 2025,
        "venue": "Test venue",
        "url": "https://example.org",
    }
    data = {
        "id": f"t-{kind}",
        "kind": kind,
        "point": point,
        "source": source,
        "license": "synthetic test",
        "targets": ["iclr"] if kind == "openreview" else [A, B, C],
        **labels,
    }
    return VenueTierItem.model_validate(data)


def _fake_ctx(tmp_path: Path, levels: dict[str, str]) -> RunContext:
    def handler(call: Any) -> dict[str, Any]:
        if call.metadata.get("step") == "scope_match":
            return {"fit": 4, "verdict": "in_scope", "matched_topics": [], "concerns": [], "rationale": "ok"}
        level = levels.get(call.metadata.get("target_id"), "borderline")
        return {
            "level": level,
            "criteria": [],
            "strengths": [],
            "weaknesses": [],
            "missing": [],
            "rationale": "ok",
        }

    ctx = RunContext(
        runtime="demo", literature_mode="replay", scratch=tmp_path / "scratch", log=lambda _m: None
    )
    ctx._env = EvalEnv(kind="demo", app_config=demo_app_config(), runtime=FakeRuntime(default=handler))
    return ctx


def test_runner_with_scripted_judge_levels(tmp_path: Path) -> None:
    import asyncio

    from orange_evals.datasets import Dataset, SetHeader

    items = [
        _item("openreview", decision="accept", human_rating=8.0, rating_scale=[1, 10], n_reviews=3),
        _item("ccf", ccf_tier="B", ccf_edition="2022", dblp_venue="conf/test"),
    ]
    header = SetHeader(
        set="venue-tier", version="v0", created="2026-12-11", sources=["synthetic"], license="CC0-1.0"
    )
    ds = Dataset(header=header, items=items)
    ctx = _fake_ctx(tmp_path, {ICLR: "meets", TA: "borderline", TB: "meets", TC: "below"})
    res = asyncio.run(venue_tier.run(ds, ctx))
    assert res.status == "ok"
    assert res.metrics["decision_accuracy"] == pytest.approx(1.0)  # accept, meets
    assert res.metrics["tier_accuracy"] == pytest.approx(1.0)  # B predicted (A borderline, B meets)
    assert res.metrics["n_failed"] == 0
    # the uncapped judge level is used, not the capped verdict (gold items carry no scores)
    or_rows = [r for r in res.items if r["kind"] == "openreview"]
    assert or_rows[0]["uncapped"] == "meets"
    assert or_rows[0]["capped"] != "meets"  # the score-missing cap pulls the verdict down


def test_summary_baseline_only_and_no_gates(tmp_path: Path) -> None:
    import asyncio

    from orange_evals.datasets import Dataset, SetHeader

    items = [_item("openreview", decision="accept", human_rating=8.0, rating_scale=[1, 10], n_reviews=3)]
    header = SetHeader(
        set="venue-tier", version="v0", created="2026-12-11", sources=["synthetic"], license="CC0-1.0"
    )
    ctx = _fake_ctx(tmp_path, {ICLR: "meets"})
    res = asyncio.run(venue_tier.run(Dataset(header=header, items=items), ctx))
    assert res.gates == []  # no Gate for venue-tier
    summary = set_summary(res, literature_mode="replay", privacy="keywords_only", limit=None)
    assert summary["baseline_only"] is True
    assert summary["gates"] == []


def test_cli_venue_tier_demo_offline_passes(tmp_path: Path) -> None:
    out = tmp_path / "results"
    code = cli.main(["venue-tier", "--runtime", "demo", "--offline", "--out", str(out), "-q"])
    assert code == 0  # the gold set is not built yet -> skipped, never a failure
    runs = sorted(p for p in out.iterdir() if p.is_dir())
    summary = json.loads((runs[0] / "summary.json").read_text(encoding="utf-8"))
    vt = summary["sets"][0]
    assert vt["set"] == "venue-tier" and vt["baseline_only"] is True
    assert vt["status"] in {"skipped", "ok"}


def test_runner_under_the_demo_runtime_is_offline_and_deterministic(tmp_path: Path) -> None:
    """The scripted demo venue_assessor runs the whole fixture offline; two runs give the same numbers."""
    import asyncio

    ds = load_dataset(FIXTURE, "venue-tier")

    def run_once(sub: Path) -> Any:
        ctx = RunContext(runtime="demo", literature_mode="replay", scratch=sub, log=lambda _m: None)
        return asyncio.run(venue_tier.run(ds, ctx))

    a = run_once(tmp_path / "a")
    b = run_once(tmp_path / "b")
    assert a.status == "ok" and a.metrics == b.metrics
    assert a.gates == []  # baseline only
    assert a.metrics["n_failed"] == 0
    assert a.metrics["n_openreview"] == 4 and a.metrics["n_ccf"] == 3
    assert a.llm_calls > 0  # the demo runtime charges its scripted calls
