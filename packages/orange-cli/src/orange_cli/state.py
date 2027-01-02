"""Per-invocation CLI state: global options, locale, consoles, workspace discovery, server client,
error reporting and ``--json`` output."""

from __future__ import annotations

import functools
import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn, TypeVar

import typer
from orange_core.errors import OrangeError
from orange_core.i18n import SUPPORTED_LOCALES, normalize_locale, set_locale, t
from orange_core.paths import orange_home
from rich.console import Console
from typer.core import TyperCommand, TyperGroup
from typer.exceptions import TyperException

from orange_cli.sdk import OrangeApiError, OrangeClient, ServerIncompatible, ServerUnavailable, ensure_server

__all__ = [
    "EXIT_ERROR",
    "EXIT_INTERRUPTED",
    "EXIT_SERVER",
    "AppState",
    "CliError",
    "LocalizedCommand",
    "LocalizedGroup",
    "WorkspaceHandle",
    "apply_locale",
    "cli_command",
    "discover_workspace",
    "fail",
    "get_state",
    "label",
    "localized_error",
    "msg",
    "read_workspace_handle",
    "resolve_locale",
    "scrub_secrets",
]

F = TypeVar("F", bound=Callable[..., Any])

EXIT_ERROR = 1
EXIT_SERVER = 3
EXIT_INTERRUPTED = 130

ENV_LOCALE = "ORANGE_LOCALE"
_SECRET_KEYS = frozenset({"api_key", "token", "password", "secret", "passphrase", "key_value"})

#: Control characters (C0 except tab/newline, DEL, C1) and bidi overrides/isolates: untrusted text
#: (a skill diff, a chat transcript) must not be able to move the cursor or rewrite the terminal.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _escape_controls(value: str) -> str:
    """Replace terminal control / bidi characters with a visible escape (``\\x1b``, ``\\u202e``…)."""

    def repl(match: re.Match[str]) -> str:
        code = ord(match.group(0))
        return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"

    return _CONTROL_RE.sub(repl, value)


class CliError(Exception):
    """A CLI-side failure with a stable code (message key ``errors.<code>``)."""

    def __init__(
        self, code: str, message: str = "", *, details: dict[str, Any] | None = None, exit_code: int = 1
    ):
        self.code = code
        self.message = message or code
        self.details = details or {}
        self.exit_code = exit_code
        super().__init__(self.message)


def msg(key: str, /, **args: Any) -> str:
    """Translate a message key in the current locale (alias of :func:`orange_core.i18n.t`)."""
    return t(key, **args)


def label(key: str, fallback: str, /, **args: Any) -> str:
    """Translate ``key``; ``fallback`` when the catalog has no such key."""
    text = t(key, **args)
    return fallback if text == key else text


# ============================================================================================
# workspace discovery
# ============================================================================================


@dataclass(frozen=True)
class WorkspaceHandle:
    """What the CLI knows locally about a workspace (read from ``orange.toml`` without opening it)."""

    root: Path
    id: str
    name: str
    ui_locale: str | None = None
    schema_version: int | None = None


def discover_workspace(start: Path | None = None) -> Path | None:
    """Walk up from ``start`` (default: cwd) to the nearest directory containing ``orange.toml``.

    A parent folder that cannot be read is passed over; ``start`` itself must be readable (``config.unreadable``).
    """
    from orange_core.config import ConfigUnreadable, has_config

    try:
        here = (start or Path.cwd()).resolve()
    except OSError as exc:  # the current folder was deleted, or it is not readable
        raise ConfigUnreadable(start or Path("."), exc) from exc
    for candidate in (here, *here.parents):
        try:
            if has_config(candidate):
                return candidate
        except ConfigUnreadable:
            if candidate == here:
                raise
    return None


def workspace_around(path: Path) -> Path | None:
    """The project that a path given by the user is in; ``None`` when the path does not exist, too."""
    from orange_core.config import ConfigUnreadable

    path = path.expanduser()
    try:
        there = path.exists()
    except OSError as exc:
        raise ConfigUnreadable(path, exc) from exc
    return discover_workspace(path) if there else None


def _raw_toml(path: Path) -> dict[str, Any]:
    from orange_core.config import read_toml

    try:
        return read_toml(path)
    except OrangeError:
        return {}


