"""Questions (+ on_answer hook), config GET/PATCH, direction, venues and budget endpoints."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.questions import QuestionService


def _ask(ow: Any, text: str = "Which dataset?", **kwargs: Any) -> Any:
    kwargs.setdefault("category", "dataset")
    kwargs.setdefault("asked_by", "verifier")
    return QuestionService(ow.workspace).ask(text, "It decides the test.", **kwargs)


# --- questions --------------------------------------------------------------------------------
def test_list_and_answer_questions(api: Any, ws_id: str, ow: Any, state: Any, err: Any) -> None:
    calls: list[tuple[str, str, str | None]] = []
    state.on_answer = lambda wid, q: calls.append((wid, q.id, q.answer))
    q1 = _ask(ow, options=["CIFAR-10", "ImageNet"])
    _ask(ow, "Wording?", category="wording")
    listed = api.get(f"/api/workspaces/{ws_id}/questions").json()
    assert [q["id"] for q in listed["items"]] == ["Q0001", "Q0002"]
    assert listed["items"][0]["blocking"] is True
    assert listed["summary"] == {"open": 2, "open_blocking": 1, "answered": 0}

    answered = api.post(
        f"/api/workspaces/{ws_id}/questions/{q1.id}/answer", {"answer": "", "option_index": 1}
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["status"] == "answered"
    assert answered.json()["answer"] == "ImageNet"
    assert answered.json()["answered_by"] == "user"
    assert calls == [(ws_id, "Q0001", "ImageNet")]

    err(
        api.post(f"/api/workspaces/{ws_id}/questions/{q1.id}/answer", {"answer": "x"}),
        409,
        "question.not_open",
    )
    assert [q["id"] for q in api.get(f"/api/workspaces/{ws_id}/questions").json()["items"]] == ["Q0002"]
    assert [
        q["id"]
        for q in api.get(f"/api/workspaces/{ws_id}/questions", params={"status": "answered"}).json()["items"]
    ] == ["Q0001"]
    assert len(api.get(f"/api/workspaces/{ws_id}/questions", params={"status": "all"}).json()["items"]) == 2
    assert api.get(f"/api/workspaces/{ws_id}/questions/q1").json()["id"] == "Q0001"


async def _async_hook_target(store: list[str], qid: str) -> None:
    store.append(qid)


def test_async_answer_hook_and_failing_hook(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    seen: list[str] = []
    state.on_answer = lambda wid, q: _async_hook_target(seen, q.id)
    q = _ask(ow)
    assert api.post(f"/api/workspaces/{ws_id}/questions/{q.id}/answer", {"answer": "mine"}).status_code == 200
    assert seen == [q.id]

    def broken(wid: str, question: Any) -> None:
        raise RuntimeError("DBOS is down")

    state.on_answer = broken
    q2 = _ask(ow, "Another?")
    response = api.post(f"/api/workspaces/{ws_id}/questions/{q2.id}/answer", {"answer": "still answered"})
    assert response.status_code == 200
    assert response.json()["status"] == "answered"


def test_answer_errors(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    q = _ask(ow, options=["A", "B"])
    err(
        api.post(f"/api/workspaces/{ws_id}/questions/{q.id}/answer", {"answer": "", "option_index": 5}),
        422,
        "question.invalid_answer",
    )
    err(
        api.post(f"/api/workspaces/{ws_id}/questions/{q.id}/answer", {"answer": ""}),
        422,
        "question.invalid_answer",
    )
    err(
        api.post(f"/api/workspaces/{ws_id}/questions/Q0042/answer", {"answer": "x"}),
        404,
        "question.not_found",
    )
    err(api.get(f"/api/workspaces/{ws_id}/questions", params={"status": "weird"}), 422, "validation_failed")
    err(
        api.post(f"/api/workspaces/{ws_id}/questions/{q.id}/answer", {"answer": "A", "revision": 7}),
        409,
        "conflict",
    )


def test_answering_clears_needs_input(api: Any, ws_id: str, ow: Any) -> None:
    api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Needs data"}).json()
    q = _ask(ow, point_id=point["id"])
    assert api.get(f"/api/workspaces/{ws_id}/points/{point['id']}").json()["flags"]["needs_input"] is True
    rows = api.get(f"/api/workspaces/{ws_id}/points").json()["items"]
    assert rows[0]["needs_input"] is True
    api.post(f"/api/workspaces/{ws_id}/questions/{q.id}/answer", {"answer": "ImageNet"})
    assert api.get(f"/api/workspaces/{ws_id}/points/{point['id']}").json()["flags"]["needs_input"] is False


# --- config -----------------------------------------------------------------------------------
def test_get_and_patch_config(api: Any, ws_id: str, ow: Any) -> None:
    config = api.get(f"/api/workspaces/{ws_id}/config").json()
    assert config["schema_version"] == 1
    assert config["project"]["workspace_id"] == ws_id
    assert config["budget"]["currency"] == "CNY"
    patched = api.patch(
        f"/api/workspaces/{ws_id}/config",
        {
            "budget": {"currency": "USD", "project_limit": 25},
            "venues": {"targets": [{"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"}]},
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["budget"]["currency"] == "USD"
    assert body["budget"]["usd_to_cny"] == 7.2  # deep merge keeps siblings
    assert body["venues"]["targets"] == [{"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"}]
    assert ow.workspace.config.budget.project_limit == 25
    assert "project_limit = 25" in (ow.workspace.root / "orange.toml").read_text(encoding="utf-8")
    # null resets to the default
    reset = api.patch(f"/api/workspaces/{ws_id}/config", {"budget": {"project_limit": None}}).json()
    assert reset["budget"]["project_limit"] is None
    budget = api.get(f"/api/workspaces/{ws_id}/budget").json()
    assert budget["currency"] == "USD"


def test_patch_config_errors(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    err(api.patch(f"/api/workspaces/{ws_id}/config", {"budget": {"currency": "EUR"}}), 422, "config.invalid")
    err(api.patch(f"/api/workspaces/{ws_id}/config", {"schema_version": 2}), 422, "validation_failed")
    err(
        api.patch(f"/api/workspaces/{ws_id}/config", {"project": {"workspace_id": "x"}}),
        422,
        "validation_failed",
    )
    err(api.patch(f"/api/workspaces/{ws_id}/config", ["not", "an", "object"]), 422, "validation_failed")


def test_app_notifications_setting_is_patchable(api: Any, state: Any) -> None:
    from orange_core.config import load_app_config

    assert api.get("/api/config").json()["notifications"] == {"os": False}
    ok = api.patch("/api/config", {"notifications": {"os": True}})
    assert ok.status_code == 200, ok.text
    assert ok.json()["notifications"]["os"] is True
    assert load_app_config().notifications.os is True
    assert state.app_config.notifications.os is True
    # an unknown key under notifications is still refused
    assert api.patch("/api/config", {"notifications": {"sms": True}}).status_code == 422


def test_hand_edit_is_taken_in_before_a_patch(api: Any, ws_id: str, ow: Any) -> None:
    toml = ow.workspace.root / "orange.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("max_rounds = 10", "max_rounds = 12"), encoding="utf-8"
    )
    # the request takes the hand edit in first: the patch applies on top of it, nothing is lost
    ok = api.patch(f"/api/workspaces/{ws_id}/config", {"explore": {"top_k": 4}})
    assert ok.status_code == 200, ok.text
    assert ok.json()["explore"] == {**ok.json()["explore"], "max_rounds": 12, "top_k": 4}
    assert "max_rounds = 12" in toml.read_text(encoding="utf-8")
    # an explicit reload reports what this very request picked up by itself
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("max_rounds = 12", "max_rounds = 13"), encoding="utf-8"
    )
    reloaded = api.post(f"/api/workspaces/{ws_id}/config/reload")
    assert reloaded.status_code == 200
    assert reloaded.json()["changed"] == ["explore.max_rounds"]
    assert reloaded.json()["config"]["explore"]["max_rounds"] == 13
    assert api.post(f"/api/workspaces/{ws_id}/config/reload").json()["changed"] == []


def test_patch_config_conflict_after_hand_edit(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    toml = ow.workspace.root / "orange.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("max_rounds = 10", "max_rounds = 12"), encoding="utf-8"
    )
    # an edit that lands after the request's check (simulated: the check already saw this version)
    ow.workspace.mark_config_file_seen()
    err(api.patch(f"/api/workspaces/{ws_id}/config", {"explore": {"top_k": 4}}), 409, "config.conflict")
    reloaded = api.post(f"/api/workspaces/{ws_id}/config/reload")
    assert reloaded.status_code == 200
    assert "explore.max_rounds" in reloaded.json()["changed"]
    ok = api.patch(f"/api/workspaces/{ws_id}/config", {"explore": {"top_k": 4}}).json()
    assert ok["explore"] == {**ok["explore"], "max_rounds": 12, "top_k": 4}


# --- direction --------------------------------------------------------------------------------
def test_direction_get_put_and_conflict(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    view = api.get(f"/api/workspaces/{ws_id}/direction").json()
    assert view["revision"] == 0
    assert view["checklist"][0] == {
        "item": "domain",
        "present": True,
        "value": "structural mechanics",
        "evidence": "line 1",
    }
    assert view["subdirections"] == []
    put = api.put(f"/api/workspaces/{ws_id}/direction", {"text": "Neural operators", "revision": 0})
    assert put.status_code == 200, put.text
    assert put.json()["text"] == "Neural operators" and put.json()["revision"] == 1
    assert ow.direction.calls[0][1].kind == "user"
    e = err(api.put(f"/api/workspaces/{ws_id}/direction", {"text": "stale", "revision": 0}), 409, "conflict")
    assert e["details"]["revision"] == 1


def test_direction_subdirections(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    ow.direction.kind = "coarse"
    ow.direction.subdirections = [
        {"id": "s1", "title": "Operators", "compute_need": "1 GPU", "selected": False},
        {"id": "s2", "title": "PINNs", "selected": False},
    ]
    view = api.get(f"/api/workspaces/{ws_id}/direction").json()
    assert view["kind"] == "rough"
    assert view["subdirections"][0]["compute"] == "1 GPU"
    chosen = api.post(f"/api/workspaces/{ws_id}/direction/subdirections", {"selected": ["s2"], "revision": 0})
    assert chosen.status_code == 200, chosen.text
    assert [s["selected"] for s in chosen.json()["subdirections"]] == [False, True]
    err(
        api.post(f"/api/workspaces/{ws_id}/direction/subdirections", {"selected": [], "revision": 0}),
        409,
        "conflict",
    )


def test_direction_unavailable_without_engine(
    api: Any, ws_id: str, ow: Any, err: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(ow, "_direction", None)
    err(api.get(f"/api/workspaces/{ws_id}/direction"), 503, "server.feature_unavailable")


# --- venues & budget --------------------------------------------------------------------------
def test_venues(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    targets = [{"id": "neurips", "priority": "primary"}, {"id": "nope", "priority": "fallback"}]
    # the API refuses a new target that names no profile ...
    e = err(api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"targets": targets}}), 422, "venues.not_found")
    assert e["details"]["id"] == "nope"
    # ... but one already configured (e.g. a profile removed since) is listed, and kept on re-sends
    from orange_core.config import patch_config

    ow.workspace.save_config(patch_config(ow.workspace.config, {"venues": {"targets": targets}}))
    again = api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"targets": targets}})
    assert again.status_code == 200, again.text
    body = api.get(f"/api/workspaces/{ws_id}/venues").json()
    ids = {p["id"] for p in body["profiles"]}
    assert "venue/neurips" in ids and "tier/workshop-preprint" in ids
    neurips = next(p for p in body["profiles"] if p["id"] == "venue/neurips")
    assert neurips["kind"] == "venue" and neurips["system"] == "ccf" and neurips["tier"] == "A"
    assert body["targets"][0] == {
        "id": "neurips",
        "priority": "primary",
        "profile_id": "venue/neurips",
        "weight_profile": "top",
        "stale_fields": [],
        "low_confidence_only": False,
    }
    assert body["targets"][1]["profile_id"] is None
    assert neurips["schema_version"] == 1 and neurips["verified"] is True and neurips["imported_ranks"] == []
    assert {"ccf", "jcr", "sjr", "cssci"} <= {s["id"] for s in body["available_systems"]}
    zh = api.get(f"/api/workspaces/{ws_id}/venues", params={"locale": "zh-CN"}).json()
    workshop = next(p for p in zh["profiles"] if p["id"] == "tier/workshop-preprint")
    assert "研讨会" in workshop["name"]


def test_weight_profiles(ow: Any) -> None:
    from orange_core.explore.services import tier_weight_profile

    assert ow.profile_for("ccf-a-ai-ml-conf") == "top"
    assert ow.profile_for("tier/ccf-b-ai-ml-conf") == "standard"
    assert ow.profile_for("tier/ccf-c-ai-ml-conf") == "entry"
    assert ow.profile_for("tier/workshop-preprint") == "entry"
    assert ow.profile_for("unknown-target") == "standard"
    # regression: REST scoring used its own ladder mapping and disagreed with the engine (jobs) on
    # EI, PKU core and OpenAlex-listed targets; one mapping for every built-in profile now
    assert ow.profile_for("tier/ei-engineering-journal") == "entry"
    assert ow.profile_for("tier/pku-core-engineering") == "entry"
    profiles = ow.venues.list()
    assert len(profiles) >= 18
    for profile in profiles:
        assert ow.profile_for(profile.id) == tier_weight_profile(profile.systems, profile.id), profile.id


def test_rest_scoring_matches_the_engine(ow: Any) -> None:
    """The REST PointService and the jobs' ExploreServices weigh targets the same way."""
    from orange_core.config import AppConfig
    from orange_core.explore.services import build_services
    from orange_core.testing import FakeRuntime

    services = build_services(ow.workspace, runtime=FakeRuntime(), app_config=AppConfig(), secrets=None)
    for target in ("tier/ei-engineering-journal", "venue/jcp", "neurips", "tier/workshop-preprint"):
        assert ow.profile_for(target) == services.profile_for(target), target


