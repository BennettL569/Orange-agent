"""Settings commands: ``model``, ``provider``, ``api``, ``kb``, ``skill``, ``budget``."""

from __future__ import annotations

import math
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands.common import confirm, is_interactive, normalize_id, read_secret
from orange_cli.sdk import OrangeApiError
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


class Currency(StrEnum):
    usd = "USD"
    cny = "CNY"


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
            if m.get("component"):  # Orange's own local model (provider "local"), run by a component
                where = (
                    Text(msg("cli.model.local_installed"), style="green")
                    if m.get("installed")
                    else Text(msg("cli.model.local_missing", component=render.s(m.get("component"))), style="yellow")
                )
            else:
                where = render.cell(label(f"models.protocol.{m.get('protocol')}", render.s(m.get("protocol"))))
            table.add_row(
                render.cell(m.get("id")),
                render.cell(m.get("name")),
                render.cell(m.get("family")),
                f"{int(ctx_window):,}" if isinstance(ctx_window, (int, float)) else "—",
                where,
            )
        state.print(table)
        state.text(msg("cli.model.count", count=len(items)), style="dim")
        if any(m.get("component") and not m.get("installed") for m in items):
            state.text(msg("cli.model.local_hint"), style="dim")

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


def _warning_values(details: Any) -> dict[str, Any]:
    """ICU values from a routing warning's ``details`` (primitives; lists joined)."""
    out: dict[str, Any] = {}
    if isinstance(details, dict):
        for k, v in details.items():
            if isinstance(v, (str, int, float, bool)):
                out[k] = v
            elif isinstance(v, list):
                out[k] = ", ".join(str(x) for x in v if isinstance(x, (str, int, float)))
    return out


def _print_routing_warnings(
    state: AppState, routing: dict[str, Any], *, only_role: str | None = None
) -> None:
    """Per-role routing notes (``models.pin.*`` / ``models.warning.*`` / ``errors.models.*``), localized.

    ``models.pin.exact`` is not a note worth showing; ``models.pin.resolved`` is informational (dim),
    everything else a warning (yellow). Equal notes across roles are printed once, naming the roles."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for r in _routing_rows(routing):
        role = r.get("role")
        if only_role is not None and role != only_role:
            continue
        role_name = render.role_label(role)
        warnings = r.get("warnings") if isinstance(r.get("warnings"), list) else []
        for w in warnings:
            if not isinstance(w, dict):
                continue
            code = w.get("code")
            if not isinstance(code, str) or code == "models.pin.exact":
                continue
            text = label(code, code, **_warning_values(w.get("details")))
            style = "dim" if code == "models.pin.resolved" else "yellow"
            roles = grouped.setdefault((style, text), [])
            if role_name not in roles:
                roles.append(role_name)
    for (style, text), roles in grouped.items():
        state.text(f"{', '.join(roles)}: {text}", style=style)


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
        _print_routing_warnings(state, routing, only_role=role)

    state.result(routing, show)


def _model_scope(state: AppState, app_scope: bool) -> tuple[str, str | None, Any]:
    """``(scope, workspace, handle)`` exactly as ``model set``: project inside a workspace, else app."""
    handle = state.workspace(required=False)
    scope = "app" if app_scope or handle is None else "project"
    workspace = state.open_on_server() if scope == "project" else None
    return scope, workspace, handle


def _check_refs(role: str, models: list[str]) -> None:
    from orange_core.runtime_api import ModelRef

    for model in models:
        try:
            ModelRef.parse(model)
        except ValueError as exc:
            raise CliError("cli.model.bad_ref", str(exc), details={"model": model}) from exc


@model_app.command("panel", cls=LocalizedCommand)
@cli_command
def model_panel(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Argument(metavar="[NAME]")] = None,
    models: Annotated[list[str] | None, typer.Argument(metavar="MODEL...")] = None,
    clear: Annotated[bool, typer.Option("--clear")] = False,
    app_scope: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    members = list(models or [])
    panel = name or "judge"
    if name is not None and ":" in name:  # first argument is a model: NAME defaults to judge
        members.insert(0, name)
        panel = "judge"
    if clear and members:
        raise CliError("cli.model.panel_clear_with_models", "give models or --clear, not both", exit_code=2)
    if not clear and not members:
        raise CliError("cli.model.panel_nothing", "give panel models or --clear", exit_code=2)
    _check_refs(panel, members)
    scope, workspace, handle = _model_scope(state, app_scope)
    routing = state.client().put_routing(
        scope, {}, workspace=workspace, panels={panel: None if clear else members}
    )

    def show() -> None:
        key = "cli.model.panel_cleared" if clear else "cli.model.panel_done"
        state.text(msg(key, role=render.role_label(panel), scope=msg(f"cli.scope.{scope}")), style="green")
        if scope == "app" and handle is None and not app_scope:
            state.text(msg("cli.model.app_scope_note"), style="dim")
        row = next((r for r in _routing_rows(routing) if r.get("role") == panel), None)
        if row is not None:
            effective = ([row["model"]] if row.get("model") else []) + (
                row.get("fallbacks") if isinstance(row.get("fallbacks"), list) else []
            )
            state.text(
                msg(
                    "cli.model.panel_row",
                    members=", ".join(map(str, effective)) or "—",
                    source=label(f"models.source.{row.get('source')}", render.s(row.get("source"))),
                ),
                style="dim",
            )
        _print_routing_warnings(state, routing, only_role=panel)

    state.result(routing, show)


@model_app.command("fallbacks", cls=LocalizedCommand)
@cli_command
def model_fallbacks(
    ctx: typer.Context,
    role: Annotated[str, typer.Argument()],
    models: Annotated[list[str] | None, typer.Argument(metavar="MODEL...")] = None,
    clear: Annotated[bool, typer.Option("--clear")] = False,
    app_scope: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    members = list(models or [])
    if clear and members:
        raise CliError(
            "cli.model.fallbacks_clear_with_models", "give models or --clear, not both", exit_code=2
        )
    if not clear and not members:
        raise CliError("cli.model.fallbacks_nothing", "give fallback models or --clear", exit_code=2)
    _check_refs(role, members)
    scope, workspace, handle = _model_scope(state, app_scope)
    routing = state.client().put_routing(
        scope, {}, workspace=workspace, fallbacks={role: None if clear else members}
    )

    def show() -> None:
        if clear:
            state.text(
                msg(
                    "cli.model.fallbacks_cleared",
                    role=render.role_label(role),
                    scope=msg(f"cli.scope.{scope}"),
                ),
                style="green",
            )
        else:
            state.text(
                msg(
                    "cli.model.fallbacks_done",
                    role=render.role_label(role),
                    models=", ".join(members),
                    scope=msg(f"cli.scope.{scope}"),
                ),
                style="green",
            )
        if scope == "app" and handle is None and not app_scope:
            state.text(msg("cli.model.app_scope_note"), style="dim")
        _print_routing_warnings(state, routing, only_role=role)

    state.result(routing, show)


@model_app.command("routing", cls=LocalizedCommand)
@cli_command
def model_routing(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = state.open_on_server() if state.workspace(required=False) is not None else None
    routing = client.get_routing(workspace)

    def show() -> None:
        _render_routing(state, routing)
        _print_routing_warnings(state, routing)

    state.result(routing, show)


# ============================================================================================
# providers
# ============================================================================================


def _where(p: dict[str, Any]) -> Text:
    """Data-flow column: this computer / your server <host> / the vendor's region."""
    locality = p.get("locality")
    if locality == "this_machine":
        return Text(msg("models.locality.this_machine"), style="green")
    if locality == "own_server":
        return Text(msg("models.locality.own_server", host=render.s(p.get("server_host"))), style="green")
    if (p.get("kind") == "local" and p.get("base_url")) or p.get("can_self_host"):
        return Text(msg("models.locality.network_unflagged"), style="yellow")
    if p.get("region"):
        return render.cell(label(f"models.region.{p.get('region')}", render.s(p.get("region"))))
    return Text("—")


