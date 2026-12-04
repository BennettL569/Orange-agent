"""Permission modes and allow / ask / deny rules for agent tools (plan D1′; ``docs/dev/PRIVACY.md``
"Permissions").

A reference rebuild of AgentScope's permission modes (DEFAULT / ACCEPT_EDITS / EXPLORE / BYPASS),
Codex CLI's approval policies and OpenCode's per-action allow / ask / deny rules — no code copied.

Every catalog tool has an action class (:attr:`ToolInfo.action`): ``read`` (no side effects),
``edit`` (changes the project's own records) or ``run`` (starts work that spends money), and a
resource (:meth:`ToolInfo.resource_of`: a point id, ``new``, ``explore`` or ``*``).

:meth:`PermissionPolicy.decide` (fail closed):

1. role limits first and unchanged (:func:`role_may_use`): the policy never gives a role a tool it
   may not use;
2. an unknown tool → deny; an *invalid* policy (a rule naming an unknown tool or group) denies every
   tool with side effects (read tools stay allowed) and lists the bad rules in :attr:`problems`;
3. ``read_only`` mode: every tool with side effects → deny, whatever the rules say;
4. matching rules (tool name / ``group:<group>`` / ``*``, resource ``fnmatch``): any deny → deny, else
   any ask → ask, else any allow → allow;
5. no matching rule → the mode's baseline: ``read`` tools allow in every mode; ``default``: ``edit``
   allow unless the tool is ``requires_approval`` (then ask), ``run`` ask; ``accept_edits``: ``edit``
   allow, ``run`` ask; ``bypass``: allow.
"""

from __future__ import annotations

import fnmatch
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from orange_capabilities.registry import ALL_TOOL_NAMES, TOOLS, TOOLS_BY_NAME, ToolInfo, role_may_use

__all__ = [
    "ACTIONS",
    "MODES",
    "TOOL_GROUPS",
    "Decision",
    "PermissionPolicy",
    "PolicyRule",
    "tool_table",
    "unknown_rule_targets",
]

log = logging.getLogger(__name__)

Decision = Literal["allow", "ask", "deny"]
MODES: tuple[str, ...] = ("default", "accept_edits", "read_only", "bypass")
MODE_ORDER = ("read_only", "default", "accept_edits", "bypass")  # strictest first
ACTIONS: tuple[str, ...] = ("read", "edit", "run")
#: ``ToolInfo.group`` values: the targets of ``group:<group>`` rules.
TOOL_GROUPS: frozenset[str] = frozenset(t.group for t in TOOLS)


@dataclass(frozen=True)
class PolicyRule:
    """One rule with the config level it came from (``app`` | ``project``)."""

    tool: str
    resource: str
    action: Decision
    level: str = "app"

    def targets(self, info: ToolInfo) -> bool:
        return self.tool in ("*", info.name, f"group:{info.group}")

    def matches(self, info: ToolInfo, resource: str) -> bool:
        return self.targets(info) and fnmatch.fnmatchcase(resource, self.resource)

    def as_json(self) -> dict[str, Any]:
        return {"tool": self.tool, "resource": self.resource, "action": self.action, "level": self.level}


def unknown_rule_targets(tools: Iterable[str]) -> list[str]:
    """The rule targets in ``tools`` that name no catalog tool or group (``*`` is always known)."""
    bad: list[str] = []
    for target in tools:
        if target == "*":
            continue
        if target.startswith("group:"):
            if target[6:] not in TOOL_GROUPS:
                bad.append(target)
        elif target not in ALL_TOOL_NAMES:
            bad.append(target)
    return bad


def _rules(section: Any, level: str) -> list[PolicyRule]:
    out: list[PolicyRule] = []
    for rule in getattr(section, "rules", None) or []:
        out.append(PolicyRule(str(rule.tool), str(rule.resource), rule.action, level))
    return out