def test_budget_and_raise(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    from orange_core.budget import ChargeData

    api.patch(f"/api/workspaces/{ws_id}/config", {"budget": {"project_limit": 10}})
    ow.budget.record_charge(
        ChargeData(role="explorer", cost_usd=0.5, point_id="P0001", stage="explore", model="a:b")
    )
    budget = api.get(f"/api/workspaces/{ws_id}/budget").json()
    assert budget["limit"] == 10
    assert budget["spent"] == pytest.approx(3.6)
    assert budget["by_role"] == {"explorer": pytest.approx(3.6)}
    assert budget["by_point"] == {"P0001": pytest.approx(3.6)}
    assert budget["by_stage"] == {"explore": pytest.approx(3.6)}
    raised = api.post(f"/api/workspaces/{ws_id}/budget/raise", {"amount": 5})
    assert raised.status_code == 200, raised.text
    assert raised.json()["limit"] == 15
    err(api.post(f"/api/workspaces/{ws_id}/budget/raise", {"amount": -1}), 422, "validation_failed")
    job = api.post(
        f"/api/workspaces/{ws_id}/budget/raise", {"amount": 2, "scope": "job", "scope_id": "J0001"}
    ).json()
    assert job["scope_status"]["scope"] == "job"


def test_budget_raise_refuses_raises_that_change_nothing(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    """Regression: a raise of an unlimited project was "accepted" with no effect, and a raise for a
    finished job suggested resuming a job that can never run again."""
    assert ow.workspace.config.budget.project_limit is None
    e = err(api.post(f"/api/workspaces/{ws_id}/budget/raise", {"amount": 20}), 409, "budget.no_limit")
    assert e["details"]["scope"] == "project"
    assert api.get(f"/api/workspaces/{ws_id}/budget").json()["limit"] is None
