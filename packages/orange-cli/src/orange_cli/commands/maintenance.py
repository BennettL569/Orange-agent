"""Workspace maintenance: ``import``, ``migrate``, ``cache``, ``history``, ``rollback`` (plan §5.19, §8 Q17).

``import`` and ``migrate`` work on folders and run locally (``orange_core.archive`` /
``orange_core.migrations``): an imported or older workspace is not open in the server. ``cache show`` /
``cache move``, ``history`` and ``rollback`` go through the server (the workspace must be closed there while
its cache is moved or it is rolled back).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any

import typer
from orange_core.errors import OrangeError
from orange_core.workspace import same_folder

from orange_cli.commands.common import confirm, human_bytes
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    label,
    localized_error,
    msg,
)

__all__ = ["cache_app", "history_cmd", "import_cmd", "migrate_cmd", "rollback_cmd"]

cache_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?\s*$", re.IGNORECASE)
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


def parse_size(text: str) -> int:
    """``20G`` / ``512MB`` / ``1.5GiB`` / ``1048576`` → bytes."""
    m = _SIZE_RE.match(text)
    if m is None:
        raise CliError("cli.import.bad_size", f"not a size: {text!r}", details={"value": text})
    value = int(float(m.group(1)) * _UNITS[m.group(2).lower()])
    if value <= 0:
        raise CliError("cli.import.bad_size", f"not a size: {text!r}", details={"value": text})
    return value


def _storage_lines(state: AppState, warnings: list[str]) -> None:
    for code in warnings:
        state.text(label(f"workspace.{code}", code), style="yellow")


# ============================================================================================
# import
# ============================================================================================


@cli_command
def import_cmd(
    ctx: typer.Context,
    archive: Annotated[Path, typer.Argument(metavar="ARCHIVE")],
    dest: Annotated[Path | None, typer.Argument(metavar="[FOLDER]")] = None,
    new_id: Annotated[bool, typer.Option("--new-id")] = False,
    max_size: Annotated[str | None, typer.Option("--max-size", metavar="SIZE")] = None,
    no_git: Annotated[bool, typer.Option("--no-git")] = False,
) -> None:
    from orange_core.archive import DEFAULT_MAX_BYTES, import_workspace

    from orange_cli.export import project_profiles

    state = get_state(ctx)
    limit = parse_size(max_size) if max_size else DEFAULT_MAX_BYTES
    result = import_workspace(archive, dest, new_id=new_id, max_bytes=limit, git=not no_git)
    payload = result.as_json()
    missing = project_profiles(result.path, missing=True)
    payload["missing_venue_profiles"] = missing

    def show() -> None:
        state.text(
            msg(
                "cli.import.done",
                name=result.name,
                files=result.files,
                size=human_bytes(result.bytes),
                path=str(result.path),
            ),
            style="green",
        )
        state.text(msg("cli.import.id", id=result.workspace_id))
        if missing is None:
            state.text(msg("cli.export.venue_profiles_unchecked"), style="yellow")
        elif missing:
            state.text(msg("cli.import.venue_profiles", ids=", ".join(missing)), style="yellow")
        if result.from_workspace_id:
            state.text(msg(f"cli.import.new_id.{result.id_reason or 'requested'}"), style="yellow")
        if result.migrated_from is not None:
            state.text(msg("cli.import.migrated", old=result.migrated_from, new=result.schema_version))
        if result.jobs_marked:
            state.text(
                msg(
                    "cli.import.jobs_marked", count=len(result.jobs_marked), ids=", ".join(result.jobs_marked)
                ),
                style="yellow",
            )
        if result.git_history == "kept":
            state.text(msg("cli.import.git_kept"), style="dim")
        elif result.git_history == "dropped":
            state.text(msg("cli.import.git_dropped"), style="dim")
        if result.git in ("unavailable", "failed"):
            state.text(msg("cli.import.no_git"), style="dim")
        _storage_lines(state, result.storage_warnings)
        state.text(msg("cli.import.next", path=str(result.path)), style="dim")

    state.result(payload, show)


# ============================================================================================
# migrate
# ============================================================================================


def _migrate_one(root: Path, *, dry_run: bool) -> dict[str, Any]:
    from orange_core.migrations import migrate_workspace

    return migrate_workspace(root, dry_run=dry_run).as_json()


def _show_report(state: AppState, report: dict[str, Any]) -> None:
    status = report["status"]
    state.text(msg("cli.migrate.version", version=report["schema_version"], supported=report["supported"]))
    if status != "older":
        state.text(msg(f"cli.migrate.status.{status}"), style="green" if status == "current" else "yellow")
        if report["dry_run"]:
            state.text(msg("cli.migrate.dry_run"), style="dim")
        return
    for step in report["migrations"]:
        state.text(msg("cli.migrate.step", old=step["from"], new=step["to"], description=step["description"]))
        state.text(
            msg(
                "cli.migrate.step_files",
                added=len(step["added"]),
                changed=len(step["changed"]),
                removed=len(step["removed"]),
            ),
            style="dim",
        )
    if report["dry_run"]:
        state.text(msg("cli.migrate.dry_run_ok"), style="green")
        return
    state.text(msg("cli.migrate.done", version=report["to_version"]), style="green")
    if report.get("backup"):
        state.text(msg("cli.migrate.backup", path=report["backup"]), style="dim")


def _collect_skill_overrides(roots: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Overridden builtins whose builtin changed or was removed (plan §5.8), after an upgrade.

    Checks the user layer once plus each workspace's project layer. Errors reading a workspace's
    skills are reported (returned), never raised: the check must not fail the migration.
    """
    from orange_core.skills import SkillScope, builtin_override_status

    skills: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    def row(s: Any, workspace: Path | None) -> dict[str, Any]:
        return {
            "name": s.name,
            "scope": s.scope.value,
            "builtin_name": s.builtin_name,
            "builtin_changed": s.builtin_changed,
            "builtin_removed": s.builtin_removed,
            "locally_modified": s.locally_modified,
            "recorded_orange_version": s.recorded_orange_version,
            "workspace": str(workspace) if workspace is not None else None,
        }

    try:
        for s in builtin_override_status(None):
            if s.builtin_changed or s.builtin_removed:
                skills.append(row(s, None))
    except Exception as exc:  # a broken user library must not fail the migration
        errors.append({"workspace": None, "error": type(exc).__name__})
    for root in roots:
        try:
            for s in builtin_override_status(root):
                if s.scope is SkillScope.PROJECT and (s.builtin_changed or s.builtin_removed):
                    skills.append(row(s, root))
        except Exception as exc:
            errors.append({"workspace": str(root), "error": type(exc).__name__})
    return skills, errors


