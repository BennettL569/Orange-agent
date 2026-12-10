"""Permission modes and allow / ask / deny rules (``orange_capabilities.permissions``): exhaustive
decisions, role limits first, fail closed."""

from __future__ import annotations

from typing import Any

import pytest
from orange_capabilities.errors import ToolNotPermitted
from orange_capabilities.permissions import (
    MODES,
    TOOL_GROUPS,
    PermissionPolicy,
    tool_table,
    unknown_rule_targets,
)
from orange_capabilities.registry import TOOLS, TOOLS_BY_NAME, toolset, toolset_for_role
from orange_core.config import AppConfig, ProjectConfig
from orange_core.runtime_api import CallAttribution, ToolContext

EDIT_TOOLS = {"add_point", "update_point", "request_verification"}
RUN_TOOLS = {"start_exploration"}


def _policy(
    mode: str = "default", rules: list[dict[str, Any]] | None = None, project: dict[str, Any] | None = None
) -> PermissionPolicy:
    app = AppConfig.model_validate({"permissions": {"mode": mode, "rules": rules or []}})
    proj = ProjectConfig.model_validate({"permissions": project}) if project else None
    return PermissionPolicy.from_config(app, proj)


def test_every_tool_has_an_action_class_and_resource() -> None:
    for info in TOOLS:
        assert info.action in ("read", "edit", "run"), info.name
        assert info.resource, info.name
        assert (info.action == "read") == (not info.side_effects), info.name
    assert {t.name for t in TOOLS if t.action == "edit"} == EDIT_TOOLS
    assert {t.name for t in TOOLS if t.action == "run"} == RUN_TOOLS
    assert TOOLS_BY_NAME["update_point"].resource_of({"point_id": " P0007 "}) == "P0007"
    assert TOOLS_BY_NAME["add_point"].resource_of({}) == "new"
    assert TOOLS_BY_NAME["start_exploration"].resource_of({"hours": 2}) == "explore"
    assert TOOLS_BY_NAME["list_points"].resource_of({}) == "*"


EXPECTED = {
    # mode: (read, edit without approval flag, edit with approval flag, run)
    "default": ("allow", "allow", "ask", "ask"),
    "accept_edits": ("allow", "allow", "allow", "ask"),
    "read_only": ("allow", "deny", "deny", "deny"),
    "bypass": ("allow", "allow", "allow", "allow"),
}


@pytest.mark.parametrize("mode", MODES)
def test_mode_baselines(mode: str) -> None:
    policy = _policy(mode)
    read, edit, edit_approval, run = EXPECTED[mode]
    assert policy.decide("list_points") == read
    assert policy.decide("add_point", "new") == edit
    assert policy.decide("request_verification", "P0001") == edit
    assert policy.decide("update_point", "P0001") == edit_approval
    assert policy.decide("start_exploration", "explore") == run


def test_deny_beats_ask_beats_allow() -> None:
    rules = [
        {"tool": "update_point", "action": "allow"},
        {"tool": "group:points", "resource": "P0007", "action": "ask"},
        {"tool": "*", "resource": "P0007", "action": "deny"},
    ]
    policy = _policy("bypass", rules)
    assert policy.decide("update_point", "P0001") == "allow"
    assert policy.decide("update_point", "P0007") == "deny"
    assert policy.decide("get_point", "P0007") == "deny"  # rules may deny read tools too
    policy = _policy("bypass", rules[:2])
    assert policy.decide("update_point", "P0007") == "ask"
    assert policy.decide("request_verification", "P0007") == "ask"


def test_resource_patterns_groups_and_star() -> None:
    policy = _policy("default", [{"tool": "group:points", "resource": "P00[0-4]*", "action": "deny"}])
    assert policy.decide("request_verification", "P0042") == "deny"
    assert policy.decide("request_verification", "P0542") == "allow"
    assert policy.decide("start_exploration", "explore") == "ask"  # other group untouched
    policy = _policy("default", [{"tool": "*", "action": "allow"}])
    assert (
        policy.decide("update_point", "P0001") == "allow"
        and policy.decide("start_exploration", "explore") == "allow"
    )


