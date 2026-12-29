"""``venue profile new|edit|check|copy|delete|export|import``: the user's own venue profiles.

Writing goes through the server (``/api/venues/profiles…``, rules in ``orange_core.venues.own``);
resolving which layer and file an id lives in, and ``check``, read the profile files directly
(nothing is written here). ``project`` on the command line is the ``workspace`` layer.
"""

from __future__ import annotations

import re
import tempfile
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.text import Text

from orange_cli.commands import common
from orange_cli.sdk import OrangeApiError
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    msg,
)

__all__ = ["profile_app"]

profile_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


class Layer(StrEnum):
    project = "project"
    user = "user"


class SourceLayer(StrEnum):
    builtin = "builtin"
    user = "user"
    project = "project"


class Kind(StrEnum):
    venue = "venue"
    tier = "tier"


class VenueTypeChoice(StrEnum):
    journal = "journal"
    conference = "conference"


class DisciplineChoice(StrEnum):
    cs = "cs"
    engineering = "engineering"
    science = "science"
    general = "general"


LayerOption = Annotated[Layer | None, typer.Option("--layer")]
FromLayerOption = Annotated[SourceLayer | None, typer.Option("--from-layer")]
_ID = re.compile(r"^(venue|tier)/[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


def _wire(layer: Layer | str) -> str:
    return "workspace" if str(layer) in ("project", "workspace") else str(layer)


def _default_layer(state: AppState, layer: Layer | None) -> str:
    if layer is not None:
        return _wire(layer)
    return "workspace" if state.workspace(required=False) is not None else "user"


def _workspace(state: AppState) -> str | None:
    """The server's id of the current project (opening it there), ``None`` outside a project."""
    return state.open_on_server() if state.workspace(required=False) is not None else None


def _registry(state: AppState) -> Any:
    from orange_core.venues.loader import VenueRegistry

    handle = state.workspace(required=False)
    return VenueRegistry(handle.root if handle is not None else None)


def _call(state: AppState, method: str, path: str, *, body: Any = None, **params: Any) -> Any:
    params = {**params, "locale": state.locale}
    return state.client().request(method, path, json_body=body, params=params)


def _profile_path(ref: str, suffix: str = "") -> str:
    kind, _, slug = ref.partition("/")
    return f"/venues/profiles/{kind}/{slug}{suffix}"


def _own_entry(state: AppState, ref: str, layer: Layer | None) -> Any:
    """The own definition of ``ref`` (of ``layer``, else the one that applies)."""
    from orange_core.venues.errors import VenueNotFound

    registry = _registry(state)
    try:
        entry = registry.entry(ref, _wire(layer) if layer else None)
    except VenueNotFound as exc:
        raise CliError(
            "cli.venue.not_found", str(exc), details={"id": ref, "has_candidates": "no", "candidates": ""}
        ) from None
    if entry.layer == "builtin":
        raise CliError("cli.venue.builtin", "a built-in profile cannot be changed", details={"id": entry.profile.id})
    return entry


def _is_file(value: str) -> bool:
    return value.casefold().endswith((".yaml", ".yml"))


def _file_layer(state: AppState, name: str, layer: Layer | None) -> str:
    if Path(name).name != name:
        raise CliError("cli.venue.profile.not_a_file_name", "give the file name only", details={"file": name})
    registry = _registry(state)
    roots = {n: p for n, p in registry.layer_roots() if n != "builtin"}
    wanted = [_wire(layer)] if layer else ["workspace", "user"]
    for candidate in wanted:
        if candidate in roots and (roots[candidate] / name).is_file():
            return candidate
    raise CliError("cli.venue.profile.no_file", "no such profile file", details={"file": name})


def _print_errors(state: AppState, errors: list[dict[str, Any]]) -> None:
    for error in errors:
        field = error.get("field") or msg("cli.venue.profile.whole_file")
        state.note(f"  {field}: {error.get('message') or error.get('code')}", style="red")


def _api_errors(exc: OrangeApiError) -> list[dict[str, Any]]:
    errors = (exc.details or {}).get("errors")
    return [e for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []


def _replace_hint(state: AppState, exc: OrangeApiError, target: str) -> None:
    """What ``--replace`` would do about a taken id: overwrite the user's own file of the layer that is
    written, or use theirs next to a definition of a lower layer."""
    if exc.code != "venues.profile_collision" or exc.details.get("reason") == "same_folder":
        return
    overwrites = target in (exc.details.get("layers") or [])
    key = "cli.venue.profile.replace_overwrites" if overwrites else "cli.venue.profile.replace_keeps"
    state.note(msg(key, id=exc.details.get("id")), style="yellow")


def _put_profile(state: AppState, ref: str, body: dict[str, Any]) -> Any:
    try:
        return _call(state, "PUT", _profile_path(ref), body=body)
    except OrangeApiError as exc:
        _replace_hint(state, exc, body["layer"])
        raise


def _keep(state: AppState, text: str) -> None:
    """The user's text is never lost: it is written to a file whose path is printed."""
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", prefix="orange-venue-", suffix=".yaml", delete=False
    ) as handle:
        handle.write(text)
    state.note(msg("cli.venue.profile.kept", path=handle.name), style="yellow")


def _saved(state: AppState, detail: dict[str, Any]) -> None:
    summary = detail.get("summary") or {}
    pid = summary.get("id")

    def show() -> None:
        state.text(
            msg(
                "cli.venue.profile.saved",
                id=pid,
                layer=msg(f"cli.layer.{detail.get('layer')}"),
                version=summary.get("profile_version"),
            ),
            style="green",
        )
        if detail.get("unconfirmed_fields"):
            state.text(
                msg("venues.unconfirmed.fields", fields=", ".join(detail["unconfirmed_fields"])),
                style="yellow",
            )

    state.result(detail, show)


def _require_id(state: AppState, ref: str) -> None:
    """The form of an id, checked before it becomes part of an address."""
    from orange_core.venues.reader import field_error, field_error_text

    if len(ref) <= 80 and _ID.match(ref):
        return
    error = field_error("id", "invalid_id")
    errors = [{**error.model_dump(mode="json"), "message": field_error_text(error, state.locale)}]
    _print_errors(state, errors)
    raise OrangeApiError(
        "venues.profile_invalid", msg("errors.venues.profile_invalid"), details={"errors": errors}
    )


def _wire_values(value: Any) -> Any:
    """YAML reads an unquoted ``2026-12-01`` as a date; the API takes the text."""
    if isinstance(value, dict):
        return {_wire_values(k): _wire_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_wire_values(v) for v in value]
    return value.isoformat() if isinstance(value, date) else value


def _edit_until_saved(state: AppState, text: str, save: Any, *, edit: bool, unchanged_ok: bool) -> Any:
    """Open the editor on ``text`` and ``save`` the result; invalid text is shown with its field errors
    and can be edited again. On every way out without a save (an error, Ctrl-C, "no" or an abort at the
    question) the text is kept in a file."""
    from orange_core.venues.reader import ProfileReadError, field_error_text, strict_load

    current = text
    first = True
    try:
        while True:
            if edit:
                changed = common.edit_text(current, suffix=".yaml")
                if first and changed is None and unchanged_ok:
                    state.result({"changed": False}, lambda: state.text(msg("cli.venue.profile.unchanged")))
                    return None
                current = current if changed is None else changed
            first = False
            try:
                try:
                    return save(current, strict_load(current))
                except ProfileReadError as exc:
                    errors = [
                        {**e.model_dump(mode="json"), "message": field_error_text(e, state.locale)}
                        for e in exc.errors
                    ]
                    raise OrangeApiError(
                        "venues.profile_invalid",
                        msg("errors.venues.profile_invalid"),
                        details={"errors": errors},
                    ) from None
            except OrangeApiError as exc:
                errors = _api_errors(exc)
                if errors:
                    _print_errors(state, errors)
                    if edit and common.is_interactive() and typer.confirm(msg("cli.venue.profile.edit_again")):
                        continue
                raise
    except BaseException:
        _keep(state, current)
        raise


def _dump(profile: dict[str, Any]) -> str:
    return yaml.safe_dump(profile, sort_keys=False, allow_unicode=True, width=120)


@profile_app.command("new", cls=LocalizedCommand)
@cli_command
def profile_new(
    ctx: typer.Context,
    profile_id: Annotated[str | None, typer.Argument()] = None,
    name: Annotated[str | None, typer.Option("--name")] = None,
    kind: Annotated[Kind, typer.Option("--kind")] = Kind.venue,
    venue_type: Annotated[VenueTypeChoice, typer.Option("--type")] = VenueTypeChoice.journal,
    discipline: Annotated[DisciplineChoice, typer.Option("--discipline")] = DisciplineChoice.general,
    source_id: Annotated[str | None, typer.Option("--from")] = None,
    openalex: Annotated[str | None, typer.Option("--openalex")] = None,
    openalex_id: Annotated[str | None, typer.Option("--openalex-id")] = None,
    like: Annotated[str | None, typer.Option("--like")] = None,
    layer: LayerOption = None,
    replace: Annotated[bool, typer.Option("--replace")] = False,
    no_edit: Annotated[bool, typer.Option("--no-edit")] = False,
    from_layer: FromLayerOption = None,
) -> None:
    state = get_state(ctx)
    if no_edit and source_id is None and openalex is None and openalex_id is None:
        raise CliError("cli.venue.profile.no_edit_needs_source", "--no-edit needs --from or --openalex")
    if profile_id:
        _require_id(state, profile_id)
    if sum(x is not None for x in (source_id, openalex, openalex_id)) > 1:
        raise typer.BadParameter(msg("cli.venue.profile.one_source"))
    target = _default_layer(state, layer)
    workspace = _workspace(state)
    request: dict[str, Any] = {
        "from": "blank",
        "kind": profile_id.split("/", 1)[0] if profile_id and "/" in profile_id else kind.value,
        "name": name or "",
        "venue_type": venue_type.value,
        "discipline": discipline.value,
        "workspace": workspace,
    }
    if source_id is not None:
        request.update({"from": "copy", "source_id": source_id, "new_id": profile_id})
        if from_layer is not None:
            request["source_layer"] = _wire(from_layer)
    elif openalex is not None or openalex_id is not None:
        state.note(msg("cli.venue.profile.openalex_sends", host="api.openalex.org"))
        request.update({"from": "openalex", "query": openalex, "openalex_id": openalex_id, "like": like})
    try:
        draft = _call(state, "POST", "/venues/profiles/draft", body=request)
    except OrangeApiError as exc:
        _print_errors(state, _api_errors(exc))
        raise
    profile = draft.get("profile")
    if profile is None:
        candidates = draft.get("candidates") or []

        def show() -> None:
            if not candidates:
                state.text(msg("cli.venue.profile.openalex_none"), style="yellow")
                return
            state.text(msg("cli.venue.profile.openalex_several"))
            for c in candidates:
                state.text(
                    "  ".join(
                        str(x) for x in (c.get("openalex_id"), c.get("name"), c.get("issn"), c.get("publisher")) if x
                    )
                )

        state.result({"candidates": candidates}, show)
        raise typer.Exit(2 if candidates else 1)
    if profile_id:
        profile = {**profile, "id": profile_id, "kind": profile_id.split("/", 1)[0]}

    def save(_text: str, data: Any) -> Any:
        ref = str(profile["id"])
        if isinstance(data, dict):
            ref = str(data.get("id"))
            _require_id(state, ref)
        body = {"layer": target, "workspace": workspace, "profile": _wire_values(data), "replace": replace}
        return _put_profile(state, ref, body)

    detail = _edit_until_saved(state, _dump(profile), save, edit=not no_edit, unchanged_ok=False)
    _saved(state, detail)


@profile_app.command("edit", cls=LocalizedCommand)
@cli_command
def profile_edit(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument()],
    layer: LayerOption = None,
    replace: Annotated[bool, typer.Option("--replace")] = False,
) -> None:
    state = get_state(ctx)
    if _is_file(ref):
        name, target = ref, _file_layer(state, ref, layer)
    else:
        entry = _own_entry(state, ref, layer)
        name, target = Path(entry.path).name, entry.layer
    workspace = _workspace(state)
    path = f"/venues/profile-files/{target}/{name}"
    current = _call(state, "GET", path, workspace=workspace)
    _print_errors(state, current.get("errors") or [])

    def save(text: str, _data: Any) -> Any:
        def put(replacing: bool) -> Any:
            body = {"yaml": text, "expected_revision": current["revision"], "replace": replacing}
            return _call(state, "PUT", path, body=body, workspace=workspace)

        try:
            return put(replace)
        except OrangeApiError as exc:
            # another layer has the id: "replace" answers that; another file of the same folder, not
            answerable = exc.code == "venues.profile_collision" and exc.details.get("reason") != "same_folder"
            if not (answerable and not replace and common.is_interactive()):
                raise
            layers = ", ".join(msg(f"cli.layer.{x}") for x in exc.details.get("layers") or [])
            question = msg("cli.venue.profile.replace_existing", id=exc.details.get("id"), layers=layers)
            if not typer.confirm(question, default=False):
                raise
            return put(True)

    result = _edit_until_saved(state, current["yaml"], save, edit=True, unchanged_ok=True)
    if result is not None:
        key = "cli.venue.profile.file_saved" if result.get("changed") else "cli.venue.profile.unchanged"
        state.result(result, lambda: state.text(msg(key, file=name), style="green"))


