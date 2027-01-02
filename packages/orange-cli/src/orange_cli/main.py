"""``orange`` — Typer application (plan D4: subcommands + progress output; §5.2.1 command table).

Global options (accepted before or after the subcommand)::

    --workspace / -w PATH|ID   workspace (default: nearest orange.toml from the current directory up)
    --json                     machine-readable output (errors: {"error": {...}} on stdout, exit 1/3)
    --lang en|zh-CN            interface language (default: $ORANGE_LOCALE, workspace ui_locale,
                               app config, en)

Exit codes: 0 ok · 1 error (also: a job followed with ``explore start|status --follow`` ended
failed, cancelled or orphaned; ``point sync`` conflicts; failed ``doctor`` / ``provider test`` checks)
· 2 usage · 3 server unavailable/incompatible · 130 interrupted.

Help texts live in the ``cli`` message catalog (``cli.help.<command path>`` for commands,
``cli.opt.<command path>.<parameter>`` for options) and are applied for the resolved locale before
the command line is parsed, so ``--help`` is localized too (the ``--help`` option's own text comes
from ``cli.help_ui.help`` via :class:`~orange_cli.state.LocalizedCommand` / ``LocalizedGroup``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import typer
from orange_core.errors import OrangeError
from orange_core.i18n import SUPPORTED_LOCALES, normalize_locale, set_locale, t

from orange_cli import __version__
from orange_cli.commands import (
    chat,
    components,
    compute,
    exp,
    maintenance,
    papers,
    permissions,
    point_drafts,
    privacy,
    project,
    ratings,
    references,
    research,
    results,
    selfcmd,
    settings,
    templates,
    venues,
    workspace,
)
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    apply_locale,
    discover_workspace,
    resolve_locale,
)

__all__ = ["app", "hoist_global_options", "localize_help", "main"]

_VALUE_OPTIONS = ("--workspace", "-w", "--lang")
_FLAG_OPTIONS = ("--json",)


def hoist_global_options(args: Sequence[str]) -> list[str]:
    """Move global options found after the subcommand to the front (``orange point list --json``)."""
    front: list[str] = []
    rest: list[str] = []
    items = list(args)
    i = 0
    while i < len(items):
        arg = items[i]
        if arg == "--":
            rest.extend(items[i:])
            break
        if arg in _FLAG_OPTIONS:
            front.append(arg)
        elif arg in _VALUE_OPTIONS and i + 1 < len(items):
            front.extend([arg, items[i + 1]])
            i += 1
        elif any(arg.startswith(opt + "=") for opt in _VALUE_OPTIONS if opt.startswith("--")):
            front.append(arg)
        else:
            rest.append(arg)
        i += 1
    return front + rest


def _option_value(args: Sequence[str], *names: str) -> str | None:
    for i, arg in enumerate(args):
        if arg == "--":
            break
        if arg in names and i + 1 < len(args):
            return args[i + 1]
        for name in names:
            if name.startswith("--") and arg.startswith(name + "="):
                return arg.split("=", 1)[1]
    return None


def _boot_locale(args: Sequence[str]) -> str:
    """Locale for help texts, resolved from the raw command line before parsing."""
    root: Path | None = None
    workspace = _option_value(args, "--workspace", "-w")
    try:
        if workspace:
            from orange_core.workspace import resolve_workspace

            root = resolve_workspace(workspace)
        else:
            root = discover_workspace()
    except (OrangeError, OSError, CliError):
        root = None
    try:
        return resolve_locale(_option_value(args, "--lang"), root)
    except Exception:
        return "en"


def _translated(key: str, locale: str) -> str | None:
    text = t(key, locale)
    return None if text == key else text


def help_text(text: str, cmd: Any) -> str:
    """A catalog text as ``cmd`` renders it: the catalog holds plain text, and Typer's rich help reads
    help as Rich markup (``[@key]``, ``[review]``, ``[user@]`` would be taken for tags and dropped), so
    brackets are escaped for a command in ``rich`` markup mode."""
    if getattr(cmd, "rich_markup_mode", None) == "rich":
        from rich.markup import escape

        return escape(text)
    return text


def localize_help(cmd: Any, path: tuple[str, ...], locale: str) -> None:
    """Apply ``cli.help.*`` / ``cli.opt.*`` texts to a command tree (fresh per invocation)."""
    dotted = ".".join(path) if path else "orange"
    text = _translated(f"cli.help.{dotted}", locale)
    if text is not None:
        cmd.help = help_text(text, cmd)
        cmd.short_help = None
    for param in getattr(cmd, "params", []):
        name = getattr(param, "name", None)
        if not name:
            continue
        ptext = _translated(f"cli.opt.{dotted}.{name}", locale)
        if ptext is not None:
            param.help = help_text(ptext, cmd)
    for name, sub in (getattr(cmd, "commands", None) or {}).items():
        localize_help(sub, (*path, name), locale)


def _localize_chrome(locale: str) -> None:
    """Section titles of Typer's rich help (module constants read at render time)."""
    try:
        from typer import rich_utils
    except ImportError:  # pragma: no cover - rich is a dependency
        return
    for attr, key in (
        ("ARGUMENTS_PANEL_TITLE", "cli.help_ui.arguments"),
        ("OPTIONS_PANEL_TITLE", "cli.help_ui.options"),
        ("COMMANDS_PANEL_TITLE", "cli.help_ui.commands"),
        ("ERRORS_PANEL_TITLE", "cli.help_ui.error"),
        ("ABORTED_TEXT", "cli.aborted"),
    ):
        text = _translated(key, locale)
        if text is not None and hasattr(rich_utils, attr):
            setattr(rich_utils, attr, text)


