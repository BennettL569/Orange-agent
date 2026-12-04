"""``orange self check|update|backup`` and the update reminder (plan §5.16 "更新"; packaging/README.md §8).

Orange never updates itself in the background; it only reminds. ``orange self update``:

1. reads the release feed (``orange_core.updates``; stable or beta channel) and picks the newest release of
   the channel, or ``--version``; an older version is refused;
2. when this Orange is not the environment made by ``packaging/install.sh`` (a checkout run with ``uv run``,
   an old ``uv tool`` install) it only says what is new and how to update by hand;
3. shows the plan, asks (``--yes`` skips the question; ``--dry-run`` stops here) and refuses while the local
   server runs;
4. backs up the Orange home and every registered workspace (``orange_core.updates.make_backup``) and
   removes the update backups beyond ``[updates] keep_backups`` (``prune_update_backups``);
5. downloads the target release's ``install.sh``, checks it against the release's ``SHA256SUMS`` and runs it
   with ``--force --version --source`` and the remembered mirror options; the installer switches to the new
   environment only once it works, so a failure leaves the old Orange in place. What decides is the version
   ``runtime/env/bin/orange --version`` reports afterwards, not only the installer's exit status: an
   installer that fails after the switch (an older release's, say, when the ``orange`` link cannot be made)
   has still installed the new version, which then migrates;
6. runs ``orange migrate --all`` of the NEW version.

After step 5 this process still runs the old code while ``runtime/env`` already holds the new one, so every
message shown afterwards is rendered before the installer starts, and only subprocesses run afterwards.

Demo mode (``ORANGE_RUNTIME=demo``) never touches the network: a release list or release folder is then read
only from a local file (``ensure_feed_allowed``, the same rule as the server's).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from orange_core.clock import utcnow
from orange_core.config import AppConfig, load_app_config
from orange_core.mirrors import install_record_path, installer_args, read_install_record
from orange_core.paths import HomePaths, orange_home
from orange_core.updates import (
    Channel,
    Release,
    UpdateError,
    UpdateStatus,
    check_releases,
    demo_runtime,
    due_reminder,
    ensure_feed_allowed,
    feed_host,
    fetch_verified_installer,
    installer_command,
    is_installer_managed,
    make_backup,
    parse_version,
    prune_update_backups,
    read_status,
    record_reminder,
    resolve_feed,
    select_release,
    write_status,
)

from orange_cli import __version__
from orange_cli.commands.common import human_bytes, is_interactive
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    localized_error,
    msg,
)

__all__ = ["MIGRATE_ALL_COMMAND", "maybe_remind", "self_app"]

self_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

#: What to run after an update (plan §5.16): migrate every registered workspace, each backed up first.
MIGRATE_ALL_COMMAND = "orange migrate --all"
#: The installer of a checkout, for updates by hand (run inside the checkout; without ``--source`` install.sh
#: would install its default release instead of the checkout).
CHECKOUT_INSTALL = "sh packaging/install.sh --source . --force"

#: Stands for an exit status in a message rendered before the process that returns it has run.
_CODE = "\u2063exit\u2063"
#: Stands for the version the installer reports, in a message rendered before it has run.
_INSTALLED = "\u2063version\u2063"
#: Tells install.sh that ``orange self update`` runs it (it then leaves out the steps this command does).
INSTALLER_CALLER = {"ORANGE_INSTALL_CALLER": "orange-self-update"}

ChannelOption = Annotated[str | None, typer.Option("--channel", metavar="stable|beta")]
BetaOption = Annotated[bool, typer.Option("--beta")]


# ============================================================================================
# helpers (tests monkeypatch the ones that look at the machine)
# ============================================================================================


def server_live() -> bool:
    """Whether a local Orange server answers (it runs the installed Orange and writes the backed-up files)."""
    from orange_cli.commands.project import _server_live

    return _server_live()


def installer_managed() -> bool:
    """This Orange is the environment of ``packaging/install.sh`` (only then can it replace itself)."""
    return is_installer_managed()


def stderr_is_tty() -> bool:
    try:
        return sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def run_process(
    args: list[str], *, capture: bool = False, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the installer / the new ``orange`` (stdin closed; output inherited unless captured; ``env`` is
    added to this process's environment)."""
    return subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        capture_output=capture,
        text=True,
        check=False,
        env={**os.environ, **env} if env else None,
    )


