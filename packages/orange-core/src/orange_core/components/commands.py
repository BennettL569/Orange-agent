"""Running the external programs of component installs (``uv``, ``docker``, a component's interpreter).

Always an ``argv`` list (never a shell), an explicit environment (:mod:`orange_core.components.env`),
stdin closed, the child in a new session so that cancelling or a timeout kills the whole process group.
What a program prints goes to the install log line by line through :func:`orange_core.secrets.redact`
(a proxy URL with a password, a token in an error message never reaches the file); carriage-return
progress bars keep only their last state. :class:`CommandRunner` is the seam the tests replace: nothing
in the test suite runs ``uv`` or ``docker``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable

from orange_core.secrets import redact

__all__ = [
    "CommandRunner",
    "CommandTimeout",
    "ProcessHandle",
    "SubprocessRunner",
    "kill_group",
    "redacted_lines",
]

_POSIX = os.name == "posix"
MAX_CAPTURE = 1024 * 1024
#: A line longer than this is written in pieces (a program printing without newlines cannot fill memory).
_MAX_LINE = 64 * 1024


class CommandTimeout(Exception):
    """The program ran longer than its timeout (its process group was killed)."""


class ProcessHandle(Protocol):
    def kill(self) -> None: ...


@runtime_checkable
class CommandRunner(Protocol):
    def run(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str],
        log_path: Path,
        timeout: float,
        cwd: Path | None = None,
        on_start: Callable[[ProcessHandle], None] | None = None,
    ) -> int:
        """Run ``argv`` with stdout and stderr appended to ``log_path``; the exit code. Raises
        :class:`CommandTimeout` after ``timeout`` seconds and ``OSError`` when it cannot start."""
        ...

    def capture(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str],
        timeout: float,
        cwd: Path | None = None,
        on_start: Callable[[ProcessHandle], None] | None = None,
    ) -> tuple[int, str, str]:
        """Run ``argv`` and return ``(exit code, stdout, stderr)``; ``127`` when it cannot start,
        ``124`` on a timeout. ``on_start`` gets a handle that kills the process group (cancel)."""
        ...


def kill_group(proc: subprocess.Popen[bytes]) -> None:
    """Kill ``proc`` and everything it started (its process group)."""
    try:
        if _POSIX:
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


class _Handle:
    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc

    def kill(self) -> None:
        kill_group(self._proc)


class SubprocessRunner:
    """The real :class:`CommandRunner`."""

    def run(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str],
        log_path: Path,
        timeout: float,
        cwd: Path | None = None,
        on_start: Callable[[ProcessHandle], None] | None = None,
    ) -> int:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab") as log:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=dict(env),
                cwd=str(cwd) if cwd else None,
                start_new_session=_POSIX,
            )
            assert proc.stdout is not None
            copier = threading.Thread(
                target=_copy_redacted, args=(proc.stdout, log), name="orange-install-log", daemon=True
            )
            copier.start()
            if on_start is not None:
                on_start(_Handle(proc))
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                kill_group(proc)
                proc.wait()
                copier.join(10)
                raise CommandTimeout(f"{argv[0]} ran longer than {timeout:.0f} s") from exc
            copier.join(30)  # the rest of the output (a grandchild may still hold the pipe: bounded)
            return code

    def capture(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str],
        timeout: float,
        cwd: Path | None = None,
        on_start: Callable[[ProcessHandle], None] | None = None,
    ) -> tuple[int, str, str]:
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=dict(env),
                cwd=str(cwd) if cwd else None,
                start_new_session=_POSIX,
            )
        except OSError as exc:
            return 127, "", str(exc)
        if on_start is not None:
            on_start(_Handle(proc))
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_group(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            return 124, _decode(out), _decode(err) + f"\n(timed out after {timeout:.0f} s)"
        return proc.returncode, _decode(out), _decode(err)


def _decode(data: bytes | None) -> str:
    return (data or b"")[:MAX_CAPTURE].decode("utf-8", errors="replace")


def redacted_lines(data: bytes) -> list[str]:
    """The lines of ``data`` as the install log keeps them: decoded, carriage-return progress collapsed
    to its last state, each through :func:`~orange_core.secrets.redact`."""
    out: list[str] = []
    for raw in data.split(b"\n"):
        line = raw.rstrip(b"\r").rsplit(b"\r", 1)[-1]
        out.append(redact(line.decode("utf-8", errors="replace")))
    return out


def _copy_redacted(source: BinaryIO, log: BinaryIO) -> None:
    """Copy a program's output to the install log, line by line, redacted (runs in a thread)."""
    pending = b""
    try:
        while True:
            chunk = source.read1(65536) if hasattr(source, "read1") else source.read(65536)
            if not chunk:
                break
            pending += chunk
            if b"\n" in pending:
                complete, pending = pending.rsplit(b"\n", 1)
                _write_lines(log, redacted_lines(complete))
            if b"\r" in pending:  # a progress bar redrawing itself: keep its last state only
                last = pending.rstrip(b"\r").rsplit(b"\r", 1)[-1]
                pending = last + (b"\r" if pending.endswith(b"\r") else b"")
            if len(pending) > _MAX_LINE:
                _write_lines(log, redacted_lines(pending))
                pending = b""
        if pending.strip():
            _write_lines(log, redacted_lines(pending))
    except (OSError, ValueError):  # the pipe or the log closed under us (kill): nothing more to copy
        pass
    finally:
        try:
            source.close()
        except OSError:
            pass


def _write_lines(log: BinaryIO, lines: list[str]) -> None:
    text = "".join(line + "\n" for line in lines if line.strip())
    if text:
        log.write(text.encode("utf-8"))
        log.flush()