def _zdr(p: dict[str, Any]) -> Text:
    """Zero-data-retention column (``[privacy] zdr_only``): local, marked by you, or no."""
    if p.get("local"):
        return Text(msg("cli.provider.zdr.local"), style="green")
    if p.get("zero_data_retention"):
        return Text(msg("cli.provider.zdr.attested"), style="green")
    return Text(msg("cli.provider.zdr.no"), style="dim")


def _training_use_label(policy: dict[str, Any]) -> str:
    """Localized training-use label, distinguishing unchecked ``unknown`` from checked-but-unstated."""
    use = policy.get("training_use")
    if use == "unknown" and policy.get("checked_at"):
        return msg("models.training_use.not_stated")
    return label(f"models.training_use.{use}", render.s(use))


def _training(p: dict[str, Any]) -> Text:
    """Training-use column: the vendor's statement, a short local note, or ``—`` without a policy.

    A ``local_inference`` policy counts only while the provider is still local; once it points
    elsewhere it is treated as no policy (the web's ``ProviderDataPolicyNote`` rule)."""
    policy = p.get("data_policy")
    if not isinstance(policy, dict):
        return Text("—", style="dim")
    if policy.get("basis") == "local_inference":
        if p.get("local"):
            return Text(msg("models.data_policy.local_short"), style="green")
        return Text("—", style="dim")
    return render.cell(_training_use_label(policy))


def _policy_line(p: dict[str, Any]) -> str | None:
    """One ``--policy`` line: training use, retention, and the source check (or the local statement)."""
    policy = p.get("data_policy")
    if not isinstance(policy, dict):
        return None
    if policy.get("basis") == "local_inference":
        if not p.get("local"):
            return None  # no longer local: no policy to state
        return msg("models.data_policy.local_inference")
    parts = [_training_use_label(policy)]
    if policy.get("retention"):
        parts.append(msg("models.data_policy.retention_stated"))
    source = policy.get("source_url")
    if source:
        if policy.get("checked_at"):
            parts.append(msg("models.data_policy.checked", date=policy["checked_at"], source=source))
        else:
            parts.append(msg("models.data_policy.unchecked", source=source))
    return "; ".join(parts)


def _render_providers(state: AppState, items: list[dict[str, Any]], *, policy: bool = False) -> None:
    table = _table(
        (msg("cli.col.id"), {"overflow": "fold"}),
        (msg("cli.col.name"), {"overflow": "fold"}),
        (msg("cli.provider.col.kind"), {"no_wrap": True}),
        (msg("cli.provider.col.region"), {"no_wrap": True}),
        (msg("cli.provider.col.training"), {"overflow": "fold"}),
        (msg("cli.provider.col.key"), {"no_wrap": True}),
        (msg("cli.provider.col.zdr"), {"justify": "center", "no_wrap": True}),
        (msg("cli.provider.col.enabled"), {"justify": "center", "no_wrap": True}),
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
            _where(p),
            _training(p),
            key,
            _zdr(p),
            _yes_no(p.get("enabled", True)),
        )
    state.print(table)
    for p in items:  # a self-hosted flag that does not count, and why
        issue = p.get("self_hosted_issue")
        if isinstance(issue, str) and issue:
            note = label(f"models.self_hosted_issue.{issue}", issue)
            state.text(f"{render.s(p.get('id'))}: {note}", style="yellow")
    if policy:
        for p in items:
            line = _policy_line(p)
            if line:
                state.text(f"{render.s(p.get('id'))}: {line}", style="dim")


@provider_app.command("list", cls=LocalizedCommand)
@cli_command
def provider_list(
    ctx: typer.Context,
    policy: Annotated[bool, typer.Option("--policy")] = False,
) -> None:
    state = get_state(ctx)
    items = [p for p in state.client().list_providers() if isinstance(p, dict)]
    state.result(
        {"items": items},
        lambda: (
            _render_providers(state, items, policy=policy)
            if items
            else state.text(msg("cli.provider.none"), style="yellow")
        ),
    )