def read_workspace_handle(root: Path) -> WorkspaceHandle:
    """Parse the identity of the workspace at ``root`` (no validation beyond what is needed)."""
    from orange_core.config import read_toml

    data = read_toml(root / "orange.toml")
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    locale = data.get("locale") if isinstance(data.get("locale"), dict) else {}
    ws_id = project.get("workspace_id")
    if not isinstance(ws_id, str) or not ws_id.strip():
        raise CliError(
            "cli.workspace_invalid",
            f"{root}/orange.toml has no project.workspace_id",
            details={"path": str(root)},
        )
    version = data.get("schema_version")
    return WorkspaceHandle(
        root=root,
        id=ws_id,
        name=str(project.get("name") or root.name),
        ui_locale=locale.get("ui_locale") if isinstance(locale.get("ui_locale"), str) else None,
        schema_version=version if isinstance(version, int) else None,
    )


def _resolve_root(option: str | None) -> Path | None:
    if option:
        from orange_core.workspace import WorkspaceNotFound, resolve_workspace

        try:
            return resolve_workspace(option)
        except WorkspaceNotFound:  # not on the list (an entry whose folder is gone or replaced is refused)
            found = workspace_around(Path(option))
            if found is None:
                raise CliError(
                    "cli.no_workspace", f"no workspace at {option}", details={"path": option}
                ) from None
            return found
    return discover_workspace()


# ============================================================================================
# locale
# ============================================================================================


def _clamp_locale(value: str | None) -> str | None:
    if not value:
        return None
    loc = normalize_locale(value)
    if loc.startswith("zh"):
        return "zh-CN"
    return loc if loc in SUPPORTED_LOCALES else "en"


def resolve_locale(cli_lang: str | None, workspace_root: Path | None) -> str:
    """``--lang`` > ``$ORANGE_LOCALE`` > workspace ``[locale].ui_locale`` > app config > ``en``."""
    for candidate in (cli_lang, os.environ.get(ENV_LOCALE)):
        loc = _clamp_locale(candidate)
        if loc:
            return loc
    if workspace_root is not None:
        locale = _raw_toml(workspace_root / "orange.toml").get("locale")
        if isinstance(locale, dict):
            loc = _clamp_locale(locale.get("ui_locale"))
            if loc:
                return loc
    locale = _raw_toml(orange_home(create=False) / "config.toml").get("locale")
    if isinstance(locale, dict):
        loc = _clamp_locale(locale.get("ui_locale"))
        if loc:
            return loc
    return "en"


# ============================================================================================
# state
# ============================================================================================


