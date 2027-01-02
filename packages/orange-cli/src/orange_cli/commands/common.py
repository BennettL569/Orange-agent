"""Helpers shared by the command modules."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import typer

from orange_cli.sdk import ACTIVE_JOB_STATES, OrangeApiError
from orange_cli.state import AppState, CliError, msg

__all__ = [
    "confirm",
    "currency_info",
    "edit_text",
    "edit_until_saved",
    "format_local_time",
    "human_bytes",
    "is_interactive",
    "keep_text",
    "latest_job",
    "normalize_id",
    "other_chats_lines",
    "parse_model_options",
    "parse_selection",
    "read_secret",
]

#: Roles whose ``--model`` value is a panel (several models, comma-separated).
PANEL_ROLES = frozenset({"judge", "review_panel"})

_ID_RE = re.compile(r"^(?P<prefix>[A-Za-z]{0,3})(?P<number>\d+)$")


def normalize_id(value: str, prefix: str) -> str:
    """``7`` / ``p7`` / ``P0007`` → ``P0007``; anything else is returned unchanged."""
    text = value.strip()
    m = _ID_RE.match(text)
    if m and (not m.group("prefix") or m.group("prefix").upper() == prefix):
        number = int(m.group("number"))
        if number >= 1:
            return f"{prefix}{number:04d}"
    return text


def parse_selection(text: str) -> list[str]:
    """``"1,3"`` / ``"1 3"`` → ``["1", "3"]`` (order kept, duplicates removed)."""
    out: list[str] = []
    for token in re.split(r"[,\s，、]+", text.strip()):
        if token and token not in out:
            out.append(token)
    return out


def parse_model_options(values: list[str] | None) -> dict[str, str | list[str]] | None:
    """``--model ROLE=PROVIDER:MODEL`` (repeatable) → the ``models`` job parameter (plan §5.7 task
    level). The judge panel takes comma-separated models (``--model judge=a:x,b:y,c:z``); a later
    option for the same role replaces an earlier one. The server checks roles and routing rules."""
    out: dict[str, str | list[str]] = {}
    for raw in values or []:
        role, sep, value = raw.partition("=")
        role, value = role.strip(), value.strip()
        if not sep or not role or ":" not in value:
            raise CliError(
                "cli.model_option_invalid",
                f"--model must look like ROLE=PROVIDER:MODEL, got {raw!r}",
                details={"value": raw},
                exit_code=2,
            )
        if role in PANEL_ROLES:
            out[role] = [m.strip() for m in value.split(",") if m.strip()]
        else:
            out[role] = value
    return out or None


def is_interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def confirm(state: AppState, question: str, *, yes: bool, aborted_key: str = "cli.aborted") -> None:
    """Ask for confirmation unless ``--yes``; with ``--json`` a prompt is never shown (``--yes`` required).
    A declined prompt prints ``aborted_key`` (say what did *not* happen: "Cancelled." would read as
    "the job was cancelled" for ``explore cancel``) and exits with status 1."""
    if yes:
        return
    if state.json_output:
        raise CliError("cli.confirmation_required", "pass --yes to confirm")
    if not typer.confirm(question, default=False):
        state.note(msg(aborted_key))
        raise typer.Exit(1)


def ask_yes_no(question: str, *, default: bool | None = None) -> bool:
    """``question`` with "y" or "n" for an answer (Enter: ``default``; without one it must be typed). Like
    ``typer.confirm``, but after anything else it says what to type in the user's language."""
    hint = {None: "y/n", True: "Y/n", False: "y/N"}[default]
    while True:
        typed = typer.prompt(f"{question} [{hint}]", default="", show_default=False).strip().lower()
        if typed in ("y", "yes", "n", "no"):
            return typed.startswith("y")
        if not typed and default is not None:
            return default
        typer.echo(msg("cli.type_yes_or_no"))


def read_secret(state: AppState, *, from_stdin: bool, prompt_key: str, ask: bool = True) -> str | None:
    """Read an API key from stdin (``--key-stdin``) or a hidden prompt. Never echoed, never logged."""
    if from_stdin:
        value = typer.get_text_stream("stdin").read().strip()
        if not value:
            raise CliError("cli.key_empty", "no key on stdin")
        return value
    if not ask:
        return None
    value = typer.prompt(msg(prompt_key), hide_input=True, default="", show_default=False, err=True)
    value = value.strip()
    return value or None