def test_read_only_beats_allow_rules() -> None:
    policy = _policy("read_only", [{"tool": "*", "action": "allow"}])
    assert policy.decide("add_point", "new") == "deny"
    assert policy.decide("list_points") == "allow"


def test_project_overrides_mode_and_adds_rules() -> None:
    policy = _policy(
        "bypass",
        [{"tool": "add_point", "action": "ask"}],
        {
            "mode": "accept_edits",
            "rules": [{"tool": "update_point", "resource": "P0002", "action": "deny"}],
            "approvals_reviewer": "auto_review",
        },
    )
    assert policy.mode == "accept_edits" and policy.approvals_reviewer == "user"
    assert policy.ignored == ({"kind": "approvals_reviewer", "value": "auto_review"},)
    assert [r.level for r in policy.rules] == ["app", "project"]
    assert policy.decide("add_point", "new") == "ask"
    assert policy.decide("update_point", "P0002") == "deny"
    assert policy.decide("start_exploration", "explore") == "ask"
    inherit = PermissionPolicy.from_config(
        AppConfig.model_validate({"permissions": {"mode": "bypass"}}), ProjectConfig()
    )
    assert inherit.mode == "bypass" and inherit.approvals_reviewer == "user"


def test_role_limits_win() -> None:
    policy = _policy("bypass", [{"tool": "*", "action": "allow"}])
    assert policy.decide("add_point", "new", role="explorer") == "deny"  # a background role
    assert policy.decide("search_literature", role="literature_scout") == "allow"
    assert policy.decide("list_points", role="literature_scout") == "deny"  # not in its tool set
    assert policy.decide("add_point", "new", role="nobody") == "deny"
    assert policy.decide("add_point", "new", role="chat") == "allow"


def test_invalid_policy_fails_closed() -> None:
    policy = _policy(
        "bypass", [{"tool": "delete_everything", "action": "allow"}, {"tool": "group:nope", "action": "ask"}]
    )
    assert not policy.valid and set(policy.problems) == {"delete_everything", "group:nope"}
    for info in TOOLS:
        expected = "deny" if info.side_effects else "allow"
        assert policy.decide(info.name, "P0001") == expected, info.name
    assert unknown_rule_targets(["*", "group:points", "update_point", "rm"]) == ["rm"]
    assert "points" in TOOL_GROUPS


def test_unknown_tool_is_denied() -> None:
    assert _policy("bypass").decide("shell") == "deny"
    assert _policy("bypass").static_decision("shell") == "deny"


def test_static_decision_and_may_ask() -> None:
    policy = _policy("default", [{"tool": "request_verification", "resource": "P0001", "action": "deny"}])
    assert policy.static_decision("request_verification") == "allow"  # denied only for one point
    policy = _policy("default", [{"tool": "request_verification", "action": "deny"}])
    assert policy.static_decision("request_verification") == "deny"
    assert policy.may_ask() == {"update_point", "start_exploration"}
    assert _policy("bypass").may_ask() == frozenset()
    assert _policy("read_only").static_decision("add_point") == "deny"
    table = {row["name"]: row for row in tool_table(_policy("default"))}
    assert table["update_point"]["decisions"] == {
        "default": "ask",
        "accept_edits": "allow",
        "read_only": "deny",
        "bypass": "allow",
    }
    assert table["list_points"]["action"] == "read" and table["start_exploration"]["action"] == "run"


class _Points:
    def __init__(self) -> None:
        self.queued: list[str] = []

    def request_verification(self, pid: str, *, actor: Any = None) -> Any:
        self.queued.append(pid)
        raise RuntimeError("stop here")  # enough: the guard let the call through


class _Services:
    def __init__(self) -> None:
        self.points = _Points()


