"""Venue commands (plan §5.4, D9): profiles, targets and the ranking lists the user holds.

* ``venue list|show`` and ``venue target add|remove|list``: profiles and targets come from ``GET
  /workspaces/{ws}/venues`` (profile names in the interface language); targets are the project setting
  ``[[venues.targets]]`` (``{id, priority}``), changed with ``PATCH /workspaces/{ws}/config`` (lists
  replace, so the whole list is sent). The server recomputes the card conclusions when the targets
  change. Outside a workspace ``venue list`` / ``venue show`` read the built-in and user profiles
  directly (``orange_core.venues``, the same summary as the server's: nothing is written). ``venue show``
  adds the profile's details (scope, review criteria, evidence bar …) read the same way.
* ``venue import FILE`` (a CSV rank list: JCR, CAS, SJR, a university list …), ``venue data`` /
  ``venue data remove KEY``, ``venue rank QUERY``, ``venue download ccf|doaj`` and ``venue facts QUERY``
  go through the server (``/api/venues/...``); the lists live in ``~/.orange/venues/imports`` and never
  leave the machine. Downloads are explicit: they contact only the hosts printed first.

Profiles are flagged where the interface must say so: stale data (§5.21 "数据可能已过时"),
low-confidence-only targets (§5.4 item 5 "低置信度估计") and built-in files that fail their SHA-256
check (§5.8).
"""

from __future__ import annotations

import base64
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands.venue_profiles import profile_app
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

__all__ = ["find_profile", "venue_app"]

venue_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
target_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
venue_app.add_typer(target_app, name="target")
venue_app.add_typer(profile_app, name="profile")


class VenueKind(StrEnum):
    tier = "tier"
    venue = "venue"


class ShowLayer(StrEnum):
    builtin = "builtin"
    user = "user"
    project = "project"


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
    """Same shape as the server's profile entries (both use ``orange_core.venues.summary``)."""
    from orange_core.venues.summary import profile_summary

    return profile_summary(entry, locale)


def _catalog(state: AppState) -> dict[str, Any]:
    """``{profiles, targets, problems}`` — from the server for a workspace, else read locally."""
    if state.workspace(required=False) is not None:
        data = state.ws_call(state.client().venues, locale=state.locale)
        return data if isinstance(data, dict) else {}
    from orange_core.venues.reader import field_error_text

    registry = _local_registry(state)
    profiles = [_profile_json(e, state.locale) for e in registry.entries()]
    broken = [
        {
            "layer": b.layer,
            "file": b.file,
            "errors": [{**e.model_dump(mode="json"), "message": field_error_text(e, state.locale)} for e in b.errors],
        }
        for b in registry.load().broken
    ]
    return {"profiles": profiles, "targets": [], "problems": list(registry.problems), "broken": broken}


def _other_problems(state: AppState, problems: list[str], broken: list[dict[str, Any]]) -> list[str]:
    """The problems that are not about a file already listed as broken."""
    if not broken:
        return problems
    registry = _local_registry(state)
    listed = {
        (root / str(b.get("file"))).resolve()
        for b in broken
        if (root := registry.layer_root(str(b.get("layer")))) is not None
    }
    return [p for p in problems if Path(p.split(": ", 1)[0]).resolve() not in listed]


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


def _local_detail(state: AppState, profile_id: str, layer: str | None = None) -> Any:
    """The full profile (``VenueProfile``) read from the profile files, or ``None``."""
    try:
        return _local_registry(state).entry(profile_id, layer).profile
    except Exception:  # not readable here (e.g. another machine's layer): the summary is enough
        return None


# ============================================================================================
# labels
# ============================================================================================


def _system_short(system: Any) -> str:
    return label(f"cli.venue.system.{system}", str(system).upper())


def _system_label(system: Any) -> str:
    return label(f"venues.system.{system}", str(system))


def _tier_label(tier: Any) -> str:
    return label(f"venues.tier.{tier}", str(tier)) if tier is not None else "—"


