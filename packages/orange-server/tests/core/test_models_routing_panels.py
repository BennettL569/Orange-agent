"""PUT /models/routing: panel validation (size, families), panel-role refusals, scoped fallbacks."""

from __future__ import annotations

from typing import Any

from orange_core.config import load_app_config

DS = "deepseek:deepseek-v4-pro"
GLM = "zai:glm-5.3"
CLAUDE = "anthropic:claude-opus-4-5-20251101"
PANEL = [DS, GLM, CLAUDE]


def _judge(routing: dict[str, Any]) -> dict[str, Any]:
    return next(r for r in routing["roles"] if r["role"] == "judge")


def test_panel_saved_as_given_at_app_and_project_scope(api: Any, ws_id: str, ow: Any) -> None:
    put = api.put("/api/models/routing", {"scope": "app", "roles": {}, "panels": {"judge": PANEL}})
    assert put.status_code == 200, put.text
    assert load_app_config().models.panels["judge"] == PANEL
    judge = _judge(put.json())
    assert judge["panel"]["app"] == PANEL and judge["from_panel"] is True
    assert judge["model"] == DS and judge["fallbacks"] == [GLM, CLAUDE]

    project_panel = ["moonshot:kimi-k3", "dashscope:qwen4-max", CLAUDE]
    put = api.put(
        "/api/models/routing",
        {"scope": "project", "workspace": ws_id, "roles": {}, "panels": {"judge": project_panel}},
    )
    assert put.status_code == 200, put.text
    assert ow.workspace.config.models.panels["judge"] == project_panel
    judge = _judge(put.json())
    assert judge["panel"]["project"] == project_panel and judge["source"] == "project"
    # the app panel is untouched
    assert load_app_config().models.panels["judge"] == PANEL


def test_panel_stored_as_typed_not_pinned_and_deduped(api: Any) -> None:
    # an alias is stored as the user gave it (pinning happens at run time); stripped, de-duplicated
    alias = "anthropic:claude-sonnet-4-5"
    put = api.put(
        "/api/models/routing",
        {"scope": "app", "roles": {}, "panels": {"judge": [f" {alias} ", alias, GLM, DS]}},
    )
    assert put.status_code == 200, put.text
    assert load_app_config().models.panels["judge"] == [alias, GLM, DS]


def test_panel_too_small_and_single_family_refused(api: Any, err: Any) -> None:
    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "panels": {"judge": [DS, GLM]}}),
        422,
        "models.panel_too_small",
    )
    err(
        api.put(
            "/api/models/routing",
            {
                "scope": "app",
                "roles": {},
                "panels": {"judge": [DS, "deepseek:deepseek-v4-flash", "dashscope:deepseek-v4-pro"]},
            },
        ),
        422,
        "models.panel_single_family",
    )
    # nothing was stored
    assert "judge" not in load_app_config().models.panels


def test_panel_role_single_model_and_fallbacks_refused(api: Any, err: Any) -> None:
    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {"judge": DS}}),
        422,
        "models.panel_role",
    )
    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "fallbacks": {"judge": [GLM]}}),
        422,
        "models.panel_role",
    )
    # clearing an old value stays allowed
    assert api.put("/api/models/routing", {"scope": "app", "roles": {"judge": None}}).status_code == 200
    assert api.put("/api/models/routing", {"scope": "app", "roles": {"judge": ""}}).status_code == 200
    assert (
        api.put(
            "/api/models/routing", {"scope": "app", "roles": {}, "fallbacks": {"judge": None}}
        ).status_code
        == 200
    )
    assert (
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "fallbacks": {"judge": []}}).status_code
        == 200
    )


def test_fallbacks_at_reports_each_scope(api: Any, ws_id: str) -> None:
    api.put(
        "/api/models/routing", {"scope": "app", "roles": {"explorer": DS}, "fallbacks": {"explorer": [GLM]}}
    )
    api.put(
        "/api/models/routing",
        {"scope": "project", "workspace": ws_id, "roles": {}, "fallbacks": {"explorer": [CLAUDE]}},
    )
    routing = api.get("/api/models/routing", params={"workspace": ws_id}).json()
    explorer = next(r for r in routing["roles"] if r["role"] == "explorer")
    assert explorer["fallbacks_at"] == {"app": [GLM], "project": [CLAUDE]}
    assert explorer["fallbacks"] == [CLAUDE] and explorer["fallback_source"] == "project"
    # without a workspace the project scope is null
    app_only = api.get("/api/models/routing").json()
    explorer = next(r for r in app_only["roles"] if r["role"] == "explorer")
    assert explorer["fallbacks_at"] == {"app": [GLM], "project": None}


def test_fallback_equal_to_primary_accepted(api: Any) -> None:
    put = api.put(
        "/api/models/routing",
        {"scope": "app", "roles": {"explorer": DS}, "fallbacks": {"explorer": [DS, GLM]}},
    )
    assert put.status_code == 200, put.text
    explorer = next(r for r in put.json()["roles"] if r["role"] == "explorer")
    assert explorer["fallbacks"] == [GLM]  # the resolver drops the one equal to the primary
    assert explorer["fallbacks_at"]["app"] == [DS, GLM]  # stored as given


def test_panel_for_non_panel_role_refused(api: Any, err: Any) -> None:
    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "panels": {"writer": PANEL}}),
        422,
        "models.not_panel",
    )
    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "panels": {"nosuchrole": PANEL}}),
        422,
        "models.role_unknown",
    )
    assert "writer" not in load_app_config().models.panels
    # clearing a non-panel name stays allowed (removes an old entry)
    assert (
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "panels": {"writer": None}}).status_code
        == 200
    )
    assert (
        api.put("/api/models/routing", {"scope": "app", "roles": {}, "panels": {"writer": []}}).status_code
        == 200
    )