def test_toolset_offers_and_guards_per_call() -> None:
    services = _Services()
    policy = _policy("default", [{"tool": "request_verification", "resource": "P0007", "action": "deny"}])
    specs = {s.name: s for s in toolset(services, policy=policy, names=["request_verification", "add_point"])}
    assert set(specs) == {"request_verification", "add_point"}
    ctx = ToolContext(attribution=CallAttribution(role="chat"), services=services)
    with pytest.raises(ToolNotPermitted) as denied:
        specs["request_verification"].func(ctx, point_id="P0007")
    assert denied.value.details["reason"] == "policy" and denied.value.details["resource"] == "P0007"
    assert services.points.queued == []  # never ran
    with pytest.raises(AttributeError):  # past the guard: the fake service has no ``get``
        specs["request_verification"].func(ctx, "P0001")  # positional arguments are bound too
    # a tool denied for every resource is not offered at all
    policy = _policy("default", [{"tool": "add_point", "action": "deny"}])
    assert "add_point" not in {s.name for s in toolset(services, policy=policy, names=["add_point"])}
    # read_only: no side-effect tool is offered to the chat
    names = {s.name for s in toolset_for_role(services, "chat", policy=_policy("read_only"))}
    assert names and not names & (EDIT_TOOLS | RUN_TOOLS)


def test_per_call_approval_predicate() -> None:
    services = _Services()
    policy = _policy("bypass", [{"tool": "request_verification", "resource": "P0009", "action": "ask"}])
    [spec] = toolset(services, policy=policy, names=["request_verification"])
    assert spec.approval is not None and not spec.requires_approval
    assert spec.approval({"point_id": "P0009"}) is True
    assert spec.approval({"point_id": "P0001"}) is False
    [plain] = toolset(services, policy=_policy("bypass"), names=["request_verification"])
    assert plain.approval is None
    [update] = toolset(services, names=["update_point"])  # no policy: the static flag as before
    assert update.requires_approval and update.approval is None


@pytest.mark.parametrize(
    ("tool", "resource", "action"),
    [
        ("start_exploration", "explore", "deny"),
        ("start_exploration", "explore", "allow"),
        ("add_point", "new", "deny"),
        ("add_point", "new", "ask"),
    ],
)
def test_constant_resources_agree_on_offering_and_decision(tool: str, resource: str, action: str) -> None:
    policy = _policy(
        rules=[
            {"tool": tool, "resource": resource, "action": action},
            {"tool": tool, "resource": "other", "action": "ask"},
        ]
    )
    assert policy.decide(tool, resource) == policy.static_decision(tool) == action
    assert (tool in policy.may_ask()) == (action == "ask")
    offered = toolset(_Services(), names=[tool], policy=policy, role="chat", available_only=False)
    assert (tool in {s.name for s in offered}) == (action != "deny")
    assert next(t for t in tool_table(policy) if t["name"] == tool)["decision"] == action


@pytest.mark.parametrize(("app_mode", "project_mode"), [("default", "accept_edits"), ("read_only", "bypass")])
@pytest.mark.parametrize("relax", [True, False])
def test_app_trust_boundary(app_mode: str, project_mode: str, relax: bool) -> None:
    app = AppConfig.model_validate({"permissions": {"mode": app_mode, "project_may_relax": relax}})
    project = ProjectConfig.model_validate(
        {
            "permissions": {
                "mode": project_mode,
                "approvals_reviewer": "auto_review",
                "rules": [
                    {"tool": "*", "action": "allow"},
                    {"tool": "add_point", "action": "ask"},
                    {"tool": "get_point", "action": "deny"},
                ],
            }
        }
    )
    policy = PermissionPolicy.from_config(app, project)
    assert policy.mode == (project_mode if relax else app_mode)
    assert policy.approvals_reviewer == ("auto_review" if relax else "user")
    assert [r.action for r in policy.rules] == (["allow"] if relax else []) + ["ask", "deny"]
    assert [r["kind"] for r in policy.ignored] == ([] if relax else ["mode", "approvals_reviewer", "rule"])
    app.permissions.approvals_reviewer = "auto_review"
    project.permissions.approvals_reviewer = "user"
    assert PermissionPolicy.from_config(app, project).approvals_reviewer == "user"
