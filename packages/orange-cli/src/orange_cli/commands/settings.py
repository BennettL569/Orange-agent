"""Settings commands: ``model``, ``provider``, ``api``, ``kb``, ``skill``, ``budget``."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands.common import is_interactive, normalize_id, read_secret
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

__all__ = ["api_app", "budget_app", "kb_app", "model_app", "provider_app", "skill_app"]

model_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
provider_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
api_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
kb_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
skill_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
budget_app = typer.Typer(invoke_without_command=True, cls=LocalizedGroup)


class Scope(StrEnum):
    project = "project"
    user = "user"


class Region(StrEnum):
    cn = "cn"
    intl = "intl"


class Kind(StrEnum):
    openai_compatible = "openai-compatible"
    anthropic_compatible = "anthropic-compatible"
    gemini = "gemini"
    local = "local"


class BudgetBy(StrEnum):
    role = "role"
    stage = "stage"
    point = "point"
    model = "model"
    day = "day"


def _table(*columns: tuple[str, dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for title, opts in columns:
        table.add_column(title, **opts)
    return table


def _yes_no(value: Any) -> Text:
    return render.check_mark(bool(value))


def _scope_workspace(state: AppState, scope: Scope) -> str | None:
    """Server id of the workspace for project-scoped requests (opened on the server first)."""
    if scope is not Scope.project:
        return None
    state.require_workspace()
    return state.open_on_server()


# ============================================================================================
# models
# ============================================================================================


@model_app.command("list", cls=LocalizedCommand)
@cli_command
def model_list(
    ctx: typer.Context, provider: Annotated[str | None, typer.Option("--provider")] = None
) -> None:
    state = get_state(ctx)
    items = [m for m in state.client().list_models(provider) if isinstance(m, dict)]
    if provider:
        items = [
            m
            for m in items
            if m.get("provider") in (None, provider) or str(m.get("id", "")).startswith(provider + ":")
        ]

    def show() -> None:
        if not items:
            state.text(msg("cli.model.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.id"), {"overflow": "fold"}),
            (msg("cli.col.name"), {"overflow": "fold"}),
            (msg("cli.model.col.family"), {}),
            (msg("cli.model.col.context"), {"justify": "right"}),
            (msg("cli.model.col.protocol"), {}),
        )
        for m in items:
            ctx_window = m.get("context_window")
            table.add_row(
                render.cell(m.get("id")),
                render.cell(m.get("name")),
                render.cell(m.get("family")),
                f"{int(ctx_window):,}" if isinstance(ctx_window, (int, float)) else "—",
                render.cell(label(f"models.protocol.{m.get('protocol')}", render.s(m.get("protocol")))),
            )
        state.print(table)
        state.text(msg("cli.model.count", count=len(items)), style="dim")

    state.result({"items": items}, show)


def _routing_rows(routing: dict[str, Any]) -> list[dict[str, Any]]:
    roles = routing.get("roles")
    if isinstance(roles, dict):  # {role: model} shape
        return [{"role": k, "model": v} for k, v in roles.items()]
    return [r for r in roles if isinstance(r, dict)] if isinstance(roles, list) else []


def _render_routing(state: AppState, routing: dict[str, Any]) -> None:
    rows = _routing_rows(routing)
    table = _table(
        (msg("cli.model.col.role"), {}),
        (msg("cli.model.col.model"), {"overflow": "fold"}),
        (msg("cli.model.col.source"), {}),
        (msg("cli.model.col.fallbacks"), {"overflow": "fold"}),
    )
    for r in rows:
        model = r.get("model")
        source = r.get("source")
        fallbacks = r.get("fallbacks") if isinstance(r.get("fallbacks"), list) else []
        table.add_row(
            render.cell(render.role_label(r.get("role"))),
            Text(str(model), style="cyan") if model else Text(msg("models.source.unset"), style="dim"),
            render.cell(label(f"models.source.{source}", render.s(source))),
            render.cell(", ".join(map(str, fallbacks))),
        )
    state.print(table)


@model_app.command("set", cls=LocalizedCommand)
@cli_command
def model_set(
    ctx: typer.Context,
    role: Annotated[str, typer.Argument()],
    model: Annotated[str, typer.Argument()],
    app_scope: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    from orange_core.runtime_api import ModelRef

    state = get_state(ctx)
    try:
        ModelRef.parse(model)
    except ValueError as exc:
        raise CliError("cli.model.bad_ref", str(exc), details={"model": model}) from exc
    client = state.client()
    handle = state.workspace(required=False)
    scope = "app" if app_scope or handle is None else "project"
    workspace = state.open_on_server() if scope == "project" else None
    routing = client.put_routing(scope, {role: model}, workspace=workspace)

    def show() -> None:
        state.text(
            msg(
                "cli.model.set_done",
                role=render.role_label(role),
                model=model,
                scope=msg(f"cli.scope.{scope}"),
            ),
            style="green",
        )
        if scope == "app" and handle is None and not app_scope:
            state.text(msg("cli.model.app_scope_note"), style="dim")

    state.result(routing, show)


@model_app.command("routing", cls=LocalizedCommand)
@cli_command
def model_routing(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = state.open_on_server() if state.workspace(required=False) is not None else None
    routing = client.get_routing(workspace)
    state.result(routing, lambda: _render_routing(state, routing))


# ============================================================================================
# providers
# ============================================================================================


def _render_providers(state: AppState, items: list[dict[str, Any]]) -> None:
    table = _table(
        (msg("cli.col.id"), {}),
        (msg("cli.col.name"), {}),
        (msg("cli.provider.col.kind"), {}),
        (msg("cli.provider.col.region"), {}),
        (msg("cli.provider.col.key"), {}),
        (msg("cli.provider.col.enabled"), {"justify": "center"}),
    )
    for p in items:
        key = (
            Text(msg("models.status.key_present"), style="green")
            if p.get("key_present")
            else Text(msg("models.status.key_missing"), style="yellow")
        )
        table.add_row(
            render.cell(p.get("id")),
            render.cell(
                p.get("label")
                or label(f"models.provider.{p.get('preset') or p.get('id')}", render.s(p.get("id")))
            ),
            render.cell(label(f"models.kind.{p.get('kind')}", render.s(p.get("kind")))),
            render.cell(label(f"models.region.{p.get('region')}", render.s(p.get("region"))))
            if p.get("region")
            else "—",
            key,
            _yes_no(p.get("enabled", True)),
        )
    state.print(table)


@provider_app.command("list", cls=LocalizedCommand)
@cli_command
def provider_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    items = [p for p in state.client().list_providers() if isinstance(p, dict)]
    state.result(
        {"items": items},
        lambda: (
            _render_providers(state, items) if items else state.text(msg("cli.provider.none"), style="yellow")
        ),
    )


@provider_app.command("add", cls=LocalizedCommand)
@cli_command
def provider_add(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    preset: Annotated[str | None, typer.Option("--preset")] = None,
    kind: Annotated[Kind | None, typer.Option("--kind")] = None,
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    region: Annotated[Region | None, typer.Option("--region")] = None,
    name: Annotated[str | None, typer.Option("--label")] = None,
    key_stdin: Annotated[bool, typer.Option("--key-stdin")] = False,
) -> None:
    state = get_state(ctx)
    keyless = False
    resolved_kind = kind.value if kind else None
    if preset:
        from orange_core.models.presets import get_preset

        spec = get_preset(preset)  # raises PresetUnknown (models.preset_unknown)
        keyless = spec.keyless
        resolved_kind = resolved_kind or spec.kind
    if resolved_kind is None:
        raise CliError("cli.provider.kind_required", "give --preset or --kind")
    api_key = read_secret(
        state,
        from_stdin=key_stdin,
        prompt_key="cli.provider.key_prompt",
        ask=not keyless and is_interactive() and not state.json_output,
    )
    info = state.client().add_provider(
        provider_id,
        kind=resolved_kind,
        preset=preset,
        base_url=base_url,
        region=region.value if region else None,
        label=name,
        api_key=api_key,
    )

    def show() -> None:
        state.text(msg("cli.provider.added", id=provider_id), style="green")
        if not info.get("key_present") and not keyless:
            state.text(msg("cli.provider.key_hint", id=provider_id), style="dim")

    state.result(info, show)


@provider_app.command("key", cls=LocalizedCommand)
@cli_command
def provider_key(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    key_stdin: Annotated[bool, typer.Option("--key-stdin")] = False,
) -> None:
    state = get_state(ctx)
    api_key = read_secret(state, from_stdin=key_stdin, prompt_key="cli.provider.key_prompt")
    if not api_key:
        raise CliError("cli.key_empty", "no key given")
    info = state.client().set_provider_key(provider_id, api_key)
    del api_key
    state.result(info, lambda: state.text(msg("cli.provider.key_saved", id=provider_id), style="green"))


def _render_test(state: AppState, target: str, result: dict[str, Any]) -> None:
    if result.get("ok"):
        latency = result.get("latency_ms")
        text = msg(
            "cli.test.ok", id=target, latency=int(latency) if isinstance(latency, (int, float)) else "—"
        )
        state.text(text, style="green")
    else:
        code = result.get("code")
        detail = str(result.get("message") or "")
        if isinstance(code, str) and code:
            detail = label(f"errors.{code}", detail or code)
        state.text(msg("cli.test.failed", id=target, message=detail or "—"), style="bold red")


@provider_app.command("test", cls=LocalizedCommand)
@cli_command
def provider_test(ctx: typer.Context, provider_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    result = state.client().test_provider(provider_id)
    state.result(result, lambda: _render_test(state, provider_id, result))
    if not result.get("ok"):
        raise typer.Exit(1)


# ============================================================================================
# non-model APIs
# ============================================================================================


@api_app.command("list", cls=LocalizedCommand)
@cli_command
def api_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    items = [a for a in state.client().list_apis() if isinstance(a, dict)]

    def show() -> None:
        if not items:
            state.text(msg("cli.api.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.id"), {}),
            (msg("cli.api.col.kind"), {}),
            (msg("cli.provider.col.key"), {}),
            (msg("cli.api.col.mailto"), {}),
            (msg("cli.api.col.usage"), {"justify": "right"}),
            (msg("cli.provider.col.enabled"), {"justify": "center"}),
        )
        for a in items:
            usage = a.get("usage_today")
            limit = a.get("daily_limit")
            table.add_row(
                render.cell(a.get("id")),
                render.cell(a.get("kind")),
                Text(msg("models.status.key_present"), style="green")
                if a.get("key_present")
                else Text("—", style="dim"),
                render.cell(a.get("mailto")),
                render.cell(f"{usage}/{limit}" if usage is not None and limit else usage),
                _yes_no(a.get("enabled", True)),
            )
        state.print(table)

    state.result({"items": items}, show)


@api_app.command("add", cls=LocalizedCommand)
@cli_command
def api_add(
    ctx: typer.Context,
    api_id: Annotated[str, typer.Argument()],
    kind: Annotated[str, typer.Option("--kind")],
    key_stdin: Annotated[bool, typer.Option("--key-stdin")] = False,
    mailto: Annotated[str | None, typer.Option("--mailto")] = None,
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
) -> None:
    state = get_state(ctx)
    api_key = read_secret(state, from_stdin=key_stdin, prompt_key="cli.api.key_prompt", ask=False)
    info = state.client().save_api(api_id, kind, api_key=api_key, mailto=mailto, base_url=base_url)
    state.result(info, lambda: state.text(msg("cli.api.saved", id=api_id), style="green"))


@api_app.command("test", cls=LocalizedCommand)
@cli_command
def api_test(ctx: typer.Context, api_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    result = state.client().test_api(api_id)
    state.result(result, lambda: _render_test(state, api_id, result))
    if not result.get("ok"):
        raise typer.Exit(1)


# ============================================================================================
# knowledge packs & skills
# ============================================================================================


def _layer_label(value: Any) -> str:
    return label(f"cli.layer.{value}", render.s(value))


@kb_app.command("add", cls=LocalizedCommand)
@cli_command
def kb_add(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument()],
    scope: Annotated[Scope, typer.Option("--scope")] = Scope.project,
) -> None:
    state = get_state(ctx)
    source = path.expanduser().resolve()
    if not source.exists():
        raise CliError("cli.path_missing", f"{source} does not exist", details={"path": str(source)})
    client = state.client()
    result = client.add_kb(source, scope.value, workspace=_scope_workspace(state, scope))

    def show() -> None:
        state.text(msg("cli.kb.added", path=str(source), scope=_layer_label(scope.value)), style="green")
        state.text(msg("cli.kb.index_note"), style="dim")

    state.result(result, show)


@kb_app.command("list", cls=LocalizedCommand)
@cli_command
def kb_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = state.open_on_server() if state.workspace(required=False) is not None else None
    items = [i for i in client.list_kb(workspace) if isinstance(i, dict)]

    def show() -> None:
        if not items:
            state.text(msg("cli.kb.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.id"), {}),
            (msg("cli.col.name"), {"overflow": "fold"}),
            (msg("cli.col.layer"), {}),
            (msg("cli.kb.col.version"), {}),
            (msg("cli.kb.col.files"), {"justify": "right"}),
        )
        for item in items:
            manifest = item.get("manifest") if isinstance(item.get("manifest"), dict) else {}
            table.add_row(
                render.cell(item.get("id") or manifest.get("id")),
                render.cell(item.get("name") or item.get("title") or manifest.get("name")),
                render.cell(_layer_label(item.get("layer"))),
                render.cell(item.get("version") or manifest.get("version")),
                render.cell(item.get("files")),
            )
        state.print(table)

    state.result({"items": items}, show)


@skill_app.command("add", cls=LocalizedCommand)
@cli_command
def skill_add(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument()],
    scope: Annotated[Scope, typer.Option("--scope")] = Scope.project,
) -> None:
    state = get_state(ctx)
    source = path.expanduser().resolve()
    if not source.exists():
        raise CliError("cli.path_missing", f"{source} does not exist", details={"path": str(source)})
    client = state.client()
    result = client.add_skill(source, scope.value, workspace=_scope_workspace(state, scope))

    def show() -> None:
        name = result.get("name") if isinstance(result, dict) else None
        state.text(
            msg("cli.skill.added", name=str(name or source.name), scope=_layer_label(scope.value)),
            style="green",
        )
        if isinstance(result, dict) and result.get("requires_confirmation"):
            state.text(msg("cli.skill.scripts_note"), style="yellow")

    state.result(result, show)


@skill_app.command("list", cls=LocalizedCommand)
@cli_command
def skill_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = state.open_on_server() if state.workspace(required=False) is not None else None
    items = [i for i in client.list_skills(workspace) if isinstance(i, dict)]

    def show() -> None:
        if not items:
            state.text(msg("cli.skill.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.name"), {}),
            (msg("cli.col.layer"), {}),
            (msg("cli.skill.col.description"), {"overflow": "fold", "ratio": 3}),
            (msg("cli.skill.col.scripts"), {"justify": "center"}),
        )
        for item in items:
            table.add_row(
                render.cell(item.get("name") or item.get("id")),
                render.cell(_layer_label(item.get("layer"))),
                render.cell(item.get("description")),
                Text("!", style="yellow")
                if item.get("requires_confirmation") or item.get("has_scripts")
                else Text(""),
            )
        state.print(table)

    state.result({"items": items}, show)


# ============================================================================================
# budget
# ============================================================================================


def _breakdown(budget: dict[str, Any], by: str) -> list[tuple[str, float, int | None]] | None:
    """Rows ``(key, amount, calls)`` from ``by_<x>`` maps or a core ``summary`` block; ``None`` when
    the server did not send this breakdown at all (as opposed to an empty one)."""
    summary = budget.get("summary")
    if isinstance(summary, dict) and summary.get("by") == by and isinstance(summary.get("rows"), list):
        out = []
        for row in summary["rows"]:
            if isinstance(row, dict):
                amount = render.num(row.get("cost")) or 0.0
                calls = row.get("calls") if isinstance(row.get("calls"), int) else None
                out.append((str(row.get("key")) if row.get("key") is not None else "", amount, calls))
        return out
    mapping = budget.get(f"by_{by}")
    rows: list[tuple[str, float, int | None]]
    if isinstance(mapping, dict):  # {key: amount}
        rows = [(str(k), render.num(v) or 0.0, None) for k, v in mapping.items()]
    elif isinstance(mapping, list):  # [{key | day, cost | amount, calls?}]
        rows = []
        for row in mapping:
            if not isinstance(row, dict):
                continue
            key = row.get("key", row.get(by))
            amount = render.num(row.get("cost", row.get("amount"))) or 0.0
            calls = row.get("calls") if isinstance(row.get("calls"), int) else None
            rows.append(("" if key is None else str(key), amount, calls))
    else:
        return None
    if by == "day":
        return sorted(rows, key=lambda r: r[0])
    return sorted(rows, key=lambda r: -r[1])


#: Keys the server uses for spending that has no role / point / model / stage.
_UNATTRIBUTED_KEYS = frozenset({"None", "unattributed"})


def _key_label(by: str, key: str) -> str:
    if not key or key in _UNATTRIBUTED_KEYS:
        return msg("budget.key.none")
    if by == "role":
        return render.role_label(key)
    if by == "stage":
        return _stage_label(key)
    return key


def _stage_label(key: str) -> str:
    """Ledger stage (``score``, ``verify.complete_card`` …) → label; a dotted stage without its own
    label is shown as ``<label of the first part> · <rest>``."""
    whole = label(f"cli.budget.stage.{key}", "")
    if whole:
        return whole
    head, _, rest = key.partition(".")
    base = (
        label(f"cli.budget.stage.{head}", "")
        or label(f"points.stage.{head}", "")
        or label(f"explore.phase.{head}", "")
    )
    if not base:
        return key
    if not rest:
        return base
    tail = label(f"cli.budget.stage.{rest}", rest)
    return f"{base} · {tail}"


def _render_budget(state: AppState, budget: dict[str, Any], by: str) -> None:
    currency = str(budget.get("currency") or "CNY")
    spent = render.num(budget.get("spent")) or 0.0
    limit = render.num(budget.get("limit"))
    if limit is not None:
        line = Text(
            msg("budget.spent_of_limit", spent=round(spent, 2), limit=round(limit, 2), currency=currency)
            + "  "
        )
        line.append_text(render.bar(spent, maximum=limit or 1.0, width=20))
        if limit and spent >= limit:
            line.append("  " + msg("budget.status.exhausted"), style="bold red")
    else:
        line = Text(msg("budget.spent_no_limit", spent=round(spent, 2), currency=currency))
    state.print(line)
    rows = _breakdown(budget, by)
    state.print(Text(""))
    state.print(Text(msg(f"budget.by.{by}"), style="bold underline"))
    if rows is None and spent > 0:  # this server does not offer the breakdown (e.g. by day)
        state.text(msg("cli.budget.breakdown_unavailable"), style="dim")
        return
    if not rows:
        state.text(msg("cli.budget.no_spend"), style="dim")
        return
    has_calls = any(calls is not None for _, _, calls in rows)
    table = _table(
        (msg(f"budget.by.{by}"), {"overflow": "fold"}),
        (msg("cli.col.cost"), {"justify": "right"}),
        *([(msg("cli.budget.col.calls"), {"justify": "right"})] if has_calls else []),
    )
    for key, amount, calls in rows:
        cells: list[Any] = [render.cell(_key_label(by, key)), render.money(amount, currency)]
        if has_calls:
            cells.append(render.cell(calls))
        table.add_row(*cells)
    state.print(table)


@budget_app.callback(invoke_without_command=True)
@cli_command
def budget_show(
    ctx: typer.Context,
    by: Annotated[BudgetBy, typer.Option("--by")] = BudgetBy.role,
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    state = get_state(ctx)
    budget = state.ws_call(state.client().budget, by.value)
    state.result(budget, lambda: _render_budget(state, budget, by.value))


@budget_app.command("raise", cls=LocalizedCommand)
@cli_command
def budget_raise(
    ctx: typer.Context,
    amount: Annotated[float, typer.Argument(min=0.01)],
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
) -> None:
    state = get_state(ctx)
    job_id = normalize_id(job, "J") if job else None
    result = state.ws_call(state.client().raise_budget, amount, job_id=job_id)

    def show() -> None:
        currency = str(result.get("currency") or "") if isinstance(result, dict) else ""
        state.text(
            msg(
                "cli.budget.raised",
                amount=round(amount, 2),
                currency=currency,
                kind="job" if job_id else "project",
                id=job_id or "",
            ),
            style="green",
        )
        if job_id:
            state.text(msg("cli.budget.resume_hint", id=job_id), style="dim")

    state.result(result, show)