def _env_version(env: Path) -> str | None:
    """The version Orange's environment runs now (``<env>/bin/orange --version`` prints ``orange X.Y.Z``);
    ``None`` when it does not answer. A subprocess, so it also works once the environment was switched."""
    try:
        done = run_process([str(env / "bin" / "orange"), "--version"], capture=True)
    except OSError:
        return None
    words = (done.stdout or "").split()
    if done.returncode != 0 or len(words) < 2 or words[0] != "orange" or parse_version(words[1]) is None:
        return None
    return words[1]


def _recorded_version(home: Path) -> str | None:
    """``orange_version`` of the record the installer has just written. Standard library only: the old
    environment, which this process still runs from, is gone by now."""
    try:
        data = tomllib.loads(install_record_path(home).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    value = data.get("orange_version")
    return value if isinstance(value, str) and value.strip() else None


def _channel(option: str | None, beta: bool, config: AppConfig) -> Channel:
    if beta:
        return "beta"
    if option is None:
        return config.updates.channel
    value = option.strip().lower()
    if value not in ("stable", "beta"):
        raise CliError(
            "cli.self.bad_channel", f"unknown channel {option!r}", details={"value": option}, exit_code=2
        )
    return "beta" if value == "beta" else "stable"


def _channel_name(channel: str) -> str:
    return msg(f"cli.self.channel_name.{channel}")


def _date(value: str | None) -> str:
    if not value:
        return "–"
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return value


def _release_json(release: Release | None) -> dict[str, Any] | None:
    return None if release is None else release.model_dump(mode="json")


def _status_json(status: UpdateStatus, channel: Channel) -> dict[str, Any]:
    offer = status.update_for(__version__, channel)
    return {
        "current_version": __version__,
        "channel": channel,
        "feed": status.feed,
        "checked_at": status.checked_at.isoformat() if status.checked_at else None,
        "latest": _release_json(status.latest),
        "update_available": offer is not None,
    }


def _manual_command(release: Release | None, mirror_args: list[str]) -> str:
    """The installer command for an update by hand."""
    tail = [*mirror_args]
    if release is None or release.source is None:
        return " ".join([CHECKOUT_INSTALL, *(shlex.quote(a) for a in tail)])
    tail = ["--force", "--version", release.version, "--source", release.source, *tail]
    if release.source.startswith("https://"):
        return f"curl -LsSf {release.source}/install.sh | sh -s -- " + " ".join(shlex.quote(a) for a in tail)
    return " ".join(["sh", shlex.quote(f"{release.source}/install.sh"), *(shlex.quote(a) for a in tail)])


def _manual_json(release: Release | None, mirror_args: list[str]) -> dict[str, Any]:
    return {
        "backup_command": "orange self backup",
        "command": _manual_command(release, mirror_args),
        "checkout_command": CHECKOUT_INSTALL,
        "migrate_command": MIGRATE_ALL_COMMAND,
        "mirror_args": mirror_args,
    }


def _show_manual(state: AppState, release: Release | None, mirror_args: list[str]) -> None:
    state.text(msg("cli.self.never_auto"))
    state.text(msg("cli.self.manual.backup"))
    # without a release from the feed: the installer of a source checkout or a downloaded release folder
    state.text(msg("cli.self.manual.install" if release is not None else "cli.self.manual.install_checkout"))
    state.text(f"     {_manual_command(release, mirror_args)}", style="bold cyan")
    if mirror_args:
        state.text(msg("cli.self.mirrors", args=" ".join(mirror_args)), style="dim")
    if release is not None:
        state.text(msg("cli.self.manual.checkout"), style="dim")
    state.text(msg("cli.self.manual.migrate"))


def _report_check_error(state: AppState, exc: UpdateError, mirror_args: list[str]) -> NoReturn:
    """A failed check of ``self update``: the localized error, then how to update by hand; exit 1."""
    if state.json_output:
        state.emit_json(
            {
                "error": {"code": exc.code, "message": exc.message, "details": exc.details},
                "manual": _manual_json(None, mirror_args),
            }
        )
        raise typer.Exit(1)
    state.err.print(
        msg("cli.error.prefix", message=localized_error(exc.code, exc.message, exc.details)),
        style="bold red",
        markup=False,
        highlight=False,
        soft_wrap=True,
    )
    hint_key = f"cli.hint.{exc.code}"
    hint = msg(hint_key)
    if hint != hint_key:
        state.err.print(f"  {hint}", style="yellow", markup=False, highlight=False, soft_wrap=True)
    _show_manual(state, None, mirror_args)
    raise typer.Exit(1)


def _show_status(state: AppState, status: UpdateStatus, channel: Channel) -> None:
    state.text(msg("cli.self.current", version=__version__))
    state.text(msg("cli.self.channel", channel=_channel_name(channel)))
    latest = status.latest
    if latest is None:
        state.text(msg("cli.self.no_release", channel=_channel_name(channel)))
    else:
        state.text(msg("cli.self.latest", version=latest.version, date=_date(latest.published_at)))
        if latest.url:
            state.text(msg("cli.self.release_page", url=latest.url), style="dim")
    if status.update_for(__version__, channel) is not None and latest is not None:
        state.text(msg("cli.self.available", version=latest.version), style="green")
    elif latest is not None:
        state.text(msg("cli.self.up_to_date"), style="green")
    host = feed_host(status.feed)
    state.text(msg("cli.self.checked_feed", feed=status.feed if host is None else host), style="dim")


# ============================================================================================
# orange self check
# ============================================================================================


@self_app.command("check", cls=LocalizedCommand)
@cli_command
def self_check(ctx: typer.Context, channel: ChannelOption = None, beta: BetaOption = False) -> None:
    state = get_state(ctx)
    config = load_app_config()
    selected = _channel(channel, beta, config)
    feed = resolve_feed(config.updates.feed_url)
    ensure_feed_allowed(feed, demo=demo_runtime())
    status, _ = check_releases(__version__, channel=selected, feed=feed)
    state.result(_status_json(status, selected), lambda: _show_status(state, status, selected))


# ============================================================================================
# orange self backup
# ============================================================================================


def _show_backup(state: AppState, folder: Path, manifest: Any) -> None:
    state.text(msg("cli.self.backup.done", path=str(folder)), style="green")
    state.text(
        msg(
            "cli.self.backup.home",
            files=manifest.home_files,
            size=human_bytes(manifest.home_bytes),
            archive=manifest.home_archive,
        ),
        style="dim",
    )
    for item in manifest.workspaces:
        name = item.name or Path(item.path).name
        if item.status == "ok":
            state.text(msg("cli.self.backup.workspace_ok", name=name, path=str(item.archive)), style="dim")
        else:
            state.text(msg("cli.self.backup.workspace_missing", name=name, path=item.path), style="yellow")
    if not manifest.include_workspaces:
        state.text(msg("cli.self.backup.no_workspaces"), style="dim")
    if manifest.skipped:
        state.text(msg("cli.self.backup.skipped", count=len(manifest.skipped)), style="dim")
    state.text(msg("cli.self.backup.restore", home=manifest.home), style="dim")


@self_app.command("backup", cls=LocalizedCommand)
@cli_command
def self_backup(
    ctx: typer.Context, skip_workspaces: Annotated[bool, typer.Option("--skip-workspaces")] = False
) -> None:
    state = get_state(ctx)
    if server_live():
        raise CliError("cli.self.server_running", "stop the server first (orange server stop)")
    if not state.json_output:
        state.note(msg("cli.self.backing_up"))
    folder, manifest = make_backup(
        reason="manual", orange_version=__version__, include_workspaces=not skip_workspaces
    )
    payload = {"path": str(folder), **manifest.model_dump(mode="json")}
    state.result(payload, lambda: _show_backup(state, folder, manifest))


# ============================================================================================
# orange self update
# ============================================================================================


@self_app.command("update", cls=LocalizedCommand)
@cli_command
def self_update(
    ctx: typer.Context,
    channel: ChannelOption = None,
    beta: BetaOption = False,
    version: Annotated[str | None, typer.Option("--version", metavar="X.Y.Z")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    skip_workspace_backup: Annotated[bool, typer.Option("--skip-workspace-backup")] = False,
) -> None:
    state = get_state(ctx)
    config = load_app_config()
    selected = _channel(channel, beta, config)
    feed = resolve_feed(config.updates.feed_url)
    mirror_args = installer_args(read_install_record())
    try:
        ensure_feed_allowed(feed, demo=demo_runtime())
        status, releases = check_releases(__version__, channel=selected, feed=feed)
    except UpdateError as exc:
        _report_check_error(state, exc, mirror_args)
    if version is not None:
        if parse_version(version) is None:
            raise CliError(
                "cli.self.version_not_found",
                f"no release {version}",
                details={"version": version},
                exit_code=2,
            )
        target = select_release(releases, selected, version=version)
        if target is None:
            raise CliError(
                "cli.self.version_not_found", f"no release {version}", details={"version": version}
            )
    else:
        target = status.latest
    current = parse_version(__version__)
    base: dict[str, Any] = {**_status_json(status, selected), "target": _release_json(target)}
    # nothing newer on the channel (a beta that is newer than the newest stable release counts as current)
    not_newer = current is not None and target is not None and target.parsed <= current and version is None
    if target is None or not_newer or (current is not None and target.parsed == current):
        state.result(
            {**base, "action": "none"},
            lambda: _show_status(state, status, selected),
        )
        return
    if current is not None and target.parsed < current:
        raise CliError(
            "cli.self.downgrade",
            f"{target.version} is older than {__version__}",
            details={"version": target.version, "current": __version__},
        )

    if not installer_managed():
        env = HomePaths(orange_home(create=False)).runtime_env

        def show_manual() -> None:
            _show_status(state, status, selected)
            state.text(msg("cli.self.manual.not_managed", env=str(env)), style="yellow")
            _show_manual(state, target, mirror_args)

        state.result({**base, "action": "manual", "manual": _manual_json(target, mirror_args)}, show_manual)
        return
    if not target.installable:
        raise CliError(
            "cli.self.not_installable",
            f"release {target.version} has no installer files",
            details={"version": target.version, "command": _manual_command(target, mirror_args)},
        )

    assert target.source is not None
    home = orange_home()
    paths = HomePaths(home)
    preview = installer_command(
        "install.sh", version=target.version, source=target.source, mirror_args=mirror_args, lang=state.locale
    )
    plan = {
        "from_version": __version__,
        "to_version": target.version,
        "channel": selected,
        "backup_folder": str(paths.backups),
        "backup_workspaces": not skip_workspace_backup,
        "installer": preview,
        "migrate": [str(paths.runtime_env / "bin" / "orange"), "migrate", "--all"],
    }

    def show_plan() -> None:
        state.text(
            msg(
                "cli.self.plan.header",
                current=__version__,
                version=target.version,
                channel=_channel_name(selected),
            ),
            style="bold",
        )
        if target.url:
            state.text(msg("cli.self.release_page", url=target.url), style="dim")
        key = "cli.self.plan.backup_home_only" if skip_workspace_backup else "cli.self.plan.backup"
        state.text(msg(key, path=str(paths.backups)))
        state.text(msg("cli.self.plan.install"))
        state.text("     " + " ".join(shlex.quote(a) for a in preview), style="bold cyan")
        if mirror_args:
            state.text(msg("cli.self.mirrors", args=" ".join(mirror_args)), style="dim")
        state.text(msg("cli.self.plan.migrate"))

    if dry_run:

        def show_dry_run() -> None:
            show_plan()
            state.text(msg("cli.self.plan.dry_run"), style="dim")

        state.result({**base, "action": "dry_run", "plan": plan}, show_dry_run)
        return
    ensure_feed_allowed(target.source, demo=demo_runtime())  # the release files, like the list
    if server_live():
        raise CliError("cli.self.server_running", "stop the server first (orange server stop)")
    if not yes:
        if state.json_output or not is_interactive():
            raise CliError("cli.self.confirm_required", "pass --yes to update without a question")
        show_plan()
        if not typer.confirm(msg("cli.self.confirm", version=target.version), default=False):
            state.note(msg("cli.aborted"))
            raise typer.Exit(1)
    elif not state.json_output:
        show_plan()

    # 4. backup (BackupFailed stops here: nothing was installed)
    if not state.json_output:
        state.note(msg("cli.self.backing_up"))
    folder, manifest = make_backup(
        reason="update",
        orange_version=__version__,
        target_version=target.version,
        channel=selected,
        include_workspaces=not skip_workspace_backup,
    )
    if not state.json_output:
        _show_backup(state, folder, manifest)
    # now, not after the installer: this process cannot import anything once the environment is switched
    keep = config.updates.keep_backups
    pruned = prune_update_backups(keep, home=paths.root, keep_folder=folder)
    if pruned and not state.json_output:
        state.text(msg("cli.self.backup.pruned", count=len(pruned), keep=keep), style="dim")

    # 5. the release's own installer, verified against its SHA256SUMS
    workdir = Path(tempfile.mkdtemp(prefix="orange-update-"))
    try:
        installer = fetch_verified_installer(target, workdir)
        command = installer_command(
            installer,
            version=target.version,
            source=target.source,
            mirror_args=mirror_args,
            lang=state.locale,
        )
        new_orange = str(paths.runtime_env / "bin" / "orange")
        migrate = [new_orange, "--lang", state.locale, "migrate", "--all"]
        if state.json_output:
            migrate.insert(1, "--json")
        # rendered now: after the installer, this process runs old code next to the new environment
        texts = {
            "installing": msg("cli.self.installing", version=target.version),
            "installer_failed": msg(
                "cli.self.installer_failed", code=_CODE, current=__version__, path=str(folder)
            ),
            "installer_incomplete": msg(
                "cli.self.installer_incomplete", code=_CODE, installed=_INSTALLED, path=str(folder)
            ),
            "migrating": msg("cli.self.migrating", version=target.version),
            "migrate_failed": msg(
                "cli.self.migrate_failed", code=_CODE, version=target.version, path=str(folder)
            ),
            "updated": msg("cli.self.updated", old=__version__, new=_INSTALLED),
            "version_differs": msg("cli.self.version_differs", installed=_INSTALLED, version=target.version),
        }
        updated_status = status.model_copy(update={"current_version": target.version})
        result: dict[str, Any] = {
            **base,
            "action": "update",
            "plan": plan,
            "backup": str(folder),
            "pruned_backups": [str(p) for p in pruned],
            "installer": {"command": command},
        }
        if not state.json_output:
            state.note(texts["installing"])
        installed = run_process(command, capture=state.json_output, env=INSTALLER_CALLER)
        result["installer"]["exit_code"] = installed.returncode
        if state.json_output:
            result["installer"]["output"] = (installed.stdout or "") + (installed.stderr or "")
        # what the environment runs now decides, not only the exit status: an installer that failed after
        # it switched the environment (e.g. the orange link) has still installed the new version
        running = _env_version(paths.runtime_env)
        switched = running is not None and running != __version__
        result["installer"]["switched"] = switched
        installer_ok = installed.returncode == 0
        if not installer_ok and not switched:
            if state.json_output:
                state.emit_json({**result, "ok": False})
            else:
                state.err.print(
                    texts["installer_failed"].replace(_CODE, str(installed.returncode)),
                    style="bold red",
                    markup=False,
                    highlight=False,
                    soft_wrap=True,
                )
            raise typer.Exit(1)
        # a release labelled with the wrong version shows here (the record is the fallback: the installer
        # writes it, but not writing it is no error)
        new_version = running or _recorded_version(paths.root) or target.version
        result["installed_version"] = new_version
        if not installer_ok and not state.json_output:
            state.err.print(
                texts["installer_incomplete"]
                .replace(_CODE, str(installed.returncode))
                .replace(_INSTALLED, new_version),
                style="yellow",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        if new_version != target.version:
            if not state.json_output:
                state.err.print(
                    texts["version_differs"].replace(_INSTALLED, new_version),
                    style="yellow",
                    markup=False,
                    highlight=False,
                    soft_wrap=True,
                )
            updated_status = updated_status.model_copy(update={"current_version": new_version})
        write_status(updated_status)

        # 6. the new version migrates the workspaces
        if not state.json_output:
            state.note(texts["migrating"])
        migrated = run_process(migrate, capture=state.json_output)
        result["migrate"] = {"command": migrate, "exit_code": migrated.returncode}
        if state.json_output:
            try:
                result["migrate"]["result"] = json.loads(migrated.stdout or "null")
            except ValueError:
                result["migrate"]["output"] = migrated.stdout
        ok = migrated.returncode == 0
        if state.json_output:
            state.emit_json({**result, "ok": ok and installer_ok})
        elif ok:
            state.console.print(
                texts["updated"].replace(_INSTALLED, new_version),
                style="green",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        else:
            state.err.print(
                texts["migrate_failed"].replace(_CODE, str(migrated.returncode)),
                style="bold red",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        if not ok or not installer_ok:
            raise typer.Exit(1)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ============================================================================================
# reminder after a command
# ============================================================================================


def maybe_remind(state: AppState, subcommand: str | None) -> None:
    """After a command: one line on stderr when the last check found a newer version, or a suggestion to
    check (``orange_core.updates.due_reminder``). Only in a terminal, never with ``--json`` or for
    ``orange self …``; local files only. Never raises."""
    if state.json_output or subcommand in (None, "self") or not stderr_is_tty():
        return
    try:
        from orange_core.mirrors import read_install_record as _record

        home = orange_home(create=False)
        if not home.is_dir():
            return
        config = load_app_config()
        record = _record(home)
        installed_at = None
        if record is not None and record.installed_at:
            try:
                installed_at = datetime.fromisoformat(record.installed_at.replace("Z", "+00:00"))
            except ValueError:
                installed_at = None
        now = utcnow()
        reminder = due_reminder(
            read_status(home),
            current_version=__version__,
            channel=config.updates.channel,
            remind=config.updates.remind,
            auto_check=config.updates.auto_check,
            installed_at=installed_at,
            now=now,
        )
        if reminder is None:
            return
        if reminder.kind == "update":
            text = msg("cli.update.available", version=str(reminder.version), current=__version__)
        else:
            feed = resolve_feed(config.updates.feed_url)
            if feed_host(feed) is not None and demo_runtime():
                return  # `orange self check` would be refused: demo mode never touches the network
            host = feed_host(feed) or msg("cli.self.feed_local")
            text = msg("cli.update.check_hint", days=reminder.days or 0, host=host)
        state.note(text)
        record_reminder(reminder, now=now, home=home)
    except Exception:
        return