def scrub_secrets(value: Any) -> Any:
    """Mask values of secret-looking keys anywhere in a JSON structure (defence in depth)."""
    if isinstance(value, dict):
        return {
            k: ("***" if k.lower() in _SECRET_KEYS and v not in (None, "") else scrub_secrets(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub_secrets(v) for v in value]
    return value


def _make_console(*, stderr: bool = False) -> Console:
    stream = sys.stderr if stderr else sys.stdout
    terminal = stream.isatty()
    width = None
    if not terminal:
        try:
            width = int(os.environ.get("COLUMNS", "120"))
        except ValueError:
            width = 120
    # markup=False: strings from the server / papers / LLMs must never be parsed as Rich markup
    return Console(file=stream, highlight=False, markup=False, width=width, soft_wrap=False)


@dataclass
class AppState:
    """Created by the root callback for every invocation (``ctx.obj``)."""

    workspace_option: str | None = None
    json_output: bool = False
    locale: str = "en"
    #: The interface language was chosen for this invocation (``--lang`` / ``$ORANGE_LOCALE``).
    locale_explicit: bool = False
    home: Path | None = None
    _console: Console | None = field(default=None, repr=False)
    _err_console: Console | None = field(default=None, repr=False)
    _client: OrangeClient | None = field(default=None, repr=False)
    _handle: WorkspaceHandle | None = field(default=None, repr=False)
    _handle_resolved: bool = False
    _remote_id: str | None = None
    #: Per-invocation memo (e.g. the project currency).
    cache: dict[str, Any] = field(default_factory=dict)

    # --- output ------------------------------------------------------------------------------
    @property
    def console(self) -> Console:
        if self._console is None:
            self._console = _make_console()
        return self._console

    @property
    def err(self) -> Console:
        if self._err_console is None:
            self._err_console = _make_console(stderr=True)
        return self._err_console

    def print(self, *objects: Any, **kwargs: Any) -> None:
        """Human output (suppressed with ``--json``)."""
        if not self.json_output:
            self.console.print(*objects, **kwargs)

    def text(self, value: str, *, style: str | None = None) -> None:
        """Print plain text without markup interpretation (terminal control characters escaped)."""
        if not self.json_output:
            self.console.print(
                _escape_controls(value), style=style, markup=False, highlight=False, soft_wrap=True
            )

    def note(self, value: str, *, style: str = "dim") -> None:
        """Progress / hint messages go to stderr so ``--json`` stdout stays parseable."""
        self.err.print(_escape_controls(value), style=style, markup=False, highlight=False, soft_wrap=True)

    def emit_json(self, value: Any) -> None:
        sys.stdout.write(
            json.dumps(scrub_secrets(value), ensure_ascii=False, indent=2, sort_keys=True, default=str)
        )
        sys.stdout.write("\n")
        sys.stdout.flush()

    def emit_json_line(self, value: Any) -> None:
        sys.stdout.write(json.dumps(scrub_secrets(value), ensure_ascii=False, sort_keys=True, default=str))
        sys.stdout.write("\n")
        sys.stdout.flush()

    def result(self, value: Any, render: Callable[[], None] | None = None) -> None:
        """``--json`` → dump ``value``; otherwise call ``render``."""
        if self.json_output:
            self.emit_json(value)
        elif render is not None:
            render()

    # --- workspace ---------------------------------------------------------------------------
    def workspace(self, *, required: bool = True) -> WorkspaceHandle | None:
        if not self._handle_resolved:
            root = _resolve_root(self.workspace_option)
            self._handle = read_workspace_handle(root) if root is not None else None
            self._handle_resolved = True
        if self._handle is None and required:
            raise CliError("cli.no_workspace", "no Orange workspace here", details={"cwd": str(Path.cwd())})
        return self._handle

    def require_workspace(self) -> WorkspaceHandle:
        handle = self.workspace(required=True)
        assert handle is not None
        return handle

    # --- server ------------------------------------------------------------------------------
    def client(self) -> OrangeClient:
        if self._client is None:
            self._client = ensure_server(
                self.home or orange_home(), on_spawn=lambda: self.note(msg("cli.server.starting"))
            )
        return self._client

    def ws_id(self) -> str:
        """Server-side id of the current workspace, once the server has opened the current FOLDER.

        The id in ``orange.toml`` alone does not say which folder is meant: a copy has the id of its original,
        and a request with that id would work on the original. The server refuses the copy when it is asked to
        open its folder (``workspace.duplicate_id``), so no command gets as far as using the id. When the
        folder holds another project by then, that is not the one the command was given for."""
        if self._remote_id is None:
            from orange_core.workspace import WorkspaceFolderReplaced

            handle = self.require_workspace()
            ref = self.client().open_workspace(handle.root, init=False)
            if ref.get("id") != handle.id:
                raise WorkspaceFolderReplaced(
                    f"the folder of workspace {handle.id!r} holds another project",
                    details={
                        "workspace_id": handle.id,
                        "name": handle.name,
                        "path": str(handle.root),
                        "other_name": str(ref.get("name") or handle.root.name),
                    },
                )
            self._remote_id = handle.id
        return self._remote_id

    def ws_call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Call ``fn(ws_id, *args)`` for the current workspace (:meth:`ws_id`)."""
        return fn(self.ws_id(), *args, **kwargs)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


# ============================================================================================
# localized help option
# ============================================================================================


def _localize_help_option(option: Any, cmd: Any) -> Any:
    if option is not None:
        text = t("cli.help_ui.help")
        if text != "cli.help_ui.help":
            if getattr(cmd, "rich_markup_mode", None) == "rich":  # plain catalog text, not markup
                from rich.markup import escape

                text = escape(text)
            option.help = text
    return option


class LocalizedCommand(TyperCommand):
    """Command whose ``--help`` option text follows the interface language (click creates that
    option lazily, after :func:`orange_cli.main.localize_help` ran)."""

    def get_help_option(self, ctx: Any) -> Any:
        return _localize_help_option(super().get_help_option(ctx), self)


class LocalizedGroup(TyperGroup):
    """Group counterpart of :class:`LocalizedCommand` (``cls`` of every sub-app)."""

    def get_help_option(self, ctx: Any) -> Any:
        return _localize_help_option(super().get_help_option(ctx), self)


def get_state(ctx: typer.Context) -> AppState:
    root = ctx.find_root()
    if not isinstance(root.obj, AppState):
        root.obj = AppState()
    return root.obj


# ============================================================================================
# errors
# ============================================================================================


def _scalar_args(details: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in details.items() if isinstance(v, (str, int, float)) and k != "locale"}


#: Errors whose English detail names the offending value and what is allowed (a Pydantic message
#: such as "explore.max_rounds: Input should be >= 1"): it is shown in every language.
_DETAIL_CODES = frozenset({"validation_failed", "config.invalid", "config.parse_error"})
#: Error codes whose ``details.reason`` is a stable code, worded by ``<prefix>.<reason>``.
_REASON_TEXTS: dict[str, str] = {
    "point.evidence_refused": "points.status",
    "point.fix_refused": "points.fix_error",
    "point.invalid_transition": "points.transition_error",
    "point.revise_refused": "points.revise_error",
    "point.score_review_refused": "points.score_review_error",
}


def _is_untranslated(code: str, message: str) -> bool:
    """A server / domain message in English shown under another interface language, which the
    localized ``errors.<code>`` text already says (details that matter are rendered separately)."""
    from orange_core.i18n import get_locale

    if get_locale().startswith("en") or code in _DETAIL_CODES:
        return False
    return all(ord(ch) < 0x2E80 for ch in message)  # no CJK: not localized


def _error_fields(details: dict[str, Any]) -> list[str]:
    """Field paths named by a validation error (``details.errors[].loc`` / ``fields`` / ``field``)."""
    out: list[str] = []
    for entry in details.get("errors") or []:
        if isinstance(entry, dict) and entry.get("loc") not in (None, ""):
            loc = entry["loc"]
            out.append(".".join(str(p) for p in loc) if isinstance(loc, list | tuple) else str(loc))
    fields = details.get("fields")
    if isinstance(fields, list):
        out += [str(f) for f in fields if isinstance(f, str | int)]
    if isinstance(details.get("field"), str):
        out.append(details["field"])
    return list(dict.fromkeys(f for f in out if f and f != "body"))


def _reason_label(code: str, details: dict[str, Any]) -> str | None:
    """The catalog label ``errors.<code>.reason.<details.reason>`` of a reason code (``None`` without one),
    so a localized message never shows a raw code such as ``case_conflict``."""
    reason = details.get("reason")
    if not isinstance(reason, str) or not reason:
        return None
    key = f"errors.{code}.reason.{reason}"
    text = t(key, **_scalar_args(details))
    return None if text == key else text


def localized_error(code: str, message: str, details: dict[str, Any]) -> str:
    key = f"errors.{code}"
    args = _scalar_args(details)
    reason = _reason_label(code, details)
    if reason is not None:
        args["reason"] = reason
    text = t(key, **args)
    return message if text == key else text


def fail(
    state: AppState,
    code: str,
    message: str,
    details: dict[str, Any],
    *,
    status: int = 0,
    exit_code: int = EXIT_ERROR,
    show_message: bool = True,
) -> NoReturn:
    """Report an error and exit. Human output: the localized message (``errors.<code>``), then —
    when ``show_message`` — the original (server / domain) message if it adds information,
    ``details.reason`` and a ``cli.hint.<code>`` hint; ``--json``: the envelope on stdout."""
    if state.json_output:
        error: dict[str, Any] = {"code": code, "message": message, "details": details}
        if status:
            error["status"] = status
        state.emit_json({"error": error})
    else:
        text = localized_error(code, message, details)
        state.err.print(
            msg("cli.error.prefix", message=text),
            style="bold red",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
        transition = code == "point.invalid_transition"
        reason = details.get("reason")
        if (transition and reason == "not_allowed") or code.startswith(("papers.invalid_transition", "papers.template_", "results.figure_exists")):
            reason = None  # already worded inside the localized message
        prefix = _REASON_TEXTS.get(code)
        if prefix and isinstance(reason, str) and reason:
            worded = label(f"{prefix}.{reason}", "")
            if worded:
                reason = worded
                if not transition:
                    show_message = False  # the worded reason says what the server's message says
        point_status = details.get("status") if transition else None
        if isinstance(point_status, str) and point_status:
            # the localized status says what the server's English message ("action 'request_verify' is
            # not allowed for a point in status 'verified'") says, without internal action names
            show_message = False
            state.err.print(
                "  "
                + msg("cli.error.point_status", status=label(f"points.status.{point_status}", point_status)),
                style="dim",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        if show_message and text != message and message and message != code:
            if not _is_untranslated(code, message):
                state.err.print(f"  {message}", style="dim", markup=False, highlight=False, soft_wrap=True)
            else:
                # the English detail is not shown; the fields it is about are
                fields = _error_fields(details)
                if fields and code != "results.invalid":  # its message names the field
                    state.err.print(
                        "  " + msg("cli.error.fields", fields=", ".join(fields)),
                        style="dim",
                        markup=False,
                        highlight=False,
                        soft_wrap=True,
                    )
        if prefix is None and isinstance(reason, str) and reason:
            # errors.<code>.reason.<reason>, when the catalog labels the code
            reason = _reason_label(code, details) or reason
        if isinstance(reason, str) and reason and reason != text and reason not in text:
            state.err.print(
                f"  {msg('cli.error.reason', reason=reason)}",
                style="dim",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        hint_key = f"cli.hint.{code}"
        hint = t(hint_key, **_scalar_args(details))
        if hint != hint_key:
            state.err.print(f"  {hint}", style="yellow", markup=False, highlight=False, soft_wrap=True)
    raise typer.Exit(exit_code)


def cli_command(fn: F) -> F:
    """Decorator for every command: maps errors to localized messages and exit codes.

    Exit codes: 0 ok, 1 error, 2 usage error (Typer), 3 server unavailable / incompatible, 130 Ctrl-C.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        ctx = kwargs.get("ctx") or next((a for a in args if isinstance(a, typer.Context)), None)
        state = get_state(ctx) if ctx is not None else AppState()
        try:
            return fn(*args, **kwargs)
        except (typer.Exit, typer.Abort, TyperException):
            raise
        except (ServerUnavailable, ServerIncompatible) as exc:
            fail(
                state,
                exc.code,
                exc.message,
                exc.details,
                status=exc.status,
                exit_code=EXIT_SERVER,
                show_message=not exc.code.startswith("cli."),
            )
        except OrangeApiError as exc:
            fail(state, exc.code, exc.message, exc.details, status=exc.status)
        except CliError as exc:
            fail(state, exc.code, exc.message, exc.details, exit_code=exc.exit_code, show_message=False)
        except OrangeError as exc:
            fail(state, exc.code, exc.message, exc.details)
        except KeyboardInterrupt:
            state.note(msg("cli.interrupted"))
            raise typer.Exit(EXIT_INTERRUPTED) from None
        except Exception as exc:  # unexpected: a local crash report if the user opted in, then re-raise
            _record_crash(ctx, exc)
            raise
        finally:
            state.close()

    return wrapper  # type: ignore[return-value]


def _record_crash(ctx: typer.Context | None, exc: BaseException) -> None:
    """``[telemetry] crash_reports`` of this computer's ``config.toml``: a scrubbed local report with
    the command name only (:mod:`orange_core.privacy.crash`). Never raises."""
    try:
        from orange_core.config import load_app_config
        from orange_core.privacy.crash import record_crash

        enabled = bool(load_app_config().telemetry.crash_reports)
        command = ctx.command_path.replace(" ", ".") if ctx is not None else None
        record_crash(exc, enabled=enabled, kind="cli", command=command)
    except Exception:  # pragma: no cover - the original error is what matters
        return


def apply_locale(state: AppState, lang: str | None) -> None:
    root = None
    try:
        handle = state.workspace(required=False)
        root = handle.root if handle else None
    except (CliError, OrangeError):
        root = None
    state.locale = resolve_locale(lang, root)
    state.locale_explicit = bool(_clamp_locale(lang) or _clamp_locale(os.environ.get(ENV_LOCALE)))
    set_locale(state.locale)