@profile_app.command("check", cls=LocalizedCommand)
@cli_command
def profile_check(ctx: typer.Context, ref: Annotated[str | None, typer.Argument()] = None) -> None:
    from orange_core.clock import utcnow
    from orange_core.venues import own
    from orange_core.venues.loader import parse_profiles
    from orange_core.venues.reader import ProfileReadError, field_error_text, read_bytes

    state = get_state(ctx)
    today = utcnow().date()

    def errors_of(errors: Any) -> list[dict[str, Any]]:
        return [{**e.model_dump(mode="json"), "message": field_error_text(e, state.locale)} for e in errors]

    def checked(name: str, profile: Any) -> dict[str, Any]:
        result = own.check_profile(profile.model_dump(mode="json", by_alias=True), today=today)
        return {
            "name": name,
            "errors": errors_of(result.errors),
            "unconfirmed_fields": result.unconfirmed_fields,
            "stale_fields": result.stale_fields,
        }

    rows: list[dict[str, Any]] = []
    if ref is not None and (Path(ref).is_file() or _is_file(ref)):
        try:
            profiles = parse_profiles(read_bytes(Path(ref)))
            rows = [checked(f"{Path(ref).name}: {p.id}", p) for p in profiles]
        except ProfileReadError as exc:
            rows = [
                {"name": Path(ref).name, "errors": errors_of(exc.errors), "unconfirmed_fields": [], "stale_fields": []}
            ]
    else:
        registry = _registry(state).load(quiet=True)
        if ref is not None:
            entry = registry.entry(ref)
            rows = [checked(entry.profile.id, entry.profile)]
        else:
            rows = [checked(e.profile.id, e.profile) for e in registry.entries() if e.layer != "builtin"]
            rows += [
                {"name": b.file, "errors": errors_of(b.errors), "unconfirmed_fields": [], "stale_fields": []}
                for b in registry.broken
            ]
    failed = any(row["errors"] for row in rows)

    def show() -> None:
        if not rows:
            state.text(msg("cli.venue.profile.none_own"))
        for row in rows:
            state.text(
                f"{'✗' if row['errors'] else '✓'} {row['name']}", style="red" if row["errors"] else "green"
            )
            for error in row["errors"]:
                field = error.get("field") or msg("cli.venue.profile.whole_file")
                state.text(f"  {field}: {error['message']}", style="red")
            if row["unconfirmed_fields"]:
                state.text(
                    "  " + msg("venues.unconfirmed.fields", fields=", ".join(row["unconfirmed_fields"])),
                    style="yellow",
                )
            if row["stale_fields"]:
                state.text("  " + msg("venues.stale.fields", fields=", ".join(row["stale_fields"])), style="yellow")

    state.result({"items": rows, "ok": not failed}, show)
    if failed:
        raise typer.Exit(1)