def _check_multiplier(value: float | None) -> None:
    if value is not None and not 0 <= value <= 1000:
        raise CliError("cli.provider.multiplier_invalid")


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
    self_hosted: Annotated[bool, typer.Option("--self-hosted")] = False,
    price_multiplier: Annotated[float | None, typer.Option("--price-multiplier")] = None,
) -> None:
    from orange_core.models.presets import get_preset, load_presets

    state = get_state(ctx)
    _check_multiplier(price_multiplier)
    if not preset and provider_id in load_presets():
        preset = provider_id
    keyless = False
    resolved_kind = kind.value if kind else None
    if preset:
        spec = get_preset(preset)  # raises PresetUnknown (models.preset_unknown)
        keyless = spec.keyless
        resolved_kind = resolved_kind or spec.kind
    elif base_url:
        resolved_kind = resolved_kind or Kind.openai_compatible.value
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
        self_hosted=self_hosted,
        price_multiplier=price_multiplier,
    )

    def show() -> None:
        state.text(msg("cli.provider.added", id=provider_id), style="green")
        if info.get("locality") == "own_server":
            state.text(msg("cli.provider.own_server", host=render.s(info.get("server_host"))), style="dim")
        if not info.get("key_present") and not keyless:
            state.text(msg("cli.provider.key_hint", id=provider_id), style="dim")
        state.text(msg("cli.provider.next", id=provider_id), style="dim")

    state.result(info, show)


@provider_app.command("edit", cls=LocalizedCommand)
@cli_command
def provider_edit(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    name: Annotated[str | None, typer.Option("--label")] = None,
    kind: Annotated[Kind | None, typer.Option("--kind")] = None,
    region: Annotated[Region | None, typer.Option("--region")] = None,
    price_multiplier: Annotated[float | None, typer.Option("--price-multiplier")] = None,
) -> None:
    state = get_state(ctx)
    _check_multiplier(price_multiplier)
    changes = {
        "base_url": base_url, "label": name, "kind": kind, "region": region,
        "price_multiplier": price_multiplier,
    }
    patch = {k: v for k, v in changes.items() if v is not None}
    if not patch:
        raise CliError("cli.provider.edit_empty")
    info = state.client().edit_provider(provider_id, patch)
    state.result(info, lambda: state.text(msg("cli.provider.edited", id=provider_id), style="green"))


