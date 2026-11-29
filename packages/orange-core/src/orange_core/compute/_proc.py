"""Running small helper programs (``ssh``, ``nvidia-smi``, ``sysctl``) safely.

* always an ``argv`` list, never ``shell=True``;
* a clean environment (plan §5.17 item 8): Orange's own secrets never reach a child process. Only
  ``PATH``, ``HOME``, locale, user and temp-dir variables pass, plus ``SSH_AUTH_SOCK`` so the user's
  SSH agent keeps working;
* a timeout, stdin closed unless input is given, output decoded leniently and capped;
* (POSIX) the child starts in a new session, so it has no controlling terminal: ``ssh`` (and the
  jump-host ``ssh`` it starts) cannot open ``/dev/tty`` to ask for a password or a host-key
  confirmation even when ``orange serve`` runs in a terminal. On timeout the whole process group is
  killed (a ProxyCommand child included).
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["MAX_OUTPUT", "ProcResult", "clean_env", "run_argv"]

MAX_OUTPUT = 256 * 1024

_KEEP = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "SYSTEMROOT",
    "SSH_AUTH_SOCK",
)


def clean_env() -> dict[str, str]:
    """Environment for helper processes: nothing but the variables listed in ``_KEEP``."""
    return {k: os.environ[k] for k in _KEEP if k in os.environ}


@dataclass(frozen=True)
class ProcResult:
    returncode: int | None
    """``None`` when the process timed out."""
    stdout: str
    stderr: str
    timed_out: bool = False


def _decode(data: bytes | None) -> str:
    if not data:
        return ""
    return data[:MAX_OUTPUT].decode("utf-8", errors="replace")


_POSIX = os.name == "posix"


def _kill(proc: subprocess.Popen[bytes]) -> None:
    try:
        if _POSIX:
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass


def run_argv(
    argv: list[str],
    *,
    timeout: float,
    input_text: str | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> ProcResult:
    """Run ``argv``; never raises for a failing program (``OSError`` when it cannot start)."""
    env = clean_env()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=_POSIX,
    )
    data = input_text.encode("utf-8") if input_text is not None else None
    try:
        out, err = proc.communicate(input=data, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:  # a grandchild in another group still holds the pipes
            proc.kill()
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            proc.wait()
            out, err = b"", b""
        return ProcResult(None, _decode(out), _decode(err), timed_out=True)
    return ProcResult(proc.returncode, _decode(out), _decode(err))
