"""Project commands: ``init``, ``web``, ``server``, ``config``, ``doctor``, ``export``, ``migrate``, ``self``."""

from __future__ import annotations

import json
import os
import shlex
import stat
import webbrowser
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import typer
from orange_core.errors import OrangeError
from orange_core.i18n import SUPPORTED_LOCALES, normalize_locale, set_locale
from orange_core.paths import orange_home
from rich.table import Table
from rich.text import Text

from orange_cli import __version__
from orange_cli.commands.common import human_bytes
from orange_cli.export import EXCLUDED_PATTERNS, default_export_path, export_workspace
from orange_cli.render import cell
from orange_cli.sdk import (
    OrangeApiError,
    ServerIncompatible,
    ServerUnavailable,
    ensure_server,
    probe_server,
    read_server_info,
    stop_server,
)
from orange_cli.state import (
    EXIT_SERVER,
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

__all__ = [
    "config_app",
    "doctor_cmd",
    "export_cmd",
    "init_cmd",
    "migrate_cmd",
    "parse_value",
    "self_app",
    "server_app",
    "web_cmd",
]

server_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
config_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
self_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

#: Indirection so tests can intercept the browser.
open_browser = webbrowser.open

#: How to upgrade (README "Updates"): run the installer again. ``uv tool upgrade`` would re-resolve the
#: original install source (a release wheel) and keep the same version.
UPDATE_COMMAND = "sh packaging/install.sh --force"


# ============================================================================================
# init
# ============================================================================================


@cli_command
def init_cmd(
    ctx: typer.Context,
    path: Annotated[Path | None, typer.Argument()] = None,
    name: Annotated[str | None, typer.Option("--name")] = None,
    locale: Annotated[str | None, typer.Option("--locale")] = None,
    no_git: Annotated[bool, typer.Option("--no-git")] = False,
    download_ccf: Annotated[bool, typer.Option("--download-ccf")] = False,
) -> None:
    """Create a workspace locally with orange_core (works without a running server).

    ``--download-ccf`` (opt-in, plan D9 "初始化时下载"): afterwards download the CCF list through the
    server (``POST /venues/downloads/ccf``, recorded in the new workspace). A failed download is a
    warning — the workspace exists — with the command to retry. Without the flag nothing is
    downloaded and the next steps mention ``orange venue download ccf``."""
    from orange_core.workspace import init_workspace

    state = get_state(ctx)
    target = (path or Path.cwd()).expanduser().resolve()
    ws_locale = normalize_locale(locale) if locale else state.locale
    if ws_locale not in SUPPORTED_LOCALES:
        raise CliError("cli.invalid_locale", f"unsupported locale {locale!r}", details={"value": str(locale)})
    ws = init_workspace(target, name=name, locale=ws_locale, git=not no_git)
    if locale and not state.locale_explicit:
        # the new workspace's language is the interface language from now on: answer in it already
        state.locale = ws_locale
        set_locale(ws_locale)
    try:
        git_status = "skipped"
        for event in ws.events.iter_events():
            if event.type == "workspace.initialized":
                git_status = str(event.data.get("git") or git_status)
                break
        warnings = list(ws.storage_warnings)
        result = {
            "workspace_id": ws.id,
            "name": ws.name,
            "path": str(target),
            "locale": ws_locale,
            "git": git_status,
            "storage_warnings": warnings,
        }
    finally:
        ws.close()
    ccf: dict[str, Any] | None = None
    if download_ccf:
        ccf = _init_download_ccf(state, target)
        result["ccf"] = ccf

    def show() -> None:
        state.text(
            msg("workspace.init.created", name=result["name"], path=result["path"]), style="bold green"
        )
        state.text(label(f"workspace.init.git.{git_status}", git_status), style="dim")
        for code in warnings:
            state.text(label(f"workspace.{code}", code), style="yellow")
        if ccf is not None and ccf.get("ok"):
            for item in ccf.get("results") or []:
                state.text(
                    msg(
                        "cli.venue.download.done",
                        count=int(item.get("count") or 0),
                        system=label(f"venues.system.{item.get('system')}", str(item.get("system"))),
                        edition=str(item.get("edition") or "—"),
                    ),
                    style="green",
                )
        elif ccf is not None:
            state.text(msg("cli.init.ccf_failed", error=str(ccf.get("error") or "")), style="yellow")
        state.text(msg("cli.init.next_steps"), style="cyan")
        if ccf is None:
            state.text(msg("cli.init.ccf_hint"), style="dim")

    state.result(result, show)


def _init_download_ccf(state: AppState, root: Path) -> dict[str, Any]:
    """``orange init --download-ccf``: open the new workspace on the server and download the CCF list
    there. Never raises: ``{ok: True, results}`` or ``{ok: False, code, error}``."""
    from orange_cli.commands.venues import download_hosts

    state.note(msg("cli.venue.download.hosts", hosts=", ".join(download_hosts("ccf"))))
    try:
        client = state.client()
        ref = client.open_workspace(root, init=False)
        ws_id = ref.get("id") if isinstance(ref, dict) else None
        data = client.download_venue_list("ccf", workspace=ws_id or None, locale=state.locale)
    except OrangeApiError as exc:
        return {"ok": False, "code": exc.code, "error": localized_error(exc.code, exc.message, exc.details)}
    except (OrangeError, OSError) as exc:
        return {"ok": False, "code": getattr(exc, "code", "error"), "error": str(exc)}
    raw = data.get("results") if isinstance(data, dict) else None
    results = [
        {"system": r.get("system"), "edition": r.get("edition"), "count": r.get("count")}
        for r in raw or []
        if isinstance(r, dict)
    ]
    return {"ok": True, "results": results}


# ============================================================================================
# web
# ============================================================================================


@cli_command
def web_cmd(ctx: typer.Context, no_open: Annotated[bool, typer.Option("--no-open")] = False) -> None:
    state = get_state(ctx)
    client = state.client()
    base = client.web_url
    if not base:
        raise CliError("cli.web.no_port", "the server has no TCP port")
    path = "/"
    if state.workspace(required=False) is not None:
        path = f"/w/{quote(state.open_on_server(), safe='')}"
    minted = client.create_auth_code()
    code = minted.get("code") if isinstance(minted, dict) else None
    if not isinstance(code, str) or not code:
        raise CliError("cli.web.no_code", "the server did not return a login code")
    url = base + path
    login_url = f"{url}?code={quote(code, safe='')}"
    opened = False
    if not no_open:
        try:
            opened = bool(open_browser(login_url))
        except Exception:
            opened = False
    result: dict[str, Any] = {"url": url, "opened": opened}
    if not opened:
        result["login_url"] = login_url
        for key in ("expires_in", "expires_at"):
            if minted.get(key) is not None:
                result[key] = minted[key]

    def show() -> None:
        if opened:
            state.text(msg("cli.web.opened", url=url), style="green")
            return
        if not no_open:
            state.text(msg("cli.web.no_browser"), style="yellow")
        state.text(msg("cli.web.open_this"))
        state.text(f"  {login_url}", style="bold cyan")
        state.text(msg("cli.web.single_use_warning"), style="yellow")

    state.result(result, show)


# ============================================================================================
# server
# ============================================================================================


def _status_payload(client: Any, info: Any) -> dict[str, Any]:
    version = getattr(client, "server_version", None) or {}
    return {
        "running": True,
        "pid": info.pid if info else None,
        "url": client.web_url,
        "socket": str(client.socket_path) if client.socket_path.exists() else None,
        "version": version.get("version") or (info.version if info else None),
        "api_version": version.get("api_version"),
    }


def _render_status(state: AppState, payload: dict[str, Any]) -> None:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column()
    running = payload.get("running")
    table.add_row(
        msg("cli.server.col.state"),
        Text(msg("cli.server.running"), style="bold green")
        if running
        else Text(msg("cli.server.stopped"), style="yellow"),
    )
    for key in ("pid", "url", "socket", "version", "api_version"):
        if payload.get(key) is not None:
            table.add_row(msg(f"cli.server.col.{key}"), cell(payload[key]))
    if payload.get("error"):
        table.add_row(msg("cli.server.col.error"), Text(str(payload["error"]), style="red"))
    state.print(table)


@server_app.command("start", cls=LocalizedCommand)
@cli_command
def server_start(ctx: typer.Context) -> None:
    state = get_state(ctx)
    home = orange_home()
    spawned: list[bool] = []

    def on_spawn() -> None:
        spawned.append(True)
        state.note(msg("cli.server.starting"))

    existing = probe_server(home)
    client = existing or ensure_server(home, on_spawn=on_spawn)
    # "started" only when this command spawned it (another CLI may have started it meanwhile)
    started = bool(spawned)
    try:
        payload = {**_status_payload(client, client.info), "started": started}
    finally:
        client.close()

    def show() -> None:
        state.text(msg("cli.server.started" if started else "cli.server.already_running"), style="green")
        _render_status(state, payload)

    state.result(payload, show)


@server_app.command("stop", cls=LocalizedCommand)
@cli_command
def server_stop(ctx: typer.Context, force: Annotated[bool, typer.Option("--force")] = False) -> None:
    state = get_state(ctx)
    outcome = stop_server(orange_home(create=False), force=force)
    state.result(
        {"result": outcome},
        lambda: state.text(
            msg(f"cli.server.stop.{outcome}"),
            style="green" if outcome in ("stopped", "not_running") else "yellow",
        ),
    )
    if outcome in ("timeout", "unresponsive"):
        raise typer.Exit(1)


@server_app.command("status", cls=LocalizedCommand)
@cli_command
def server_status(ctx: typer.Context) -> None:
    state = get_state(ctx)
    home = orange_home(create=False)
    info = read_server_info(home)
    payload: dict[str, Any] = {"running": False, "pid": info.pid if info else None}
    try:
        client = probe_server(home)
    except ServerIncompatible as exc:
        client = None
        payload.update(
            running=True, compatible=False, error=localized_error(exc.code, exc.message, exc.details)
        )
    if client is not None:
        try:
            payload = {**_status_payload(client, info), "compatible": True}
        finally:
            client.close()
    state.result(payload, lambda: _render_status(state, payload))
    if not payload.get("running") or payload.get("compatible") is False:
        raise typer.Exit(EXIT_SERVER)


# ============================================================================================
# config
# ============================================================================================


def _server_live() -> bool:
    """Whether an Orange server answers (any API version) — it keeps its own copy of the app settings
    and the workspace state, so some local writes must wait until it is stopped."""
    try:
        live = probe_server(orange_home(create=False))
    except ServerIncompatible:
        return True
    if live is None:
        return False
    live.close()
    return True


def parse_value(text: str) -> Any:
    """``3`` / ``2.5`` / ``true`` / ``null`` / ``["a","b"]`` / ``{"x":1}`` as JSON, else the raw string."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def _nest(key: str, value: Any) -> dict[str, Any]:
    parts = [p for p in key.split(".") if p]
    if not parts:
        raise CliError("cli.config.bad_key", "empty key", details={"key": key})
    out: Any = value
    for part in reversed(parts):
        out = {part: out}
    return out


def _dig(data: Any, key: str) -> tuple[bool, Any]:
    node = data
    for part in [p for p in key.split(".") if p]:
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return False, None
    return True, node


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_drop_none(v) for v in value if v is not None]
    return value


def _as_toml(data: dict[str, Any], *, app: bool) -> str:
    from orange_core.config import AppConfig, ProjectConfig, dump_toml
    from pydantic import BaseModel

    model_cls: type[BaseModel] = AppConfig if app else ProjectConfig
    try:
        return dump_toml(model_cls.model_validate(_drop_none(data)))
    except Exception:
        return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _app_config_json() -> dict[str, Any]:
    from orange_core.config import load_app_config

    return load_app_config().model_dump(mode="json", exclude_none=True)


def _schema_knows(key: str, *, app: bool) -> bool:
    """Whether ``key`` (dotted) names a setting of ``AppConfig`` / ``ProjectConfig`` (entries of
    mapping sections such as ``providers.<id>`` count as known)."""
    import types
    import typing

    from orange_core.config import AppConfig, ProjectConfig
    from pydantic import BaseModel

    node: Any = AppConfig if app else ProjectConfig
    parts = [p for p in key.split(".") if p]
    i = 0
    while i < len(parts):
        if isinstance(node, type) and issubclass(node, BaseModel):
            field = node.model_fields.get(parts[i])
            if field is None:
                return False
            node = field.annotation
            i += 1
            continue
        origin = typing.get_origin(node)
        if origin in (typing.Union, types.UnionType):
            options = [a for a in typing.get_args(node) if a is not type(None)]
            if len(options) != 1:
                return False
            node = options[0]
            continue
        if origin is dict:
            node = typing.get_args(node)[1]
            i += 1
            continue
        return False
    return True


def _server_endpoint_missing(exc: OrangeApiError) -> bool:
    """An older server without ``/api/config`` (app settings) answers 404 / 405."""
    return exc.status in (404, 405) and exc.code in ("not_found", "http_405", "method_not_allowed")


def _live_server() -> Any:
    """Client of the running server (``None`` when none runs); a server of another API version
    raises :class:`ServerIncompatible`. Never starts a server."""
    return probe_server(orange_home(create=False))


def _show_app_config() -> dict[str, Any]:
    """App settings: from the running server (its current copy), else read from ``config.toml``."""
    try:
        client = _live_server()
    except ServerIncompatible:
        client = None
    if client is None:
        return _app_config_json()
    try:
        return client.get_app_config()
    except OrangeApiError as exc:
        if isinstance(exc, (ServerUnavailable, ServerIncompatible)) or _server_endpoint_missing(exc):
            return _app_config_json()
        raise
    finally:
        client.close()


def _set_app_config(key: str, patch: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Change the app settings: ``PATCH /api/config`` when a server runs (it saves ``config.toml``
    and refreshes its own copy), else write ``config.toml`` directly. Returns ``(settings, known)``."""
    try:
        client = _live_server()
    except ServerIncompatible as exc:
        raise CliError(
            "cli.config.server_running", "stop the server before changing app settings (orange server stop)"
        ) from exc
    if client is None:
        from orange_core.config import load_app_config, patch_config, save_app_config

        current = load_app_config()
        known, _ = _dig(current.model_dump(mode="json"), key)
        updated = patch_config(current, patch)
        save_app_config(updated)
        return updated.model_dump(mode="json", exclude_none=True), known
    try:
        current_json = client.get_app_config()
        known, _ = _dig(current_json, key)
        return client.patch_app_config(patch), known
    except OrangeApiError as exc:
        if _server_endpoint_missing(exc):
            # this server keeps the app settings in memory and has no endpoint to change them: a
            # local write would be overwritten by its stale copy on its next settings change
            raise CliError(
                "cli.config.server_running",
                "stop the server before changing app settings (orange server stop)",
            ) from exc
        raise
    finally:
        client.close()


@config_app.command("show", cls=LocalizedCommand)
@cli_command
def config_show(
    ctx: typer.Context,
    key: Annotated[str | None, typer.Argument()] = None,
    app_scope: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    data = _show_app_config() if app_scope else state.ws_call(state.client().get_config)
    if key:
        found, value = _dig(data, key)
        if not found:
            raise CliError("cli.config.unknown_key", f"no setting {key}", details={"key": key})
        if state.json_output:
            state.emit_json(value)
        elif isinstance(value, dict):
            state.text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            state.text(json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value)
        return
    state.result(data, lambda: state.text(_as_toml(data, app=app_scope).rstrip()))


@config_app.command("set", cls=LocalizedCommand)
@cli_command
def config_set(
    ctx: typer.Context,
    key: Annotated[str, typer.Argument()],
    value: Annotated[str, typer.Argument()],
    app_scope: Annotated[bool, typer.Option("--app")] = False,
) -> None:
    state = get_state(ctx)
    parsed = parse_value(value)
    patch = _nest(key, parsed)
    if app_scope:
        data, known = _set_app_config(key, patch)
    else:
        client = state.client()
        known, _ = _dig(state.ws_call(client.get_config), key)
        data = state.ws_call(client.patch_config, patch)
    known = known or _schema_knows(key, app=app_scope)
    if not known:
        state.note(msg("cli.config.new_key_warning", key=key), style="yellow")
    shown = json.dumps(parsed, ensure_ascii=False) if not isinstance(parsed, str) else parsed
    scope = msg("cli.scope.app" if app_scope else "cli.scope.project")
    state.result(
        data, lambda: state.text(msg("cli.config.set_done", key=key, value=shown, scope=scope), style="green")
    )


@config_app.command("reload", cls=LocalizedCommand)
@cli_command
def config_reload(ctx: typer.Context) -> None:
    """Take in a hand edit of ``orange.toml``: the server re-reads it, recomputes the card conclusions
    and flags the points whose verification depends on a changed key ``stale``."""
    state = get_state(ctx)
    data = state.ws_call(state.client().reload_config)
    changed = [str(k) for k in (data.get("changed") or [])] if isinstance(data, dict) else []
    stale = [str(p) for p in (data.get("stale_points") or [])] if isinstance(data, dict) else []

    def show() -> None:
        if not changed:
            state.text(msg("cli.config.reload_unchanged"), style="dim")
            return
        state.text(msg("cli.config.reload_done", count=len(changed), keys=", ".join(changed)), style="green")
        if stale:
            state.text(msg("cli.config.reload_stale", count=len(stale), ids=", ".join(stale)), style="yellow")

    state.result(data, show)


# ============================================================================================
# doctor
# ============================================================================================


def _check(check_id: str, status: str, message: str = "") -> dict[str, Any]:
    return {"id": check_id, "status": status, "message": message, "source": "cli"}


def _mode_ok(path: Path, mask: int) -> bool:
    if os.name != "posix":
        return True
    try:
        return not (stat.S_IMODE(path.stat().st_mode) & mask)
    except OSError:
        return True


def _mirrors_check(app_config: Any, home: Path) -> dict[str, Any]:
    """Download mirrors in effect (plan §5.16): ``[mirrors]`` of config.toml, what the installer
    remembered, the preset. Information only: no mirror is a fine setting."""
    from orange_core.mirrors import effective_mirrors, read_install_record

    mirrors = effective_mirrors(app_config, read_install_record(home))
    items = mirrors.items()
    if not items:
        return _check("mirrors", "info", msg("cli.doctor.msg.mirrors_none"))
    lines = [
        msg(
            "cli.doctor.msg.mirror_item",
            name=label(f"cli.doctor.mirror.{key}", key),
            value=value,
            source=msg(f"cli.doctor.mirror.source.{source}", preset=mirrors.preset or ""),
        )
        for key, value, source in items
    ]
    return _check("mirrors", "info", "\n".join(lines))


def _local_checks(state: AppState) -> list[dict[str, Any]]:
    from orange_core.config import (
        SUPPORTED_SCHEMA_VERSION,
        config_schema_version,
        load_app_config,
        read_toml,
        validate_project_config,
    )
    from orange_core.paths import HomePaths
    from orange_core.workspace import detect_storage_warnings

    checks: list[dict[str, Any]] = []
    home = orange_home(create=False)
    paths = HomePaths(home)
    if not home.is_dir():
        checks.append(_check("home", "warn", msg("cli.doctor.msg.home_missing", path=str(home))))
    elif not _mode_ok(home, 0o077):
        checks.append(_check("home", "warn", msg("cli.doctor.msg.home_permissions", path=str(home))))
    else:
        checks.append(_check("home", "ok", str(home)))
    if paths.server_json.exists() and not _mode_ok(paths.server_json, 0o077):
        checks.append(_check("server_json", "fail", msg("cli.doctor.msg.server_json_permissions")))
    app_config: Any = None
    try:
        app_config = load_app_config()
        if paths.config_toml.exists():
            checks.append(_check("app_config", "ok", str(paths.config_toml)))
        else:
            checks.append(_check("app_config", "ok", msg("cli.doctor.msg.app_config_default")))
    except OrangeError as exc:
        checks.append(_check("app_config", "fail", localized_error(exc.code, exc.message, exc.details)))
    checks.append(_mirrors_check(app_config, home))
    try:
        handle = state.workspace(required=False)
    except (CliError, OrangeError) as exc:
        checks.append(_check("workspace", "fail", str(exc)))
        return checks
    if handle is None:
        checks.append(_check("workspace", "warn", msg("cli.doctor.msg.no_workspace")))
        return checks
    checks.append(_check("workspace", "ok", f"{handle.name} — {handle.root}"))
    toml_path = handle.root / "orange.toml"
    try:
        raw = read_toml(toml_path)
        version = config_schema_version(raw, toml_path)
        if version > SUPPORTED_SCHEMA_VERSION:
            checks.append(
                _check(
                    "schema",
                    "warn",
                    msg(
                        "workspace.open.read_only", schema_version=version, supported=SUPPORTED_SCHEMA_VERSION
                    ),
                )
            )
        else:
            validate_project_config(raw, toml_path)
            checks.append(_check("schema", "ok", msg("cli.doctor.msg.schema_ok", version=version)))
    except OrangeError as exc:
        checks.append(_check("schema", "fail", localized_error(exc.code, exc.message, exc.details)))
    warnings = detect_storage_warnings(handle.root)
    for code in warnings:
        checks.append(_check("storage", "warn", label(f"workspace.{code}", code)))
    if not warnings:
        checks.append(_check("storage", "ok", msg("cli.doctor.msg.storage_ok")))
    return checks


_STATUS_ALIASES = {
    "pass": "ok",
    "passed": "ok",
    "success": "ok",
    "warning": "warn",
    "error": "fail",
    "failed": "fail",
    "critical": "fail",
}


def _normalize_remote(check: dict[str, Any]) -> dict[str, Any]:
    status = check.get("status")
    if not isinstance(status, str):
        status = "ok" if check.get("ok", True) else "fail"
    status = _STATUS_ALIASES.get(status.lower(), status.lower())
    message = str(check.get("message") or check.get("detail") or "")
    code = check.get("code")
    if isinstance(code, str) and code and status != "ok":
        details = check.get("details") if isinstance(check.get("details"), dict) else {}
        message = localized_error(code, message, details)
    check_id = str(check.get("id") or check.get("name") or check.get("check") or "server")
    return {**check, "id": check_id, "status": status, "message": message, "source": "server"}


_STATUS_TEXT = {
    "ok": ("✓", "green"),
    "warn": ("!", "yellow"),
    "fail": ("✗", "bold red"),
    "info": ("·", "cyan"),
}


def _check_name(check: dict[str, Any], repeated: bool) -> str:
    """Label of a check; a check the server runs both for the app and for the workspace (search
    index, orphaned jobs) says which one it is."""
    name = label(f"cli.doctor.check.{check['id']}", check["id"])
    if not repeated or check.get("source") != "server":
        return name
    details = check.get("details") if isinstance(check.get("details"), dict) else {}
    scope = "project" if details.get("workspace_id") else "home"
    return msg("cli.doctor.scoped", check=name, scope=msg(f"cli.doctor.scope.{scope}"))


def _render_checks(state: AppState, checks: list[dict[str, Any]]) -> None:
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True, style="bold")
    table.add_column(overflow="fold")
    counts: dict[str, int] = {}
    for c in checks:
        counts[c["id"]] = counts.get(c["id"], 0) + 1
    for c in checks:
        mark, style = _STATUS_TEXT.get(c["status"], ("?", ""))
        table.add_row(
            Text(mark, style=style),
            cell(_check_name(c, counts[c["id"]] > 1)),
            Text(str(c.get("message") or "")),
        )
    state.print(table)
    failed = sum(1 for c in checks if c["status"] == "fail")
    warned = sum(1 for c in checks if c["status"] == "warn")
    style = "bold red" if failed else ("yellow" if warned else "bold green")
    state.text(msg("cli.doctor.summary", failed=failed, warned=warned), style=style)


def _rebuild(state: AppState) -> dict[str, Any]:
    from orange_core.workspace import open_workspace

    handle = state.require_workspace()
    if _server_live():
        raise CliError("cli.doctor.server_running", "stop the server before rebuilding (orange server stop)")
    ws = open_workspace(handle.root)
    try:
        ws.rebuild_state()
        last_seq = ws.events.last_seq
    finally:
        ws.close()
    return {"rebuilt": True, "last_seq": last_seq}


def _server_checks(state: AppState, checks: list[dict[str, Any]]) -> None:
    """Connection + the server's own checks. API errors (e.g. an invalid orange.toml the server
    refuses to open) become failed checks so the rest of the report is still shown."""
    client = state.client()
    version = client.server_version or {}
    checks.append(
        _check(
            "connection",
            "ok",
            msg(
                "cli.doctor.msg.server_ok",
                version=str(version.get("version") or "?"),
                url=str(client.web_url or client.socket_path),
            ),
        )
    )
    try:
        handle = state.workspace(required=False)
    except (CliError, OrangeError):
        handle = None  # already reported by the local checks
    workspace: str | None = None
    if handle is not None:
        try:
            workspace = state.open_on_server()
        except (ServerUnavailable, ServerIncompatible):
            raise
        except OrangeApiError as exc:
            checks.append(
                _check("workspace_server", "fail", localized_error(exc.code, exc.message, exc.details))
            )
    remote: Any = None
    # the workspace-specific report first; if the server refuses it, at least its general checks
    for target in [workspace, None] if workspace is not None else [None]:
        try:
            remote = client.doctor(target, locale=state.locale)
            break
        except (ServerUnavailable, ServerIncompatible):
            raise
        except OrangeApiError as exc:
            check_id = "workspace_server" if target is not None else "server"
            checks.append(_check(check_id, "fail", localized_error(exc.code, exc.message, exc.details)))
    items = remote.get("checks") if isinstance(remote, dict) else remote
    local_ok = {c["id"] for c in checks if c["status"] == "ok"}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            remote_check = _normalize_remote(item)
            # the same check passed locally (localized message): only repeat it if the server disagrees
            if remote_check["id"] in local_ok and remote_check["status"] == "ok":
                continue
            checks.append(remote_check)


@cli_command
def doctor_cmd(ctx: typer.Context, rebuild: Annotated[bool, typer.Option("--rebuild")] = False) -> None:
    state = get_state(ctx)
    if rebuild:
        result = _rebuild(state)
        state.result(
            result, lambda: state.text(msg("cli.doctor.rebuilt", seq=result["last_seq"]), style="green")
        )
        return
    # the server checks first: they may start the server, which creates the Orange home - the local
    # checks then describe the home as it is now (they are still listed first)
    server: list[dict[str, Any]] = []
    try:
        _server_checks(state, server)
    except (ServerUnavailable, ServerIncompatible) as exc:
        server.append(_check("connection", "fail", localized_error(exc.code, exc.message, exc.details)))
    checks = [*_local_checks(state), *server]
    ok = not any(c["status"] == "fail" for c in checks)
    state.result({"ok": ok, "checks": checks}, lambda: _render_checks(state, checks))
    if not ok:
        raise typer.Exit(1)


# ============================================================================================
# export / migrate / self update
# ============================================================================================


@cli_command
def export_cmd(
    ctx: typer.Context,
    out: Annotated[Path | None, typer.Option("--out", "-o")] = None,
    include_git: Annotated[bool, typer.Option("--include-git")] = False,
) -> None:
    state = get_state(ctx)
    handle = state.require_workspace()
    target = out.expanduser() if out else default_export_path(handle.root)
    if target.is_dir():
        target = default_export_path(handle.root, target)
    result = export_workspace(
        handle.root,
        target,
        include_git=include_git,
        manifest={"workspace_id": handle.id, "name": handle.name, "schema_version": handle.schema_version},
    )
    payload = result.as_json()

    def show() -> None:
        state.text(
            msg("cli.export.done", files=result.files, size=human_bytes(result.bytes), path=str(result.path)),
            style="green",
        )
        state.text(msg("cli.export.excluded", patterns=", ".join(EXCLUDED_PATTERNS)), style="dim")
        if result.skipped_symlinks:
            state.text(msg("cli.export.symlinks", count=len(result.skipped_symlinks)), style="yellow")

    state.result(payload, show)


@cli_command
def migrate_cmd(ctx: typer.Context, dry_run: Annotated[bool, typer.Option("--dry-run")] = False) -> None:
    from orange_core.config import SUPPORTED_SCHEMA_VERSION, config_schema_version, read_toml

    state = get_state(ctx)
    handle = state.require_workspace()
    toml_path = handle.root / "orange.toml"
    version = config_schema_version(read_toml(toml_path), toml_path)
    if version == SUPPORTED_SCHEMA_VERSION:
        status = "current"
    elif version > SUPPORTED_SCHEMA_VERSION:
        status = "newer"
    else:
        status = "older"
    payload = {
        "workspace": str(handle.root),
        "schema_version": version,
        "supported": SUPPORTED_SCHEMA_VERSION,
        "status": status,
        "migrations": [],
        "dry_run": dry_run,
        "changed": False,
    }

    def show() -> None:
        state.text(msg("cli.migrate.version", version=version, supported=SUPPORTED_SCHEMA_VERSION))
        state.text(msg(f"cli.migrate.status.{status}"), style="green" if status == "current" else "yellow")
        if dry_run:
            state.text(msg("cli.migrate.dry_run"), style="dim")

    state.result(payload, show)
    if status != "current":
        raise typer.Exit(1)


@self_app.command("update", cls=LocalizedCommand)
@cli_command
def self_update(ctx: typer.Context, beta: Annotated[bool, typer.Option("--beta")] = False) -> None:
    from orange_core.mirrors import installer_args, read_install_record

    state = get_state(ctx)
    # the mirror settings packaging/install.sh remembered (runtime/install.toml), repeated explicitly so the
    # command also works with a fresh copy of the installer
    mirror_args = installer_args(read_install_record())
    command = " ".join([UPDATE_COMMAND, *(shlex.quote(a) for a in mirror_args)])
    command += " --version VERSION" if beta else ""
    payload = {
        "current_version": __version__,
        "channel": "beta" if beta else "stable",
        "command": command,
        "mirror_args": mirror_args,
    }

    def show() -> None:
        state.text(msg("cli.self.current", version=__version__))
        state.text(msg("cli.self.never_auto"))
        state.text(f"  {command}", style="bold cyan")
        if mirror_args:
            state.text(msg("cli.self.mirrors", args=" ".join(mirror_args)), style="dim")
        if beta:
            state.text(msg("cli.self.beta_hint"), style="dim")
        state.text(msg("cli.self.after_update"), style="dim")

    state.result(payload, show)