@profile_app.command("copy", cls=LocalizedCommand)
@cli_command
def profile_copy(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument()],
    new_id: Annotated[str, typer.Argument()],
    layer: LayerOption = None,
    replace: Annotated[bool, typer.Option("--replace")] = False,
    from_layer: FromLayerOption = None,
) -> None:
    state = get_state(ctx)
    _require_id(state, new_id)
    workspace = _workspace(state)
    request = {"from": "copy", "source_id": ref, "new_id": new_id, "workspace": workspace}
    if from_layer is not None:
        request["source_layer"] = _wire(from_layer)
    try:
        draft = _call(state, "POST", "/venues/profiles/draft", body=request)
    except OrangeApiError as exc:
        _print_errors(state, _api_errors(exc))
        raise
    body = {
        "layer": _default_layer(state, layer),
        "workspace": workspace,
        "profile": draft["profile"],
        "replace": replace,
    }
    detail = _put_profile(state, new_id, body)
    _saved(state, detail)


def _usage_lines(usage: dict[str, Any]) -> list[str]:
    lines = [
        msg("cli.venue.profile.use.target", id=u["target"], project=u["workspace_name"])
        for u in usage.get("targets") or []
    ]
    for key in ("points", "papers"):
        lines += [
            msg(f"cli.venue.profile.use.{key}", id=u["id"], title=u.get("title") or "", project=u["workspace_name"])
            for u in usage.get(key) or []
        ]
    if usage.get("verdicts"):
        lines.append(msg("cli.venue.profile.use.verdicts", count=usage["verdicts"]))
    if usage.get("unchecked"):
        names = ", ".join(str(u["workspace_name"]) for u in usage["unchecked"])
        lines.append(msg("cli.venue.profile.use.unchecked", projects=names))
    fallback = usage.get("falls_back_to")
    lines.append(
        msg("cli.venue.profile.use.falls_back", layer=msg(f"cli.layer.{fallback}"))
        if fallback
        else msg("cli.venue.profile.use.no_fallback")
    )
    return lines


