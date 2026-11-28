"""Venue commands: ``venue list|show`` and ``venue target add|remove|list`` (plan §5.4).

Profiles and targets come from ``GET /workspaces/{ws}/venues`` (profile names in the interface
language); targets are the project setting ``[[venues.targets]]`` (``{id, priority}``), changed with
``PATCH /workspaces/{ws}/config`` (lists replace, so the whole list is sent). The server recomputes
the card conclusions when the targets change.

Outside a workspace ``venue list`` / ``venue show`` read the built-in and user profiles directly
(``orange_core.venues``; nothing is written). ``venue show`` adds the profile's details (scope,
review criteria, evidence bar …) read the same way, since the API lists only the summary fields.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated, Any

import typer
from rich.console import Group, RenderableType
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

__all__ = ["find_profile", "venue_app"]

venue_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
target_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
venue_app.add_typer(target_app, name="target")


class VenueKind(StrEnum):
    tier = "tier"
    venue = "venue"


class Priority(StrEnum):
    primary = "primary"
    secondary = "secondary"
    fallback = "fallback"


_PRIORITY_ORDER = {"primary": 0, "secondary": 1, "fallback": 2}
_PRIORITY_STYLE = {"primary": "bold green", "secondary": "cyan", "fallback": "dim"}


# ============================================================================================
# data
# ============================================================================================


def _local_registry(state: AppState) -> Any:
    from orange_core.venues.loader import VenueRegistry

    handle = state.workspace(required=False)
    return VenueRegistry(handle.root if handle is not None else None)


def _profile_json(entry: Any, locale: str) -> dict[str, Any]:
    """Same shape as the server's profile entries (``orange_server.routes.venues.profile_json``)."""
    profile = entry.profile
    system, tier = (None, None)
    if profile.systems:
        system, rank = next(iter(profile.systems.items()))
        tier = rank.tier
    return {
        "id": profile.id,
        "slug": profile.id.split("/", 1)[-1],
        "name": profile.name.get(locale),
        "kind": profile.kind.value,
        "system": system,
        "tier": tier,
        "systems": {sid: rank.tier for sid, rank in profile.systems.items()},
        "venue_type": profile.venue_type.value,
        "discipline": profile.discipline.value,
        "profile_version": profile.profile_version,
        "default_confidence": profile.default_confidence.value,
        "layer": entry.layer,
    }


def _catalog(state: AppState) -> dict[str, Any]:
    """``{profiles, targets, problems}`` — from the server for a workspace, else read locally."""
    if state.workspace(required=False) is not None:
        data = state.ws_call(state.client().venues, locale=state.locale)
        return data if isinstance(data, dict) else {}
    registry = _local_registry(state)
    profiles = [_profile_json(e, state.locale) for e in registry.entries()]
    return {"profiles": profiles, "targets": [], "problems": list(registry.problems)}