def _imported(profile: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = (profile or {}).get("imported_ranks")
    return [r for r in raw if isinstance(r, dict) and r.get("system")] if isinstance(raw, list) else []


def _rank_text(profile: dict[str, Any]) -> str:
    """The profile's own ranks, then ranks from imported lists for systems the profile does not rank
    (one per system: the lists come ordered, evaluation basis first)."""
    systems = profile.get("systems") if isinstance(profile.get("systems"), dict) else {}
    if not systems and profile.get("system"):
        systems = {profile["system"]: profile.get("tier")}
    parts = [
        msg("venues.rank", system=_system_short(system), tier=_tier_label(tier))
        for system, tier in systems.items()
    ]
    seen = set(systems)
    for rank in _imported(profile):
        if rank["system"] in seen:
            continue
        seen.add(rank["system"])
        parts.append(
            msg("venues.rank", system=_system_short(rank["system"]), tier=_tier_label(rank.get("tier")))
        )
    return ", ".join(parts)


def _stale(profile: dict[str, Any] | None) -> list[str]:
    raw = (profile or {}).get("stale_fields")
    return [str(f) for f in raw if f] if isinstance(raw, list) else []


def _marks(profile: dict[str, Any] | None) -> str:
    """``⚠`` stale data, ``≈`` low-confidence estimate only, ``✗`` built-in file fails its checksum."""
    marks = ""
    if _stale(profile):
        marks += "⚠"
    if (profile or {}).get("low_confidence_only"):
        marks += "≈"
    if (profile or {}).get("verified") is False:
        marks += "✗"
    if (profile or {}).get("unconfirmed_fields"):
        marks += "?"
    return marks


def _mark_notes(profiles: Iterable[dict[str, Any]]) -> list[str]:
    """Footnotes for the marks used in a listing."""
    used = "".join(_marks(p) for p in profiles)
    notes = []
    if "⚠" in used:
        notes.append(msg("cli.venue.note.stale"))
    if "≈" in used:
        notes.append(msg("cli.venue.note.low_estimate"))
    if "✗" in used:
        notes.append(msg("cli.venue.note.unverified"))
    if "?" in used:
        notes.append(msg("cli.venue.note.unconfirmed"))
    return notes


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


def _layer_text(profile: dict[str, Any]) -> str:
    """The profile's layer, and what it replaces."""
    layer = str(profile.get("layer"))
    text = label(f"cli.layer.{layer}", layer)
    replaces = profile.get("replaces") or []
    if replaces:
        text += ", " + msg("cli.venue.replaces", layer=label(f"cli.layer.{replaces[-1]}", str(replaces[-1])))
    return text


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
        name = Text(render.s(profile.get("name")))
        marks = _marks(profile)
        if marks:
            name.append(f" {marks}", style="yellow")
        if profile.get("layer") in ("user", "workspace"):
            name.append(f" [{_layer_text(profile)}]", style="dim")
        table.add_row(
            Text(str(profile["id"]), style="bold" if target else ""),
            name,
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

    broken = [b for b in catalog.get("broken") or [] if isinstance(b, dict)]

    def show() -> None:
        for item in broken:
            errors = "; ".join(f"{e.get('field') or '-'}: {e.get('message')}" for e in item.get("errors") or [])
            layer = label(f"cli.layer.{item.get('layer')}", str(item.get("layer")))
            state.note(msg("cli.venue.broken", layer=layer, file=item.get("file"), errors=errors), style="yellow")
        if not profiles:
            state.text(msg("cli.venue.none"), style="yellow")
        else:
            _render_list(state, profiles, targets)
            for note in _mark_notes(profiles):
                state.text(note, style="dim")
            state.text(msg("cli.venue.count", count=len(profiles)), style="dim")
            if state.workspace(required=False) is not None:
                state.text(msg("cli.venue.list_hint"), style="dim")
        for problem in _other_problems(state, problems, broken):
            state.note(msg("cli.venue.problem", problem=problem), style="yellow")

    state.result({"items": profiles, "targets": targets, "problems": problems, "broken": broken}, show)


def _detail_rows(detail: Any, locale: str) -> list[tuple[str, Any]]:
    rows: list[tuple[str, Any]] = []
    scope = detail.scope
    rows.append((msg("cli.venue.show.scope"), Text(scope.summary.get(locale))))
    if scope.topics:
        rows.append((msg("cli.venue.show.topics"), Text(", ".join(scope.topics))))
    dist = getattr(scope, "topic_distribution", None)
    if dist is not None and dist.topics:
        shares = ", ".join(
            f"{t.name} {msg('common.percent', value=t.share)}" for t in dist.topics[:8]
        )
        rows.append(
            (
                msg("cli.venue.show.topic_distribution"),
                Text(
                    msg(
                        "cli.venue.show.topic_distribution_value",
                        topics=shares,
                        works=dist.works,
                        start=dist.from_year,
                        end=dist.to_year,
                        date=dist.retrieved_at.isoformat(),
                    )
                ),
            )
        )
    if getattr(detail, "exemplars", None):
        rows.append(
            (msg("cli.venue.show.exemplars"), Text("\n".join(f"https://doi.org/{d}" for d in detail.exemplars)))
        )
    if getattr(detail, "openalex_id", None):
        rows.append((msg("cli.venue.show.openalex_id"), Text(f"{detail.openalex_id} (https://openalex.org/{detail.openalex_id})")))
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
            counts = f" ({msg(f'venues.page_count.{length.counts}')})" if length.counts else ""
            bits.append(msg("cli.venue.show.pages", count=length.pages) + counts)
        if length.words:
            bits.append(msg("cli.venue.show.words", count=length.words))
        if length.uncounted_sections:
            bits.append(msg("cli.venue.show.uncounted", sections=", ".join(length.uncounted_sections)))
        if length.notes:
            bits.append(length.notes)
        rows.append((msg("cli.venue.show.length"), Text("; ".join(bits))))
    if detail.author_names:
        rows.append((msg("cli.venue.show.author_names"), Text(msg(f"venues.author_names.{detail.author_names}"))))
    if detail.review_cycle:
        rows.append((msg("cli.venue.show.review_cycle"), Text(detail.review_cycle)))
    if detail.acceptance_rate is not None:
        rate = detail.acceptance_rate
        text = msg("common.percent", value=rate.value)
        if rate.year:
            text += f" ({rate.year})"
        source = rate.source or msg("cli.venue.show.no_source")
        rows.append((msg("cli.venue.show.acceptance_rate"), Text(f"{text} — {source}")))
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


def _confidence_text(profile: dict[str, Any]) -> Text:
    """The confidence cap, and for a target without public review data the low-estimate sentence."""
    value = profile.get("default_confidence")
    text = Text(label(f"venues.confidence.{value}", render.s(value)))
    if profile.get("low_confidence_only"):
        text.append("\n" + msg("venues.confidence.low_estimate"), style="dim")
    return text


def _date(value: Any) -> str:
    return str(value)[:10] if value else "—"


def _ranks_table(ranks: list[dict[str, Any]]) -> Table:
    """Imported ranks: system (basis systems first and marked), tier, edition, source, licence, date."""
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.venue.col.system"), overflow="fold")
    table.add_column(msg("cli.venue.col.tier"), no_wrap=True)
    table.add_column(msg("cli.venue.col.edition"), overflow="fold")
    table.add_column(msg("cli.venue.col.source"), overflow="fold", ratio=2)
    table.add_column(msg("cli.venue.col.licence"), overflow="fold", ratio=2)
    table.add_column(msg("cli.venue.col.retrieved"), no_wrap=True)
    for rank in ranks:
        system = Text(_system_label(rank["system"]), style="bold" if rank.get("in_basis") else "")
        if rank.get("in_basis"):
            system.append(f" ({msg('cli.venue.basis')})", style="green")
        tier = Text(_tier_label(rank.get("tier")))
        if rank.get("unconfirmed"):
            tier.append(f" ({msg('venues.rank.unconfirmed')})", style="yellow")
        table.add_row(
            system,
            tier,
            render.cell(rank.get("edition")),
            render.cell(rank.get("source")),
            render.cell(rank.get("license")),
            _date(rank.get("retrieved_at")),
        )
    return table


def _attribution_lines(rows: Iterable[dict[str, Any]], key: str = "attribution") -> list[str]:
    """``Data: DOAJ (doaj.org), CC BY-SA 4.0`` … once per source that needs attribution."""
    keys = sorted({str(r[key]) for r in rows if isinstance(r, dict) and r.get(key)})
    return [label(f"venues.attribution.{k}", k) for k in keys]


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
    stale = _stale(profile)
    if stale:
        parts.append(Text("⚠ " + msg("venues.stale.fields", fields=", ".join(stale)), style="yellow"))
    if profile.get("verified") is False:
        parts.append(Text("✗ " + msg("venues.verified.no"), style="bold red"))
    if profile.get("unconfirmed_fields"):
        fields = ", ".join(str(f) for f in profile["unconfirmed_fields"])
        parts.append(Text("? " + msg("venues.unconfirmed.fields", fields=fields), style="yellow"))
    rows: list[tuple[str, Any]] = [
        (
            msg("cli.venue.col.target"),
            _priority_text(target.get("priority"))
            if target
            else Text(msg("cli.venue.show.not_target"), style="dim"),
        ),
        (msg("cli.venue.show.confidence_cap"), _confidence_text(profile)),
        (
            msg("cli.venue.show.source"),
            Text(
                _layer_text(profile)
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
    ranks = _imported(profile)
    if ranks:
        parts.append(Text(""))
        parts.append(Text(msg("cli.venue.ranks.title"), style="bold underline"))
        parts.append(_ranks_table(ranks))
        parts.extend(Text(line, style="dim") for line in _attribution_lines(ranks))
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
def venue_show(
    ctx: typer.Context,
    venue_id: Annotated[str, typer.Argument()],
    layer: Annotated[ShowLayer | None, typer.Option("--layer")] = None,
) -> None:
    state = get_state(ctx)
    catalog = _catalog(state)
    profile = find_profile(_profiles(catalog), venue_id)
    target = _target_of(profile, _targets(catalog))
    wanted = None if layer is None else "workspace" if layer is ShowLayer.project else layer.value
    if wanted is not None:  # another definition of the id, e.g. the replaced built-in one
        entry = _local_registry(state).entry(str(profile["id"]), wanted)
        profile = _profile_json(entry, state.locale)
    detail = _local_detail(state, str(profile["id"]), wanted)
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
                "stale_fields": target.get("stale_fields") or _stale(profile),
                "low_confidence_only": bool(
                    target.get("low_confidence_only") or (profile or {}).get("low_confidence_only")
                ),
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
        name = Text(render.s(row.get("name")))
        marks = _marks(row)
        if marks:
            name.append(f" {marks}", style="yellow")
        table.add_row(
            _priority_text(row.get("priority")),
            Text(str(row["id"]), style="bold"),
            Text(msg("cli.venue.target.unresolved"), style="red") if unresolved else name,
            render.cell(row.get("rank")),
        )
    state.print(table)
    for note in _mark_notes(rows):
        state.text(note, style="dim")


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


# ============================================================================================
# ranking lists: venue import / data / rank / download / facts
# ============================================================================================


data_app = typer.Typer(invoke_without_command=True, cls=LocalizedGroup)
venue_app.add_typer(data_app, name="data")


class ListType(StrEnum):
    journal = "journal"
    conference = "conference"


class DownloadSource(StrEnum):
    ccf = "ccf"
    doaj = "doaj"


def download_hosts(which: str) -> tuple[str, ...]:
    """The hosts a download may contact (printed before anything is fetched), from the downloaders
    themselves; the server refuses any other host, redirects included."""
    from orange_core.venues.ccf import CCF_HOSTS
    from orange_core.venues.doaj import DOAJ_HOSTS

    return {"ccf": CCF_HOSTS, "doaj": DOAJ_HOSTS}[which]

#: row-level import warnings shown per list (the rest is counted); file-level ones are always shown
_MAX_ROW_WARNINGS = 15


def _in_workspace(state: AppState, fn: Any) -> Any:
    """``fn(workspace_id | None)``: inside a workspace the server records the change there
    (``venue.imported``) and applies the project's privacy settings."""
    if state.workspace(required=False) is None:
        return fn(None)
    return state.ws_call(fn)


def _warning_lines(state: AppState, warnings: list[Any], seen: set[tuple[Any, ...]] | None = None) -> None:
    """Import warnings: the JCR data-year warning stands out in its own paragraph; row warnings are
    capped (the count of the rest is shown). ``seen`` (shared by the results of one import) drops a
    warning already shown for another list."""
    items = []
    for w in warnings:
        if not isinstance(w, dict):
            continue
        key = (w.get("code"), w.get("row"), w.get("message"))
        if seen is not None:
            if key in seen:
                continue
            seen.add(key)
        items.append(w)
    rows = [w for w in items if w.get("row") is not None]
    for w in items:
        if w.get("row") is not None:
            continue
        text = str(w.get("message") or w.get("code") or "")
        if w.get("code") in ("jcr_year_warning", "ccf_official_unavailable", "ccf_official_kept"):
            state.text("")
            state.text("⚠ " + text, style="bold yellow")
            state.text("")
        else:
            state.text("  • " + text, style="yellow")
    for w in rows[:_MAX_ROW_WARNINGS]:
        state.text("  • " + str(w.get("message") or w.get("code") or ""), style="yellow")
    if len(rows) > _MAX_ROW_WARNINGS:
        state.text(
            "  " + msg("cli.venue.import.more_warnings", count=len(rows) - _MAX_ROW_WARNINGS), style="dim"
        )


def _results(data: Any) -> list[dict[str, Any]]:
    raw = data.get("results") if isinstance(data, dict) else None
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


@venue_app.command("import", cls=LocalizedCommand)
@cli_command
def venue_import(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument()],
    system: Annotated[str | None, typer.Option("--system")] = None,
    edition: Annotated[str | None, typer.Option("--edition")] = None,
    source: Annotated[str | None, typer.Option("--source")] = None,
    license: Annotated[str | None, typer.Option("--license")] = None,
    venue_type: Annotated[ListType | None, typer.Option("--type")] = None,
    tier: Annotated[str | None, typer.Option("--tier")] = None,
) -> None:
    """Import a CSV rank list into ``~/.orange/venues/imports`` (``POST /venues/imports`` with the
    file's absolute path; the server reads it on this machine). ``--tier`` fills rows without a tier
    (a CSSCI / CSCD list without a level column); single-tier lists (SCI, Scopus, EI) need none."""
    state = get_state(ctx)
    path = file.expanduser().resolve()
    if not path.is_file():
        raise CliError("cli.venue.import.no_file", f"{path} is not a file", details={"path": str(path)})
    body: dict[str, Any] = {"path": str(path)}
    for key, value in (
        ("system", system),
        ("edition", edition),
        ("source", source),
        ("license", license),
        ("tier", tier),
    ):
        if value is not None and value.strip():
            body[key] = value.strip()
    if venue_type is not None:
        body["venue_type"] = venue_type.value
    client = state.client()
    try:
        data = _in_workspace(
            state,
            lambda ws: client.import_venue_list(
                {**body, **({"workspace": ws} if ws else {})}, locale=state.locale
            ),
        )
    except OrangeApiError as exc:
        details = exc.details if isinstance(exc.details, dict) else {}
        if exc.code == "venues.import_failed" and details.get("hint") == "edition" and edition is None:
            raise CliError("cli.venue.import.need_edition", exc.message, details={"file": path.name}) from exc
        if exc.code == "venues.import_failed" and details.get("hint_system") and system is None:
            raise CliError("cli.venue.import.need_system", exc.message, details={"file": path.name}) from exc
        if exc.code == "venues.import_failed" and details.get("hint_tier") and tier is None:
            raise CliError("cli.venue.import.need_tier", exc.message, details={"file": path.name}) from exc
        raise
    results = _results(data)

    def show() -> None:
        seen: set[tuple[Any, ...]] = set()
        for result in results:
            state.text(
                msg(
                    "cli.venue.import.done",
                    count=int(result.get("count") or 0),
                    system=_system_label(result.get("system")),
                    edition=render.s(result.get("edition")),
                    total=int(result.get("total") or 0),
                ),
                style="green",
            )
            if result.get("skipped"):
                state.text(
                    "  " + msg("cli.venue.import.skipped", count=int(result["skipped"])), style="yellow"
                )
            _warning_lines(state, result.get("warnings") or [], seen)
        state.text(msg("cli.venue.import.licence_note"), style="dim")

    state.result({"results": results, "items": _lists(data)}, show)


def _lists(data: Any) -> list[dict[str, Any]]:
    raw = data.get("items") if isinstance(data, dict) else None
    return [i for i in raw if isinstance(i, dict)] if isinstance(raw, list) else []


def _render_lists(state: AppState, lists: list[dict[str, Any]]) -> None:
    if not lists:
        state.text(msg("cli.venue.data.none"), style="yellow")
        return
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.venue.col.key"), no_wrap=True)
    table.add_column(msg("cli.venue.col.system"), overflow="fold")
    table.add_column(msg("cli.venue.col.edition"), overflow="fold")
    table.add_column(msg("cli.venue.col.count"), justify="right", no_wrap=True)
    table.add_column(msg("cli.venue.col.retrieved"), no_wrap=True)
    table.add_column(msg("cli.venue.col.licence"), overflow="fold", ratio=2)
    for item in lists:
        count = Text(str(item.get("count") or 0))
        if item.get("unconfirmed"):
            count.append(
                f" ({msg('venues.data.unconfirmed', count=int(item['unconfirmed']))})", style="yellow"
            )
        licences = item.get("licenses") if isinstance(item.get("licenses"), list) else []
        table.add_row(
            Text(str(item.get("key") or ""), style="bold"),
            render.cell(item.get("label") or item.get("system")),
            render.cell(item.get("edition")),
            count,
            _date(item.get("retrieved_at")),
            render.cell("; ".join(str(x) for x in licences)),
        )
    state.print(table)
    for line in _list_attribution_lines(lists):
        state.text(line, style="dim")


def _list_attribution_lines(lists: list[dict[str, Any]]) -> list[str]:
    """Every attribution the lists need (a CCF list mixes the official PDF, OpenAlex and ccf-deadlines
    data), once each, in the server's order."""
    keys: list[str] = []
    for item in lists:
        for key in item.get("attributions") or []:
            if isinstance(key, str) and key and key not in keys:
                keys.append(key)
    return [label(f"venues.attribution.{k}", k) for k in keys]


@data_app.callback(invoke_without_command=True)
@cli_command
def data_list(ctx: typer.Context) -> None:
    """The ranking lists the user imported or downloaded (``GET /venues/imports``)."""
    if ctx.invoked_subcommand is not None:
        return
    state = get_state(ctx)
    lists = _lists(state.client().venue_lists(locale=state.locale))
    state.result({"items": lists}, lambda: _render_lists(state, lists))


@data_app.command("remove", cls=LocalizedCommand)
@cli_command
def data_remove(ctx: typer.Context, key: Annotated[str, typer.Argument()]) -> None:
    """Delete one list (``DELETE /venues/imports/{key}``; the key is shown by ``orange venue data``)."""
    state = get_state(ctx)
    data = state.client().remove_venue_list(key.strip(), locale=state.locale)
    removed = data.get("removed") if isinstance(data, dict) and isinstance(data.get("removed"), dict) else {}

    def show() -> None:
        state.text(
            msg(
                "cli.venue.data.removed",
                system=render.s(removed.get("label") or removed.get("system")),
                edition=render.s(removed.get("edition")),
                count=int(removed.get("count") or 0),
            ),
            style="green",
        )

    state.result({"removed": removed}, show)


def _rank_rows_table(rows: list[dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.venue.col.venue"), overflow="fold", ratio=3)
    table.add_column(msg("cli.venue.facts.issn"), no_wrap=True)
    table.add_column(msg("cli.venue.col.system"), overflow="fold")
    table.add_column(msg("cli.venue.col.tier"), no_wrap=True)
    table.add_column(msg("cli.venue.col.edition"), overflow="fold")
    table.add_column(msg("cli.venue.col.source"), overflow="fold", ratio=2)
    for row in rows:
        name = Text(render.s(row.get("name")))
        if row.get("abbr"):
            name.append(f" ({row['abbr']})", style="dim")
        tier = Text(_tier_label(row.get("tier")))
        if row.get("unconfirmed"):
            tier.append(f" ({msg('venues.rank.unconfirmed')})", style="yellow")
        issns = " / ".join(str(x) for x in (row.get("issn"), row.get("eissn")) if x)
        table.add_row(
            name,
            render.cell(issns),
            render.cell(_system_label(row.get("system"))),
            tier,
            render.cell(row.get("edition")),
            render.cell(row.get("source")),
        )
    return table


@venue_app.command("rank", cls=LocalizedCommand)
@cli_command
def venue_rank(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument()],
    system: Annotated[list[str] | None, typer.Option("--system")] = None,
) -> None:
    """Ranks of a venue in the local lists, by ISSN, name or short name (``GET /venues/ranks``; offline)."""
    state = get_state(ctx)
    systems = ",".join(s.strip() for s in system or [] if s.strip()) or None
    data = state.client().venue_ranks(query, systems=systems, locale=state.locale)
    rows = _lists(data)
    attributions = [str(a) for a in (data.get("attributions") if isinstance(data, dict) else None) or [] if a]

    def show() -> None:
        if not rows:
            state.text(msg("cli.venue.rank.none", query=query), style="yellow")
            return
        state.print(_rank_rows_table(rows))
        for line in attributions:
            state.text(line, style="dim")

    state.result({"items": rows, "attributions": attributions}, show)


def _report_line(report: dict[str, Any]) -> str:
    counts = report.get("counts") if isinstance(report.get("counts"), dict) else {}
    return msg(
        "cli.venue.download.report",
        official="yes" if report.get("official") else "no",
        entries=sum(int(v) for v in counts.values() if isinstance(v, int)),
        matched=int(report.get("matched") or 0),
        conflicts=len(report.get("tier_conflicts") or []),
        unconfirmed=len(report.get("unconfirmed") or []),
    )


def _download_attributions(
    which: str, results: list[dict[str, Any]], report: dict[str, Any] | None
) -> list[str]:
    if which == "doaj":
        return [msg("venues.attribution.doaj")]
    keys = []
    if report and report.get("official"):
        keys.append("ccf_official")
    hosts = set(report.get("hosts") or []) if report else set()
    if "api.openalex.org" in hosts:
        keys.append("openalex")
    if "ccfddl.com" in hosts or any(r.get("system") == "core" for r in results):
        keys.append("ccfddl")
    return [msg(f"venues.attribution.{k}") for k in keys]


@venue_app.command("download", cls=LocalizedCommand)
@cli_command
def venue_download(
    ctx: typer.Context,
    source: Annotated[DownloadSource, typer.Argument()],
    file: Annotated[Path | None, typer.Option("--file", "-f")] = None,
) -> None:
    """Download an open list on this machine (``POST /venues/downloads/{ccf|doaj}``): the CCF list (the
    official PDF from www.ccf.org.cn, with ISSNs from OpenAlex and dblp keys / CORE ranks from
    ccf-deadlines) or the DOAJ journal list. Only the named hosts are contacted; nothing about the
    project is sent. A project whose literature access is off refuses (``venues.offline``).
    ``--file PATH`` (ccf only) instead reads the official list from a PDF the user saved from the CCF
    site (``POST /venues/imports/ccf``); the PDF is read on this machine and www.ccf.org.cn is never
    contacted."""
    state = get_state(ctx)
    which = source.value
    if file is not None and which != "ccf":
        raise CliError(
            "cli.venue.download.file_only_ccf", "--file works only with ccf", exit_code=2
        )
    client = state.client()
    if file is not None:
        from orange_core.venues.ccf import CCF_LANDING_URL, MAX_PDF_BYTES

        path = file.expanduser().resolve()
        if not path.is_file():
            raise CliError("cli.venue.import.no_file", f"{path} is not a file", details={"path": str(path)})
        if path.stat().st_size > MAX_PDF_BYTES:
            raise CliError(
                "venues.ccf_file_rejected",
                "the PDF is larger than the import limit",
                details={"reason": "too_large", "url": CCF_LANDING_URL},
            )
        hosts = tuple(h for h in download_hosts("ccf") if h != "www.ccf.org.cn")
        state.note(msg("cli.venue.download.file_note", file=str(path), hosts=", ".join(hosts)))
        content = base64.b64encode(path.read_bytes()).decode("ascii")
        data = _in_workspace(
            state, lambda ws: client.import_ccf_file(content, workspace=ws, locale=state.locale)
        )
    else:
        state.note(msg("cli.venue.download.hosts", hosts=", ".join(download_hosts(which))))
        data = _in_workspace(
            state, lambda ws: client.download_venue_list(which, workspace=ws, locale=state.locale)
        )
    results = _results(data)
    report = data.get("report") if isinstance(data, dict) and isinstance(data.get("report"), dict) else None
    attributions = _download_attributions(which, results, report)
    # open data reused from this computer (a kept official list, merged ISSNs) needs its attribution too
    written = {(r.get("system"), r.get("edition")) for r in results}
    reused = [i for i in _lists(data) if (i.get("system"), i.get("edition")) in written]
    for line in _list_attribution_lines(reused):
        if line not in attributions:
            attributions.append(line)

    def show() -> None:
        seen: set[tuple[Any, ...]] = set()
        for result in results:
            count = int(result.get("count") or 0)
            total = int(result.get("total") or 0)
            if not (count == 0 and total > 0):  # a kept list was not written again
                state.text(
                    msg(
                        "cli.venue.download.done",
                        count=count,
                        system=_system_label(result.get("system")),
                        edition=render.s(result.get("edition")),
                    ),
                    style="green",
                )
            _warning_lines(state, result.get("warnings") or [], seen)
        if report is not None:
            state.text(_report_line(report))
        for line in attributions:
            state.text(line, style="dim")

    payload: dict[str, Any] = {"results": results, "attributions": attributions}
    if report is not None:
        payload["report"] = report
    state.result(payload, show)


def _yes_no(value: Any) -> str:
    if value is None:
        return "—"
    return msg("cli.venue.facts.yes") if value else msg("cli.venue.facts.no")


def _facts_rows(facts: dict[str, Any]) -> list[tuple[str, Any]]:
    issns = [str(x) for x in facts.get("issns") or [] if x]
    rows: list[tuple[str, Any]] = [
        (msg("cli.venue.facts.publisher"), render.s(facts.get("publisher"))),
        (msg("cli.venue.facts.issn"), ", ".join(issns) or render.s(facts.get("issn_l"))),
        (msg("cli.venue.facts.type"), render.s(facts.get("type"))),
        (msg("cli.venue.facts.open_access"), _yes_no(facts.get("is_oa"))),
        (msg("cli.venue.facts.doaj"), _yes_no(facts.get("is_in_doaj"))),
    ]
    if facts.get("apc_usd") is not None:
        rows.append((msg("cli.venue.facts.apc"), str(facts["apc_usd"])))
    for key, field in (("works", "works_count"), ("citations", "cited_by_count"), ("h_index", "h_index")):
        if facts.get(field) is not None:
            rows.append((msg(f"cli.venue.facts.{key}"), str(facts[field])))
    if facts.get("homepage_url"):
        rows.append((msg("cli.venue.facts.homepage"), str(facts["homepage_url"])))
    topics = [str(x) for x in facts.get("topics") or [] if x]
    if topics:
        rows.append((msg("cli.venue.facts.topics"), ", ".join(topics)))
    return rows


def _doaj_rows(doaj: dict[str, Any]) -> list[tuple[str, Any]]:
    rows: list[tuple[str, Any]] = []
    if doaj.get("doaj_url"):
        rows.append(("DOAJ", str(doaj["doaj_url"])))
    if doaj.get("apc") is not None:
        amount = f" ({doaj['apc_amount']})" if doaj.get("apc_amount") else ""
        rows.append((msg("cli.venue.facts.apc_doaj"), _yes_no(doaj.get("apc")) + amount))
    if doaj.get("journal_license"):
        rows.append((msg("cli.venue.facts.journal_licence"), str(doaj["journal_license"])))
    if doaj.get("languages"):
        rows.append((msg("cli.venue.show.languages"), ", ".join(str(x) for x in doaj["languages"])))
    return rows


@venue_app.command("facts", cls=LocalizedCommand)
@cli_command
def venue_facts(ctx: typer.Context, query: Annotated[str, typer.Argument()]) -> None:
    """OpenAlex facts of a venue (by ISSN or name), its ranks in the local lists and its DOAJ entry
    (``GET /venues/facts``). Only the name or ISSN is sent to OpenAlex; inside a project whose literature
    access is off, only cached answers are used."""
    state = get_state(ctx)
    client = state.client()
    data = _in_workspace(state, lambda ws: client.venue_facts(query, workspace=ws, locale=state.locale))
    data = data if isinstance(data, dict) else {}
    facts = data.get("facts") if isinstance(data.get("facts"), dict) else None
    ranks = [r for r in data.get("imported_ranks") or [] if isinstance(r, dict)]
    doaj = data.get("doaj") if isinstance(data.get("doaj"), dict) else None
    attributions = [str(a) for a in data.get("attributions") or [] if a]

    def show() -> None:
        if facts is None:
            state.text(msg("cli.venue.facts.none", query=query), style="yellow")
        else:
            head = Text(render.s(facts.get("display_name")), style="bold")
            if facts.get("source_url"):
                head.append(f"  {facts['source_url']}", style="dim")
            state.print(head)
            state.print(render.kv_table(_facts_rows(facts)))
        if doaj is not None:
            state.text("")
            state.text(msg("cli.venue.facts.doaj_entry"), style="bold underline")
            state.print(render.kv_table(_doaj_rows(doaj)))
        if ranks:
            state.text("")
            state.text(msg("cli.venue.ranks.title"), style="bold underline")
            state.print(_rank_rows_table(ranks))
        for line in attributions:
            state.text(line, style="dim")

    state.result({"facts": facts, "imported_ranks": ranks, "doaj": doaj, "attributions": attributions}, show)