def _file_usage_lines(state: AppState, path: str, workspace: str | None) -> list[str]:
    """The uses of every id a file defines; a file that cannot be read can still be deleted."""
    unchecked = [msg("cli.venue.profile.uses_unchecked_file")]
    try:
        found = _call(state, "GET", path, workspace=workspace)
    except OrangeApiError as exc:
        if exc.code != "venues.profile_invalid":
            raise
        return unchecked
    usage = found.get("usage") or {}
    if not usage:
        return unchecked if found.get("errors") else []
    return [
        line
        for ref, used in usage.items()
        for line in (msg("cli.venue.profile.use.of", id=ref), *_usage_lines(used))
    ]


@profile_app.command("delete", cls=LocalizedCommand)
@cli_command
def profile_delete(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument()],
    layer: LayerOption = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    if state.json_output and not yes:
        raise CliError("cli.venue.profile.yes_required", "--json needs --yes")
    if _is_file(ref):
        target = _file_layer(state, ref, layer)
        path = f"/venues/profile-files/{target}/{ref}"
        params: dict[str, Any] = {}
    else:
        entry = _own_entry(state, ref, layer)
        ref, target = entry.profile.id, entry.layer
        path = _profile_path(ref)
        params = {"layer": target}
    workspace = _workspace(state)
    if not _is_file(ref):
        detail = _call(state, "GET", path, workspace=workspace, **params)
        lines = _usage_lines(detail.get("usage") or {})
    else:
        lines = _file_usage_lines(state, path, workspace)
    for line in lines:
        state.note(line)
    common.confirm(state, msg("cli.venue.profile.confirm_delete", id=ref, layer=msg(f"cli.layer.{target}")), yes=yes)
    done = _call(state, "DELETE", path, workspace=workspace, force=True, **params)
    state.result(done, lambda: state.text(msg("cli.venue.profile.deleted", id=ref), style="green"))