@provider_app.command("remove", cls=LocalizedCommand)
@cli_command
def provider_remove(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = state.open_on_server() if state.workspace(required=False) is not None else None
    usage = client.provider_usage(provider_id, workspace)
    for scope in ("app", "project"):
        if roles := usage.get(scope):
            state.text(msg(f"cli.provider.usage.{scope}", roles=", ".join(roles)), style="yellow")
    confirm(state, msg("cli.provider.confirm_remove", id=provider_id), yes=yes)
    client.remove_provider(provider_id)
    state.result(
        {"removed": provider_id, "usage": usage},
        lambda: state.text(msg("cli.provider.removed", id=provider_id), style="green"),
    )


@provider_app.command("models", cls=LocalizedCommand)
@cli_command
def provider_models(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
) -> None:
    state = get_state(ctx)
    data = state.client().provider_models(provider_id, refresh)

    def show() -> None:
        table = _table(
            (msg("cli.provider.col.model"), {"overflow": "fold"}),
            (msg("cli.model.col.family"), {}),
            (msg("cli.provider.col.price"), {"justify": "right"}),
            (msg("cli.provider.col.cache_read"), {"justify": "right"}),
            (msg("cli.provider.col.source"), {}),
        )
        for item in data["items"]:
            price = item["price"]
            amounts = " / ".join("—" if price[k] is None else f"{price[k]:g}" for k in ("input", "output"))
            cache_read = "—" if price.get("cache_read") is None else f"{price['cache_read']:g}"
            table.add_row(
                render.cell(item["model"]), render.cell(item.get("family")), amounts, cache_read,
                render.cell(msg(f"cli.provider.source.{price['source']}")),
            )
        if data["items"]:
            state.print(table)
        state.text(msg("cli.model.count", count=len(data["items"])))
        if data.get("stale"):
            state.text(msg("cli.provider.refresh_hint", id=provider_id), style="yellow")

    state.result(data, show)


def _format_model_price(ref: str, entry: dict[str, Any]) -> str:
    curr = str(entry.get("currency") or Currency.usd.value)
    parts = [
        msg("cli.provider.price_part_input", amount=f"{entry['input']:g}", currency=curr),
        msg("cli.provider.price_part_output", amount=f"{entry['output']:g}", currency=curr),
    ]
    if entry.get("cache_read") is not None:
        parts.append(msg("cli.provider.price_part_cache_read", amount=f"{entry['cache_read']:g}", currency=curr))
    if entry.get("cache_write") is not None:
        parts.append(msg("cli.provider.price_part_cache_write", amount=f"{entry['cache_write']:g}", currency=curr))
    rates = " / ".join(parts)
    key = "cli.provider.price_shown" if entry.get("cache_read") is not None else "cli.provider.price_shown_no_cache"
    return msg(key, ref=ref, rates=rates)


@provider_app.command("price", cls=LocalizedCommand)
@cli_command
def provider_price(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    model: Annotated[str, typer.Argument()],
    input_price: Annotated[float | None, typer.Option("--input")] = None,
    output_price: Annotated[float | None, typer.Option("--output")] = None,
    cache_read: Annotated[float | None, typer.Option("--cache-read")] = None,
    currency: Annotated[Currency | None, typer.Option("--currency", case_sensitive=False)] = None,
    clear: Annotated[bool, typer.Option("--clear")] = False,
) -> None:
    state = get_state(ctx)
    given_rates = (input_price, output_price, cache_read)
    show_only = not clear and given_rates == (None, None, None) and currency is None
    if clear and (given_rates != (None, None, None) or currency is not None):
        raise CliError("cli.provider.price_invalid")
    if not clear and not show_only:
        if any(v is not None and (not math.isfinite(v) or v < 0) for v in given_rates):
            raise CliError("cli.provider.price_invalid")
        if (input_price is None) != (output_price is None):
            raise CliError("cli.provider.price_invalid")
        if input_price is None and cache_read is None:
            raise CliError("cli.provider.price_invalid")

    client = state.client()
    provider = next((p for p in client.list_providers() if p["id"] == provider_id and p["configured"]), None)
    if provider is None:
        raise CliError("models.provider_not_found", details={"provider": provider_id})
    prices = dict(provider.get("model_prices") or {})
    existing = prices.get(model) if isinstance(prices.get(model), dict) else None
    ref = f"{provider_id}:{model}"

    if show_only:
        def show_stored() -> None:
            if existing is None:
                state.text(msg("cli.provider.price_none", ref=ref), style="dim")
            else:
                state.text(_format_model_price(ref, existing))

        state.result({"provider": provider_id, "model": model, "price": existing}, show_stored)
        return

    if clear:
        prices.pop(model, None)
        info = client.edit_provider(provider_id, {"model_prices": prices})
        state.result(info, lambda: state.text(msg("cli.provider.price_cleared", ref=ref), style="green"))
        return

    stored_currency = str(existing.get("currency") or Currency.usd.value) if existing is not None else None
    new_currency = currency.value if currency is not None else stored_currency or Currency.usd.value
    changes_currency = stored_currency is not None and new_currency != stored_currency
    if input_price is None:
        # Updating only --cache-read requires existing input and output prices, in their currency.
        if existing is None or existing.get("input") is None or existing.get("output") is None or changes_currency:
            raise CliError("cli.provider.price_invalid")
        final_input = float(existing["input"])
        final_output = float(existing["output"])
    else:
        assert output_price is not None
        final_input = input_price
        final_output = output_price

    entry: dict[str, Any] = {"input": final_input, "output": final_output, "currency": new_currency}
    kept_parts: list[str] = []
    dropped = ""
    if cache_read is not None:
        if cache_read > final_input:
            raise CliError(
                "cli.provider.price_cache_above_input",
                details={"cache_read": f"{cache_read:g}", "input": f"{final_input:g}"},
            )
        entry["cache_read"] = cache_read
    elif existing is not None and existing.get("cache_read") is not None:
        if changes_currency:
            raise CliError("cli.provider.price_cache_currency", details={"currency": str(stored_currency)})
        stored_cr = float(existing["cache_read"])
        if stored_cr > final_input:
            raise CliError(
                "cli.provider.price_cache_above_input",
                details={"cache_read": f"{stored_cr:g}", "input": f"{final_input:g}"},
            )
        entry["cache_read"] = existing["cache_read"]
        kept_parts.append(msg("cli.provider.price_part_cache_read", amount=f"{stored_cr:g}", currency=new_currency))
    if existing is not None and existing.get("cache_write") is not None:
        stored_cw = float(existing["cache_write"])
        if changes_currency:
            # no option sets it: drop it, and say so, rather than read it in another currency
            entry["cache_write"] = None
            dropped = msg(
                "cli.provider.price_part_cache_write", amount=f"{stored_cw:g}", currency=str(stored_currency)
            )
        else:
            entry["cache_write"] = existing["cache_write"]
            kept_parts.append(msg("cli.provider.price_part_cache_write", amount=f"{stored_cw:g}", currency=new_currency))

    prices[model] = entry
    info = client.edit_provider(provider_id, {"model_prices": prices})

    def show_saved() -> None:
        state.text(msg("cli.provider.price_set", ref=ref), style="green")
        state.text(_format_model_price(ref, entry))
        if kept_parts:
            state.text(msg("cli.provider.price_kept_cache", prices=" / ".join(kept_parts)), style="dim")
        if dropped:
            state.text(msg("cli.provider.price_dropped_cache", prices=dropped), style="yellow")

    state.result(info, show_saved)


@provider_app.command("self-hosted", cls=LocalizedCommand)
@cli_command
def provider_self_hosted(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    off: Annotated[bool, typer.Option("--off")] = False,
) -> None:
    state = get_state(ctx)
    info = state.client().set_provider_self_hosted(provider_id, not off)

    def show() -> None:
        if off:
            state.text(msg("cli.provider.self_hosted_off", id=provider_id), style="green")
        else:
            state.text(msg("cli.provider.own_server", host=render.s(info.get("server_host"))), style="green")

    state.result(info, show)


@provider_app.command("zdr", cls=LocalizedCommand)
@cli_command
def provider_zdr(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    on: Annotated[bool, typer.Option("--on/--off")] = True,
) -> None:
    state = get_state(ctx)
    info = state.client().set_provider_zero_data_retention(provider_id, on)

    def show() -> None:
        key = "cli.provider.zdr_on" if on else "cli.provider.zdr_off"
        state.text(msg(key, id=provider_id), style="green")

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
        if "model_count" in result:
            state.text(msg("cli.model.count", count=result["model_count"]))
    else:
        code = result.get("code")
        detail = str(result.get("message") or "")
        if isinstance(code, str) and code:
            if code in ("connection.base_url_needs_version", "connection.model_refused"):
                values = {key: result[key] for key in ("suggested_base_url", "status") if key in result}
                detail = msg(f"errors.{code}", **values)
            elif not code.startswith("models."):
                detail = label(f"errors.{code}", detail or code)
        state.text(msg("cli.test.failed", id=target, message=detail or "—"), style="bold red")
    if "cost_usd" in result:
        cost = result["cost_usd"]
        state.text(msg("cli.provider.test_cost", amount=f"{cost:.8g}" if cost is not None else "—"))
    if result.get("usage_estimated"):
        state.text(msg("cli.provider.test_usage_missing"), style="yellow")


@provider_app.command("test", cls=LocalizedCommand)
@cli_command
def provider_test(
    ctx: typer.Context,
    provider_id: Annotated[str, typer.Argument()],
    model: Annotated[str | None, typer.Option("--model")] = None,
) -> None:
    state = get_state(ctx)
    result = state.client().test_provider(provider_id, model)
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
            (msg("cli.api.col.credits"), {"justify": "right"}),
            (msg("cli.api.col.status"), {}),
            (msg("cli.provider.col.enabled"), {"justify": "center"}),
        )
        for a in items:
            usage = a.get("usage_today")
            limit = a.get("daily_limit")
            credits = a.get("credits") if isinstance(a.get("credits"), dict) else {}
            remaining, credit_limit = credits.get("remaining"), credits.get("limit")
            table.add_row(
                render.cell(a.get("id")),
                render.cell(a.get("kind")),
                Text(msg("models.status.key_present"), style="green")
                if a.get("key_present")
                else Text("—", style="dim"),
                render.cell(a.get("mailto")),
                render.cell(f"{usage}/{limit}" if usage is not None and limit else usage),
                render.cell(f"{remaining}/{credit_limit}" if remaining is not None and credit_limit else None),
                _api_status(a.get("rate_limit")),
                _yes_no(a.get("enabled", True)),
            )
        state.print(table)
        if any(a.get("terms") == "non_commercial" and not a.get("enabled") for a in items):
            state.text(msg("literature.api_status.semantic_scholar_terms"), style="dim")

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
    def show() -> None:
        state.text(msg("cli.api.saved", id=api_id), style="green")
        if info.get("terms") == "non_commercial" and not info.get("enabled"):
            state.text(msg("literature.api_status.semantic_scholar_terms"), style="yellow")

    state.result(info, show)