def _show_skill_overrides(
    state: AppState, skills: list[dict[str, Any]], errors: list[dict[str, Any]]
) -> None:
    for err in errors:
        state.text(
            msg("cli.migrate.skill_check_error", path=err["workspace"] or "~/.orange", error=err["error"]),
            style="yellow",
        )
    # "Needs review" = the builtin changed and still ships; a removed builtin cannot be followed, so it
    # is listed separately with a note and no override / keep suggestion.
    changed = [s for s in skills if s["builtin_changed"] and not s["builtin_removed"]]
    removed = [s for s in skills if s["builtin_removed"]]
    if changed:
        state.text(msg("cli.migrate.skill_overrides", count=len(changed)), style="yellow")
        state.text(msg("cli.migrate.skill_review_hint"), style="dim")
        for s in changed:
            status = msg("cli.migrate.skill_changed")
            if s["locally_modified"]:
                status += "; " + msg("cli.migrate.skill_locally_modified")
            scope_flag = " --scope user" if s["scope"] == "user" else ""
            layer = label(f"cli.layer.{s['scope']}", s["scope"])
            state.text(msg("cli.migrate.skill_override_item", name=s["name"], scope=layer, status=status))
            state.text(
                "  " + msg("cli.migrate.skill_cmd_diff", name=s["name"], scope=scope_flag), style="dim"
            )
            state.text(
                "  " + msg("cli.migrate.skill_cmd_override", name=s["name"], scope=scope_flag), style="dim"
            )
            state.text(
                "  " + msg("cli.migrate.skill_cmd_keep", name=s["name"], scope=scope_flag), style="dim"
            )
    if removed:
        state.text(msg("cli.migrate.skill_removed_heading", count=len(removed)), style="dim")
        for s in removed:
            layer = label(f"cli.layer.{s['scope']}", s["scope"])
            state.text(
                msg(
                    "cli.migrate.skill_override_item",
                    name=s["name"],
                    scope=layer,
                    status=msg("cli.migrate.skill_removed"),
                )
            )
            state.text("  " + msg("cli.skill.removed_note"), style="dim")