@profile_app.command("export", cls=LocalizedCommand)
@cli_command
def profile_export(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument()],
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    state = get_state(ctx)
    entry = _registry(state).entry(ref)
    data = _call(state, "GET", _profile_path(entry.profile.id, "/export"), workspace=_workspace(state))
    if output is None:
        if state.json_output:
            state.emit_json(data)
        else:
            typer.echo(data["yaml"], nl=False)
        return
    try:
        with open(output, "x", encoding="utf-8") as handle:
            handle.write(data["yaml"])
    except FileExistsError:
        raise CliError("cli.venue.profile.exists", "the file exists", details={"path": str(output)}) from None
    except OSError as exc:
        raise CliError("cli.venue.profile.unreadable", str(exc), details={"path": str(output)}) from None
    state.result(
        {"path": str(output), "filename": data["filename"]},
        lambda: state.text(msg("cli.venue.profile.exported", path=str(output)), style="green"),
    )


@profile_app.command("import", cls=LocalizedCommand)
@cli_command
def profile_import(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument()],
    layer: LayerOption = None,
    new_id: Annotated[str | None, typer.Option("--id")] = None,
    replace: Annotated[bool, typer.Option("--replace")] = False,
) -> None:
    from orange_core.venues.reader import MAX_PROFILE_BYTES

    state = get_state(ctx)
    try:
        with open(file, "rb") as handle:
            raw = handle.read(MAX_PROFILE_BYTES + 1)
        if len(raw) > MAX_PROFILE_BYTES:
            raise CliError("cli.venue.profile.unreadable", "too large", details={"path": str(file)})
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError("cli.venue.profile.unreadable", str(exc), details={"path": str(file)}) from None
    target = _default_layer(state, layer)
    try:
        detail = _call(
            state,
            "POST",
            "/venues/profiles/import",
            body={
                "yaml": text,
                "layer": target,
                "workspace": _workspace(state),
                "id": new_id,
                "replace": replace,
            },
        )
    except OrangeApiError as exc:
        _print_errors(state, _api_errors(exc))
        _replace_hint(state, exc, target)
        raise
    _saved(state, detail)
    if detail.get("dropped_statements"):
        state.note(
            Text(msg("cli.venue.profile.dropped", fields=", ".join(detail["dropped_statements"]))).plain,
            style="yellow",
        )
