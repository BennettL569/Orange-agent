"""BudgetService: limits (config defaults, set, raise), currency, checks, summaries."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from orange_core.budget import BudgetScope, BudgetService, ChargeData, InvalidBudgetAmount, InvalidBudgetScope
from orange_core.clock import frozen_clock
from orange_core.config import patch_config
from orange_core.errors import BudgetExceeded, ReadOnlyWorkspace, ValidationFailed
from orange_core.runtime_api import CallAttribution
from orange_core.workspace import Workspace, open_workspace

FX = 7.2  # default [budget] usd_to_cny


def charge(svc: BudgetService, usd: float | None, **kw: object) -> None:
    data: dict[str, object] = {"role": "explorer", "model": "deepseek:deepseek-v4-pro", "cost_usd": usd}
    data.update(kw)
    svc.record_charge(ChargeData.model_validate(data))


def configure(ws: Workspace, **budget: object) -> None:
    ws.save_config(patch_config(ws.config, {"budget": budget}))


# --- defaults & currency -----------------------------------------------------------------------------


def test_config_default_limits(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    project = svc.status("project")
    assert project.limit is None and project.limit_source == "none" and not project.exhausted
    assert project.remaining is None
    job = svc.status("job", "J0001")
    assert job.limit == pytest.approx(50.0) and job.limit_source == "config"
    assert job.limit_usd == pytest.approx(50.0 / FX)
    assert job.currency == "CNY"
    point = svc.status(BudgetScope.POINT, "P0001")
    assert point.limit == pytest.approx(10.0)
    configure(workspace, project_limit=200.0, explore_window=30.0, per_point_verify=5.0)
    assert svc.status("project").limit == pytest.approx(200.0)
    assert svc.status("job", "J0001").limit == pytest.approx(30.0)
    assert svc.status("point", "P0001").limit == pytest.approx(5.0)


def test_spent_in_usd_and_display_currency(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    charge(svc, 1.0, job_id="J0001")
    charge(svc, None, job_id="J0001")
    money = svc.spent("job", "J0001")
    assert money.usd == pytest.approx(1.0) and money.amount == pytest.approx(FX) and money.currency == "CNY"
    st_ = svc.status("job", "J0001")
    assert st_.calls == 2 and st_.unknown_cost_calls == 1
    assert st_.remaining == pytest.approx(50 - FX)
    configure(workspace, currency="USD")
    assert svc.spent("job", "J0001").amount == pytest.approx(1.0)
    assert svc.status("job", "J0001").limit == pytest.approx(50.0)  # config default now read as USD
    configure(workspace, currency="CNY", usd_to_cny=7.0)
    assert svc.spent("project").amount == pytest.approx(7.0)


def test_limit_set_in_other_currency_is_converted(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 2.0, "USD")
    st_ = svc.status("job", "J0001")
    assert st_.limit_usd == pytest.approx(2.0)
    assert st_.limit == pytest.approx(2.0 * FX)
    assert st_.limit_source == "set"
    configure(workspace, usd_to_cny=8.0)
    assert svc.status("job", "J0001").limit == pytest.approx(16.0)
    svc.set_limit("job", "J0002", 72.0)  # CNY (display currency) by default
    assert svc.status("job", "J0002").limit_usd == pytest.approx(9.0)


# --- checks --------------------------------------------------------------------------------------------


def test_check_passes_until_exhausted_then_fails(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.set_limit("point", "P0001", 1.0, "USD")
    assert svc.check("point", "P0001").remaining_usd == pytest.approx(1.0)
    charge(svc, 0.6, point_id="P0001")
    svc.check("point", "P0001")
    charge(svc, 0.4, point_id="P0001")  # exactly at the limit → exhausted
    with pytest.raises(BudgetExceeded) as exc:
        svc.check("point", "P0001")
    err = exc.value
    assert err.code == "budget.exceeded" and err.http_status == 402
    assert err.details["scope"] == "point" and err.details["id"] == "P0001"
    assert err.details["currency"] == "CNY"
    assert err.details["limit_usd"] == pytest.approx(1.0)
    assert err.details["spent_usd"] == pytest.approx(1.0)
    assert err.details["limit"] == pytest.approx(FX)
    assert set(err.details) >= {"limit", "spent", "remaining", "estimate", "estimate_usd"}


def test_overrun_is_charged_and_next_check_fails(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 1.0, "USD")
    svc.check("job", "J0001")
    charge(svc, 5.0, job_id="J0001")  # one expensive call overshoots
    assert svc.status("job", "J0001").spent_usd == pytest.approx(5.0)
    assert svc.status("job", "J0001").remaining_usd == pytest.approx(-4.0)
    with pytest.raises(BudgetExceeded):
        svc.check("job", "J0001")
    svc.raise_limit("job", "J0001", 5.0, "USD")
    st_ = svc.check("job", "J0001")
    assert st_.raised == pytest.approx(5.0 * FX)
    assert st_.remaining_usd == pytest.approx(1.0)


def test_check_with_estimate(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", 1.0, "USD")
    charge(svc, 0.5, job_id="J0001")
    svc.check("job", "J0001", estimate_usd=0.5)
    with pytest.raises(BudgetExceeded) as exc:
        svc.check("job", "J0001", estimate_usd=0.51)
    assert exc.value.details["estimate_usd"] == pytest.approx(0.51)
    with pytest.raises(InvalidBudgetAmount):
        svc.check("job", "J0001", estimate_usd=-1)


def test_unlimited_and_zero_limits(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.set_limit("job", "J0001", None)
    charge(svc, 1000.0, job_id="J0001")
    assert svc.check("job", "J0001", estimate_usd=1e6).limit is None
    svc.raise_limit("job", "J0001", 1)
    assert svc.status("job", "J0001").limit is None  # raising "unlimited" keeps it unlimited
    svc.set_limit("point", "P0001", 0)
    with pytest.raises(BudgetExceeded):
        svc.check("point", "P0001")


def test_check_call_checks_every_attributed_scope(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    att = CallAttribution(role="explorer", job_id="J0001", point_id="P0001")
    statuses = svc.check_call(att)
    assert [s.scope for s in statuses] == [BudgetScope.PROJECT, BudgetScope.JOB, BudgetScope.POINT]
    assert [s.scope for s in svc.check_call(CallAttribution(role="x"))] == [BudgetScope.PROJECT]
    svc.set_limit("point", "P0001", 0.1, "USD")
    charge(svc, 0.2, point_id="P0001")
    with pytest.raises(BudgetExceeded) as exc:
        svc.check_call(att)
    assert exc.value.details["scope"] == "point"
    svc.check_call(CallAttribution(role="explorer", job_id="J0001", point_id="P0002"))
    svc.set_limit("project", None, 0.2, "USD")
    with pytest.raises(BudgetExceeded) as exc2:
        svc.check_call(CallAttribution(role="explorer"))
    assert exc2.value.details["scope"] == "project" and exc2.value.details["id"] is None


# --- validation ------------------------------------------------------------------------------------------


def test_invalid_scopes_and_amounts(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    with pytest.raises(InvalidBudgetScope):
        svc.status("galaxy", "x")
    with pytest.raises(InvalidBudgetScope):
        svc.status("job")
    with pytest.raises(InvalidBudgetScope) as exc:
        svc.set_limit("point", "", 1)
    assert exc.value.code == "budget.invalid_scope"
    for bad in (-1.0, math.nan, math.inf):
        with pytest.raises(InvalidBudgetAmount):
            svc.set_limit("job", "J1", bad)
    for bad_raise in (0.0, -2.0):
        with pytest.raises(InvalidBudgetAmount):
            svc.raise_limit("job", "J1", bad_raise)
    with pytest.raises(InvalidBudgetAmount):
        svc.set_limit("job", "J1", 1, "EUR")
    assert workspace.state.budget.limits == {}


# --- summaries -------------------------------------------------------------------------------------------


def _ledger(svc: BudgetService) -> None:
    t0 = datetime(2026, 11, 26, 23, 0, tzinfo=UTC)
    with frozen_clock(t0) as clock:
        charge(svc, 1.0, role="explorer", stage="explore", job_id="J0001", point_id="P0001", input_tokens=10)
        clock.advance(timedelta(hours=2))  # next UTC day
        charge(svc, 2.0, role="judge", stage="verify", job_id="J0001", point_id="P0002", model="zai:glm-5.3")
        charge(svc, None, role="judge", stage="verify", job_id="J0002", point_id="P0002", output_tokens=7)
        charge(svc, 0.5, role="explorer", cost_estimated=True)


@pytest.mark.parametrize(
    ("by", "keys"),
    [
        ("role", ["judge", "explorer"]),
        ("stage", ["verify", "explore", None]),
        ("point", ["P0002", "P0001", None]),
        ("model", ["zai:glm-5.3", "deepseek:deepseek-v4-pro"]),
        ("day", ["2026-11-26", "2026-11-27"]),
        ("job", ["J0001", None, "J0002"]),
    ],
)
def test_summary_dimensions(workspace: Workspace, by: str, keys: list[str | None]) -> None:
    svc = BudgetService(workspace)
    _ledger(svc)
    summary = svc.summary(by)
    assert [r.key for r in summary.rows] == keys
    assert summary.total.calls == 4
    assert summary.total.cost_usd == pytest.approx(3.5)
    assert summary.total.cost == pytest.approx(3.5 * FX)
    assert summary.total.unknown_cost_calls == 1
    assert summary.total.estimated_cost_usd == pytest.approx(0.5)
    assert sum(r.calls for r in summary.rows) == 4
    assert summary.currency == "CNY" and summary.by == by


def test_summary_filters_and_details(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    _ledger(svc)
    by_role = {r.key: r for r in svc.summary("role", job_id="J0001").rows}
    assert set(by_role) == {"explorer", "judge"}
    assert by_role["explorer"].input_tokens == 10
    judge_p2 = svc.summary("role", point_id="P0002").rows
    assert len(judge_p2) == 1 and judge_p2[0].calls == 2 and judge_p2[0].unknown_cost_calls == 1
    assert judge_p2[0].output_tokens == 7
    assert svc.summary("day").rows[1].cost_usd == pytest.approx(2.5)
    assert len(svc.charges(job_id="J0001")) == 2
    with pytest.raises(ValidationFailed):
        svc.summary("planet")


def test_empty_summary(workspace: Workspace) -> None:
    summary = BudgetService(workspace).summary()
    assert summary.rows == [] and summary.total.calls == 0


# --- read-only workspaces ------------------------------------------------------------------------------------


def test_read_only_workspace_can_report_but_not_write(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    charge(svc, 1.0, job_id="J0001")
    root = workspace.root
    workspace.close()
    toml = (
        (root / "orange.toml").read_text(encoding="utf-8").replace("schema_version = 1", "schema_version = 2")
    )
    (root / "orange.toml").write_text(toml, encoding="utf-8")
    ro = open_workspace(root, register=False)
    try:
        assert ro.read_only
        ro_svc = BudgetService(ro)
        assert ro_svc.spent("job", "J0001").usd == pytest.approx(1.0)
        assert ro_svc.summary("role").total.calls == 1
        with pytest.raises(ReadOnlyWorkspace):
            ro_svc.set_limit("job", "J0001", 1)
    finally:
        ro.close()


# --- model-based property test -------------------------------------------------------------------------------

_ops = st.lists(
    st.one_of(
        st.tuples(st.just("charge"), st.one_of(st.none(), st.floats(0, 5, allow_nan=False))),
        st.tuples(st.just("set"), st.one_of(st.none(), st.floats(0, 20, allow_nan=False))),
        st.tuples(st.just("raise"), st.floats(0.01, 10, allow_nan=False)),
    ),
    max_size=12,
)


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ops=_ops)
def test_status_matches_naive_model(workspace: Workspace, ops: list[tuple[str, float | None]]) -> None:
    svc = BudgetService(workspace)
    job = f"J-{uuid.uuid4().hex[:8]}"
    spent = 0.0
    base: float | None = 50.0 / FX  # config default (CNY) in USD
    raised = 0.0
    for op, value in ops:
        if op == "charge":
            charge(svc, value, job_id=job)
            spent += value or 0.0
        elif op == "set":
            svc.set_limit("job", job, value, "USD")
            base, raised = value, 0.0
        else:
            assert value is not None
            svc.raise_limit("job", job, value, "USD")
            raised += value
    status = svc.status("job", job)
    assert status.spent_usd == pytest.approx(spent)
    limit = None if base is None else base + raised
    if limit is None:
        assert status.limit_usd is None and not status.exhausted
        svc.check("job", job)
    else:
        assert status.limit_usd == pytest.approx(limit)
        assert status.exhausted == (spent >= limit - 1e-12)
        if status.exhausted:
            with pytest.raises(BudgetExceeded):
                svc.check("job", job)
        else:
            svc.check("job", job)


# --- regressions (review round 2) ---------------------------------------------------------------------


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, -0.01, True])
def test_check_rejects_bad_estimates(workspace: Workspace, bad: float) -> None:
    svc = BudgetService(workspace)
    svc.set_limit("job", "J1", 1.0, "USD")
    with pytest.raises(InvalidBudgetAmount):
        svc.check("job", "J1", estimate_usd=bad)
    with pytest.raises(InvalidBudgetAmount):
        svc.check_call(CallAttribution(role="explorer", job_id="J1"), bad)
    # NaN used to pass every comparison; a real over-estimate still raises BudgetExceeded
    with pytest.raises(BudgetExceeded):
        svc.check("job", "J1", estimate_usd=2.0)
    svc.check("job", "J1", estimate_usd=0)