def currency_info(state: AppState) -> dict[str, Any]:
    """``{currency, usd_to_cny}`` of the current workspace (empty when unavailable)."""
    cached = state.cache.get("currency")
    if cached is not None:
        return cached
    info: dict[str, Any] = {}
    try:
        config = state.ws_call(state.client().get_config)
        budget = config.get("budget") if isinstance(config, dict) else None
        if isinstance(budget, dict):
            info = {"currency": budget.get("currency"), "usd_to_cny": budget.get("usd_to_cny")}
    except Exception:
        info = {}
    state.cache["currency"] = info
    return info


def _job_sort_key(job: dict[str, Any]) -> tuple[str, str]:
    return (str(job.get("created_at") or ""), str(job.get("id") or ""))


def latest_job(jobs: list[dict[str, Any]], *, active_only: bool = False) -> dict[str, Any] | None:
    candidates = [j for j in jobs if isinstance(j, dict)]
    if active_only:
        candidates = [j for j in candidates if j.get("state") in ACTIVE_JOB_STATES]
    if not candidates:
        return None
    return max(candidates, key=_job_sort_key)


def edit_text(initial: str, *, suffix: str = ".md") -> str | None:
    """Open ``$VISUAL`` / ``$EDITOR`` on ``initial``; returns the new text or ``None`` if unchanged."""
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ("notepad" if os.name == "nt" else "vi")
    fd, name = tempfile.mkstemp(prefix="orange-", suffix=suffix)
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(initial)
        try:
            subprocess.run([*shlex.split(editor), str(path)], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise CliError("cli.editor_failed", str(exc), details={"editor": editor}) from exc
        text = path.read_text(encoding="utf-8")
    finally:
        path.unlink(missing_ok=True)
    return None if text == initial else text


def keep_text(state: AppState, text: str, *, prefix: str) -> str:
    """The user's text is never lost: it is written to a file whose path is printed."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", prefix=prefix, suffix=".yaml", delete=False) as handle:
        handle.write(text)
    state.note(msg("cli.venue.profile.kept", path=handle.name), style="yellow")
    return handle.name


def edit_until_saved(
    state: AppState,
    text: str,
    save: Callable[[str], Any],
    *,
    prefix: str,
    show_errors: Callable[[Exception], bool],
    edit: bool = True,
    unchanged_ok: bool = True,
) -> Any:
    """Open the editor on ``text`` and ``save`` the result; when ``show_errors`` says that the text needs a
    correction, it can be edited again. On every way out without a save (an error, Ctrl-C, "no" or an abort at the
    question) the text is kept in a file."""
    current = text
    first = True
    try:
        while True:
            if edit:
                changed = edit_text(current, suffix=".yaml")
                if first and changed is None and unchanged_ok:
                    state.result({"changed": False}, lambda: state.text(msg("cli.venue.profile.unchanged")))
                    return None
                current = current if changed is None else changed
            first = False
            try:
                return save(current)
            except (OrangeApiError, CliError) as exc:
                again = show_errors(exc) and edit and is_interactive()
                if again and typer.confirm(msg("cli.venue.profile.edit_again")):
                    continue
                raise
    except BaseException:
        keep_text(state, current, prefix=prefix)
        raise


def format_local_time(value: Any, *, empty: str = "") -> str:
    """Format an ISO timestamp (trailing ``Z`` accepted) in local time, ``%Y-%m-%d %H:%M``."""
    text = str(value or "")
    if not text:
        return empty
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text[:16].replace("T", " ")
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def other_chats_lines(others: list[dict[str, Any]], cache: str) -> list[str]:
    """Where chats are that the project's ``cache`` does not have, and how to get at them (``other_chats`` of
    ``orange_core.cache_location``)."""
    lines = []
    for chats in others:
        kind = "elsewhere" if not chats["used_by"] else "open" if chats["opens"] else "used_by"
        lines.append(msg(f"cli.cache.other.{kind}", path=chats["path"], folder=chats["used_by"] or ""))
    if any(not chats["opens"] for chats in others):
        lines.append(msg("cli.cache.other.hint", cache=cache))
    return lines


def human_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"  # pragma: no cover