def _profiles(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    raw = catalog.get("profiles")
    return [p for p in raw if isinstance(p, dict) and p.get("id")] if isinstance(raw, list) else []


def _targets(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    raw = catalog.get("targets")
    return [t for t in raw if isinstance(t, dict) and t.get("id")] if isinstance(raw, list) else []


def _slug(profile: dict[str, Any]) -> str:
    return str(profile.get("slug") or str(profile.get("id", "")).split("/", 1)[-1])


def find_profile(profiles: list[dict[str, Any]], ref: str) -> dict[str, Any]:
    """The profile ``ref`` names: its id (``tier/ccf-b-ai-ml-conf``) or bare slug (a ``venue/``
    profile wins over a ``tier/`` one with the same slug), case-insensitive. Raises
    ``cli.venue.not_found`` listing ids that start with ``ref``."""
    wanted = ref.strip().casefold()
    by_id = {str(p["id"]).casefold(): p for p in profiles}
    if wanted in by_id:
        return by_id[wanted]
    if "/" not in wanted:
        for kind in ("venue", "tier"):
            if f"{kind}/{wanted}" in by_id:
                return by_id[f"{kind}/{wanted}"]
    candidates = sorted(
        str(p["id"])
        for p in profiles
        if wanted and (str(p["id"]).casefold().startswith(wanted) or _slug(p).casefold().startswith(wanted))
    )[:8]
    raise CliError(
        "cli.venue.not_found",
        f"no venue profile {ref!r}",
        details={
            "id": ref,
            "has_candidates": "yes" if candidates else "no",
            "candidates": ", ".join(candidates),
        },
    )


def _target_of(profile: dict[str, Any], targets: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    pid = str(profile.get("id", "")).casefold()
    slug = _slug(profile).casefold()
    for target in targets:
        tid = str(target.get("id", "")).casefold()
        resolved = str(target.get("profile_id") or "").casefold()
        if pid in (tid, resolved) or tid == slug:
            return target
    return None


def _local_detail(state: AppState, profile_id: str) -> Any:
    """The full profile (``VenueProfile``) read from the profile files, or ``None``."""
    try:
        return _local_registry(state).get(profile_id)
    except Exception:  # not readable here (e.g. another machine's layer): the summary is enough
        return None


# ============================================================================================
# labels
# ============================================================================================


def _rank_text(profile: dict[str, Any]) -> str:
    systems = profile.get("systems") if isinstance(profile.get("systems"), dict) else {}
    if not systems and profile.get("system"):
        systems = {profile["system"]: profile.get("tier")}
    parts = []
    for system, tier in systems.items():
        tier_text = label(f"venues.tier.{tier}", str(tier)) if tier is not None else "—"
        short = label(f"cli.venue.system.{system}", str(system).upper())
        parts.append(msg("venues.rank", system=short, tier=tier_text))
    return ", ".join(parts)


def _kind_label(value: Any) -> str:
    return label(f"venues.kind.{value}", render.s(value))


def _type_label(value: Any) -> str:
    return label(f"venues.type.{value}", render.s(value))


def _discipline_label(value: Any) -> str:
    return label(f"cli.venue.discipline.{value}", render.s(value))


def _priority_text(priority: Any) -> Text:
    return Text(
        label(f"venues.priority.{priority}", render.s(priority)), style=_PRIORITY_STYLE.get(str(priority), "")
    )


# ============================================================================================
# venue list / show
# ============================================================================================


def _haystack(profile: dict[str, Any], detail: Any) -> str:
    parts: list[str] = [
        str(profile.get(k) or "") for k in ("id", "slug", "name", "kind", "venue_type", "discipline")
    ]
    parts.append(_rank_text(profile))
    systems = profile.get("systems") if isinstance(profile.get("systems"), dict) else {}
    parts.extend(f"{k} {v}" for k, v in systems.items())
    if detail is not None:
        parts.extend(
            [detail.name.en, detail.name.zh or "", detail.scope.summary.en, detail.scope.summary.zh or ""]
        )
        parts.extend(detail.scope.topics)
    return " ".join(parts).casefold()


def _matches(haystack: str, tokens: set[str], word: str) -> bool:
    """Latin words match whole words (``b`` is the rank B, not any word starting with b) or word
    beginnings from 3 letters on (``mechan`` → mechanics); other scripts (Chinese) match anywhere."""
    if not word.isascii():
        return word in haystack
    if word in tokens:
        return True
    return len(word) >= 3 and any(tok.startswith(word) for tok in tokens)


def _search(state: AppState, profiles: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Profiles that contain every word of ``text`` (id, name, rank, scope summary, topics)."""
    import re

    query = text.casefold().strip()
    words = [w for w in query.split() if w]
    if not words:
        return profiles
    registry = _local_registry(state)
    out = []
    for profile in profiles:
        try:
            detail = registry.get(str(profile["id"]))
        except Exception:
            detail = None
        haystack = _haystack(profile, detail)
        tokens = set(re.findall(r"\w+", haystack))
        if query in haystack or all(_matches(haystack, tokens, w) for w in words):
            out.append(profile)
    return out


def _render_list(state: AppState, profiles: list[dict[str, Any]], targets: list[dict[str, Any]]) -> None:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.col.id"), no_wrap=True)
    table.add_column(msg("cli.col.name"), overflow="fold", ratio=3)
    table.add_column(msg("cli.venue.col.kind"), no_wrap=True)
    table.add_column(msg("cli.venue.col.rank"), overflow="fold")
    table.add_column(msg("cli.venue.col.type"), no_wrap=True)
    table.add_column(msg("cli.venue.col.target"), no_wrap=True)
    for profile in profiles:
        target = _target_of(profile, targets)
        table.add_row(
            Text(str(profile["id"]), style="bold" if target else ""),
            render.cell(profile.get("name")),
            render.cell(_kind_label(profile.get("kind"))),
            render.cell(_rank_text(profile)),
            render.cell(_type_label(profile.get("venue_type"))),
            _priority_text(target.get("priority")) if target else Text("—", style="dim"),
        )
    state.print(table)


@venue_app.command("list", cls=LocalizedCommand)
@cli_command
def venue_list(
    ctx: typer.Context,
    kind: Annotated[VenueKind | None, typer.Option("--kind")] = None,
    search: Annotated[str | None, typer.Option("--search", "-s")] = None,
) -> None:
    state = get_state(ctx)
    catalog = _catalog(state)
    profiles = _profiles(catalog)
    if kind is not None:
        profiles = [p for p in profiles if p.get("kind") == kind.value]
    if search:
        profiles = _search(state, profiles, search)
    targets = _targets(catalog)
    problems = [str(p) for p in catalog.get("problems") or []]

    def show() -> None:
        if not profiles:
            state.text(msg("cli.venue.none"), style="yellow")
        else:
            _render_list(state, profiles, targets)
            state.text(msg("cli.venue.count", count=len(profiles)), style="dim")
            if state.workspace(required=False) is not None:
                state.text(msg("cli.venue.list_hint"), style="dim")
        for problem in problems:
            state.note(msg("cli.venue.problem", problem=problem), style="yellow")

    state.result({"items": profiles, "targets": targets, "problems": problems}, show)


def _detail_rows(detail: Any, locale: str) -> list[tuple[str, Any]]:
    rows: list[tuple[str, Any]] = []
    scope = detail.scope
    rows.append((msg("cli.venue.show.scope"), Text(scope.summary.get(locale))))
    if scope.topics:
        rows.append((msg("cli.venue.show.topics"), Text(", ".join(scope.topics))))
    if scope.url:
        rows.append((msg("cli.venue.show.url"), Text(scope.url)))
    if detail.article_types:
        rows.append(
            (
                msg("cli.venue.show.article_types"),
                Text(", ".join(label(f"venues.article_type.{a}", str(a)) for a in detail.article_types)),
            )
        )
    if detail.languages:
        rows.append(
            (
                msg("cli.venue.show.languages"),
                Text(", ".join(label(f"venues.language.{lang}", lang) for lang in detail.languages)),
            )
        )
    length = detail.length
    if length is not None and (length.pages or length.words or length.notes):
        bits = []
        if length.pages:
            bits.append(msg("cli.venue.show.pages", count=length.pages))
        if length.words:
            bits.append(msg("cli.venue.show.words", count=length.words))
        if length.notes:
            bits.append(length.notes)
        rows.append((msg("cli.venue.show.length"), Text("; ".join(bits))))
    if detail.review_cycle:
        rows.append((msg("cli.venue.show.review_cycle"), Text(detail.review_cycle)))
    if detail.acceptance_rate is not None:
        rate = detail.acceptance_rate
        text = msg("common.percent", value=rate.value)
        if rate.year:
            text += f" ({rate.year})"
        rows.append((msg("cli.venue.show.acceptance_rate"), Text(f"{text} — {rate.source}")))
    if detail.apc is not None and (detail.apc.amount is not None or detail.apc.notes):
        apc = detail.apc
        amount = f"{apc.amount:g} {apc.currency or ''}".strip() if apc.amount is not None else ""
        rows.append((msg("cli.venue.show.apc"), Text("; ".join(x for x in (amount, apc.notes or "") if x))))
    if detail.ai_policy is not None:
        rows.append((msg("cli.venue.show.ai_policy"), Text(detail.ai_policy.summary)))
    return rows


def _criteria_table(detail: Any, locale: str) -> Table | None:
    if not detail.review_criteria:
        return None
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.venue.show.criterion"))
    table.add_column(msg("cli.venue.show.weight"), justify="right", no_wrap=True)
    table.add_column(msg("cli.venue.show.description"), overflow="fold", ratio=3)
    for c in detail.review_criteria:
        table.add_row(render.cell(c.name.get(locale)), f"{c.weight:g}", render.cell(c.description))
    return table


def _bar_text(detail: Any) -> Text:
    bar = detail.evidence_bar
    parts = []
    for dim in ("N", "S"):
        value = getattr(bar, f"{dim}_min")
        if value:
            parts.append(f"{label(f'venues.dimension.{dim}', dim)} ≥ {value:g}")
    if bar.E_min is not None:
        parts.append(f"{label('venues.dimension.E', 'E')} ≥ {bar.E_min:g}")
    if bar.requires_experiment:
        parts.append(msg("cli.venue.show.requires_experiment"))
    if bar.min_seeds:
        parts.append(msg("cli.venue.show.min_seeds", count=bar.min_seeds))
    text = Text("; ".join(parts) if parts else "—")
    if bar.notes:
        text.append(f"\n{bar.notes}", style="dim")
    return text


def _weights_text(detail: Any) -> Text | None:
    if not detail.weights:
        return None
    return Text(
        ", ".join(
            f"{label(f'venues.dimension.{dim}', str(dim))} {weight:g}"
            for dim, weight in detail.weights.items()
        )
    )


def _render_show(
    state: AppState, profile: dict[str, Any], target: dict[str, Any] | None, detail: Any
) -> RenderableType:
    parts: list[RenderableType] = []
    head = Text(f"{profile['id']}  ", style="bold")
    head.append(render.s(profile.get("name")), style="bold")
    parts.append(head)
    meta = Text(_kind_label(profile.get("kind")))
    meta.append(" · " + _type_label(profile.get("venue_type")))
    rank = _rank_text(profile)
    if rank:
        meta.append(" · " + rank)
    meta.append(" · " + _discipline_label(profile.get("discipline")))
    parts.append(meta)
    rows: list[tuple[str, Any]] = [
        (
            msg("cli.venue.col.target"),
            _priority_text(target.get("priority"))
            if target
            else Text(msg("cli.venue.show.not_target"), style="dim"),
        ),
        (
            msg("cli.venue.show.confidence_cap"),
            Text(
                label(
                    f"venues.confidence.{profile.get('default_confidence')}",
                    render.s(profile.get("default_confidence")),
                )
            ),
        ),
        (
            msg("cli.venue.show.source"),
            Text(
                label(f"cli.layer.{profile.get('layer')}", render.s(profile.get("layer")))
                + (f" · {profile['profile_version']}" if profile.get("profile_version") else "")
            ),
        ),
    ]
    if detail is not None:
        rows.extend(_detail_rows(detail, state.locale))
        weights = _weights_text(detail)
        if weights is not None:
            rows.append((msg("cli.venue.show.weights"), weights))
        rows.append((msg("cli.venue.show.evidence_bar"), _bar_text(detail)))
    parts.append(Text(""))
    parts.append(render.kv_table(rows))
    if detail is not None:
        criteria = _criteria_table(detail, state.locale)
        if criteria is not None:
            parts.append(Text(""))
            parts.append(Text(msg("cli.venue.show.criteria"), style="bold underline"))
            parts.append(criteria)
        if detail.warnings:
            parts.append(Text(""))
            for warning in detail.warnings:
                line = label(f"venues.warning.{warning.code}", warning.code)
                if warning.note:
                    line += f" — {warning.note}"
                parts.append(Text("⚠ " + line, style="bold red"))
        disclaimer = detail.disclaimer.get(state.locale) if detail.disclaimer is not None else None
        if disclaimer is None and profile.get("kind") == "tier":
            disclaimer = msg("venues.disclaimer.tier")
        if disclaimer:
            parts.append(Text(""))
            parts.append(Text(disclaimer, style="dim"))
    return Group(*parts)


@venue_app.command("show", cls=LocalizedCommand)
@cli_command
def venue_show(ctx: typer.Context, venue_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    catalog = _catalog(state)
    profile = find_profile(_profiles(catalog), venue_id)
    target = _target_of(profile, _targets(catalog))
    detail = _local_detail(state, str(profile["id"]))
    payload: dict[str, Any] = {**profile, "target": target}
    if detail is not None:
        payload["profile"] = detail.model_dump(mode="json", exclude_none=True)
    state.result(payload, lambda: state.print(_render_show(state, profile, target, detail)))


# ============================================================================================
# venue target add / remove / list
# ============================================================================================


def _target_rows(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Targets in priority order (the first primary one is the main target), with profile names."""
    profiles = {str(p["id"]).casefold(): p for p in _profiles(catalog)}
    rows = []
    for index, target in enumerate(_targets(catalog)):
        resolved = target.get("profile_id")
        profile = profiles.get(str(resolved or target["id"]).casefold())
        rows.append(
            {
                "id": target["id"],
                "priority": target.get("priority"),
                "profile_id": resolved if resolved is not None else (profile or {}).get("id"),
                "name": (profile or {}).get("name"),
                "kind": (profile or {}).get("kind"),
                "rank": _rank_text(profile) if profile else None,
                "weight_profile": target.get("weight_profile"),
                "_order": (_PRIORITY_ORDER.get(str(target.get("priority")), 3), index),
            }
        )
    rows.sort(key=lambda r: r["_order"])
    for row in rows:
        row.pop("_order")
    return rows


def _render_targets(state: AppState, rows: list[dict[str, Any]]) -> None:
    if not rows:
        state.text(msg("cli.venue.target.none"), style="yellow")
        return
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.venue.col.priority"), no_wrap=True)
    table.add_column(msg("cli.col.id"), no_wrap=True)
    table.add_column(msg("cli.col.name"), overflow="fold", ratio=3)
    table.add_column(msg("cli.venue.col.rank"), overflow="fold")
    for row in rows:
        unresolved = row.get("profile_id") is None
        table.add_row(
            _priority_text(row.get("priority")),
            Text(str(row["id"]), style="bold"),
            Text(msg("cli.venue.target.unresolved"), style="red")
            if unresolved
            else render.cell(row.get("name")),
            render.cell(row.get("rank")),
        )
    state.print(table)


def _workspace_catalog(state: AppState) -> dict[str, Any]:
    state.require_workspace()
    return _catalog(state)


def _save_targets(state: AppState, targets: list[dict[str, Any]]) -> dict[str, Any]:
    """Replace ``[[venues.targets]]`` (``PATCH …/config``; the server refreshes card conclusions)."""
    body = [{"id": str(t["id"]), "priority": str(t.get("priority") or "primary")} for t in targets]
    state.ws_call(state.client().patch_config, {"venues": {"targets": body}})
    return state.ws_call(state.client().venues, locale=state.locale)


@target_app.command("list", cls=LocalizedCommand)
@cli_command
def target_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    rows = _target_rows(_workspace_catalog(state))
    state.result({"items": rows}, lambda: _render_targets(state, rows))


@target_app.command("add", cls=LocalizedCommand)
@cli_command
def target_add(
    ctx: typer.Context,
    venue_id: Annotated[str, typer.Argument()],
    priority: Annotated[Priority | None, typer.Option("--priority", "-p")] = None,
) -> None:
    """Add (or re-prioritise) a target. Without ``--priority`` a new target is the primary one while
    the project has none, else a secondary one (a project has one primary target); an existing
    target keeps its priority."""
    state = get_state(ctx)
    catalog = _workspace_catalog(state)
    profile = find_profile(_profiles(catalog), venue_id)
    pid = str(profile["id"])
    targets = [{"id": t["id"], "priority": t.get("priority") or "primary"} for t in _targets(catalog)]
    existing = _target_of(profile, _targets(catalog))
    if priority is None:
        if existing is not None:
            priority = Priority(str(existing.get("priority") or "primary"))
        elif any(t["priority"] == "primary" for t in targets):
            priority = Priority.secondary
        else:
            priority = Priority.primary
    if existing is not None and existing.get("priority") == priority.value:
        outcome = "unchanged"
    else:
        outcome = "updated" if existing is not None else "added"
        if existing is not None:
            for t in targets:
                if t["id"] == existing["id"]:
                    t["priority"] = priority.value
        else:
            targets.append({"id": pid, "priority": priority.value})
        catalog = _save_targets(state, targets)
    rows = _target_rows(catalog)
    name = render.s(profile.get("name"))
    prio = label(f"venues.priority.{priority.value}", priority.value)

    def show() -> None:
        state.text(msg(f"cli.venue.target.{outcome}", id=pid, name=name, priority=prio), style="green")
        _render_targets(state, rows)

    state.result({"result": outcome, "id": pid, "priority": priority.value, "items": rows}, show)


@target_app.command("remove", cls=LocalizedCommand)
@cli_command
def target_remove(ctx: typer.Context, venue_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    catalog = _workspace_catalog(state)
    targets = _targets(catalog)
    wanted = venue_id.strip().casefold()
    match = next(
        (
            t
            for t in targets
            if wanted in (str(t["id"]).casefold(), str(t.get("profile_id") or "").casefold())
            or str(t.get("profile_id") or t["id"]).casefold().split("/", 1)[-1] == wanted
        ),
        None,
    )
    if match is None:
        try:  # the profile's other spelling (``ccf-b-ai-ml-conf`` for ``tier/ccf-b-ai-ml-conf``)
            match = _target_of(find_profile(_profiles(catalog), venue_id), targets)
        except CliError:
            match = None
    if match is None:
        raise CliError("cli.venue.not_a_target", f"{venue_id} is not a target", details={"id": venue_id})
    remaining = [{"id": t["id"], "priority": t.get("priority")} for t in targets if t is not match]
    rows = _target_rows(_save_targets(state, remaining))

    def show() -> None:
        state.text(msg("cli.venue.target.removed", id=str(match["id"])), style="green")
        _render_targets(state, rows)

    state.result({"result": "removed", "id": match["id"], "items": rows}, show)