@cli_command
def migrate_cmd(
    ctx: typer.Context,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    all_workspaces: Annotated[bool, typer.Option("--all")] = False,
) -> None:
    state = get_state(ctx)
    if not all_workspaces:
        handle = state.require_workspace()
        report = _migrate_one(handle.root, dry_run=dry_run)
        skills, errors = ([], []) if dry_run else _collect_skill_overrides([handle.root])
        payload = (
            dict(report)
            if dry_run
            else {**report, "skill_overrides": skills, "skill_override_errors": errors}
        )

        def show_one() -> None:
            _show_report(state, report)
            _show_skill_overrides(state, skills, errors)

        state.result(payload, show_one)
        if report["status"] == "newer":
            raise typer.Exit(1)
        return

    from orange_core.workspace import list_registered_workspaces

    entries = list_registered_workspaces()
    items: list[dict[str, Any]] = []
    failed = False
    for entry in entries:
        item: dict[str, Any] = {"workspace_id": entry.id, "name": entry.name, "path": entry.path}
        if not entry.exists:  # e.g. on a drive that is not connected: reported, not a failure
            item["status"] = "missing"
        else:
            try:
                item.update(_migrate_one(Path(entry.path), dry_run=dry_run))
                failed |= item["status"] == "newer"
            except OrangeError as exc:
                failed = True
                item["status"] = "error"
                item["error"] = {"code": exc.code, "message": exc.message, "details": exc.details}
        items.append(item)

    roots = [Path(e.path) for e in entries if e.exists]
    skills, errors = ([], []) if dry_run else _collect_skill_overrides(roots)

    def show() -> None:
        if not items:
            state.text(msg("cli.migrate.all_none"))
        for item in items:
            status = item["status"]
            if status == "error":
                err = item["error"]
                text = localized_error(err["code"], err["message"], err["details"])
            elif status == "older":
                key = "cli.migrate.all_would_migrate" if dry_run else "cli.migrate.all_migrated"
                text = msg(key, old=item["schema_version"], new=item["to_version"])
            else:
                text = label(f"cli.migrate.all_status.{status}", status)
            name = item.get("name") or Path(item["path"]).name
            style = {"error": "bold red", "newer": "yellow", "missing": "dim"}.get(status)
            state.text(msg("cli.migrate.all_item", name=name, path=item["path"], status=text), style=style)
        _show_skill_overrides(state, skills, errors)

    all_payload: dict[str, Any] = {"workspaces": items}
    if not dry_run:
        all_payload["skill_overrides"] = skills
        all_payload["skill_override_errors"] = errors
    state.result(all_payload, show)
    if failed:
        raise typer.Exit(1)


# ============================================================================================
# cache
# ============================================================================================


@cache_app.command("show", cls=LocalizedCommand)
@cli_command
def cache_show(ctx: typer.Context) -> None:
    state = get_state(ctx)
    payload = state.ws_call(lambda ws: state.client().cache_info(ws))
    kind, path = payload["location"], payload["path"]
    size = payload.get("size_bytes")
    warnings = payload.get("storage_warnings", [])

    def show() -> None:
        state.text(msg(f"cli.cache.location.{kind}", path=str(path)))
        if size is not None:
            state.text(msg("cli.cache.size", size=human_bytes(size)), style="dim")
        _storage_lines(state, warnings)
        if kind == "workspace" and warnings:
            state.text(msg("cli.cache.hint_move"), style="dim")

    state.result(payload, show)


@cache_app.command("move", cls=LocalizedCommand)
@cli_command
def cache_move(ctx: typer.Context, back: Annotated[bool, typer.Option("--back")] = False) -> None:
    state = get_state(ctx)
    target = "workspace" if back else "home"
    result = state.ws_call(lambda ws: state.client().move_cache(ws, target))

    def show() -> None:
        state.text(
            msg(
                f"cli.cache.moved.{target}",
                path=str(result.get("to", "")),
                size=human_bytes(int(result.get("bytes") or 0)),
            ),
            style="green",
        )
        if result.get("kept_for"):
            other = str(result["kept_for"])
            replaced = same_folder(other, Path(str(result.get("to", ""))).parent)
            key = "cli.cache.moved.kept_replaced" if replaced else "cli.cache.moved.kept"
            state.text(msg(key, path=str(result.get("from", "")), other=other), style="dim")

    state.result(result, show)