_STATUS_STYLES = {
    "ok": "green",
    "idle": "dim",
    "off": "dim",
    "backing_off": "yellow",
    "rate_limited": "yellow",
    "exhausted": "red",
    "auth_failed": "red",
    "blocked": "red",
    "unavailable": "red",
}


def _api_status(status: Any) -> Text:
    """The localized rate-limit state of a literature service (``—`` for other APIs)."""
    if not isinstance(status, dict) or not status.get("state"):
        return Text("—", style="dim")
    state_name = str(status["state"])
    seconds = status.get("retry_after_s")
    text = label(f"literature.api_status.{state_name}", state_name, seconds=round(seconds) if seconds else 0)
    return Text(text, style=_STATUS_STYLES.get(state_name, ""))


def _set_api_enabled(ctx: typer.Context, api_id: str, enabled: bool) -> None:
    state = get_state(ctx)
    info = state.client().set_api_enabled(api_id, enabled)

    def show() -> None:
        # the entry actually switched (``enable semantic_scholar`` switches an ``[apis.s2]`` of that kind)
        shown = str(info.get("id") or api_id)
        state.text(msg("cli.api.enabled" if enabled else "cli.api.disabled", id=shown), style="green")
        if enabled and info.get("terms") == "non_commercial":
            state.text(msg("literature.api_status.semantic_scholar_terms"), style="yellow")

    state.result(info, show)


@api_app.command("enable", cls=LocalizedCommand)
@cli_command
def api_enable(ctx: typer.Context, api_id: Annotated[str, typer.Argument()]) -> None:
    _set_api_enabled(ctx, api_id, True)


@api_app.command("disable", cls=LocalizedCommand)
@cli_command
def api_disable(ctx: typer.Context, api_id: Annotated[str, typer.Argument()]) -> None:
    _set_api_enabled(ctx, api_id, False)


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
    path: Annotated[list[Path], typer.Argument()],
    scope: Annotated[Scope, typer.Option("--scope")] = Scope.project,
    subdir: Annotated[str | None, typer.Option("--subdir")] = None,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
    replace: Annotated[bool, typer.Option("--replace")] = False,
) -> None:
    state = get_state(ctx)
    sources = [p.expanduser().resolve() for p in path]
    for source in sources:
        if not source.exists():
            raise CliError("cli.path_missing", f"{source} does not exist", details={"path": str(source)})
    client = state.client()
    workspace = _scope_workspace(state, scope)
    results = [
        client.add_kb(
            source, scope.value, workspace=workspace, subdir=subdir, overwrite=overwrite, replace=replace
        )
        for source in sources
    ]

    def show() -> None:
        for source, result in zip(sources, results, strict=True):
            files = result.get("files") if isinstance(result, dict) else None
            if result.get("kind") == "files" and isinstance(files, list):
                text = msg(
                    "cli.kb.added_files", count=len(files), path=str(source), scope=_layer_label(scope.value)
                )
            else:
                text = msg("cli.kb.added", path=str(source), scope=_layer_label(scope.value))
            state.text(text, style="green")
        state.text(msg("cli.kb.index_note"), style="dim")

    # one path: the server's answer as it is; several: {"items": [...]}
    state.result(results[0] if len(results) == 1 else {"items": results}, show)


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


def _kb_workspace(state: AppState) -> str | None:
    """The server id of the current workspace, or ``None`` outside one (user + built-in layers)."""
    return state.open_on_server() if state.workspace(required=False) is not None else None


def _model_line(kind: str, info: Any) -> str:
    """``Embedding model: <model> — <state>`` (``kind``: ``embedder`` / ``reranker``). A missing or
    unusable reranker leaves search hybrid (results are only not reranked): its own texts."""
    info = info if isinstance(info, dict) else {}
    state_value = str(info.get("state") or "unset")
    reason = info.get("reason")
    family = "rerank_state" if kind == "reranker" else "state"
    status = label(f"cli.kb.{family}.{state_value}", state_value)
    if reason:
        status = f"{status} ({label(f'cli.kb.reason.{reason}', str(reason))})"
    model = info.get("model") or msg("cli.kb.no_model")
    return msg(f"cli.kb.status.{kind}", model=str(model), status=status)


def _problem_lines(report: Any) -> list[str]:
    problems = report.get("problems") if isinstance(report, dict) else None
    return [str(p.get("message") or p.get("code")) for p in problems or [] if isinstance(p, dict)]