class OrangeGroup(LocalizedGroup):
    """Root group: hoists global options and localizes help before parsing."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if ctx.parent is None:
            args = hoist_global_options(args)
            locale = _boot_locale(args)
            set_locale(locale)
            localize_help(self, (), locale)
            _localize_chrome(locale)
        return super().parse_args(ctx, args)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"orange {__version__}")
        raise typer.Exit()


app = typer.Typer(
    name="orange",
    cls=OrangeGroup,
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@app.callback()
def root(
    ctx: typer.Context,
    workspace: Annotated[str | None, typer.Option("--workspace", "-w", metavar="PATH|ID")] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    lang: Annotated[str | None, typer.Option("--lang", metavar="en|zh-CN")] = None,
    version: Annotated[bool, typer.Option("--version", callback=_version_callback, is_eager=True)] = False,
) -> None:
    """Orange — local academic research agent."""
    if lang is not None and normalize_locale(lang) not in SUPPORTED_LOCALES:
        raise typer.BadParameter(t("errors.cli.invalid_locale", value=lang), param_hint="--lang")
    state = AppState(workspace_option=workspace, json_output=json_output)
    ctx.obj = state
    apply_locale(state, lang)
    # plan §5.16: Orange never updates itself, it reminds (one line on stderr, terminals only)
    subcommand = ctx.invoked_subcommand
    ctx.call_on_close(lambda: selfcmd.maybe_remind(state, subcommand))


# --- project -----------------------------------------------------------------------------------
app.command("init", cls=LocalizedCommand)(project.init_cmd)
app.command("web", cls=LocalizedCommand)(project.web_cmd)
app.add_typer(workspace.workspace_app, name="workspace")
app.add_typer(project.server_app, name="server")
app.add_typer(project.config_app, name="config")
app.command("doctor", cls=LocalizedCommand)(project.doctor_cmd)
app.command("export", cls=LocalizedCommand)(project.export_cmd)
app.command("import", cls=LocalizedCommand)(maintenance.import_cmd)
app.command("migrate", cls=LocalizedCommand)(maintenance.migrate_cmd)
app.add_typer(maintenance.cache_app, name="cache")
app.command("history", cls=LocalizedCommand)(maintenance.history_cmd)
app.command("rollback", cls=LocalizedCommand)(maintenance.rollback_cmd)
app.add_typer(selfcmd.self_app, name="self")
# --- research ----------------------------------------------------------------------------------
app.add_typer(research.direction_app, name="direction")
app.add_typer(research.explore_app, name="explore")
research.point_app.command("confirm", cls=LocalizedCommand)(point_drafts.point_confirm)
research.point_app.command("edit", cls=LocalizedCommand)(point_drafts.point_edit)
research.point_app.command("import", cls=LocalizedCommand)(point_drafts.point_import)
research.point_app.command("rate", cls=LocalizedCommand)(ratings.point_rate)
app.add_typer(research.point_app, name="point")
app.command("inbox", cls=LocalizedCommand)(research.inbox_cmd)
app.command("answer", cls=LocalizedCommand)(research.answer_cmd)
app.add_typer(chat.chat_app, name="chat")
app.add_typer(venues.venue_app, name="venue")
app.add_typer(papers.paper_app, name="paper")
app.add_typer(templates.template_app, name="template")
app.add_typer(references.ref_app, name="ref")
app.command("lint-numbers", cls=LocalizedCommand)(papers.lint_numbers_cmd)
# --- settings ----------------------------------------------------------------------------------
app.add_typer(settings.model_app, name="model")
app.add_typer(settings.provider_app, name="provider")
app.add_typer(settings.api_app, name="api")
app.add_typer(settings.kb_app, name="kb")
app.add_typer(settings.skill_app, name="skill")
app.add_typer(settings.budget_app, name="budget")
app.add_typer(privacy.privacy_app, name="privacy")
app.add_typer(permissions.permissions_app, name="permissions")
# --- compute & runs ----------------------------------------------------------------------------
app.add_typer(compute.compute_app, name="compute")
app.add_typer(components.component_app, name="component")
app.add_typer(compute.run_app, name="run")
app.add_typer(exp.exp_app, name="exp")
# --- data, figures, tables, reproduction packages -----------------------------------------------
app.add_typer(results.data_app, name="data")
app.add_typer(results.figure_app, name="figure")
app.add_typer(results.table_app, name="table")
app.add_typer(results.repro_app, name="repro")


def main() -> None:  # pragma: no cover - console entry point
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
