"""The ``budget`` projection slice: reducers, tolerance, replay, idempotency, state.db rows."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from orange_core.budget import BudgetService, ChargeData
from orange_core.budget.events import EVENT_CHARGED, EVENT_LIMIT_SET, EVENT_RAISED, BudgetState
from orange_core.clock import frozen_clock
from orange_core.events import Actor, NewEvent, registered_slices
from orange_core.workspace import Workspace, open_workspace


def charge(**kw: object) -> ChargeData:
    base: dict[str, object] = {"role": "explorer", "model": "deepseek:deepseek-v4-pro", "cost_usd": 0.5}
    base.update(kw)
    return ChargeData.model_validate(base)


def test_slice_registered(workspace: Workspace) -> None:
    assert "budget" in registered_slices()
    assert isinstance(workspace.state.budget, BudgetState)


def test_charged_updates_totals(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.record_charge(
        charge(job_id="J0001", point_id="P0001", input_tokens=100, output_tokens=10, requests=2)
    )
    svc.record_charge(charge(job_id="J0001", cost_usd=None, input_tokens=5))
    svc.record_charge(charge(point_id="P0002", cost_usd=0.25, cost_estimated=True))
    st: BudgetState = workspace.state.budget
    assert len(st.charges) == 3
    assert st.project.calls == 3 and st.project.cost_usd == pytest.approx(0.75)
    assert st.project.unknown_cost_calls == 1
    assert st.project.estimated_usd == pytest.approx(0.25)
    assert st.project.input_tokens == 105 and st.project.requests == 2
    assert st.jobs["J0001"].calls == 2 and st.jobs["J0001"].cost_usd == pytest.approx(0.5)
    assert st.points["P0001"].cost_usd == pytest.approx(0.5)
    assert st.points["P0002"].cost_usd == pytest.approx(0.25)
    assert st.totals("job", "J9999").calls == 0


def test_charged_event_envelope(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    ev = svc.record_charge(charge(job_id="J0003", point_id="P0001", trace_id="t1"))
    assert ev.type == EVENT_CHARGED
    assert ev.subject == "J0003"
    assert ev.actor == Actor.agent("explorer")
    assert ev.data["cost_usd"] == 0.5 and ev.data["cost_estimated"] is False
    for key in (
        "role",
        "model",
        "prompt_ref",
        "point_id",
        "job_id",
        "stage",
        "input_tokens",
        "output_tokens",
    ):
        assert key in ev.data
    ev2 = svc.record_charge(charge(point_id="P0001"))
    assert ev2.subject == "P0001"
    ev3 = svc.record_charge(charge())
    assert ev3.subject is None


def test_idempotent_charges(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    a = svc.record_charge(charge(), idem="job:J1:step:3")
    b = svc.record_charge(charge(cost_usd=9.0), idem="job:J1:step:3")
    assert a.seq == b.seq
    assert workspace.state.budget.project.calls == 1
    assert workspace.state.budget.project.cost_usd == pytest.approx(0.5)


def test_limit_set_and_raised(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    ev = svc.set_limit("job", "J0001", 10, "CNY")
    assert ev.type == EVENT_LIMIT_SET and ev.subject == "J0001"
    assert ev.data == {"scope": "job", "id": "J0001", "amount": 10, "currency": "CNY"}
    svc.raise_limit("job", "J0001", 5)
    svc.raise_limit("job", "J0001", 1, "USD")
    entry = workspace.state.budget.limits[("job", "J0001")]
    assert entry.has_base and entry.base_amount == 10 and entry.raises == [(5, "CNY"), (1, "USD")]
    assert entry.revision == 3
    svc.set_limit("job", "J0001", 20)
    assert entry.raises == [] and entry.base_amount == 20
    # project ids are normalized
    pev = svc.set_limit("project", None, 100)
    assert pev.data["id"] == workspace.id and pev.subject == workspace.id
    assert ("project", "") in workspace.state.budget.limits
    raised = svc.raise_limit("project", "ignored", 3)
    assert raised.type == EVENT_RAISED
    assert workspace.state.budget.limits[("project", "")].raises == [(3, "CNY")]


@pytest.mark.parametrize(
    ("event_type", "data"),
    [
        (EVENT_CHARGED, {}),
        (EVENT_CHARGED, {"cost_usd": "lots", "input_tokens": -5, "requests": True}),
        (EVENT_CHARGED, {"cost_usd": float("nan")}),
        (EVENT_CHARGED, {"cost_usd": -1.0}),
        (EVENT_LIMIT_SET, {"scope": "galaxy", "id": "x", "amount": 1, "currency": "CNY"}),
        (EVENT_LIMIT_SET, {"scope": "job", "amount": 1, "currency": "CNY"}),  # job without id
        (EVENT_LIMIT_SET, {"scope": "job", "id": "J1", "amount": -1, "currency": "CNY"}),
        (EVENT_RAISED, {"scope": "job", "id": "J1", "amount": 0, "currency": "CNY"}),
        (EVENT_RAISED, {"scope": "job", "id": "J1", "amount": 1, "currency": "EUR"}),
    ],
)
def test_reducers_tolerate_malformed_events(
    workspace: Workspace, event_type: str, data: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The point of this test is malformed payloads the reducers must tolerate, so opt out of strict
    # payload validation (which would reject them at append before a reducer ever runs).
    monkeypatch.delenv("ORANGE_STRICT_EVENT_PAYLOADS", raising=False)
    # the fixture workspace runs with strict reducers: any reducer exception would fail here
    workspace.commit(NewEvent(type=event_type, actor=Actor.system(), data=data))
    st: BudgetState = workspace.state.budget
    if event_type == EVENT_CHARGED:
        assert st.project.calls == 1
        assert st.project.cost_usd == 0.0
        assert st.charges[0].role == "unknown" or st.charges[0].role
        assert st.charges[0].input_tokens == 0
    else:
        assert st.limits == {} or all(not v.has_base and not v.raises for v in st.limits.values())


def test_replay_after_reopen(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    with frozen_clock(datetime(2026, 11, 27, 12, tzinfo=UTC)):
        svc.record_charge(charge(job_id="J0001"))
        svc.set_limit("job", "J0001", 3)
        svc.raise_limit("job", "J0001", 2)
    root = workspace.root
    workspace.close()
    ws2 = open_workspace(root, register=False)
    try:
        st: BudgetState = ws2.state.budget
        assert st.project.cost_usd == pytest.approx(0.5)
        assert st.charges[0].day == "2026-11-27"
        assert st.limits[("job", "J0001")].raises == [(2, "CNY")]
        rows = {r["id"]: r for r in ws2.query_entities("budget")}
        assert rows["job:J0001"]["data"]["spent_usd"] == pytest.approx(0.5)
        assert rows["job:J0001"]["data"]["limit"] == {"amount": 3, "currency": "CNY"}
        assert rows["job:J0001"]["revision"] == 2
        assert rows["project"]["data"]["calls"] == 1
    finally:
        ws2.close()


def test_entity_rows_follow_commits(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    svc.record_charge(charge(point_id="P0004", cost_usd=1.0))
    rows = {r["id"]: r for r in workspace.query_entities("budget")}
    assert rows["point:P0004"]["data"]["spent_usd"] == pytest.approx(1.0)
    assert rows["point:P0004"]["data"]["scope"] == "point"
    svc.record_charge(charge(point_id="P0004", cost_usd=2.0))
    rows = {r["id"]: r for r in workspace.query_entities("budget")}
    assert rows["point:P0004"]["data"]["spent_usd"] == pytest.approx(3.0)


# --- regressions (review round 2) ---------------------------------------------------------------------


def test_raise_without_currency_uses_configured_currency(workspace: Workspace) -> None:
    """``budget.raised {scope, id, amount}`` (the brief's shape, no currency) must not be dropped."""
    svc = BudgetService(workspace)
    svc.set_limit("job", "J1", 1.0, "USD")
    workspace.commit(
        NewEvent(
            type=EVENT_RAISED,
            actor=Actor.user(),
            subject="J1",
            data={"scope": "job", "id": "J1", "amount": 5.0},
        )
    )
    entry = workspace.state.budget.limits[("job", "J1")]
    assert entry.raises == [(5.0, None)]
    status = svc.status("job", "J1")
    assert status.limit_usd == pytest.approx(1.0 + svc.to_usd(5.0))  # 5 in [budget] currency (CNY)
    assert status.limit_usd > 1.0
    # an explicit null currency is accepted as well
    workspace.commit(
        NewEvent(
            type=EVENT_RAISED,
            actor=Actor.user(),
            data={"scope": "job", "id": "J1", "amount": 2.0, "currency": None},
        )
    )
    assert svc.status("job", "J1").limit_usd == pytest.approx(1.0 + svc.to_usd(7.0))


def test_limit_set_without_currency_uses_configured_currency(workspace: Workspace) -> None:
    svc = BudgetService(workspace)
    workspace.commit(
        NewEvent(
            type=EVENT_LIMIT_SET, actor=Actor.user(), data={"scope": "point", "id": "P1", "amount": 72.0}
        )
    )
    status = svc.status("point", "P1")
    assert status.limit_source == "set"
    assert status.limit_usd == pytest.approx(svc.to_usd(72.0))
    rows = {r["id"]: r for r in workspace.query_entities("budget")}
    assert rows["point:P1"]["data"]["limit"] == {"amount": 72.0, "currency": None}


def test_charge_data_declares_pinning_fields() -> None:
    data = ChargeData(
        role="writer",
        model="anthropic:claude-sonnet-4-5-20250929",
        requested_model="anthropic:claude-sonnet-4-5",
        served_model="anthropic:claude-sonnet-4-5",
        model_pinning="resolved",
        model_release_date="2025-09-29",
    ).model_dump(mode="json")
    assert data["model_pinning"] == "resolved" and data["model_release_date"] == "2025-09-29"
    assert data["served_model"] == "anthropic:claude-sonnet-4-5"