@kb_app.command("status", cls=LocalizedCommand)
@cli_command
def kb_status(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    data = client.kb_status(_kb_workspace(state), locale=state.locale)

    def show() -> None:
        state.text(_model_line("embedder", data.get("embedder")))
        state.text(_model_line("reranker", data.get("reranker")))
        if data.get("watch") is False:
            state.text(msg("cli.kb.status.watch_off"), style="yellow")
        table = _table(
            (msg("cli.col.layer"), {}),
            (msg("cli.kb.col.files"), {"justify": "right"}),
            (msg("cli.kb.col.chunks"), {"justify": "right"}),
            (msg("cli.kb.col.failed"), {"justify": "right"}),
            (msg("cli.kb.col.hidden"), {"justify": "right"}),
            (msg("cli.kb.col.index"), {"overflow": "fold"}),
        )
        for layer in data.get("layers") or []:
            if not isinstance(layer, dict):
                continue
            if not layer.get("exists"):
                index = msg("cli.kb.index.none")
            elif layer.get("needs_rebuild"):
                index = msg("cli.kb.index.rebuild", reasons=", ".join(map(str, layer.get("reasons") or [])))
            else:
                index = msg("cli.kb.index.ok")
            table.add_row(
                render.cell(layer.get("label") or _layer_label(layer.get("layer"))),
                render.cell(layer.get("docs")),
                render.cell(layer.get("chunks")),
                render.cell(layer.get("failed")),
                render.cell(layer.get("hidden_text")),
                render.cell(index),
            )
        state.print(table)
        stale = [str(s) for s in data.get("stale") or []]
        if data.get("refreshing"):
            state.text(msg("cli.kb.status.refreshing"), style="cyan")
        elif stale:
            state.text(msg("cli.kb.status.stale", layers=", ".join(_layer_label(s) for s in stale)), style="cyan")
        at = data.get("last_refresh_at")
        if isinstance(at, (int, float)):
            when = datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M:%S")
            state.text(msg("cli.kb.status.last", time=when), style="dim")
        if data.get("last_error"):
            state.text(msg("cli.kb.status.failed", error=str(data["last_error"])), style="red")
        retry = data.get("retry_at")
        retry_time = "—"
        if isinstance(retry, (int, float)):
            retry_time = datetime.fromtimestamp(retry).strftime("%Y-%m-%d %H:%M:%S")
        layers = [layer for layer in data.get("layers") or [] if isinstance(layer, dict)]
        pending = sum(int(layer.get("vectors_pending") or 0) for layer in layers)
        if pending:
            state.text(msg("cli.kb.status.vectors_pending", count=pending, time=retry_time), style="yellow")
        elif data.get("last_error") and isinstance(retry, (int, float)):
            state.text(msg("cli.kb.status.retry", time=retry_time), style="dim")
        for line in _problem_lines(data.get("last_report")):
            state.text(f"- {line}", style="yellow")

    state.result(data, show)


@kb_app.command("refresh", cls=LocalizedCommand)
@cli_command
def kb_refresh(
    ctx: typer.Context,
    rebuild: Annotated[bool, typer.Option("--rebuild")] = False,
    wait: Annotated[bool, typer.Option("--wait")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _kb_workspace(state)
    result = client.kb_refresh(workspace, rebuild=rebuild, wait=wait, locale=state.locale)

    def show() -> None:
        if result.get("started"):
            state.text(msg("cli.kb.refresh_started"), style="green")
            return
        state.text(msg("cli.kb.refreshed", summary=str(result.get("summary") or "")), style="green")
        for line in _problem_lines(result):
            state.text(f"- {line}", style="yellow")

    state.result(result, show)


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


def _skill_workspace(state: AppState) -> str | None:
    """The current workspace's server id when there is one (for the project layer), else ``None``."""
    return state.open_on_server() if state.workspace(required=False) is not None else None


def _builtin_flag(item: dict[str, Any]) -> str:
    if item.get("builtin_removed"):
        return msg("cli.skill.builtin_removed")
    if item.get("builtin_changed"):
        return msg("cli.skill.builtin_changed")
    return ""


@skill_app.command("list", cls=LocalizedCommand)
@cli_command
def skill_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _skill_workspace(state)
    items = [i for i in client.list_skills(workspace) if isinstance(i, dict)]
    changed = {
        o.get("name"): o
        for o in client.list_skill_overrides(workspace)
        if isinstance(o, dict) and (o.get("builtin_changed") or o.get("builtin_removed"))
    }
    # the JSON carries the same builtin flags the table shows
    enriched = [
        {
            **item,
            "builtin_changed": bool(
                changed.get(item.get("name") or item.get("id"), {}).get("builtin_changed")
            ),
            "builtin_removed": bool(
                changed.get(item.get("name") or item.get("id"), {}).get("builtin_removed")
            ),
        }
        for item in items
    ]

    def show() -> None:
        if not items:
            state.text(msg("cli.skill.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.name"), {}),
            (msg("cli.col.layer"), {}),
            (msg("cli.skill.col.description"), {"overflow": "fold", "ratio": 3}),
            (msg("cli.skill.col.scripts"), {"justify": "center"}),
            (msg("cli.skill.col.builtin"), {}),
        )
        for item in items:
            name = item.get("name") or item.get("id")
            flag = _builtin_flag(changed.get(name, {}))
            table.add_row(
                render.cell(name),
                render.cell(_layer_label(item.get("layer"))),
                render.cell(item.get("description")),
                Text("!", style="yellow")
                if item.get("requires_confirmation") or item.get("has_scripts")
                else Text(""),
                Text(flag, style="yellow") if flag else Text(""),
            )
        state.print(table)

    state.result({"items": enriched}, show)


@skill_app.command("override", cls=LocalizedCommand)
@cli_command
def skill_override(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    scope: Annotated[Scope, typer.Option("--scope")] = Scope.project,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _scope_workspace(state, scope)
    if overwrite:
        # Replacing a copy loses its files: ask first. Only `skills.not_found` means "no copy yet";
        # `skills.not_builtin_copy` is an independently written skill that will be replaced (ask too);
        # any other error propagates. A builtin copy always asks (the hash ignores hidden files, so
        # "unmodified" is not a safe signal).
        try:
            diff = client.skill_diff(name, scope.value, workspace=workspace)
        except OrangeApiError as exc:
            if exc.code == "skills.not_found":
                diff = None  # no copy yet
            elif exc.code == "skills.not_builtin_copy":
                confirm(
                    state,
                    msg("cli.skill.override_not_builtin_confirm", name=name),
                    yes=yes,
                    aborted_key="cli.skill.override_aborted",
                )
                diff = None
            else:
                raise
        if isinstance(diff, dict):
            confirm(
                state,
                msg("cli.skill.override_confirm", name=name),
                yes=yes,
                aborted_key="cli.skill.override_aborted",
            )
    result = client.override_skill(name, scope.value, workspace=workspace, overwrite=overwrite)

    def show() -> None:
        state.text(msg("cli.skill.overridden", name=name, scope=_layer_label(scope.value)), style="green")
        if isinstance(result, dict) and result.get("requires_confirmation"):
            state.text(msg("cli.skill.scripts_note"), style="yellow")

    state.result(result, show)


def _print_diff(state: AppState, text: str) -> None:
    """Print unified diff text with ``+`` / ``-`` lines coloured (markup disabled; the signs stay).

    File headers (``--- `` / ``+++ ``) and hunk markers (``@@``) are not coloured as removed / added.
    """
    for line in text.splitlines():
        if line.startswith(("--- ", "+++ ", "@@")):
            state.text(line)
        elif line.startswith("+"):
            state.text(line, style="green")
        elif line.startswith("-"):
            state.text(line, style="red")
        else:
            state.text(line)


@skill_app.command("diff", cls=LocalizedCommand)
@cli_command
def skill_diff_cmd(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    scope: Annotated[Scope | None, typer.Option("--scope")] = None,
    upstream: Annotated[bool, typer.Option("--upstream")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _skill_workspace(state)
    diff = client.skill_diff(name, scope.value if scope else None, workspace=workspace)

    def show() -> None:
        flags = ", ".join(
            label
            for key, label in (
                ("builtin_changed", msg("cli.skill.builtin_changed")),
                ("builtin_removed", msg("cli.skill.builtin_removed")),
                ("locally_modified", msg("cli.skill.locally_modified")),
            )
            if diff.get(key)
        ) or msg("cli.skill.diff_unchanged")
        state.text(
            msg(
                "cli.skill.diff_header",
                name=name,
                recorded=diff.get("recorded_orange_version") or "?",
                current=diff.get("current_orange_version") or "?",
                flags=flags,
            )
        )
        text = diff.get("upstream_diff" if upstream else "diff") or ""
        if not text:
            state.text(msg("cli.skill.diff_empty"), style="dim")
            return
        _print_diff(state, text)

    state.result(diff, show)


@skill_app.command("keep", cls=LocalizedCommand)
@cli_command
def skill_keep(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    scope: Annotated[Scope | None, typer.Option("--scope")] = None,
) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _skill_workspace(state)
    diff = client.keep_skill(name, scope.value if scope else None, workspace=workspace)
    state.result(diff, lambda: state.text(msg("cli.skill.kept", name=name), style="green"))


@skill_app.command("check", cls=LocalizedCommand)
@cli_command
def skill_check(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _skill_workspace(state)
    items = [i for i in client.list_skill_overrides(workspace) if isinstance(i, dict)]

    def show() -> None:
        if not items:
            state.text(msg("cli.skill.check_none"), style="green")
            return
        table = _table(
            (msg("cli.col.name"), {}),
            (msg("cli.col.layer"), {}),
            (msg("cli.skill.col.copied_from"), {}),
            (msg("cli.skill.col.builtin"), {}),
            (msg("cli.skill.col.modified"), {"justify": "center"}),
            (msg("cli.skill.col.next"), {"overflow": "fold", "ratio": 2}),
        )
        for item in items:
            flag = _builtin_flag(item)
            if item.get("builtin_removed"):
                nxt = msg("cli.skill.next_removed")
            elif item.get("builtin_changed"):
                nxt = msg("cli.skill.next_changed")
            else:
                nxt = msg("cli.skill.next_current")
            table.add_row(
                render.cell(item.get("name")),
                render.cell(_layer_label(item.get("scope"))),
                render.cell(item.get("recorded_orange_version") or "?"),
                Text(flag, style="yellow") if flag else Text(""),
                _yes_no(item.get("locally_modified")),
                render.cell(nxt),
            )
        state.print(table)

    state.result({"items": items}, show)


@skill_app.command("confirm", cls=LocalizedCommand)
@cli_command
def skill_confirm(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    scope: Annotated[Scope | None, typer.Option("--scope")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    revoke: Annotated[bool, typer.Option("--revoke")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = _skill_workspace(state)
    scope_value = scope.value if scope else None
    if revoke:
        result = client.revoke_skill_scripts(name, scope_value, workspace=workspace)
        key = "cli.skill.revoked" if result.get("revoked") else "cli.skill.revoke_none"
        state.result(result, lambda: state.text(msg(key, name=name)))
        return
    listing = client.skill_scripts(name, scope_value, workspace=workspace)
    if not state.json_output:
        state.text(msg("cli.skill.scripts_title", name=name), style="bold")
        files = listing.get("script_files") or []
        for path in files:
            state.text(f"  {path}")
        if not files:
            state.text(msg("cli.skill.no_scripts"), style="dim")
        state.text(msg("cli.skill.never_runs"), style="yellow")
        state.text(msg("cli.skill.covers_current"), style="dim")
    confirm(
        state,
        msg("cli.skill.confirm_prompt", name=name),
        yes=yes,
        aborted_key="cli.skill.confirm_aborted",
    )
    result = client.confirm_skill_scripts(
        name, scope_value, workspace=workspace, expected_sha256=listing.get("files_sha256")
    )
    state.result(result, lambda: state.text(msg("cli.skill.confirmed", name=name), style="green"))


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


def _report_money(value: Any, currency: str) -> str:
    v = render.num(value)
    if v is None:
        return "—"
    if 0 < abs(v) < 0.01:
        return f"{v:.4f} {currency}"
    return render.money(v, currency)


def _dist_cells(dist: Any, fmt: Any) -> list[str]:
    d = dist if isinstance(dist, dict) else {}
    return [fmt(d.get("p50")), fmt(d.get("p90")), fmt(d.get("total"))]


def _count(value: Any) -> str:
    v = render.num(value)
    if v is None:
        return "—"
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _render_report(state: AppState, report: dict[str, Any]) -> None:
    currency = str(report.get("currency") or "CNY")
    totals = report.get("totals") if isinstance(report.get("totals"), dict) else {}
    state.print(Text(msg("cli.budget.report.title"), style="bold underline"))
    scope = []
    if report.get("job"):
        scope.append(msg("cli.budget.report.scope_job", id=render.s(report.get("job"))))
    if report.get("since"):
        scope.append(msg("cli.budget.report.scope_since", date=render.s(report.get("since"))))
    state.text(
        msg(
            "cli.budget.report.summary",
            points=int(totals.get("points") or 0),
            jobs=int(totals.get("jobs") or 0),
            calls=int(totals.get("calls") or 0),
            cost=_report_money(totals.get("cost"), currency),
        )
        + (msg("cli.budget.report.scope", items=msg("points.view.list_separator").join(scope)) if scope else "")
    )
    target = report.get("target") if isinstance(report.get("target"), dict) else {}
    status = str(target.get("status") or "no_data")
    style = {"pass": "green", "fail": "bold red"}.get(status, "dim")
    state.text(
        msg(
            f"cli.budget.report.target_{status}",
            p50=_report_money(target.get("p50"), currency),
            target=_report_money(target.get("target"), currency),
            count=int(target.get("verifications") or 0),
        ),
        style=style,
    )
    sources = [str(x) for x in report.get("sources") or [] if isinstance(x, str)]
    table = _table(
        (msg("cli.budget.report.col.group"), {}),
        (msg("cli.budget.report.col.metric"), {}),
        (msg("cli.budget.report.col.units"), {"justify": "right"}),
        ("P50", {"justify": "right"}),
        ("P90", {"justify": "right"}),
        (msg("cli.budget.report.col.total"), {"justify": "right"}),
    )
    for group in ("per_point", "per_point_all_in", "per_verification"):
        metrics = report.get(group) if isinstance(report.get(group), dict) else {}
        units = str(int(metrics.get("units") or 0))
        rows: list[tuple[str, Any, Any]] = [
            (msg("cli.budget.report.metric.cost"), metrics.get("cost"), lambda v: _report_money(v, currency)),
            (msg("cli.budget.report.metric.tokens"), metrics.get("tokens"), _count),
            (msg("cli.budget.report.metric.literature"), metrics.get("literature"), _count),
        ]
        by_source = metrics.get("literature_by_source") if isinstance(metrics.get("literature_by_source"), dict) else {}
        for source in sources:
            rows.append(
                (
                    msg("cli.budget.report.metric.source", source=label(f"literature.source.{source}", source)),
                    by_source.get(source),
                    _count,
                )
            )
        for i, (metric, dist, fmt) in enumerate(rows):
            table.add_row(
                Text(msg(f"cli.budget.report.group.{group}") if i == 0 else ""),
                Text(metric),
                Text(units if i == 0 else ""),
                *(Text(c) for c in _dist_cells(dist, fmt)),
            )
    state.print(table)
    stages = [row for row in report.get("stages") or [] if isinstance(row, dict)]
    if stages:
        state.print(Text(""))
        state.print(Text(msg("budget.by.stage"), style="bold underline"))
        st = _table(
            (msg("cli.budget.report.col.stage"), {}),
            (msg("cli.budget.report.col.unit"), {}),
            (msg("cli.budget.report.col.units"), {"justify": "right"}),
            (msg("cli.budget.report.col.cost_p50"), {"justify": "right"}),
            (msg("cli.budget.report.col.cost_p90"), {"justify": "right"}),
            (msg("cli.budget.report.col.tokens_p50"), {"justify": "right"}),
            (msg("cli.budget.report.col.tokens_p90"), {"justify": "right"}),
            (msg("cli.budget.report.col.literature_p50"), {"justify": "right"}),
            (msg("cli.budget.report.col.literature_p90"), {"justify": "right"}),
        )
        by_source_rows: list[tuple[str, str, dict[str, Any]]] = []
        for row in stages:
            m = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
            cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}
            tokens = m.get("tokens") if isinstance(m.get("tokens"), dict) else {}
            lit = m.get("literature") if isinstance(m.get("literature"), dict) else {}
            stage_label = _key_label("stage", str(row.get("stage") or ""))
            unit = str(row.get("unit") or "")
            unit_label = label(f"cli.budget.report.unit.{unit}", unit or "—")
            st.add_row(
                render.cell(stage_label),
                render.cell(unit_label),
                Text(str(int(m.get("units") or 0))),
                Text(_report_money(cost.get("p50"), currency)),
                Text(_report_money(cost.get("p90"), currency)),
                Text(_count(tokens.get("p50"))),
                Text(_count(tokens.get("p90"))),
                Text(_count(lit.get("p50"))),
                Text(_count(lit.get("p90"))),
            )
            by_source = m.get("literature_by_source") if isinstance(m.get("literature_by_source"), dict) else {}
            for source in sources:
                dist = by_source.get(source)
                if isinstance(dist, dict) and (render.num(dist.get("total")) or 0) > 0:
                    row_label = (
                        msg("cli.budget.report.stage_unit", stage=stage_label, unit=unit_label) if unit else stage_label
                    )
                    by_source_rows.append((row_label, source, dist))
        state.print(st)
        if by_source_rows:
            state.print(Text(""))
            state.print(Text(msg("cli.budget.report.literature_title"), style="bold underline"))
            lt = _table(
                (msg("cli.budget.report.col.stage"), {}),
                (msg("cli.budget.report.col.source"), {}),
                ("P50", {"justify": "right"}),
                ("P90", {"justify": "right"}),
                (msg("cli.budget.report.col.total"), {"justify": "right"}),
            )
            previous = None
            for stage_label, source, dist in by_source_rows:
                lt.add_row(
                    render.cell(stage_label) if stage_label != previous else Text(""),
                    Text(label(f"literature.source.{source}", source)),
                    *(Text(c) for c in _dist_cells(dist, _count)),
                )
                previous = stage_label
            state.print(lt)
    for note in report.get("notes") or []:
        if isinstance(note, str):
            state.text(label(f"budget.report.note.{note}", note), style="dim")
    state.text(msg("cli.budget.report.method_note"), style="dim")


@budget_app.command("report", cls=LocalizedCommand)
@cli_command
def budget_report(
    ctx: typer.Context,
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    since: Annotated[str | None, typer.Option("--since", metavar="YYYY-MM-DD")] = None,
) -> None:
    state = get_state(ctx)
    job_id = normalize_id(job, "J") if job else None
    if since is not None:
        try:
            since = date.fromisoformat(since.strip()).isoformat()
        except ValueError:
            raise CliError(
                "cli.budget.invalid_since", f"{since!r} is not a date (YYYY-MM-DD)", details={"value": since}
            ) from None
    report = state.ws_call(state.client().budget_report, job=job_id, since=since)
    state.result(report, lambda: _render_report(state, report))


@budget_app.command("raise", cls=LocalizedCommand)
@cli_command
def budget_raise(
    ctx: typer.Context,
    amount: Annotated[float, typer.Argument(min=0.01)],
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    point: Annotated[str | None, typer.Option("--point", "-p")] = None,
) -> None:
    state = get_state(ctx)
    if job and point:
        raise CliError("cli.budget.job_or_point", "give --job or --point, not both")
    job_id = normalize_id(job, "J") if job else None
    point_id = normalize_id(point, "P") if point else None
    result = state.ws_call(state.client().raise_budget, amount, job_id=job_id, point_id=point_id)
    resumed = [str(p) for p in (result.get("resumed_points") or [])] if isinstance(result, dict) else []

    def show() -> None:
        currency = str(result.get("currency") or "") if isinstance(result, dict) else ""
        state.text(
            msg(
                "cli.budget.raised",
                amount=round(amount, 2),
                currency=currency,
                kind="point" if point_id else "job" if job_id else "project",
                id=point_id or job_id or "",
            ),
            style="green",
        )
        if job_id:
            state.text(msg("cli.budget.resume_hint", id=job_id), style="dim")
        if point_id and resumed:
            state.text(msg("cli.budget.point_resumed", id=point_id), style="dim")

    state.result(result, show)