# ============================================================================================
# history / rollback
# ============================================================================================


def _reason_text(reasons: list[dict[str, Any]], subject: str) -> str:
    """Localized summary of an Orange snapshot (``orange_core.history.parse_reasons``)."""
    if not reasons:
        return subject
    parts = []
    for reason in reasons:
        kind = str(reason.get("kind") or "other")
        raw = str(reason.get("value") or "")
        value = raw
        if kind == "job" and raw:
            value = label(f"cli.job.state.{raw}", label(f"jobs.state.{raw}", raw))
        elif kind == "paper_status" and raw:
            value = label(f"papers.status.{raw}", raw)
        elif kind == "run_marked" and raw and raw != "none":
            value = label(f"compute.mark.{raw}", raw)
        parts.append(
            label(
                f"cli.history.reason.{kind}",
                value or str(reason.get("subject") or kind),
                subject=str(reason.get("subject") or ""),
                value=value,
            )
        )
    return "; ".join(parts)


@cli_command
def history_cmd(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=200)] = 20,
) -> None:
    state = get_state(ctx)
    data = state.ws_call(lambda ws: state.client().history(ws, limit=limit))

    def show() -> None:
        status = data.get("status")
        if status != "ok":
            state.text(
                msg(
                    f"cli.history.status.{status}"
                    if status in ("no_repo", "unavailable")
                    else "cli.history.empty"
                )
            )
            return
        items = data.get("items") or []
        if not items:
            state.text(msg("cli.history.empty"))
            return
        for item in items:
            when = str(item.get("at") or "")[:16].replace("T", " ")
            text = _reason_text(item.get("reasons") or [], str(item.get("subject") or ""))
            state.text(msg("cli.history.item", version=str(item.get("short") or ""), at=when, text=text))
        if data.get("has_more"):
            state.text(msg("cli.history.more", limit=limit), style="dim")
        state.text(msg("cli.history.hint"), style="dim")

    state.result(data, show)


@cli_command
def rollback_cmd(
    ctx: typer.Context,
    version: Annotated[str, typer.Argument(metavar="VERSION")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    preview = state.ws_call(lambda ws: client.history_version(ws, version))
    short = str(preview.get("short") or version)
    if preview.get("current"):
        state.result(
            {**preview, "rolled_back": False}, lambda: state.text(msg("cli.rollback.current", version=short))
        )
        return
    blockers = [str(b) for b in preview.get("blockers") or []]
    if blockers:
        details = {"ids": ", ".join(preview.get("jobs_active") or []), "version": short}
        code = blockers[0]
        raise CliError(code, f"cannot roll back to {short}: {code}", details=details)
    if not state.json_output:
        when = str(preview.get("at") or "")[:16].replace("T", " ")
        state.text(
            msg("cli.rollback.preview", version=short, at=when, count=int(preview.get("changed_total") or 0))
        )
        for item in (preview.get("changed_files") or [])[:15]:
            state.text(
                msg(f"cli.rollback.file.{item.get('status', 'revert')}", path=str(item.get("path"))),
                style="dim",
            )
        if int(preview.get("changed_total") or 0) > 15:
            state.text(msg("cli.rollback.more_files", count=int(preview["changed_total"]) - 15), style="dim")
    confirm(state, msg("cli.rollback.confirm", version=short), yes=yes, aborted_key="cli.rollback.aborted")
    target = str(preview.get("commit") or version)  # the full id: the version that was previewed
    result = state.ws_call(lambda ws: client.rollback(ws, target))

    def show() -> None:
        state.text(msg("cli.rollback.done", version=short), style="green")
        if result.get("before_short"):
            state.text(msg("cli.rollback.undo", version=str(result["before_short"])), style="dim")
        marked = result.get("jobs_marked") or []
        if marked:
            state.text(
                msg("cli.rollback.jobs_marked", count=len(marked), ids=", ".join(marked)), style="yellow"
            )

    state.result({**result, "rolled_back": True}, show)
