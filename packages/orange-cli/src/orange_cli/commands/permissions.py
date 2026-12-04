"""``orange permissions …`` (plan D1′): what the chat agent may do without asking.

* ``orange permissions show`` — the effective settings (``GET /permissions``) for the current project
  (``--app``: the machine-wide defaults only) and each tool's decision;
* ``orange permissions mode <default|accept_edits|read_only|bypass> [--app]``;
* ``orange permissions rule add <tool> <allow|ask|deny> [--resource PATTERN] [--app]`` and
  ``orange permissions rule remove <n> [--app]`` (``n`` as numbered by ``show``, within its level);
* ``orange permissions reviewer <user|auto_review> [--app]``.

Without ``--app`` the commands change the current project (``orange.toml``); outside a project they
change the app settings. Rules naming an unknown tool or group are refused by the server (422
``permissions.unknown_tool``).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    label,
    msg,
)

__all__ = ["permissions_app"]

permissions_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
rule_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
permissions_app.add_typer(rule_app, name="rule")


class Mode(StrEnum):
    default = "default"
    accept_edits = "accept_edits"
    read_only = "read_only"
    bypass = "bypass"


class Action(StrEnum):
    allow = "allow"
    ask = "ask"
    deny = "deny"


class Reviewer(StrEnum):
    user = "user"
    auto_review = "auto_review"


_STYLE = {"allow": "green", "ask": "yellow", "deny": "red"}


def _workspace(state: AppState, app_only: bool) -> str | None:
    if app_only or state.workspace(required=False) is None:
        return None
    return state.open_on_server()


def _decision(value: Any) -> Text:
    text = render.s(value)
    return Text(label(f"cli.permissions.decision.{text}", text), style=_STYLE.get(text, ""))


def _rule_target(tool: str) -> str:
    if tool == "*":
        return msg("cli.permissions.all_tools")
    if tool.startswith("group:"):
        return msg("cli.permissions.group", group=tool[6:])
    return tool


def _render(state: AppState, data: dict[str, Any]) -> None:
    effective = data.get("effective") or {}
    mode = render.s(effective.get("mode"))
    reviewer = render.s(effective.get("approvals_reviewer"))
    state.text(msg("cli.permissions.mode", mode=label(f"cli.permissions.mode.{mode}", mode)), style="bold")
    state.text(msg(f"cli.permissions.mode_help.{mode}"), style="dim")
    state.text(
        msg("cli.permissions.reviewer", reviewer=label(f"cli.permissions.reviewer.{reviewer}", reviewer))
    )
    if reviewer == "auto_review" and not data.get("reviewer_routed"):
        state.text(msg("cli.permissions.reviewer_not_routed"), style="yellow")
    for problem in data.get("problems") or []:
        state.text(msg("cli.permissions.problem", tool=render.s(problem)), style="bold red")
    # project settings the app's ceiling left out ([permissions] project_may_relax = false)
    ignored = [i for i in data.get("ignored_project_settings") or [] if isinstance(i, dict)]
    if ignored:
        state.text(msg("cli.permissions.ignored"), style="yellow")
        for item in ignored:
            kind = render.s(item.get("kind"))
            if kind == "rule" and isinstance(item.get("rule"), dict):
                rule = item["rule"]
                state.text(
                    f"  {_rule_target(render.s(rule.get('tool')))}  {render.s(rule.get('resource'))}  "
                    f"{_decision(rule.get('action')).plain}"
                )
            elif kind in ("mode", "approvals_reviewer"):
                value = render.s(item.get("value"))
                key = "mode" if kind == "mode" else "reviewer"
                text = label(f"cli.permissions.{key}.{value}", value)
                state.text("  " + msg(f"cli.permissions.{key}", **{key: text}))
    # Number all stored rules, including ignored ones, as 'rule remove N' does.
    rules = [
        {**rule, "level": level}
        for level in ("app", "project")
        for rule in (data.get(level) or {}).get("rules", [])
    ]
    if rules:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        for col in ("n", "level", "tool", "resource", "action"):
            table.add_column(msg(f"cli.permissions.col.{col}"))
        counters: dict[str, int] = {}
        for rule in rules:
            level = render.s(rule.get("level"))
            counters[level] = counters.get(level, 0) + 1
            table.add_row(
                str(counters[level]),
                label(f"cli.permissions.level.{level}", level),
                render.cell(_rule_target(render.s(rule.get("tool")))),
                render.cell(render.s(rule.get("resource"))),
                _decision(rule.get("action")),
            )
        state.print(table)
    else:
        state.text(msg("cli.permissions.no_rules"), style="dim")
    tools = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for col in ("tool", "group", "action_class", "decision"):
        tools.add_column(msg(f"cli.permissions.col.{col}"))
    for row in data.get("tools") or []:
        if not isinstance(row, dict):
            continue
        action = render.s(row.get("action"))
        tools.add_row(
            render.s(row.get("name")),
            render.s(row.get("group")),
            label(f"cli.permissions.action.{action}", action),
            _decision(row.get("decision")),
        )
    state.print(tools)


@permissions_app.command("show", cls=LocalizedCommand)
@cli_command
def permissions_show(ctx: typer.Context, app_only: Annotated[bool, typer.Option("--app")] = False) -> None:
    state = get_state(ctx)
    data = state.client().get_permissions(workspace=_workspace(state, app_only))
    state.result(data, lambda: _render(state, data))


def _patch(state: AppState, app_only: bool, section: dict[str, Any]) -> dict[str, Any]:
    client = state.client()
    workspace = _workspace(state, app_only)
    if workspace is None:
        client.patch_app_config({"permissions": section})
    else:
        client.patch_config(workspace, {"permissions": section})
    return client.get_permissions(workspace=workspace)


def _current_rules(state: AppState, app_only: bool) -> list[dict[str, Any]]:
    data = state.client().get_permissions(workspace=_workspace(state, app_only))
    level = data.get("app") if _workspace(state, app_only) is None else data.get("project")
    rules = (level or {}).get("rules") or []
    return [
        {"tool": r["tool"], "resource": r.get("resource", "*"), "action": r["action"]}
        for r in rules
        if isinstance(r, dict)
    ]


@permissions_app.command("mode", cls=LocalizedCommand)
@cli_command
def permissions_mode(
    ctx: typer.Context,
    mode: Annotated[Mode, typer.Argument()],
    app_only: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    data = _patch(state, app_only, {"mode": mode.value})
    state.result(data, lambda: _render(state, data))


@permissions_app.command("reviewer", cls=LocalizedCommand)
@cli_command
def permissions_reviewer(
    ctx: typer.Context,
    reviewer: Annotated[Reviewer, typer.Argument()],
    app_only: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    data = _patch(state, app_only, {"approvals_reviewer": reviewer.value})
    state.result(data, lambda: _render(state, data))


@rule_app.command("add", cls=LocalizedCommand)
@cli_command
def rule_add(
    ctx: typer.Context,
    tool: Annotated[str, typer.Argument()],
    action: Annotated[Action, typer.Argument()],
    resource: Annotated[str, typer.Option("--resource")] = "*",
    app_only: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    rules = _current_rules(state, app_only)
    rules.append({"tool": tool.strip(), "resource": resource.strip() or "*", "action": action.value})
    data = _patch(state, app_only, {"rules": rules})
    state.result(data, lambda: _render(state, data))


@rule_app.command("remove", cls=LocalizedCommand)
@cli_command
def rule_remove(
    ctx: typer.Context,
    number: Annotated[int, typer.Argument(min=1)],
    app_only: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    rules = _current_rules(state, app_only)
    if number > len(rules):
        raise CliError(
            "cli.permissions_no_such_rule",
            f"there is no rule {number} ({len(rules)} rules)",
            details={"n": number, "count": len(rules)},
        )
    del rules[number - 1]
    data = _patch(state, app_only, {"rules": rules})
    state.result(data, lambda: _render(state, data))