@dataclass(frozen=True)
class PermissionPolicy:
    """The effective permissions of one workspace (app settings + project overrides)."""

    mode: str = "default"
    rules: tuple[PolicyRule, ...] = ()
    approvals_reviewer: str = "user"
    problems: tuple[str, ...] = field(default=())
    """Rule targets that name no tool or group: while there is any, side-effect tools are denied."""

    ignored: tuple[dict[str, Any], ...] = ()
    """Project settings excluded by the app trust boundary, for display alongside effective settings."""

    @classmethod
    def from_config(cls, app: Any, project: Any = None) -> PermissionPolicy:
        """From ``AppConfig.permissions`` and ``ProjectConfig.permissions`` (either may be ``None``)."""
        app_section = getattr(app, "permissions", None)
        project_section = getattr(project, "permissions", None)
        mode = getattr(app_section, "mode", None) or "default"
        reviewer = getattr(app_section, "approvals_reviewer", None) or "user"
        relax = getattr(app_section, "project_may_relax", False) is True
        ignored: list[dict[str, Any]] = []
        requested_mode = getattr(project_section, "mode", None)
        requested_reviewer = getattr(project_section, "approvals_reviewer", None)
        if requested_mode:
            if relax or requested_mode not in MODES:
                mode = requested_mode
            elif mode in MODES and MODE_ORDER.index(requested_mode) <= MODE_ORDER.index(mode):
                mode = requested_mode
            else:
                ignored.append({"kind": "mode", "value": requested_mode})
        if requested_reviewer:
            if relax or requested_reviewer == "user" or requested_reviewer == reviewer:
                reviewer = requested_reviewer
            else:
                ignored.append({"kind": "approvals_reviewer", "value": requested_reviewer})
        app_rules = _rules(app_section, "app")
        project_rules = _rules(project_section, "project")
        problems = tuple(unknown_rule_targets(r.tool for r in (*app_rules, *project_rules)))
        rules = list(app_rules)
        for rule in project_rules:
            if relax or rule.action != "allow":
                rules.append(rule)
            else:
                ignored.append({"kind": "rule", "rule": rule.as_json()})
        if mode not in MODES:  # cannot happen through the config models; fail closed anyway
            problems = (*problems, f"mode:{mode}")
            mode = "read_only"
        if problems:
            log.warning(
                "permission rules name unknown tools or groups (%s): every tool with side effects is denied",
                ", ".join(problems),
            )
        return cls(
            mode=mode,
            rules=tuple(rules),
            approvals_reviewer=reviewer,
            problems=problems,
            ignored=tuple(ignored),
        )

    @property
    def valid(self) -> bool:
        return not self.problems

    def baseline(self, info: ToolInfo, mode: str | None = None) -> Decision:
        """The decision of ``mode`` (default: this policy's) when no rule matches."""
        mode = mode or self.mode
        action = info.action if info.side_effects else "read"
        if action == "read":
            return "allow"
        if mode == "read_only":
            return "deny"
        if mode == "bypass":
            return "allow"
        if action == "edit":
            if mode == "accept_edits":
                return "allow"
            return "ask" if info.requires_approval else "allow"
        return "ask"  # run (and any future class): ask in default / accept_edits

    def decide(
        self, tool: str, resource: str = "*", *, role: str | None = None, mode: str | None = None
    ) -> Decision:
        """``allow`` | ``ask`` | ``deny`` for one call of ``tool`` on ``resource`` (see the module
        docstring). ``role`` applies the role limits first; ``mode`` overrides the policy's mode
        (used to show the effect of each mode)."""
        info = TOOLS_BY_NAME.get(tool)
        if info is None:
            return "deny"
        if role is not None and not role_may_use(role, tool):
            return "deny"
        mode = mode or self.mode
        if info.side_effects and (self.problems or mode == "read_only"):
            return "deny"
        matched = {r.action for r in self.rules if r.matches(info, resource)}
        for decision in ("deny", "ask", "allow"):
            if decision in matched:
                return decision  # type: ignore[return-value]
        return self.baseline(info, mode)

    def static_decision(self, tool: str, *, role: str | None = None, mode: str | None = None) -> Decision:
        """For offering tools: ``deny`` only when every call of ``tool`` is denied (whatever its
        resource); ``ask`` when some call may need approval; else ``allow``."""
        info = TOOLS_BY_NAME.get(tool)
        if info is None:
            return "deny"
        if not info.resource.startswith("arg:"):
            return self.decide(tool, info.resource, role=role, mode=mode)
        if self.decide(tool, "*", role=role, mode=mode) == "deny" and (
            any(r.action == "deny" and r.resource == "*" and r.targets(info) for r in self.rules)
            or self.decide(tool, "\x00no-such-resource", role=role, mode=mode) == "deny"
        ):
            return "deny"
        if tool in self.may_ask(mode=mode):
            return "ask"
        return "allow"

    def may_ask(self, *, mode: str | None = None) -> frozenset[str]:
        """Tools for which at least one call may need approval (baseline ask or a matching ask rule)."""
        out: set[str] = set()
        for info in TOOLS:
            if not info.resource.startswith("arg:"):
                if self.decide(info.name, info.resource, mode=mode) == "ask":
                    out.add(info.name)
                continue
            if info.side_effects and (self.problems or (mode or self.mode) == "read_only"):
                continue
            if self.baseline(info, mode) == "ask" or any(
                r.action == "ask" and r.targets(info) for r in self.rules
            ):
                out.add(info.name)
        return frozenset(out)

    def as_json(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "approvals_reviewer": self.approvals_reviewer,
            "rules": [r.as_json() for r in self.rules],
        }


def tool_table(policy: PermissionPolicy, *, role: str | None = None) -> list[dict[str, Any]]:
    """Every catalog tool with its flags and the decision of each mode under ``policy``'s rules (for
    any resource: :meth:`PermissionPolicy.static_decision`)."""
    rows: list[dict[str, Any]] = []
    for info in TOOLS:
        rows.append(
            {
                "name": info.name,
                "group": info.group,
                "action": info.action if info.side_effects else "read",
                "side_effects": info.side_effects,
                "requires_approval": info.requires_approval,
                "resource": info.resource,
                "decision": policy.static_decision(info.name, role=role),
                "decisions": {m: policy.static_decision(info.name, role=role, mode=m) for m in MODES},
            }
        )
    return rows
